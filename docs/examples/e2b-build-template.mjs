// Builds the E2B template `switchboard-claude`: E2B's base image with Claude Code installed, so a handoff skips the
// install. Run once (and again to update Claude Code): node build-template.mjs. Then E2B_TEMPLATE=switchboard-claude.
import { Template, defaultBuildLogger } from 'e2b'
import { readFileSync } from 'node:fs'; import { homedir } from 'node:os'; import { join } from 'node:path'
const conf = Object.fromEntries(readFileSync(join(homedir(), '.config', 'switchboard-e2b.env'), 'utf8').split('\n')
  .map(l => l.trim()).filter(l => l && !l.startsWith('#') && l.includes('='))
  .map(l => [l.slice(0, l.indexOf('=')).trim(), l.slice(l.indexOf('=') + 1).trim().replace(/^["']|["']$/g, '')]))
const template = Template().fromTemplate('base')
  .runCmd('curl -fsSL https://claude.ai/install.sh | bash', { user: 'user' })
  .runCmd('/home/user/.local/bin/claude --version', { user: 'user' })
const info = await Template.build(template, 'switchboard-claude', { apiKey: conf.E2B_API_KEY, onBuildLogs: defaultBuildLogger() })
console.log('built', info.templateId || '', info.name || 'switchboard-claude')
