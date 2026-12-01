"""Carries a Claude Code chat that is still working to a cloud machine when the Mac is about to sleep.

Off until `switchboard cloud on`. When it is on and the lid shuts on battery power while a chat's turn is still going
(awake.py: the Mac then sleeps whatever is held, and the chat stops), that chat is started again as a cloud session:
`claude --cloud DESCRIPTION`, run in the folder the chat's work last ran in. With nothing else set, the session runs
on Anthropic's own cloud machines (Claude Code on the web), so nothing has to be set up. `switchboard cloud on
--environment ccpool_...` runs it on a self-hosted environment of your own instead.

A machine of your own over SSH, a Mac in the cloud or a Linux box: `switchboard cloud on --ssh HOST`. Nothing goes
through GitHub: the folder is copied straight there as it is (tar over ssh), the chat's own file is put in that
machine's Claude Code folder, and `claude --resume ID` starts there in tmux, so the same chat goes on, not a note of
it. A Mac there gets the folder whole; Linux gets it without what is built for one system (node_modules, .venv,
__pycache__ and the like: SYSTEM_BUILT), to be installed there again. It goes to the same path when that machine lets
it be made (paths the chat names keep working), else to a folder of that name in its home. Files that usually hold a
secret stay behind unless `--with-secrets` (SECRET_NAMES). What runs on this Mac (a server, a database) does not
move. That machine needs Claude Code signed in, and tmux; `ssh -t HOST tmux attach -t sb-<chat>` opens the chat there.

Any other sandbox: `switchboard cloud on --run "COMMAND"`. Switchboard runs your command at once (no shell; split as a
shell would split it; nothing is pushed first, so nothing waits on GitHub) in the chat's folder instead of
`claude --cloud`, for up to OWN_WAIT seconds, with SWITCHBOARD_CLOUD_REPO (origin's address) and
SWITCHBOARD_CLOUD_PROMPT (the words a cloud session would start with) in its environment, and, for a machine of your own that should be an exact copy,
SWITCHBOARD_CLOUD_FOLDER (the folder on this Mac), SWITCHBOARD_CLOUD_FOLDERS (every folder the chat's work ran in,
one per line, that one first: work_folders()), SWITCHBOARD_CLOUD_CHAT (the chat's own file) and
SWITCHBOARD_CLOUD_CHAT_ID: copied into that machine's Claude Code folder, `claude --resume ID` goes on with the chat
itself. Your command decides what it copies; the chat's file holds every tool's output as it was. The first https link it prints is the link you are given. Starting a
sandbox at E2B, Modal, Daytona, Codespaces or a machine of your own is that command's work, not Switchboard's.

What goes: a copy of what you were working on. The folder's files as they are now, committed or not (untracked files
too, except what .gitignore leaves out and files that usually hold a secret: redact.secret_file), go up as one commit
on a branch of their own, switchboard/cloud-<chat>, pushed to the folder's `origin`; your own branch, index and files
are not touched. The commit also holds HANDOFF.md, the note `switchboard continue` writes of the chat (handoff.make:
no model call, what looks like a secret taken out). The cloud session's first words name that branch and the note.
When the folder has no git repository or no origin, or the push fails, only the words go: your last request, with
what looks like a secret taken out. Each chat goes once. Nothing is sent while the lid is open or the Mac is on power,
except by `switchboard cloud now`. Switchboard passes no flag that loosens the cloud session's permissions.

Checked against Claude Code 2.1.332 `claude --help`: "--cloud [description|session_id|url]  Create a cloud session with
the given description" and "--environment <environment_id>  Create a new cloud session that runs on the given
self-hosted environment (ccpool_...)". Tried on a Mac (2026-11-29): `switchboard cloud now` pushed the
copy, the session was made, and it worked on the copy's branch. Not tried yet: how often a lid shut on battery leaves
time for the push and the start before the Mac sleeps.
"""
import json
import os
import re
import subprocess
import tempfile
import threading
import time

from . import core

KEY = 'cloud'           # settings.json: {"on", "environment": "ccpool_...", "run": "COMMAND", "ssh": HOST, "secrets"}
ENVIRONMENT_RE = re.compile(r'^ccpool_[A-Za-z0-9_-]{1,128}$')
TAIL = 256 * 1024               # how much of a transcript's end to read for its folder, branch and last request
PROMPT_MAX = 2000               # characters of the last request that go into the description
SENT = set()                    # chats already carried this run of Switchboard: each goes once
SENT_LOCK = threading.Lock()
BRANCH = 'switchboard/cloud-%s'
NOTE_NAME = 'HANDOFF.md'
PUSH_TIMEOUT = 60.0
HOST_RE = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.@:-]{0,254}$')     # user@host or an ~/.ssh/config name; never an option
SSH_OPTIONS = ('-o', 'BatchMode=yes', '-o', 'ConnectTimeout=15')     # never a password prompt nobody can answer
SSH_TIMEOUT = 600.0
MOVES_FILE = 'cloud-moves.json'     # the last MOVES_KEPT moves, newest last: when, the folder's name, where, the link
MOVES_KEPT = 20
SECRET_NAMES = ('.env', '.env.*', '*.pem', '*.key', '*.p12', 'id_rsa*', 'id_ed25519*', 'id_ecdsa*', '.netrc', '.npmrc',
                '.pypirc', 'credentials*')
SYSTEM_BUILT = ('node_modules', '.venv', 'venv', '__pycache__', '*.pyc', '.next', '.turbo', '*.so', '*.dylib')


def setting():
    """{'on': bool, 'environment', 'run', 'ssh': str or None, 'secrets': bool}."""
    s = core.settings().get(KEY)
    s = s if isinstance(s, dict) else {}
    env, run, ssh = s.get('environment'), s.get('run'), s.get('ssh')
    return {'on': s.get('on') is True,
            'environment': env if isinstance(env, str) and ENVIRONMENT_RE.match(env) else None,
            'run': run if isinstance(run, str) and run.strip() else None,
            'ssh': ssh if isinstance(ssh, str) and HOST_RE.match(ssh) else None,
            'secrets': s.get('secrets') is True}


def turn(on, environment=None, run=None, ssh=None, secrets=False):
    """Turn it on (on Anthropic's cloud, a self-hosted environment of yours, a machine over SSH, or your own command)
    or off. Returns setting()."""
    if environment is not None and not ENVIRONMENT_RE.match(environment):
        raise core.SwitchError('An environment id looks like ccpool_... (claude --help, --environment).')
    if run is not None and not runnable(run):
        raise core.SwitchError('The command must start with a program this Mac can run, with no shell words like && '
                               'or |: switchboard cloud on --run "node ~/my-sandbox.mjs". For a shell line: sh -c "..."')
    if ssh is not None and not HOST_RE.match(ssh):
        raise core.SwitchError('Give the machine as user@host, or a name from ~/.ssh/config.')
    if not on:
        core.set_setting(KEY, {'on': False})
    else:
        chosen = (('environment', environment), ('run', run), ('ssh', ssh), ('secrets', bool(ssh and secrets)))
        core.set_setting(KEY, dict({'on': True}, **{k: v for k, v in chosen if v}))
    return setting()


SHELL_WORDS = ('&&', '||', '|', ';', '>', '>>', '<', '&')


def runnable(run):
    """The command splits, names a program found on the PATH or by its path, and holds no word only a shell reads."""
    import shutil
    words = _split(run)
    if not words or any(w in SHELL_WORDS for w in words):
        return False
    first = os.path.expanduser(words[0])
    return bool(shutil.which(first) or (os.path.isfile(first) and os.access(first, os.X_OK)))


def _split(run):
    import shlex
    try:
        return shlex.split(run)
    except ValueError:
        return []


def chat_facts(path, tail=TAIL):
    """{'session', 'cwd', 'branch', 'prompt'} from the end of a chat's transcript; None when it names no folder."""
    try:
        with open(path, 'rb') as f:
            size = os.fstat(f.fileno()).st_size
            f.seek(max(0, size - tail))
            lines = f.read().split(b'\n')
    except OSError:
        return None
    if size > tail:
        lines = lines[1:]               # the first line is only the end of one
    facts = {'session': os.path.splitext(os.path.basename(path))[0], 'cwd': None, 'branch': None, 'prompt': None}
    for raw in reversed(lines):
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        if facts['cwd'] is None and isinstance(d.get('cwd'), str):
            facts['cwd'] = d['cwd']
        if facts['branch'] is None and isinstance(d.get('gitBranch'), str) and d['gitBranch']:
            facts['branch'] = d['gitBranch']
        if facts['prompt'] is None and d.get('type') == 'user' and not d.get('isMeta'):
            content = (d.get('message') or {}).get('content') if isinstance(d.get('message'), dict) else None
            if isinstance(content, str) and content.strip():
                facts['prompt'] = content.strip()       # a tool's result comes as a list: never taken as a request
        if facts['cwd'] and facts['prompt'] and facts['branch']:
            break
    return facts if facts['cwd'] else None


WORK_TAIL = 4 * 1024 * 1024     # how much of a chat's end to read for where its work ran
CD_RE = re.compile(r'(?:^|[;&|(]\s*)cd\s+("[^"]+"|\'[^\']+\'|[^\s;&|)]+)')
WRITES = ('Edit', 'Write', 'MultiEdit', 'NotebookEdit')
NOT_WORK = ('.claude', '.switchboard', '.switchboard-notes', '.codex', 'Library', '.ssh', '.config')


def work_folders(path, facts, tail=WORK_TAIL):
    """The folders the chat's work ran in, the one it started in first, then by how often its commands went there
    (`cd /abs/path`) or it wrote files there: each the top of its git repository when it is in one. A chat started
    in one folder often works in another (a git worktree, a second repository); its copy has to be there too. Never
    / or the home folder itself, nor Claude Code's, Switchboard's or the system's own folders."""
    import collections
    home = os.path.realpath(os.path.expanduser('~'))
    seen = collections.Counter()
    try:
        with open(path, 'rb') as f:
            size = os.fstat(f.fileno()).st_size
            f.seek(max(0, size - tail))
            lines = f.read().split(b'\n')[1 if size > tail else 0:]
    except OSError:
        lines = []
    for raw in lines:
        if b'tool_use' not in raw:
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        m = d.get('message') if isinstance(d, dict) and isinstance(d.get('message'), dict) else {}
        for b in m.get('content') or []:
            if not (isinstance(b, dict) and b.get('type') == 'tool_use' and isinstance(b.get('input'), dict)):
                continue
            given = b['input']
            if b.get('name') in WRITES and isinstance(given.get('file_path') or given.get('notebook_path'), str):
                seen[os.path.dirname(given.get('file_path') or given.get('notebook_path'))] += 1
            if isinstance(given.get('command'), str):
                for word in CD_RE.findall(given['command']):
                    word = os.path.expanduser(word.strip('"\''))
                    if os.path.isabs(word):
                        seen[word] += 1
    tops = collections.OrderedDict()
    for folder, n in [(facts['cwd'], float('inf'))] + seen.most_common():
        top = _top(folder, home)
        if top:
            tops[top] = tops.get(top, 0) + n
    order = [t for t, _ in sorted(tops.items(), key=lambda x: -x[1])]
    # A plain folder copies as files, so a repository or worktree inside it (a worktree in a scratch folder) is a
    # work folder of its own: copied as a plain file, its .git would name a place on the Mac.
    for top in list(order):
        if not os.path.isdir(os.path.join(top, '.git')) and not os.path.isfile(os.path.join(top, '.git')):
            order += [t for t in _repos_in(top) if t not in order]
    return order


def _repos_in(folder, depth=3):
    found = []
    for root, dirs, files in os.walk(folder):
        if '.git' in dirs or '.git' in files:
            if root != folder:
                found.append(os.path.realpath(root))
                dirs[:] = []
                continue
        dirs[:] = [d for d in dirs if d not in ('node_modules', '.git')] if root[len(folder):].count(os.sep) < depth else []
    return found


def _top(folder, home):
    real = os.path.realpath(folder)
    if not os.path.isdir(real) or real in ('/', home) or (home + os.sep).startswith(real.rstrip(os.sep) + os.sep):
        return None
    if real.startswith(home + os.sep) and real[len(home) + 1:].split(os.sep)[0] in NOT_WORK:
        return None
    top = _git(real, 'rev-parse', '--show-toplevel')
    top = os.path.realpath(top.decode().strip()) if top else real
    return None if top in ('/', home) else top


def description(facts, copy=None):
    """The cloud session's first words: fixed words, where the copy is (copy: the branch snapshot() pushed) or the
    branch, and the last request with secrets taken out."""
    from .providers import redact
    prompt = facts.get('prompt') or ''
    if prompt:
        prompt, _ = redact.scrub(prompt[:PROMPT_MAX], redact.env_secrets(os.environ))
    lines = ['Carry on with this work from my Mac, which went to sleep in the middle of it.']
    if copy:
        lines.append('A copy of my work, uncommitted changes included, is on the branch %s (on top of %s). Check it '
                     'out first. %s in it is a note of our chat so far: read it, then carry on from where it stops.'
                     % (copy, facts.get('branch') or 'my branch', NOTE_NAME))
    elif facts.get('branch'):
        lines.append('Branch: %s. Work that was not pushed stayed on the Mac.' % facts['branch'])
    if prompt:
        lines.append('My last request was:\n%s' % prompt)
    return '\n\n'.join(lines)


def _folder_ok(cwd):
    """Never `/`, the home folder or a folder that holds it (the rule `switchboard continue` keeps), and it must be
    there."""
    if not cwd or not os.path.isdir(cwd):
        return False
    real, home = os.path.realpath(cwd), os.path.realpath(os.path.expanduser('~'))
    return real != '/' and not (home + os.sep).startswith(real.rstrip(os.sep) + os.sep)


def command(facts, environment, claude, copy=None):
    argv = [claude, '--cloud', description(facts, copy)]
    if environment:
        argv += ['--environment', environment]
    return argv


def tick(status, chats, claude=None, start=None, snap=None):
    """When it is on and the lid is shut on battery, carry each working chat not carried yet (carry()).
    status: awake's status; chats: awake.Awake.working_chats(). Returns the links of the sessions started."""
    s = setting()
    if not s['on'] or not (status.get('on_ac') is False and status.get('lid_closed') is True):
        return []
    done = carry_all(chats, environment=s['environment'], claude=claude, start=start, snap=snap, run=s['run'],
                     ssh=s['ssh'], secrets=s['secrets'])
    return [link for _, link in done if link]


def carry(path, environment=None, claude=None, start=None, snap=None, run=None, ssh=None, secrets=False):
    """Push a copy of the chat's folder (snapshot()) and start a session on it, once per chat: your own command
    (run, start_own()) or `claude --cloud` (start_cloud()). Returns the session's link (or, from your own command that
    prints none, 'started'), or None when none was started."""
    facts = chat_facts(path)
    if not facts or not _folder_ok(facts['cwd']):
        return None
    claude = None if run or ssh else (claude or _claude())
    if not (run or ssh or claude):
        return None
    with SENT_LOCK:                         # two ticks a few seconds apart must not both carry it
        if facts['session'] in SENT:
            return None
        SENT.add(facts['session'])          # before the start: a failed start is not tried again while the Mac sleeps
    if ssh:                                 # straight there, the chat itself: no copy through GitHub
        link = (start or start_ssh)(ssh, facts, path, secrets)
        if not link:
            core.log('cloud session over ssh not started')
        else:
            remember(facts, link, ssh)
        return link
    copy = None
    if not run:                         # your own command copies the folder itself: no push to wait on
        try:
            copy = (snap or snapshot)(facts, path)
        except Exception as e:  # noqa: BLE001 - the words alone still go
            core.log('cloud copy not made (%s)' % type(e).__name__)
    if run:
        link = (start or start_own)(_split(run), facts['cwd'], own_env(facts, copy, path), problem=facts['session'])
    else:
        link = (start or start_cloud)(command(facts, environment, claude, copy), facts['cwd'])
    if not link:
        core.log('cloud session not started')
    else:
        remember(facts, link, 'ssh %s' % ssh if ssh else 'your command' if run else
                 'your environment %s' % environment if environment else "Claude's cloud")
    return link


def remember(facts, link, where, clock=time.time):
    """Keep the move for `switchboard cloud` to list: the folder's name only, never a word of the chat."""
    try:
        kept = moves()
        kept.append({'at': clock(), 'folder': os.path.basename(facts['cwd']), 'where': where, 'link': link})
        core.write_json(core.data_path(MOVES_FILE), {'moves': kept[-MOVES_KEPT:]})
    except Exception as e:  # noqa: BLE001 - the move happened; only the list misses it
        core.log('cloud move not listed (%s)' % type(e).__name__)


def moves():
    """The kept moves, oldest first."""
    kept = core.read_json(core.data_path(MOVES_FILE)).get('moves')     # read_json: always a dict
    return [m for m in kept if isinstance(m, dict)] if isinstance(kept, list) else []


def own_env(facts, copy, path=None):
    """What your own command is told (see the top of this file)."""
    origin = _git(facts['cwd'], 'remote', 'get-url', 'origin')
    return dict(os.environ, SWITCHBOARD_CLOUD_REPO=origin.decode().strip() if origin else '',
                SWITCHBOARD_CLOUD_PROMPT=description(facts, copy), SWITCHBOARD_CLOUD_FOLDER=facts['cwd'],
                SWITCHBOARD_CLOUD_FOLDERS='\n'.join(work_folders(path, facts) if path else [facts['cwd']]),
                SWITCHBOARD_CLOUD_CHAT=path or '', SWITCHBOARD_CLOUD_CHAT_ID=facts['session'])


def on_host(host, script, data=None, ssh='ssh', timeout=SSH_TIMEOUT):
    """One shell line run on `host` over ssh (never a password prompt): its output, or None when it failed."""
    try:
        r = subprocess.run([ssh] + list(SSH_OPTIONS) + [host, script], input=data, capture_output=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.decode('utf-8', 'replace').strip() if r.returncode == 0 else None


def start_ssh(host, facts, path, secrets=False, ssh='ssh', tar='/usr/bin/tar'):
    """Copy the folder and the chat to `host` and resume the chat there in tmux (see the top of this file). Returns
    the line that opens it, or None."""
    import shlex
    q = shlex.quote
    src, chat_id = os.path.realpath(facts['cwd']), facts['session']

    def remote(script, data=None):
        return on_host(host, script, data, ssh=ssh)

    system = remote('uname -s')
    if not system:
        return None
    # The same path when it can be made there, so paths the chat names keep working; else ~/<its name>. pwd -P: the
    # path Claude Code files the chat under is the real one (/tmp is /private/tmp on a Mac).
    # No subshell: the cd must hold for the pwd. Never that machine's home itself, nor /.
    base = q(os.path.basename(src))
    dest = remote('if mkdir -p %s 2>/dev/null && test -w %s; then cd %s; else mkdir -p "$HOME"/%s && cd "$HOME"/%s; '
                  'fi && here=$(pwd -P) && [ "$here" != / ] && [ "$here" != "$(cd "$HOME" && pwd -P)" ] && echo "$here"'
                  % (q(src), q(src), q(src), base, base))
    if not dest or not dest.startswith('/'):
        return None
    leave = list(() if secrets else SECRET_NAMES) + list(() if system == 'Darwin' else SYSTEM_BUILT)
    argv = [tar, '-c', '--no-xattrs', '-f', '-'] + [w for p in leave for w in ('--exclude', p)] + ['.']
    try:
        packed = subprocess.Popen(argv, cwd=src, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  env=dict(os.environ, COPYFILE_DISABLE='1'))
        r = subprocess.run([ssh] + list(SSH_OPTIONS) + [host, 'cd %s && tar -x -f - 2>/dev/null' % q(dest)],
                           stdin=packed.stdout, capture_output=True, timeout=SSH_TIMEOUT)
        packed.stdout.close()
        if packed.wait(timeout=SSH_TIMEOUT) != 0 or r.returncode != 0:
            return None
    except (OSError, subprocess.TimeoutExpired):
        return None
    # Claude Code files a chat under its folder's path with every other character made '-' (2.1.332, ~/.claude/projects).
    slug = re.sub(r'[^A-Za-z0-9]', '-', dest)
    with open(path, 'rb') as f:
        chat = f.read()
    folder = '"${CLAUDE_CONFIG_DIR:-"$HOME"/.claude}"/projects/%s' % q(slug)     # that machine's home, not this one
    if remote('mkdir -p %s && cat > %s/%s' % (folder, folder, q(chat_id + '.jsonl')), data=chat) is None:
        return None
    name = 'sb-' + re.sub(r'[^A-Za-z0-9]', '', chat_id)[:8]
    words = ('The Mac this chat was on went to sleep, and this is a copy of it on another machine. Carry on where we '
             'stopped.')
    start = ('command -v tmux >/dev/null && cd %s && PATH="$HOME/.local/bin:$PATH" tmux new-session -d -s %s %s'
             % (q(dest), q(name), q('claude --resume %s %s' % (q(chat_id), q(words)))))
    if remote(start) is None:
        return None
    return 'ssh -t %s tmux attach -t %s' % (host, name)


LINK_RE = re.compile(r'https://[^\s\'"<>]+')


def start_own(argv, cwd, env, wait=None, problem=None):
    """Your own command, to its end or `wait` seconds. The first https link it prints; when it printed none and ended
    well, its last line (how to open what it started, for `switchboard cloud` to list), else 'started'; or None."""
    wait = OWN_WAIT if wait is None else wait
    try:
        r = subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True, timeout=wait)
    except subprocess.TimeoutExpired:
        LAST_PROBLEM[problem] = 'it was still running after %d minutes, so it was stopped' % (wait // 60)
        return None
    except OSError as e:
        LAST_PROBLEM[problem] = 'it could not start (%s)' % (e.strerror or type(e).__name__)
        return None
    out = r.stdout.decode('utf-8', 'replace')
    m = LINK_RE.search(out)
    if m:
        return m.group(0)
    if r.returncode != 0:
        said = [x.strip() for x in r.stderr.decode('utf-8', 'replace').splitlines() if x.strip()]
        named = [x for x in said if re.search(r'error|missing|denied|not found|failed', x, re.I)]   # not a trailer line
        last = (named or said)[-1:]
        LAST_PROBLEM[problem] = 'it ended with %d%s' % (r.returncode, ': ' + last[0][:300] if last else '')
        return None
    lines = [x.strip() for x in out.splitlines() if x.strip()]
    return lines[-1][:300] if lines else 'started'


# Claude Code 2.1.332, with no terminal: "Error: --cloud requires an interactive terminal." In a pseudo-terminal it
# makes the session and prints "Created cloud session: <title>" and "View: https://claude.ai/code/session_..."; the
# session goes on at Anthropic after this end of it is closed. In a folder never trusted it first asks "Is this a
# project you created or one you trust?": that question is the person's, so it is never answered here.
SESSION_LINK_RE = re.compile(rb'https://claude\.ai/code/session_[A-Za-z0-9]+')
TRUST_ASKED = b'Itrustthisfolder'           # the trust question's answer, with the screen's codes and spaces out
START_WAIT = 120.0
OWN_WAIT = 15 * 60.0            # your own command may pack and upload a large folder before its sandbox starts
LAST_PROBLEM = {}               # chat id -> the last line your own command wrote to stderr when it failed


def start_cloud(argv, cwd, wait=START_WAIT):
    """Run `claude --cloud` in a pseudo-terminal until it prints the new session's link, then close it. Returns the
    link, or None (the folder was never trusted, it failed, or no link within `wait` seconds)."""
    import pty
    import select
    import signal
    try:
        pid, fd = pty.fork()
    except OSError:
        return None
    if pid == 0:                            # the child: Claude Code, in the chat's folder
        try:
            os.chdir(cwd)
            os.environ['TERM'] = 'xterm-256color'     # a caller's TERM=dumb (a job, a pipe) draws no screen
            os.execv(argv[0], argv)
        finally:
            os._exit(127)
    seen, link, end = b'', None, time.monotonic() + wait
    try:
        while link is None and time.monotonic() < end:
            ready, _, _ = select.select([fd], [], [], 1.0)
            if not ready:
                continue
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                break
            if not chunk:
                break
            seen = (seen + chunk)[-65536:]
            if TRUST_ASKED in re.sub(rb'\x1b\[[0-9;?]*[A-Za-z]|\s', b'', seen):
                break
            m = SESSION_LINK_RE.search(seen)
            link = m.group(0).decode() if m else None
    finally:
        _end(pid, signal)
        os.close(fd)
    return link


def _end(pid, signal, grace=5.0):
    """SIGTERM, then SIGKILL after `grace` seconds: Claude Code 2.1.332 waiting on its screen did not end on SIGTERM."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.kill(pid, sig)
        except OSError:
            return
        end = time.monotonic() + grace
        while time.monotonic() < end:
            try:
                if os.waitpid(pid, os.WNOHANG)[0]:
                    return
            except OSError:
                return
            time.sleep(0.1)


def newest_chat(folder):
    """The transcript of the newest Claude Code chat started in folder, or None (for `switchboard cloud now`)."""
    from .providers import claude_chats, run
    refs = claude_chats.chats(run.default_reach(), os.path.realpath(folder), time.time())
    refs = sorted(refs, key=lambda r: -(r.last_at or 0))
    return refs[0].path if refs else None


SESSION_ID_RE = re.compile(r'^[A-Za-z0-9-]{8,64}$')


def this_session_chat(env=None):
    """The chat file of the Claude Code session this command runs inside (Claude Code 2.1.332 sets
    CLAUDE_CODE_SESSION_ID in its shell), or None outside one. Several sessions in one folder: this one, not the
    newest."""
    from .providers import claude_chats, run
    env = os.environ if env is None else env
    sid = env.get('CLAUDE_CODE_SESSION_ID') or ''
    if not SESSION_ID_RE.match(sid):
        return None
    projects = os.path.join(claude_chats.claude_dir(run.default_reach()), 'projects')
    try:
        folders = os.listdir(projects)
    except OSError:
        return None
    for name in folders:
        path = os.path.join(projects, name, sid + '.jsonl')
        if os.path.isfile(path):
            return path
    return None


def carry_all(paths, **settings):
    """Carry every chat in `paths` at once, each on a thread of its own: no cap, as many as the sandbox takes.
    Returns [(path, link or None)] in the order given."""
    from concurrent.futures import ThreadPoolExecutor
    paths = list(dict.fromkeys(paths))
    if not paths:
        return []
    with ThreadPoolExecutor(max_workers=len(paths)) as pool:
        links = list(pool.map(lambda p: carry(p, **settings), paths))
    return list(zip(paths, links))


# ---------- the copy ----------

def _git(cwd, *args, env=None, data=None, timeout=20.0):
    """git with the repository's hooks and file monitor off (handoff.GIT_FLAGS); its output, or None on failure."""
    from .providers import handoff
    try:
        r = subprocess.run([handoff.GIT] + list(handoff.GIT_FLAGS) + list(args), cwd=cwd, input=data,
                           capture_output=True, timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 else None


def snapshot(facts, path):
    """The folder's files as they are now, and the chat's note, as one commit on top of HEAD, pushed to origin as
    BRANCH. Done through a throwaway index, so the person's own index, branch and files are untouched. Returns the
    branch, or None when there is no repository, no origin, or the push failed."""
    from .providers import redact
    cwd = facts['cwd']
    top = _git(cwd, 'rev-parse', '--show-toplevel')
    if not top or not _git(cwd, 'remote', 'get-url', 'origin'):
        return None
    top = top.decode().strip()
    head = _git(top, 'rev-parse', '--verify', 'HEAD')
    with tempfile.TemporaryDirectory() as tmp:
        env = dict(os.environ, GIT_INDEX_FILE=os.path.join(tmp, 'index'), GIT_TERMINAL_PROMPT='0',
                   GIT_OPTIONAL_LOCKS='0')
        if head and _git(top, 'read-tree', 'HEAD', env=env) is None:
            return None
        if _git(top, 'add', '-A', env=env) is None:          # what .gitignore leaves out stays out
            return None
        listed = _git(top, 'diff', '--cached', '--name-only', '-z', '--diff-filter=AM', *(['HEAD'] if head else []),
                      env=env) or b''
        for name in [n for n in listed.decode('utf-8', 'replace').split('\0') if n]:
            if redact.secret_file(name):
                _git(top, 'rm', '--cached', '-q', '--', name, env=env)
        blob = _note_blob(top, facts, path)
        if blob:
            _git(top, 'update-index', '--add', '--cacheinfo', '100644,%s,%s' % (blob, NOTE_NAME), env=env)
        tree = _git(top, 'write-tree', env=env)
        if not tree:
            return None
        message = b'A copy of work in progress, for a cloud session (Switchboard)\n'
        parent = ['-p', head.decode().strip()] if head else []
        commit = _git(top, 'commit-tree', tree.decode().strip(), *parent, data=message)
        if not commit:
            return None
    branch = BRANCH % re.sub(r'[^A-Za-z0-9-]', '', facts['session'])[:12]
    pushed = _git(top, 'push', '--force', '--no-verify', '-q', 'origin',
                  '%s:refs/heads/%s' % (commit.decode().strip(), branch), timeout=PUSH_TIMEOUT)
    return branch if pushed is not None else None


def _note_blob(top, facts, path):
    """The chat's note (handoff.make, as `switchboard continue` writes it) stored in the repository; None without."""
    from .providers import claude_chats, handoff, run, tasks
    reach = run.default_reach()
    refs = [r for r in claude_chats.chats(reach, os.path.realpath(facts['cwd']), time.time())
            if r.id == facts['session'] or r.path == path]
    if not refs:
        return None
    transcript = claude_chats.read(reach, refs[0])
    note = handoff.make(transcript, hop=tasks.new_hop_id(),
                        task=tasks.task_for(refs[0].folder, 'claude', refs[0].id), to_name='Claude Code in the cloud',
                        from_name='Claude Code', why='The Mac went to sleep in the middle of this work.', stand=None,
                        reach=reach)
    with open(note.path, 'rb') as f:
        blob = _git(top, 'hash-object', '-w', '--stdin', data=f.read())
    return blob.decode().strip() if blob else None


def _claude():
    from . import connect
    return connect.claude_bin()


# ---------- setting it up: `switchboard cloud setup` ----------

PLACES = ("Claude's cloud: nothing to set up",
          'E2B: a 1:1 copy of your work in a sandbox; it asks only for your E2B key',
          'A machine of yours: an AWS instance (picked from your account), a Mac in the cloud, any Linux box',
          'Another sandbox (Modal, Daytona...): your own command starts it')
E2B_DIR = 'e2b'                 # in Switchboard's folder: the E2B runner (sandboxes/e2b), its npm packages, keys.env
E2B_KEYS = 'keys.env'           # E2B_API_KEY, CLAUDE_CODE_OAUTH_TOKEN, readable by you only
OLD_E2B_KEYS = os.path.join('~', '.config', 'switchboard-e2b.env')     # where keys were kept before setup made them
CLAUDE_TOKEN_RE = re.compile(r'sk-ant-oat01-[A-Za-z0-9_-]{20,}')
# What `aws` prints for each running instance, one per line, tab between: id, public name, system, Name tag.
AWS_LIST = ['aws', 'ec2', 'describe-instances', '--filters', 'Name=instance-state-name,Values=running', '--query',
            "Reservations[].Instances[].[InstanceId,PublicDnsName,PlatformDetails,Tags[?Key=='Name']|[0].Value]",
            '--output', 'text']
AWS_USERS = (('mac', 'ec2-user'), ('ubuntu', 'ubuntu'), ('debian', 'admin'), ('', 'ec2-user'))   # AWS's own defaults


def aws_instances(run=subprocess.run):
    """[(label, public name, system)] of the running instances in the AWS CLI's own account and region, or None when
    there is no AWS CLI, no sign-in, or it failed. Only lists: nothing is made or started."""
    try:
        r = run(AWS_LIST, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    out = []
    for line in r.stdout.decode('utf-8', 'replace').splitlines():
        parts = (line.split('\t') + ['', '', '', ''])[:4]
        iid, dns, system, name = (p.strip() for p in parts)
        if dns and dns != 'None':
            out.append(('%s (%s)' % (name, iid) if name and name != 'None' else iid, dns, system))
    return out


def aws_user(system, name=''):
    """The user AWS's own images sign in as: ec2-user (Amazon Linux, Mac), ubuntu, admin (Debian)."""
    words = ('%s %s' % (system, name)).lower()
    return next(u for k, u in AWS_USERS if k in words)


def check_host(host, on=on_host):
    """[(what, ok, what to do)] for a machine to carry chats to: it answers, Claude Code, tmux."""
    system = on(host, 'uname -s', timeout=30)
    if not system:
        return [('ssh %s' % host, False, 'It did not answer. Check you can run: ssh %s' % host)]
    found = on(host, 'PATH="$HOME/.local/bin:$PATH"; for p in claude tmux; do command -v $p >/dev/null && echo $p; '
               'done', timeout=30) or ''
    have = found.split()
    return [('ssh %s (%s)' % (host, system), True, ''),
            ('Claude Code there', 'claude' in have, 'Install it there and sign in: curl -fsSL https://claude.ai/install.sh'
             ' | bash, then claude'),
            ('tmux there', 'tmux' in have, 'Install tmux there with its system\'s own installer')]


def setup(ask=input, say=print, run=subprocess.run, on=on_host, secret=None, claude_token=None):
    """Ask where chats go, check it, and turn it on. Returns setting(), or None when nothing was chosen."""
    say('Where should your work go when the lid shuts?')
    for i, words in enumerate(PLACES, 1):
        say('  %d  %s' % (i, words))
    pick = ask('Choose 1, 2, 3 or 4: ').strip()
    if pick == '1':
        if not _claude():
            say('Claude Code is not on this Mac. Install it first.')
            return None
        s = turn(True)
    elif pick == '2':
        s = setup_e2b(say, run, secret, claude_token)
        if not s:
            return None
    elif pick == '3':
        host = _pick_host(ask, say, run)
        if not host:
            return None
        rows = check_host(host, on)
        for what, ok, fix in rows:
            say('  %s %s%s' % ('ok ' if ok else 'no ', what, '' if ok else ': ' + fix))
        if not all(ok for _, ok, _ in rows):
            say('Nothing was turned on. Fix the above, then run: switchboard cloud setup')
            return None
        secrets = ask('Copy files that hold secrets (.env, keys) to that machine too? [y/N] ').strip().lower() == 'y'
        s = turn(True, ssh=host, secrets=secrets)
    elif pick == '4':
        say('Your command runs in the chat\'s folder with SWITCHBOARD_CLOUD_FOLDERS, SWITCHBOARD_CLOUD_CHAT, '
            'SWITCHBOARD_CLOUD_CHAT_ID, SWITCHBOARD_CLOUD_REPO and SWITCHBOARD_CLOUD_PROMPT set; the first https link '
            'it prints, or its last line, is how you open it.')
        command_line = ask('The command: ').strip()
        if not runnable(command_line):
            say('That is not a command this Mac can run on its own (one program and its words, no && or |). '
                'Nothing was changed.')
            return None
        s = turn(True, run=command_line)
    else:
        say('Nothing was changed.')
        return None
    say('On. Try it now in a project folder: switchboard cloud now')
    return s


def _keys(path):
    """{name: value} from a keys file, {} when there is none."""
    try:
        with open(path) as f:
            text = f.read()
    except OSError:
        return {}
    out = {}
    for line in text.splitlines():
        name, eq, value = line.strip().partition('=')
        if eq and name and not name.startswith('#'):
            out[name.strip()] = value.strip().strip('"\'')
    return out


def setup_e2b(say, run=subprocess.run, secret=None, claude_token=None):
    """Everything E2B needs, asking only for the E2B key: the runner put in Switchboard's folder with its packages,
    the Claude Code token got from `claude setup-token` (you approve in the browser it opens), GitHub through your
    `gh` sign-in, the sandbox image built once. Returns setting(), or None (with the reason said)."""
    import getpass
    import shutil
    node, npm = shutil.which('node'), shutil.which('npm')
    if not (node and npm):
        say('E2B needs Node.js on this Mac (nodejs.org). Then run: switchboard cloud setup')
        return None
    here = core.data_path(E2B_DIR)
    source = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'sandboxes', 'e2b')
    os.makedirs(here, mode=0o700, exist_ok=True)
    for name in os.listdir(source):
        shutil.copyfile(os.path.join(source, name), os.path.join(here, name))
    keys_path = os.path.join(here, E2B_KEYS)
    keys = dict(_keys(os.path.expanduser(OLD_E2B_KEYS)), **_keys(keys_path))
    if not keys.get('E2B_API_KEY'):
        key = (secret or getpass.getpass)('Your E2B API key (e2b.dev, Dashboard, API keys; it is not shown): ').strip()
        if not key:
            say('Nothing was changed.')
            return None
        keys['E2B_API_KEY'] = key
    if not keys.get('CLAUDE_CODE_OAUTH_TOKEN'):
        say('Claude Code in the sandbox runs on your plan, with a token of its own, never your login (that stays on '
            'this Mac). A browser opens once: approve there.')
        token = (claude_token or claude_setup_token)()
        if not token:
            say('No Claude Code token came back. Nothing was turned on; run switchboard cloud setup again.')
            return None
        keys['CLAUDE_CODE_OAUTH_TOKEN'] = token
    core.write_text(keys_path, ''.join('%s=%s\n' % kv for kv in sorted(keys.items())), mode=0o600)
    say('Getting the E2B runner ready...')
    try:
        r = run([npm, 'install', '--silent', '--no-audit', '--no-fund'], cwd=here, capture_output=True, timeout=600)
        ok = r.returncode == 0
        if ok:
            say('Building your sandbox image (once, about 30 seconds)...')
            r = run([node, 'build-template.mjs'], cwd=here, capture_output=True, timeout=900)
            ok = r.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    if not ok:
        said = (getattr(r, 'stderr', b'') or b'').decode('utf-8', 'replace').strip().splitlines()
        say('E2B setup stopped%s. Check the key, then run: switchboard cloud setup' % (': ' + said[-1][:200] if said else ''))
        return None
    gh = shutil.which('gh')
    signed = bool(gh) and run([gh, 'auth', 'status'], capture_output=True, timeout=30).returncode == 0
    say('GitHub in the sandbox: %s.' % ('your gh sign-in, as on this Mac' if signed else
                                        'none (sign in with gh auth login to give it GitHub)'))
    return turn(True, run='%s %s' % (node, os.path.join(here, 'start.mjs')))


def claude_setup_token(argv=None, stdin=0, stdout=1):
    """Run `claude setup-token` in this terminal, as you would, and take the token it prints (sk-ant-oat01-...) so
    you never copy it. None when none came. Not pty.spawn: on Python 3.9 it waits for this terminal's input to end
    after the program has, which a terminal never does."""
    import pty
    import select
    import termios
    import tty
    argv = argv or [_claude() or 'claude', 'setup-token']
    try:
        pid, fd = pty.fork()
    except OSError:
        return None
    if pid == 0:
        try:
            os.execvp(argv[0], argv)
        finally:
            os._exit(127)
    old, seen, reading = None, [], True
    try:
        if os.isatty(stdin):
            old = termios.tcgetattr(stdin)
            tty.setraw(stdin)
    except (termios.error, OSError):
        old = None
    try:
        while True:
            ready, _, _ = select.select([fd] + ([stdin] if reading else []), [], [])
            if fd in ready:
                try:
                    data = os.read(fd, 4096)
                except OSError:             # the program ended: its side of the terminal is gone
                    break
                if not data:
                    break
                seen.append(data)
                os.write(stdout, data)
            if reading and stdin in ready:
                data = os.read(stdin, 1024)
                if data:
                    os.write(fd, data)
                else:
                    reading = False
    finally:
        if old is not None:
            termios.tcsetattr(stdin, termios.TCSAFLUSH, old)
        os.close(fd)
        try:
            os.waitpid(pid, 0)
        except OSError:
            pass
    m = CLAUDE_TOKEN_RE.search(re.sub(r'\x1b\[[0-9;?]*[A-Za-z]|\s', '', b''.join(seen).decode('utf-8', 'replace')))
    return m.group(0) if m else None


def _pick_host(ask, say, run):
    found = aws_instances(run)
    if found:
        say('Running in your AWS account:')
        for i, (label, dns, system) in enumerate(found, 1):
            say('  %d  %s  %s' % (i, label, system))
        pick = ask('Choose one, or press Enter to type an address: ').strip()
        if pick.isdigit() and 1 <= int(pick) <= len(found):
            label, dns, system = found[int(pick) - 1]
            user = ask('Sign in as [%s]: ' % aws_user(system, label)).strip() or aws_user(system, label)
            host = '%s@%s' % (user, dns)
            return host if HOST_RE.match(host) else None
    elif found is not None:
        say('No running instances in your AWS account (its default region). Start one, or type an address.')
    host = ask('The machine, as user@host or a name from ~/.ssh/config: ').strip()
    if not HOST_RE.match(host):
        say('That is not a machine name.')
        return None
    return host
