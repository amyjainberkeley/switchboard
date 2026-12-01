// The E2B template switchboard-claude: E2B's base image with Claude Code in it, so a handoff skips the install. Built
// by start.mjs on first use, or by hand to update Claude Code: node build-template.mjs (keys as start.mjs reads them).
import { Template } from 'e2b'
import { readFileSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, join } from 'node:path'
import { existsSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

export const TEMPLATE = 'switchboard-claude'

export async function buildTemplate(apiKey, onBuildLogs) {
  const template = Template().fromTemplate('base')
    .runCmd('curl -fsSL https://claude.ai/install.sh | bash', { user: 'user' })
    .runCmd('/home/user/.local/bin/claude --version', { user: 'user' })
  return Template.build(template, TEMPLATE, { apiKey, ...(onBuildLogs ? { onBuildLogs } : {}) })
}

if (process.argv[1] === fileURLToPath(import.meta.url)) {
  const keys = process.env.SWITCHBOARD_E2B_KEYS || [join(dirname(fileURLToPath(import.meta.url)), 'keys.env'),
    join(homedir(), '.config', 'switchboard-e2b.env')].find(existsSync)
  const key = readFileSync(keys, 'utf8').split('\n').find(l => l.trim().startsWith('E2B_API_KEY='))
  if (!key) { console.error('error: E2B_API_KEY is missing: run switchboard cloud setup'); process.exit(2) }
  const info = await buildTemplate(key.slice(key.indexOf('=') + 1).trim(), l => console.log(String(l)))
  console.log('built', TEMPLATE, info.templateId || '')
}
