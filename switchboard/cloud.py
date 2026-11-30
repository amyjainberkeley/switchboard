"""Carries a Claude Code chat that is still working to a cloud machine when the Mac is about to sleep.

Off until `switchboard cloud on`. When it is on and the lid shuts on battery power while a chat's turn is still going
(awake.py: the Mac then sleeps whatever is held, and the chat stops), that chat is started again as a cloud session:
`claude --cloud DESCRIPTION`, run in the folder the chat's work last ran in. With nothing else set, the session runs
on Anthropic's own cloud machines (Claude Code on the web), so nothing has to be set up. `switchboard cloud on
--environment ccpool_...` runs it on a self-hosted environment of your own instead.

Any other sandbox: `switchboard cloud on --run "COMMAND"`. After the copy is pushed, Switchboard runs your command (no
shell; split as a shell would split it) in the chat's folder instead of `claude --cloud`, for up to START_WAIT
seconds, with SWITCHBOARD_CLOUD_REPO (origin's address), SWITCHBOARD_CLOUD_BRANCH (the copy's branch, empty when none
was pushed), SWITCHBOARD_CLOUD_NOTE (the note's path in that branch) and SWITCHBOARD_CLOUD_PROMPT (the words a cloud
session would start with) in its environment. The first https link it prints is the link you are given. Starting a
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

KEY = 'cloud'                   # settings.json: {"on": bool, "environment": "ccpool_...", "run": "COMMAND"}
ENVIRONMENT_RE = re.compile(r'^ccpool_[A-Za-z0-9_-]{1,128}$')
TAIL = 256 * 1024               # how much of a transcript's end to read for its folder, branch and last request
PROMPT_MAX = 2000               # characters of the last request that go into the description
SENT = set()                    # chats already carried this run of Switchboard: each goes once
SENT_LOCK = threading.Lock()
BRANCH = 'switchboard/cloud-%s'
NOTE_NAME = 'HANDOFF.md'
PUSH_TIMEOUT = 60.0


def setting():
    """{'on': bool, 'environment': str or None, 'run': str or None}."""
    s = core.settings().get(KEY)
    s = s if isinstance(s, dict) else {}
    env, run = s.get('environment'), s.get('run')
    return {'on': s.get('on') is True,
            'environment': env if isinstance(env, str) and ENVIRONMENT_RE.match(env) else None,
            'run': run if isinstance(run, str) and run.strip() else None}


def turn(on, environment=None, run=None):
    """Turn it on (on Anthropic's cloud, a self-hosted environment of yours, or your own command) or off. Returns
    setting()."""
    if environment is not None and not ENVIRONMENT_RE.match(environment):
        raise core.SwitchError('An environment id looks like ccpool_... (claude --help, --environment).')
    if run is not None and not _split(run):
        raise core.SwitchError('Give the command that starts your sandbox, in quotes: switchboard cloud on --run "..."')
    if not on:
        core.set_setting(KEY, {'on': False})
    else:
        core.set_setting(KEY, dict({'on': True}, **{k: v for k, v in (('environment', environment), ('run', run)) if v}))
    return setting()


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
    started = []
    for path in chats:
        link = carry(path, s['environment'], claude=claude, start=start, snap=snap, run=s['run'])
        if link:
            started.append(link)
    return started


def carry(path, environment=None, claude=None, start=None, snap=None, run=None):
    """Push a copy of the chat's folder (snapshot()) and start a session on it, once per chat: your own command
    (run, start_own()) or `claude --cloud` (start_cloud()). Returns the session's link (or, from your own command that
    prints none, 'started'), or None when none was started."""
    facts = chat_facts(path)
    if not facts or not _folder_ok(facts['cwd']):
        return None
    claude = None if run else (claude or _claude())
    if not run and not claude:
        return None
    with SENT_LOCK:                         # two ticks a few seconds apart must not both carry it
        if facts['session'] in SENT:
            return None
        SENT.add(facts['session'])          # before the start: a failed start is not tried again while the Mac sleeps
    try:
        copy = (snap or snapshot)(facts, path)
    except Exception as e:  # noqa: BLE001 - the words alone still go
        core.log('cloud copy not made (%s)' % type(e).__name__)
        copy = None
    if run:
        link = (start or start_own)(_split(run), facts['cwd'], own_env(facts, copy))
    else:
        link = (start or start_cloud)(command(facts, environment, claude, copy), facts['cwd'])
    if not link:
        core.log('cloud session not started')
    return link


def own_env(facts, copy):
    """What your own command is told (see the top of this file)."""
    origin = _git(facts['cwd'], 'remote', 'get-url', 'origin')
    return dict(os.environ, SWITCHBOARD_CLOUD_REPO=origin.decode().strip() if origin else '',
                SWITCHBOARD_CLOUD_BRANCH=copy or '', SWITCHBOARD_CLOUD_NOTE=NOTE_NAME if copy else '',
                SWITCHBOARD_CLOUD_PROMPT=description(facts, copy))


LINK_RE = re.compile(r'https://[^\s\'"<>]+')


def start_own(argv, cwd, env, wait=None):
    """Your own command, to its end or `wait` seconds. The first https link it prints, 'started' when it printed
    none and ended well, or None."""
    try:
        r = subprocess.run(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                           timeout=START_WAIT if wait is None else wait)
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = LINK_RE.search(r.stdout.decode('utf-8', 'replace'))
    return m.group(0) if m else ('started' if r.returncode == 0 else None)


# Claude Code 2.1.332, with no terminal: "Error: --cloud requires an interactive terminal." In a pseudo-terminal it
# makes the session and prints "Created cloud session: <title>" and "View: https://claude.ai/code/session_..."; the
# session goes on at Anthropic after this end of it is closed. In a folder never trusted it first asks "Is this a
# project you created or one you trust?": that question is the person's, so it is never answered here.
SESSION_LINK_RE = re.compile(rb'https://claude\.ai/code/session_[A-Za-z0-9]+')
TRUST_ASKED = b'Itrustthisfolder'           # the trust question's answer, with the screen's codes and spaces out
START_WAIT = 120.0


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
