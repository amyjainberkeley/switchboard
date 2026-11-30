// Carries a Claude Code chat to an E2B sandbox for Switchboard. `switchboard cloud setup` (choose E2B) puts this folder
// in Switchboard's own and turns it on; it asks only for the E2B key.
// Keys come from SWITCHBOARD_E2B_KEYS (setup's file, readable by you only), never from the command line:
//   E2B_API_KEY=...              e2b.dev, Dashboard, API keys
//   CLAUDE_CODE_OAUTH_TOKEN=...  setup gets it from `claude setup-token`: Claude Code in the sandbox runs on your plan
//   GITHUB_TOKEN=...             optional; with none, the sandbox uses the GitHub sign-in `gh` has on this Mac (the
//                                same access Claude Code has here); GITHUB_TOKEN=none gives it no GitHub at all
//   E2B_TEMPLATE=...             optional; with none, switchboard-claude (E2B's base with Claude Code in it), built on
//                                first use; HOURS=1 optional
//
// A 1:1 copy of every folder the chat worked in (SWITCHBOARD_CLOUD_FOLDERS), at the same path as on the Mac, so every
// path in the chat holds and the chat is filed where Claude Code looks for it. For a git repository: the sandbox
// clones it from GitHub (server to server, fast), checks out the Mac's own commit on the Mac's own branch, takes the
// commits that were never pushed from a git bundle the Mac sends, and the Mac sends the files changed or new since
// (secrets stay behind). A repository with no origin, or one the sandbox cannot clone, comes whole as a bundle. A
// folder that is no repository comes as it is, without secrets and what is built for macOS.
// Fast by doing at once what does not wait on each other: every folder, the sandbox's start and the chat upload.
import { Sandbox } from 'e2b'
import { readFileSync, mkdtempSync, rmSync, existsSync } from 'node:fs'
import { execFile } from 'node:child_process'
import { homedir, tmpdir } from 'node:os'
import { basename, dirname, join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { promisify } from 'node:util'

const started = Date.now()
const run = promisify(execFile)
const BIG = { maxBuffer: 8 * 2 ** 30, encoding: 'buffer' }
import { TEMPLATE, buildTemplate } from './build-template.mjs'
const HERE = dirname(fileURLToPath(import.meta.url))
const KEYS = process.env.SWITCHBOARD_E2B_KEYS || [join(HERE, 'keys.env'), join(homedir(), '.config', 'switchboard-e2b.env')].find(existsSync)
const conf = Object.fromEntries(readFileSync(KEYS, 'utf8').split('\n')
  .map(l => l.trim()).filter(l => l && !l.startsWith('#') && l.includes('='))
  .map(l => [l.slice(0, l.indexOf('=')).trim(), l.slice(l.indexOf('=') + 1).trim().replace(/^["']|["']$/g, '')]))
for (const k of ['E2B_API_KEY', 'CLAUDE_CODE_OAUTH_TOKEN']) if (!conf[k]) { console.error(`error: ${k} is missing: run switchboard cloud setup`); process.exit(2) }
const chat = process.env.SWITCHBOARD_CLOUD_CHAT, id = process.env.SWITCHBOARD_CLOUD_CHAT_ID
const folders = (process.env.SWITCHBOARD_CLOUD_FOLDERS || process.env.SWITCHBOARD_CLOUD_FOLDER || '').split('\n').filter(Boolean)
if (!folders.length || !chat || !id) { console.error('error: run by Switchboard: switchboard cloud now'); process.exit(2) }
const github = conf.GITHUB_TOKEN === 'none' ? '' : conf.GITHUB_TOKEN && conf.GITHUB_TOKEN !== 'from-gh' ? conf.GITHUB_TOKEN
  : await run('gh', ['auth', 'token']).then(r => r.stdout.trim(), () => '')

const SECRET = [/^\.env(\..*)?$/, /\.(pem|key|p12)$/, /^id_(rsa|ed25519|ecdsa)/, /^\.(netrc|npmrc|pypirc)$/, /^credentials/]
const secret = p => SECRET.some(r => r.test(basename(p)))
const LEAVE = ['.env', '.env.*', '*.pem', '*.key', 'id_rsa*', 'id_ed25519*', '.netrc', '.npmrc', 'credentials*',
  'node_modules', '.venv', 'venv', '__pycache__', '*.pyc', '.next', '.turbo', '*.so', '*.dylib']
const tarEnv = { ...process.env, COPYFILE_DISABLE: '1' }
const scratch = mkdtempSync(join(tmpdir(), 'sb-e2b-'))
const git = (cwd, ...a) => run('git', a, { cwd, maxBuffer: 1 << 30 }).then(r => r.stdout.trim(), () => null)
const q = s => `'${String(s).replace(/'/g, `'\\''`)}'`

function tarList(cwd, files) {
  return new Promise((ok, no) => {
    const t = execFile('/usr/bin/tar', ['-c', '-z', '--no-xattrs', '--null', '-T', '-', '-f', '-'], { cwd, env: tarEnv, ...BIG },
      (e, out) => e ? no(e) : ok(out))
    t.stdin.end(files.join('\0'))
  })
}
// https://github.com/owner/repo for any GitHub origin (ssh or https), else null.
function githubUrl(origin) {
  const m = origin && origin.match(/github\.com[:/]+([^/]+)\/(.+?)(\.git)?\/?$/)
  return m ? `https://github.com/${m[1]}/${m[2]}.git` : null
}

// What one folder needs, read on the Mac: for a repository its commit, branch, origin, unpushed commits and changes.
async function read(top, n) {
  const head = await git(top, 'rev-parse', 'HEAD')
  // A plain folder leaves out the work folders inside it (a worktree in a scratch folder): each is copied as itself,
  // and the plain copy would bring its .git pointer, which names a place on the Mac, over the real clone.
  const inside = folders.filter(f => f.startsWith(top + '/')).map(f => '.' + f.slice(top.length))
  if (!head) return { top, plain: (await run('/usr/bin/tar', ['-c', '-z', '--no-xattrs', '-f', '-',
    ...[...LEAVE, ...inside].flatMap(p => ['--exclude', p]), '.'], { cwd: top, env: tarEnv, ...BIG })).stdout }
  const [branch, origin, changed, gone] = await Promise.all([git(top, 'symbolic-ref', '--short', '-q', 'HEAD'),
    git(top, 'remote', 'get-url', 'origin'), git(top, 'ls-files', '-m', '-o', '--exclude-standard', '-z'),
    git(top, 'ls-files', '-d', '-z')])
  const deleted = (gone || '').split('\0').filter(Boolean)
  const files = (changed || '').split('\0').filter(f => f && !secret(f) && !deleted.includes(f) &&
    !inside.some(i => ('./' + f + '/').startsWith(i + '/')))
  const url = githubUrl(origin)
  // Commits the remote does not have; the whole repository when there is no GitHub origin to clone.
  const bundle = join(scratch, `${n}.bundle`)
  const made = await run('git', url ? ['bundle', 'create', bundle, 'HEAD', '--not', '--remotes'] : ['bundle', 'create', bundle, '--all', 'HEAD'],
    { cwd: top }).then(() => true, () => false)
  return { top, head, branch, origin, url, deleted, changes: files.length ? await tarList(top, files) : null,
    bundle: made ? readFileSync(bundle) : null }
}

const hours = Number(conf.HOURS || 1)
const template = conf.E2B_TEMPLATE || TEMPLATE
async function create() {
  const make = () => Sandbox.create(template, { apiKey: conf.E2B_API_KEY, timeoutMs: hours * 3600_000,
    envs: { CLAUDE_CODE_OAUTH_TOKEN: conf.CLAUDE_CODE_OAUTH_TOKEN, ...(github ? { GH_TOKEN: github } : {}) } })
  try { return await make() } catch (e) {
    if (template !== TEMPLATE || !/not found|404/i.test(String(e && e.message))) throw e
    await buildTemplate(conf.E2B_API_KEY)            // first use: about 30 seconds, once
    return make()
  }
}
const [sbx, reads, chatData, name, email] = await Promise.all([
  create(),
  Promise.all(folders.map(read)), Promise.resolve(readFileSync(chat)),
  git(folders[0], 'config', 'user.name'), git(folders[0], 'config', 'user.email')])
const sh = (c, t = 600_000) => sbx.commands.run(c, { timeoutMs: t })

await sbx.commands.run("mkdir -p /home/user/.sb", { timeoutMs: 30_000 })
// git as you there: your name, and GitHub through the token when there is one.
await sh([name && `git config --global user.name ${q(name)}`, email && `git config --global user.email ${q(email)}`,
  github && `git config --global credential.helper store && printf '%s\\n' ${q(`https://x-access-token:${github}@github.com`)} > ~/.git-credentials && chmod 600 ~/.git-credentials`,
  'true'].filter(Boolean).join(' && '))

async function place(r, n) {
  await sh(`sudo -n mkdir -p ${q(r.top)} && sudo -n chown user ${q(r.top)}`)
  if (r.plain) {
    await sbx.files.write(`/home/user/.sb/${n}.tgz`, new Uint8Array(r.plain))
    return sh(`tar -xzf /home/user/.sb/${n}.tgz -C ${q(r.top)} 2>/dev/null; rm -f /home/user/.sb/${n}.tgz`)
  }
  if (r.bundle) await sbx.files.write(`/home/user/.sb/${n}.bundle`, new Uint8Array(r.bundle))
  let cloned = false
  if (r.url) cloned = await sh(`git clone -q --no-checkout ${q(r.url)} ${q(r.top + '/.sbclone')} && mv ${q(r.top + '/.sbclone/.git')} ${q(r.top + '/.git')} && rmdir ${q(r.top + '/.sbclone')}`)
    .then(() => true, () => false)
  if (!cloned) {                      // no origin, or one the sandbox cannot reach: the whole repository from the Mac
    if (r.url) { const whole = join(scratch, `${n}-all.bundle`); await run('git', ['bundle', 'create', whole, '--all', 'HEAD'], { cwd: r.top })
      await sbx.files.write(`/home/user/.sb/${n}.bundle`, new Uint8Array(readFileSync(whole))) }
    await sh(`cd ${q(r.top)} && git init -q && git fetch -q /home/user/.sb/${n}.bundle '+refs/*:refs/*' 2>/dev/null; git fetch -q /home/user/.sb/${n}.bundle HEAD` +
      (r.origin ? ` && git remote add origin ${q(r.origin)}` : ''))
  } else if (r.bundle) {
    await sh(`cd ${q(r.top)} && git fetch -q /home/user/.sb/${n}.bundle HEAD`)
  }
  await sh(`cd ${q(r.top)} && ${r.branch ? `git checkout -q -B ${q(r.branch)} ${r.head} && (git branch -q -u origin/${q(r.branch)} 2>/dev/null; true)`
    : `git checkout -q --detach ${r.head}`} && rm -f /home/user/.sb/${n}.bundle`)
  if (r.changes) { await sbx.files.write(`/home/user/.sb/${n}.tgz`, new Uint8Array(r.changes)); await sh(`tar -xzf /home/user/.sb/${n}.tgz -C ${q(r.top)} && rm -f /home/user/.sb/${n}.tgz`) }
  if (r.deleted.length) await sh(`cd ${q(r.top)} && rm -f -- ${r.deleted.map(q).join(' ')}`)
}

const cwd = folders[0]
const slug = cwd.replace(/[^A-Za-z0-9]/g, '-')        // the Mac's own: the same path, so the same place for the chat
const words = 'The Mac this chat was on went to sleep; this is a 1:1 copy of it in a sandbox, at the same paths. Carry on where we stopped.'
await Promise.all([
  ...reads.map(place),
  sh('command -v claude >/dev/null || [ -x ~/.local/bin/claude ] || curl -fsSL https://claude.ai/install.sh | bash'),
  sbx.files.write(`/home/user/.claude/projects/${slug}/${id}.jsonl`, chatData),
  // A throwaway sandbox: its folders are trusted and Claude Code skips its first-run questions there.
  sbx.files.write('/home/user/.claude.json', JSON.stringify({ hasCompletedOnboarding: true,
    projects: Object.fromEntries(folders.map(f => [f, { hasTrustDialogAccepted: true }])) })),
])
rmSync(scratch, { recursive: true, force: true })
if (process.env.SWITCHBOARD_E2B_NO_CLAUDE) { console.log(`E2B sandbox ${sbx.sandboxId} copied (no chat started).`); process.exit(0) }
// It carries on with the chat itself, headless, writing what it does to ~/claude-run.log.
await sbx.commands.run(`cd ${q(cwd)} && ~/.local/bin/claude -p --resume ${id} --dangerously-skip-permissions ${q(words)} ` +
  `> /home/user/claude-run.log 2>&1`, { background: true, timeoutMs: 0 })
console.log(`E2B sandbox ${sbx.sandboxId} (${folders.length} folder${folders.length > 1 ? 's' : ''}, ${hours} h, started in ` +
  `${Math.round((Date.now() - started) / 1000)} s). Watch it: e2b sandbox connect ${sbx.sandboxId}, then tail -f ~/claude-run.log`)
process.exit(0)
