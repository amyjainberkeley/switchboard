import _isolate  # noqa: F401  (first: it gives switchboard a throwaway data folder)

# Tests for carrying a working chat to a cloud session when the lid shuts on battery.
# Nothing here starts claude: the start is a fake. Transcripts and folders are throwaway ones.
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))

from switchboard import awake, cloud, core

SHUT_ON_BATTERY = {'on_ac': False, 'lid_closed': True}


def NO_COPY(facts, path):
    return None


def git(cwd, *args):
    return subprocess.run(['git', '-c', 'user.name=Test', '-c', 'user.email=test@example.example'] + list(args),
                          cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def line(kind, **more):
    return json.dumps(dict({'type': kind, 'sessionId': 's1'}, **more)) + '\n'


class Starts(object):
    def __init__(self):
        self.calls = []

    def __call__(self, argv, cwd):
        self.calls.append((argv, {'cwd': cwd}))
        return 'https://claude.ai/code/session_test%d' % len(self.calls)


class CloudTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.work = os.path.join(self.tmp, 'repo')
        os.makedirs(self.work)
        self.root = os.path.join(self.tmp, 'projects')
        os.makedirs(os.path.join(self.root, '-repo', 'chat-1', 'subagents'))
        self.chat = os.path.join(self.root, '-repo', 'chat-1.jsonl')
        with open(self.chat, 'w') as f:
            f.write(line('user', cwd=self.work, gitBranch='feature', message={'role': 'user', 'content': 'Fix the login bug'}))
            f.write(line('user', cwd=self.work, message={'role': 'user', 'content': [{'type': 'tool_result'}]}))
            f.write(line('assistant', cwd=self.work, message={'stop_reason': 'tool_use', 'content': [{'type': 'tool_use'}]}))
        with open(os.path.join(self.root, '-repo', 'chat-1', 'subagents', 'agent-a.jsonl'), 'w') as f:
            f.write(line('assistant', cwd=self.work, message={'stop_reason': 'tool_use', 'content': [{'type': 'tool_use'}]}))
        cloud.SENT.clear()
        core.set_setting(cloud.KEY, {'on': False})
        core.write_json(core.data_path(cloud.MOVES_FILE), {})

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)
        cloud.SENT.clear()

    def test_off_by_default_and_starts_nothing(self):
        start = Starts()
        self.assertEqual(cloud.tick(SHUT_ON_BATTERY, [self.chat], claude='/bin/claude', start=start, snap=NO_COPY), [])
        self.assertEqual(start.calls, [])

    def test_lid_shut_on_battery_starts_one_cloud_session_once(self):
        cloud.turn(True)
        start = Starts()
        self.assertEqual(cloud.tick(SHUT_ON_BATTERY, [self.chat], claude='/bin/claude', start=start, snap=NO_COPY),
                         ['https://claude.ai/code/session_test1'])
        argv, kw = start.calls[0]
        self.assertEqual(argv[:2], ['/bin/claude', '--cloud'])
        self.assertIn('Fix the login bug', argv[2])
        self.assertIn('Branch: feature.', argv[2])
        self.assertEqual(kw['cwd'], self.work)
        self.assertEqual(cloud.tick(SHUT_ON_BATTERY, [self.chat], claude='/bin/claude', start=start, snap=NO_COPY), [])
        self.assertEqual(len(start.calls), 1)
        self.assertEqual([(m['folder'], m['where'], m['link']) for m in cloud.moves()][-1:],
                         [('repo', "Claude's cloud", 'https://claude.ai/code/session_test1')])

    def test_lid_open_or_on_power_starts_nothing(self):
        cloud.turn(True)
        start = Starts()
        for st in ({'on_ac': True, 'lid_closed': True}, {'on_ac': False, 'lid_closed': False}, {}):
            self.assertEqual(cloud.tick(st, [self.chat], claude='/bin/claude', start=start, snap=NO_COPY), [])
        self.assertEqual(start.calls, [])

    def test_own_environment_is_passed_and_checked(self):
        cloud.turn(True, 'ccpool_abc123')
        start = Starts()
        cloud.tick(SHUT_ON_BATTERY, [self.chat], claude='/bin/claude', start=start, snap=NO_COPY)
        self.assertEqual(start.calls[0][0][-2:], ['--environment', 'ccpool_abc123'])
        with self.assertRaises(core.SwitchError):
            cloud.turn(True, '--dangerously-skip-permissions')

    def test_secret_in_the_request_is_taken_out(self):
        facts = {'session': 'x', 'cwd': self.work, 'branch': None,
                 'prompt': 'use key sk-ant-api03-' + 'a' * 90 + ' please'}
        self.assertNotIn('a' * 90, cloud.description(facts))

    def test_home_folder_is_never_used(self):
        self.assertFalse(cloud._folder_ok(os.path.expanduser('~')))
        self.assertFalse(cloud._folder_ok('/'))
        self.assertTrue(cloud._folder_ok(self.work))

    def test_description_names_the_copy(self):
        facts = {'session': 'x', 'cwd': self.work, 'branch': 'feature', 'prompt': 'go'}
        words = cloud.description(facts, 'switchboard/cloud-x')
        self.assertIn('switchboard/cloud-x', words)
        self.assertIn(cloud.NOTE_NAME, words)

    def test_snapshot_pushes_uncommitted_work_and_leaves_the_folder_alone(self):
        remote = os.path.join(self.tmp, 'remote.git')
        git(self.tmp, 'init', '-q', '--bare', remote)
        git(self.work, 'init', '-q', '-b', 'feature')
        with open(os.path.join(self.work, 'app.py'), 'w') as f:
            f.write('v1\n')
        with open(os.path.join(self.work, '.gitignore'), 'w') as f:
            f.write('build/\n')
        git(self.work, 'add', '-A')
        git(self.work, 'commit', '-q', '-m', 'one')
        git(self.work, 'remote', 'add', 'origin', remote)
        with open(os.path.join(self.work, 'app.py'), 'w') as f:
            f.write('v2 not committed\n')
        for name, text in (('new.py', 'untracked\n'), ('.env', 'SECRET=1\n')):
            with open(os.path.join(self.work, name), 'w') as f:
                f.write(text)
        os.makedirs(os.path.join(self.work, 'build'))
        with open(os.path.join(self.work, 'build', 'out.bin'), 'w') as f:
            f.write('ignored\n')
        status_before = git(self.work, 'status', '--porcelain')
        facts = cloud.chat_facts(self.chat)
        with unittest.mock.patch.object(cloud, '_note_blob', return_value=None):
            branch = cloud.snapshot(facts, self.chat)
        self.assertEqual(branch, 'switchboard/cloud-chat-1')
        files = git(remote, 'ls-tree', '-r', '--name-only', branch).split('\n')
        self.assertEqual(sorted(files), ['.gitignore', 'app.py', 'new.py'])
        self.assertEqual(git(remote, 'show', branch + ':app.py'), 'v2 not committed')
        self.assertEqual(git(self.work, 'status', '--porcelain'), status_before)
        self.assertEqual(git(self.work, 'rev-parse', '--abbrev-ref', 'HEAD'), 'feature')

    def test_snapshot_without_origin_sends_only_words(self):
        git(self.work, 'init', '-q')
        self.assertIsNone(cloud.snapshot(cloud.chat_facts(self.chat), self.chat))

    def test_start_reads_the_link_and_never_answers_the_trust_question(self):
        fake = os.path.join(self.tmp, 'fake-claude')
        with open(fake, 'w') as f:
            f.write('#!/bin/sh\nif [ -f trusted ]; then echo "Created cloud session: x"; '
                    'echo "View: https://claude.ai/code/session_01AbC?from=cli"; sleep 30\n'
                    'else echo "Yes, I trust this folder"; read answer; touch answered; fi\n')
        os.chmod(fake, 0o755)
        self.assertIsNone(cloud.start_cloud([fake], self.work, wait=10))
        self.assertFalse(os.path.exists(os.path.join(self.work, 'answered')))
        open(os.path.join(self.work, 'trusted'), 'w').close()
        self.assertEqual(cloud.start_cloud([fake], self.work, wait=10), 'https://claude.ai/code/session_01AbC')

    def test_own_sandbox_command_gets_the_copy_and_gives_the_link(self):
        remote = os.path.join(self.tmp, 'remote.git')
        git(self.tmp, 'init', '-q', '--bare', remote)
        git(self.work, 'init', '-q', '-b', 'main')
        with open(os.path.join(self.work, 'app.py'), 'w') as f:
            f.write('v1\n')
        git(self.work, 'add', '-A')
        git(self.work, 'commit', '-q', '-m', 'one')
        git(self.work, 'remote', 'add', 'origin', remote)
        with open(os.path.join(self.work, 'app.py'), 'w') as f:
            f.write('v2 not committed\n')
        box = os.path.join(self.tmp, 'sandbox')
        run = ('/bin/sh -c \'cp -R "$SWITCHBOARD_CLOUD_FOLDER" %s && '
               'test -n "$SWITCHBOARD_CLOUD_PROMPT" && test -f "$SWITCHBOARD_CLOUD_CHAT" && '
               'test "$SWITCHBOARD_CLOUD_CHAT_ID" = chat-1 && test -d "$SWITCHBOARD_CLOUD_FOLDER" && echo "Box ready: https://sandbox.example/box1"\'' % box)
        cloud.turn(True, run=run)
        with unittest.mock.patch.object(cloud, 'snapshot', side_effect=AssertionError('pushed')):
            links = cloud.tick(SHUT_ON_BATTERY, [self.chat])
        self.assertEqual(links, ['https://sandbox.example/box1'])
        with open(os.path.join(box, 'app.py')) as f:
            self.assertEqual(f.read(), 'v2 not committed\n')

    def test_own_command_must_be_given(self):
        with self.assertRaises(core.SwitchError):
            cloud.turn(True, run='   ')
        self.assertEqual(cloud.start_own(['/bin/sh', '-c', 'exit 0'], self.work, dict(os.environ)), 'started')
        self.assertEqual(cloud.start_own(['/bin/sh', '-c', 'echo made; echo "watch: box connect 1"'], self.work,
                                         dict(os.environ)), 'watch: box connect 1')
        self.assertIsNone(cloud.start_own(['/bin/sh', '-c', 'echo "no E2B key" >&2; exit 3'], self.work,
                                          dict(os.environ), problem='c'))
        self.assertEqual(cloud.LAST_PROBLEM['c'], 'it ended with 3: no E2B key')
        cloud.start_own(['/bin/sh', '-c', 'echo "RangeError: too big" >&2; echo "Node.js v24" >&2; exit 1'], self.work,
                        dict(os.environ), problem='e')
        self.assertEqual(cloud.LAST_PROBLEM['e'], 'it ended with 1: RangeError: too big')
        self.assertIsNone(cloud.start_own(['/bin/sleep', '5'], self.work, dict(os.environ), wait=0.5, problem='d'))
        self.assertIn('still running', cloud.LAST_PROBLEM['d'])

    def _fake_remote(self, system):
        """An ssh that runs the remote side here, in a home of its own, and says it is `system`; tmux is recorded."""
        far = os.path.join(self.tmp, 'far-' + system)
        bin_dir = os.path.join(far, 'bin')
        os.makedirs(os.path.join(far, 'home'))
        os.makedirs(bin_dir)
        with open(os.path.join(bin_dir, 'tmux'), 'w') as f:
            f.write('#!/bin/sh\nprintf "%%s\\n" "$@" > %s\n' % os.path.join(far, 'tmux-args'))
        ssh = os.path.join(far, 'ssh')
        with open(ssh, 'w') as f:
            f.write('#!/bin/sh\nwhile [ "$1" = -o ]; do shift 2; done\nshift\n'
                    '[ "$1" = "uname -s" ] && { echo %s; exit 0; }\n'
                    'unset CLAUDE_CONFIG_DIR\n'          # that machine's own, not this test run's
                    'HOME=%s PATH=%s:$PATH exec /bin/sh -c "$1"\n'
                    % (system, os.path.join(far, 'home'), bin_dir))
        os.chmod(ssh, 0o755)
        os.chmod(os.path.join(bin_dir, 'tmux'), 0o755)
        return far, ssh

    def _project(self):
        for name, text in (('app.py', 'v2 not committed\n'), ('.env', 'SECRET=1\n')):
            with open(os.path.join(self.work, name), 'w') as f:
                f.write(text)
        os.makedirs(os.path.join(self.work, 'node_modules', 'pkg'))
        with open(os.path.join(self.work, 'node_modules', 'pkg', 'built.node'), 'w') as f:
            f.write('mac build\n')

    def test_ssh_to_a_mac_copies_everything_but_secrets_and_resumes_the_chat_itself(self):
        self._project()
        far, ssh = self._fake_remote('Darwin')
        line = cloud.start_ssh('me@box.example', cloud.chat_facts(self.chat), self.chat, ssh=ssh)
        self.assertEqual(line, 'ssh -t me@box.example tmux attach -t sb-chat1')
        dest = os.path.realpath(self.work)          # the same path, made there: here it is the same folder
        slug = ''.join(c if c.isalnum() else '-' for c in dest)
        with open(os.path.join(far, 'home', '.claude', 'projects', slug, 'chat-1.jsonl'), 'rb') as f, \
                open(self.chat, 'rb') as g:
            self.assertEqual(f.read(), g.read())
        with open(os.path.join(far, 'tmux-args')) as f:
            args = f.read()
        self.assertIn("claude --resume chat-1 'The Mac this chat was on went to sleep", args)

    def test_ssh_to_linux_leaves_system_builds_and_secrets(self):
        self._project()
        far, ssh = self._fake_remote('Linux')
        dest_home = os.path.join(far, 'home')
        os.chmod(self.work, 0o555)                  # the same path can't be written there: it goes to ~/repo
        try:
            line = cloud.start_ssh('box', cloud.chat_facts(self.chat), self.chat, ssh=ssh)
        finally:
            os.chmod(self.work, 0o755)
        self.assertTrue(line)
        copied = os.path.join(dest_home, 'repo')
        self.assertFalse(os.path.exists(os.path.join(os.getcwd(), 'app.py')))   # never where the command started
        self.assertTrue(os.path.exists(os.path.join(copied, 'app.py')))
        self.assertFalse(os.path.exists(os.path.join(copied, '.env')))
        self.assertFalse(os.path.exists(os.path.join(copied, 'node_modules')))
        slug = ''.join(c if c.isalnum() else '-' for c in os.path.realpath(copied))
        self.assertTrue(os.path.exists(os.path.join(dest_home, '.claude', 'projects', slug, 'chat-1.jsonl')))

    def test_ssh_host_is_never_an_option(self):
        with self.assertRaises(core.SwitchError):
            cloud.turn(True, ssh='-oProxyCommand=touch')

    def _answers(self, *words):
        said, left = [], list(words)
        return said, (lambda q: (said.append(q), left.pop(0))[1]), said.append

    def test_setup_picks_an_aws_instance_checks_it_and_turns_on(self):
        listed = subprocess.CompletedProcess([], 0, stdout=b'i-0abc\tec2-1-2-3-4.compute.example\tLinux/UNIX\tbox\n'
                                                           b'i-0def\t\tLinux/UNIX\tprivate-only\n')
        hosts = []

        def on(host, script, data=None, timeout=None):
            hosts.append(host)
            return 'Linux' if script == 'uname -s' else 'claude\ntmux'
        said, ask, say = self._answers('3', '1', '', 'n')
        s = cloud.setup(ask=ask, say=say, run=lambda argv, **kw: listed, on=on)
        self.assertEqual(s['ssh'], 'ec2-user@ec2-1-2-3-4.compute.example')
        self.assertFalse(s['secrets'])
        self.assertEqual(set(hosts), {'ec2-user@ec2-1-2-3-4.compute.example'})
        self.assertFalse(any('private-only' in w for w in said))      # no public name: no row

    def test_setup_turns_nothing_on_when_the_machine_lacks_claude(self):
        said, ask, say = self._answers('3', 'me@box.example')

        def on(host, script, data=None, timeout=None):
            return 'Darwin' if script == 'uname -s' else 'tmux'
        self.assertIsNone(cloud.setup(ask=ask, say=say, run=lambda argv, **kw: subprocess.CompletedProcess([], 255),
                                      on=on))
        self.assertFalse(cloud.setting()['on'])
        self.assertTrue(any('install.sh' in w for w in said))

    def test_setup_own_command(self):
        said, ask, say = self._answers('4', 'cd ~/x && python3 -m thing')
        self.assertIsNone(cloud.setup(ask=ask, say=say))
        said, ask, say = self._answers('4', 'sh -c "echo hi"')
        self.assertEqual(cloud.setup(ask=ask, say=say)['run'], 'sh -c "echo hi"')
        with self.assertRaises(core.SwitchError):
            cloud.turn(True, run='no-such-program-here --go')

    def test_aws_users(self):
        self.assertEqual(cloud.aws_user('Linux/UNIX', 'ubuntu-dev'), 'ubuntu')
        self.assertEqual(cloud.aws_user('Linux/UNIX'), 'ec2-user')

    def test_this_session_chat_is_found_by_its_id(self):
        cfg = os.path.join(self.tmp, 'cfg')
        os.makedirs(os.path.join(cfg, 'projects', '-a'))
        target = os.path.join(cfg, 'projects', '-a', 'abcd1234-ef.jsonl')
        open(target, 'w').close()
        with unittest.mock.patch.dict(os.environ, {'CLAUDE_CONFIG_DIR': cfg}):
            self.assertEqual(cloud.this_session_chat({'CLAUDE_CODE_SESSION_ID': 'abcd1234-ef'}), target)
            self.assertIsNone(cloud.this_session_chat({'CLAUDE_CODE_SESSION_ID': '../../etc'}))
            self.assertIsNone(cloud.this_session_chat({}))

    def test_carry_all_runs_every_chat_at_once(self):
        import threading
        chats, folders = [], []
        for n in range(30):
            folder = os.path.join(self.tmp, 'p%d' % n)
            os.makedirs(folder)
            path = os.path.join(self.root, '-p%d.jsonl' % n)
            with open(path, 'w') as f:
                f.write(line('user', cwd=folder, message={'role': 'user', 'content': 'go %d' % n}))
            chats.append(path)
            folders.append(folder)
        inside, most, lock = [0], [0], threading.Lock()

        def start(argv, cwd):
            with lock:
                inside[0] += 1
                most[0] = max(most[0], inside[0])
            threading.Event().wait(0.3)
            with lock:
                inside[0] -= 1
            return 'https://claude.ai/code/session_%s' % os.path.basename(cwd)
        done = cloud.carry_all(chats, claude='/bin/claude', start=start, snap=NO_COPY)
        self.assertEqual([link for _, link in done], ['https://claude.ai/code/session_p%d' % n for n in range(30)])
        self.assertEqual(most[0], 30)                    # all at once, not one after another

    def test_work_folders_follow_where_the_chat_worked(self):
        other = os.path.join(self.tmp, 'worktree')
        os.makedirs(os.path.join(other, 'web'))
        git(other, 'init', '-q')
        with open(self.chat, 'a') as f:
            for cmd in ('cd %s/web && npm test' % other, 'cd %s && git status' % other, 'cd web', 'cd ~'):
                f.write(line('assistant', message={'content': [{'type': 'tool_use', 'name': 'Bash',
                                                                'input': {'command': cmd}}]}))
            f.write(line('assistant', message={'content': [{'type': 'tool_use', 'name': 'Read',
                                                            'input': {'file_path': '/etc/hosts'}}]}))
        folders = cloud.work_folders(self.chat, cloud.chat_facts(self.chat))
        self.assertEqual(folders, [os.path.realpath(self.work), os.path.realpath(other)])

    def test_a_worktree_inside_a_plain_folder_is_a_work_folder_of_its_own(self):
        scratch = os.path.join(self.tmp, 'scratch')
        tree = os.path.join(scratch, 'approot')
        os.makedirs(os.path.join(scratch, 'node_modules', 'pkg'))
        git(os.path.join(scratch, 'node_modules', 'pkg'), 'init', '-q')      # not looked into
        main = os.path.join(self.tmp, 'main')
        os.makedirs(main)
        git(main, 'init', '-q')
        git(main, 'commit', '-q', '--allow-empty', '-m', 'one')
        git(main, 'worktree', 'add', '-q', tree)                            # .git here is a file
        with open(self.chat, 'a') as f:
            f.write(line('assistant', message={'content': [{'type': 'tool_use', 'name': 'Write',
                                                            'input': {'file_path': scratch + '/notes.md'}}]}))
        folders = cloud.work_folders(self.chat, cloud.chat_facts(self.chat))
        self.assertEqual(folders, [os.path.realpath(p) for p in (self.work, scratch, tree)])

    def test_e2b_setup_asks_only_for_the_e2b_key(self):
        asked, ran = [], []

        def run(argv, **kw):
            ran.append(argv[1:2])
            return subprocess.CompletedProcess(argv, 0, stdout=b'', stderr=b'')
        said, ask, say = self._answers('2')
        s = cloud.setup(ask=ask, say=say, run=run, secret=lambda q: (asked.append(q), 'e2b_test_key')[1],
                        claude_token=lambda: 'sk-ant-oat01-' + 'x' * 30)
        self.assertEqual(len(asked), 1)                                   # the one question
        here = core.data_path(cloud.E2B_DIR)
        self.assertEqual(s['run'].split()[-1], os.path.join(here, 'start.mjs'))
        self.assertTrue(os.path.exists(os.path.join(here, 'start.mjs')))
        keys = os.path.join(here, cloud.E2B_KEYS)
        self.assertEqual(os.stat(keys).st_mode & 0o777, 0o600)
        self.assertEqual(cloud._keys(keys), {'E2B_API_KEY': 'e2b_test_key',
                                             'CLAUDE_CODE_OAUTH_TOKEN': 'sk-ant-oat01-' + 'x' * 30})
        self.assertIn(['install'], ran)
        self.assertIn(['build-template.mjs'], ran)
        said, ask, say = self._answers('2')                              # again: nothing asked, keys kept
        cloud.setup(ask=ask, say=say, run=run, secret=lambda q: self.fail('asked again'),
                    claude_token=lambda: self.fail('signed in again'))

    def test_claude_token_is_taken_from_what_setup_token_prints(self):
        fake = os.path.join(self.tmp, 'setup-token')
        with open(fake, 'w') as f:
            f.write('#!/bin/sh\nprintf "Your token:\\n\\033[1msk-ant-oat01-abcdefghij\\nklmnopqrstuvwxyz0123\\033[0m\\n"\n')
        os.chmod(fake, 0o755)
        r, w = os.pipe()                    # input that never ends, as a terminal's does
        out = open(os.devnull, 'w')
        try:
            self.assertEqual(cloud.claude_setup_token([fake], stdin=r, stdout=out.fileno()),
                             'sk-ant-oat01-abcdefghijklmnopqrstuvwxyz0123')
        finally:
            os.close(r)
            os.close(w)
            out.close()

    def test_working_chats_skips_helpers_files(self):
        helper = awake.Awake(run=lambda cmd: '', root=self.root)
        self.assertEqual(helper.working_chats(), [self.chat])


if __name__ == '__main__':
    unittest.main()
