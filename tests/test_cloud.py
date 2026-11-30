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
        run = ('sh -c \'git clone -q -b "$SWITCHBOARD_CLOUD_BRANCH" "$SWITCHBOARD_CLOUD_REPO" %s && '
               'test -n "$SWITCHBOARD_CLOUD_PROMPT" && echo "Box ready: https://sandbox.example/box1"\'' % box)
        cloud.turn(True, run=run)
        with unittest.mock.patch.object(cloud, '_note_blob', return_value=None):
            links = cloud.tick(SHUT_ON_BATTERY, [self.chat])
        self.assertEqual(links, ['https://sandbox.example/box1'])
        with open(os.path.join(box, 'app.py')) as f:
            self.assertEqual(f.read(), 'v2 not committed\n')

    def test_own_command_must_be_given(self):
        with self.assertRaises(core.SwitchError):
            cloud.turn(True, run='   ')
        self.assertEqual(cloud.start_own(['/bin/sh', '-c', 'exit 0'], self.work, dict(os.environ)), 'started')
        self.assertIsNone(cloud.start_own(['/bin/sh', '-c', 'exit 3'], self.work, dict(os.environ)))

    def test_working_chats_skips_helpers_files(self):
        helper = awake.Awake(run=lambda cmd: '', root=self.root)
        self.assertEqual(helper.working_chats(), [self.chat])


if __name__ == '__main__':
    unittest.main()
