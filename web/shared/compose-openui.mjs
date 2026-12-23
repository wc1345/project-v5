/**
 * AgentResult.blocks → OpenUI Lang 的确定性 composer。
 *
 * 只做“事实到组件”的映射，不调用模型、不生成新数字。
 * 输入：AgentResult（见 docs/体验层接口契约.md）
 * 输出：OpenUI Lang 文本，可整段喂 Renderer，也可按行分片流式发送。
 */

function isIdent(key) {
  return /^[A-Za-z_$][A-Za-z0-9_$]*$/.test(key)
}

function keyOf(key) {
  return isIdent(key) ? key : JSON.stringify(key)
}

function str(value) {
  return JSON.stringify(String(value ?? ''))
}

export function literal(value) {
  if (value === null || value === undefined) return 'null'
  if (typeof value === 'string') return str(value)
  if (typeof value === 'number') return Number.isFinite(value) ? String(value) : 'null'
  if (typeof value === 'boolean') return value ? 'true' : 'false'
  if (Array.isArray(value)) {
    return `[${value.map((item) => literal(item)).join(', ')}]`
  }
  if (typeof value === 'object') {
    const entries = Object.entries(value)
      .filter(([, val]) => val !== undefined)
      .map(([key, val]) => `${keyOf(key)}: ${literal(val)}`)
    return `{${entries.join(', ')}}`
  }
  return 'null'
}

function refsArg(refs) {
  return Array.isArray(refs) && refs.length ? `, ${literal(refs)}` : ''
}

export function blockToOpenUI(block) {
  if (!block || typeof block !== 'object') return null
  switch (block.type) {
    case 'headline':
      return `Headline(${str(block.text)})`
    case 'subheading':
      return `Subheading(${str(block.text)}, ${literal(block.level || 2)}${refsArg(block.refs)})`
    case 'metrics':
      return `Metrics(${literal(block.items || [])})`
    case 'paragraph':
      if (Array.isArray(block.segments) && block.segments.length) {
        return `RichParagraph(${literal(block.segments)}${refsArg(block.refs)})`
      }
      return `Paragraph(${str(block.text)}${refsArg(block.refs)})`
    case 'chart':
      return `ChartBlock(${literal(block.spec || {})})`
    case 'table':
      return `TableBlock(${literal(block.spec || {})})`
    case 'progress':
      return `ProgressBlock(${literal({ title: block.title || '', items: block.items || [], unit: block.unit || '', refs: block.refs || [] })})`
    case 'caveat':
      return `Caveat(${str(block.text)}, ${str(block.title || '')}${refsArg(block.refs)})`
    case 'clarify':
      return `Clarify(${str(block.question)}, ${literal(block.options || [])})`
    case 'chips':
      return `Chips(${literal(block.items || [])}${refsArg(block.refs)})`
    default:
      return null
  }
}

const LAYOUT_TEMPLATES = new Set(['overview', 'comparison', 'investigation', 'report'])

function normalizeTemplate(value) {
  return LAYOUT_TEMPLATES.has(value) ? value : 'report'
}

export function composeOpenUI(result) {
  let blocks = Array.isArray(result?.blocks) ? result.blocks : []
  // visualsInWorkbench：可视化块只在右侧「数据」工作区展示，答案区只留文字块
  if (result?.visualsInWorkbench) {
    blocks = blocks.filter((block) => block.type !== 'chart' && block.type !== 'table')
  }
  const template = normalizeTemplate(result?.uiRecipe?.layoutTemplate)
  const entries = []
  for (const block of blocks) {
    const expr = blockToOpenUI(block)
    if (!expr) continue
    entries.push({ block, expr })
  }

  if (template === 'investigation') {
    const graph = result?.graph
    if (graph && graph.center) {
      const paragraphIndex = entries.findIndex((entry) => entry.block?.type === 'paragraph')
      const insertAt = paragraphIndex >= 0 ? paragraphIndex + 1 : entries.length
      entries.splice(insertAt, 0, {
        expr: `GraphMini(${str(graph.center.label || '实体关系')})`,
      })
    }
  }

  const sectionTitles = blocks
    .filter((block) => block && block.type === 'subheading' && typeof block.text === 'string' && block.text.trim())
    .map((block) => block.text.trim())
    .slice(0, 8)
  if (sectionTitles.length >= 3) {
    const paragraphIndex = entries.findIndex((entry) => entry.block?.type === 'paragraph')
    const insertAt = paragraphIndex >= 0 ? paragraphIndex + 1 : 0
    entries.splice(insertAt, 0, { expr: `SectionNav(${literal(sectionTitles)})` })
  }
  const followUps = Array.isArray(result?.followUps)
    ? result.followUps.filter((item) => typeof item === 'string' && item.trim()).slice(0, 3)
    : []
  if (followUps.length) {
    entries.push({ expr: `FollowUps(${literal(followUps)})` })
  }

  const parts = entries.map((entry, index) => ({ id: `b${index + 1}`, expr: entry.expr }))
  const rootCall = template === 'report'
    ? `AnswerLayout([${parts.map((part) => part.id).join(', ')}])`
    : `AnswerLayout([${parts.map((part) => part.id).join(', ')}], ${str(template)})`
  const lines = [`root = ${rootCall}`]
  for (const part of parts) lines.push(`${part.id} = ${part.expr}`)
  return lines.join('\n')
}

/**
 * 把 OpenUI Lang 按“root 一行 + 每个块一行”切成适合 SSE 的片段。
 * 不切字符串内部，保证每个片段都是完整语句（最后一段带 done 标记由调用方控制）。
 */
export function splitOpenUIForStream(lang) {
  if (!lang) return []
  const lines = lang.split('\n')
  return lines.map((line, index) => ({
    delta: line + (index < lines.length - 1 ? '\n' : ''),
    line: index,
  }))
}
