import { createParser, createStreamingParser } from '@openuidev/react-lang'
import { composeOpenUI, splitOpenUIForStream } from '../shared/compose-openui.mjs'
import { v5Library, buildV5OpenUISystemPrompt } from '../src/openui/library'
import { buildResult } from '../mock/data.mjs'

const questions = [
  '2026 Q3 各产品线营收',
  'Top 5 客户是谁',
  '现在有多少在职员工',
  '合同状态分布',
  '最近有什么故障复盘',
  '本月薪酬总额',
  '营收',
  '随便问点什么',
]

const parser = createParser(v5Library.toJSONSchema(), v5Library.root)
let failed = 0

for (const question of questions) {
  const result = buildResult(question, 'boss', `req-verify-${question}`)
  const ui = composeOpenUI(result)
  const parsed = parser.parse(ui)
  const errors = parsed.meta.errors || []
  const blockCount = parsed.root?.props?.blocks?.length ?? 0
  if (errors.length || parsed.root?.typeName !== 'AnswerLayout' || blockCount !== result.blocks.length) {
    failed += 1
    console.log('FAIL', question, { errors, blockCount, blocks: result.blocks.length })
    console.log(ui)
  } else {
    console.log(`OK   ${question}  blocks=${blockCount}  chars=${ui.length}`)
  }

  // 模拟 SSE：按行分片喂流式解析器
  const streaming = createStreamingParser(v5Library.toJSONSchema(), v5Library.root)
  let latest = null
  for (const part of splitOpenUIForStream(ui)) latest = streaming.push(part.delta)
  if (latest && (latest.meta?.errors || []).length) {
    failed += 1
    console.log('FAIL streaming', question, latest.meta.errors)
  }
}

console.log('prompt chars:', buildV5OpenUISystemPrompt().length)
console.log(failed ? `FAILED ${failed}` : 'ALL OK')
process.exit(failed ? 1 : 0)
