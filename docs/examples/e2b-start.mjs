// Carries a Claude Code chat to an E2B sandbox for Switchboard (`switchboard cloud on --run "node ~/.switchboard-e2b/start.mjs"`).
// Keys come from ~/.config/switchboard-e2b.env (chmod 600), never from the command line:
//   E2B_API_KEY=...              e2b.dev, Dashboard, API keys
//   CLAUDE_CODE_OAUTH_TOKEN=...  from `claude setup-token`: Claude Code in the sandbox runs on your plan
//   E2B_TEMPLATE=base            optional; HOURS=1 optional (how long the sandbox lives; your E2B plan caps it)
import { Sandbox } from 'e2b'
import { readFileSync } from 'node:fs'
import { execFileSync } from 'node:child_process'
import { homedir } from 'node:os'
import { basename, join } from 'node:path'

const conf = Object.fromEntries(readFileSync(join(homedir(), '.config', 'switchboard-e2b.env'), 'utf8').split('\n')
  .map(l => l.trim()).filter(l => l && !l.startsWith('#') && l.includes('='))
  .map(l => [l.slice(0, l.indexOf('=')).trim(), l.slice(l.indexOf('=') + 1).trim().replace(/^["']|["']$/g, '')]))
for (const k of ['E2B_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN']) if (!conf[k]) { console.error(`${k} is missing`); process.exit(2) }
const folder = process.env.SWITCHBOARD_CLOUD_FOLDER, chat = process.env.SWITCHBOARD_CLOUD_CHAT, id = process.env.SWITCHBOARD_CLOUD_CHAT_ID
if (!folder || !chat || !id) { console.error('Run by Switchboard: switchboard cloud now'); process.exit(2) }

// The folder as it is, without secrets and without what is built for macOS (the sandbox is Linux).
const leave = ['.env', '.env.*', '*.pem', '*.key', 'id_rsa*', 'id_ed25519*', '.netrc', '.npmrc', 'credentials*',
  'node_modules', '.venv', 'venv', '__pycache__', '*.pyc', '.next', '.turbo', '*.so', '*.dylib']
const packed = execFileSync('/usr/bin/tar', ['-c', '-z', '--no-xattrs', '-f', '-', ...leave.flatMap(p => ['--exclude', p]), '.'],
  { cwd: folder, env: { ...process.env, COPYFILE_DISABLE: '1' }, maxBuffer: 4 << 30 })

const hours = Number(conf.HOURS || 1)
const sbx = await Sandbox.create(conf.E2B_TEMPLATE || 'base', { apiKey: conf.E2B_API_KEY, timeoutMs: hours * 3600_000,
  envs: { CLAUDE_CODE_OAUTH_TOKEN: conf.CLAUDE_CODE_OAUTH_TOKEN } })
const dest = `/home/user/${basename(folder).replace(/[^A-Za-z0-9._-]/g, '-')}`
await sbx.files.write('/tmp/work.tgz', new Uint8Array(packed))
await sbx.commands.run(`mkdir -p ${dest} && tar -xzf /tmp/work.tgz -C ${dest} 2>/dev/null; rm /tmp/work.tgz`)
// Claude Code files a chat under its folder's path, every other character made '-'.
const slug = dest.replace(/[^A-Za-z0-9]/g, '-')
await sbx.files.write(`/home/user/.claude/projects/${slug}/${id}.jsonl`, readFileSync(chat))
await sbx.commands.run('command -v claude >/dev/null || [ -x ~/.local/bin/claude ] || curl -fsSL https://claude.ai/install.sh | bash',
  { timeoutMs: 600_000 })
// A throwaway sandbox: the folder is trusted and Claude Code skips its questions there. It carries on with the chat
// itself, headless, writing what it does to ~/claude-run.log.
await sbx.files.write('/home/user/.claude.json', JSON.stringify({ hasCompletedOnboarding: true,
  projects: { [dest]: { hasTrustDialogAccepted: true } } }))
const words = 'The Mac this chat was on went to sleep; this is a copy of it in a sandbox. Carry on where we stopped.'
await sbx.commands.run(`cd ${dest} && ~/.local/bin/claude -p --resume ${id} --dangerously-skip-permissions ${JSON.stringify(words)} ` +
  `> /home/user/claude-run.log 2>&1`, { background: true, timeoutMs: 0 })
console.log(`E2B sandbox ${sbx.sandboxId} (${hours} h). Watch it: e2b sandbox connect ${sbx.sandboxId}, then tail -f ~/claude-run.log`)
process.exit(0)
