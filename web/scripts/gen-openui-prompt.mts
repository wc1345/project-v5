import { writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'
import { buildV5OpenUISystemPrompt } from '../src/openui/library'

const here = dirname(fileURLToPath(import.meta.url))
const out = resolve(here, '..', 'openui-system-prompt.md')
const prompt = buildV5OpenUISystemPrompt()
writeFileSync(out, prompt, 'utf-8')
console.log(`wrote ${out} (${prompt.length} chars)`)
