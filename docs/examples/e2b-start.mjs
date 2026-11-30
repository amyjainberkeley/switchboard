// Carries a Claude Code chat to an E2B sandbox for Switchboard: switchboard cloud on --run "node /path/to/e2b-start.mjs"
// Keys come from ~/.config/switchboard-e2b.env (chmod 600), never from the command line:
//   E2B_API_KEY=...              e2b.dev, Dashboard, API keys
//   CLAUDE_CODE_OAUTH_TOKEN=...  from `claude setup-token`: Claude Code in the sandbox runs on your plan
//   E2B_TEMPLATE=base            optional (a template with Claude Code in it skips the install); HOURS=1 optional
// Fast by doing at once what does not depend on each other: the sandbox starts while the folder is packed, Claude
// Code installs while the folder and the chat upload. Only what git sees goes (tracked files and new ones, not what
// .gitignore leaves out), without secrets; a folder that is no git repository goes whole, without secrets and builds.
import { Sandbox } from 'e2b'
import { readFileSync } from 'node:fs'
import { execFile } from 'node:child_process'
import { homedir } from 'node:os'
import { basename, join } from 'node:path'
import { promisify } from 'node:util'

const started = Date.now()
const run = promisify(execFile)
const conf = Object.fromEntries(readFileSync(join(homedir(), '.config', 'switchboard-e2b.env'), 'utf8').split('\n')
  .map(l => l.trim()).filter(l => l && !l.startsWith('#') && l.includes('='))
  .map(l => [l.slice(0, l.indexOf('=')).trim(), l.slice(l.indexOf('=') + 1).trim().replace(/^["']|["']$/g, '')]))
for (const k of ['E2B_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN']) if (!conf[k]) { console.error(`${k} is missing from ~/.config/switchboard-e2b.env`); process.exit(2) }
const folder = process.env.SWITCHBOARD_CLOUD_FOLDER, chat = process.env.SWITCHBOARD_CLOUD_CHAT, id = process.env.SWITCHBOARD_CLOUD_CHAT_ID
if (!folder || !chat || !id) { console.error('Run by Switchboard: switchboard cloud now'); process.exit(2) }

const SECRET = [/^\.env(\..*)?$/, /\.(pem|key|p12)$/, /^id_(rsa|ed25519|ecdsa)/, /^\.(netrc|npmrc|pypirc)$/, /^credentials/]
const secret = p => SECRET.some(r => r.test(basename(p)))
const BUILT = ['node_modules', '.venv', 'venv', '__pycache__', '*.pyc', '.next', '.turbo', '*.so', '*.dylib']
const tarEnv = { ...process.env, COPYFILE_DISABLE: '1' }

async function pack() {
  try {
    const { stdout } = await run('git', ['ls-files', '-co', '--exclude-standard', '-z'], { cwd: folder, maxBuffer: 1 << 30 })
    const files = stdout.split('\0').filter(f => f && !secret(f))
    return await new Promise((ok, no) => {
      const t = execFile('/usr/bin/tar', ['-c', '-z', '--no-xattrs', '--null', '-T', '-', '-f', '-'],
        { cwd: folder, env: tarEnv, encoding: 'buffer', maxBuffer: 8 * 2 ** 30 }, (e, out) => e ? no(e) : ok(out))
      t.stdin.end(files.join('\0'))
    })
  } catch {                         // not a git repository: the whole folder, without secrets and system builds
    const leave = ['.env', '.env.*', '*.pem', '*.key', 'id_rsa*', 'id_ed25519*', '.netrc', '.npmrc', 'credentials*', ...BUILT]
    const { stdout } = await run('/usr/bin/tar', ['-c', '-z', '--no-xattrs', '-f', '-', ...leave.flatMap(p => ['--exclude', p]), '.'],
      { cwd: folder, env: tarEnv, encoding: 'buffer', maxBuffer: 8 * 2 ** 30 })
    return stdout
  }
}
const origin = run('git', ['remote', 'get-url', 'origin'], { cwd: folder }).then(r => r.stdout.trim(), () => '')

const hours = Number(conf.HOURS || 1)
const [sbx, packed, chatData, repo] = await Promise.all([
  Sandbox.create(conf.E2B_TEMPLATE || 'base', { apiKey: conf.E2B_API_KEY, timeoutMs: hours * 3600_000,
    envs: { CLAUDE_CODE_OAUTH_TOKEN: conf.CLAUDE_CODE_OAUTH_TOKEN } }),
  pack(), Promise.resolve(readFileSync(chat)), origin])
const dest = `/home/user/${basename(folder).replace(/[^A-Za-z0-9._-]/g, '-')}`
const slug = dest.replace(/[^A-Za-z0-9]/g, '-')        // Claude Code files a chat under its folder's path this way
const words = 'The Mac this chat was on went to sleep; this is a copy of it in a sandbox. Carry on where we stopped.'

await Promise.all([
  sbx.commands.run('command -v claude >/dev/null || [ -x ~/.local/bin/claude ] || curl -fsSL https://claude.ai/install.sh | bash',
    { timeoutMs: 600_000 }),
  sbx.files.write('/tmp/work.tgz', new Uint8Array(packed)).then(() => sbx.commands.run(
    `mkdir -p ${dest} && tar -xzf /tmp/work.tgz -C ${dest} 2>/dev/null; rm -f /tmp/work.tgz; cd ${dest} && ` +
    `{ [ -d .git ] || { git init -q && git add -A && git -c user.name=Switchboard -c user.email=switchboard@localhost.invalid ` +
    `commit -qm 'Copy from the Mac' && ${repo ? `git remote add origin ${JSON.stringify(repo)}` : 'true'}; }; }`,
    { timeoutMs: 600_000 })),
  sbx.files.write(`/home/user/.claude/projects/${slug}/${id}.jsonl`, chatData),
  // A throwaway sandbox: the folder is trusted and Claude Code skips its first-run questions there.
  sbx.files.write('/home/user/.claude.json', JSON.stringify({ hasCompletedOnboarding: true,
    projects: { [dest]: { hasTrustDialogAccepted: true } } })),
])
// It carries on with the chat itself, headless, writing what it does to ~/claude-run.log.
await sbx.commands.run(`cd ${dest} && ~/.local/bin/claude -p --resume ${id} --dangerously-skip-permissions ${JSON.stringify(words)} ` +
  `> /home/user/claude-run.log 2>&1`, { background: true, timeoutMs: 0 })
console.log(`E2B sandbox ${sbx.sandboxId} (${hours} h, started in ${Math.round((Date.now() - started) / 1000)} s). ` +
  `Watch it: e2b sandbox connect ${sbx.sandboxId}, then tail -f ~/claude-run.log`)
process.exit(0)
