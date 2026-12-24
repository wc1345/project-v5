import type { AgentResult, Block, Citation, TableSpec } from '../api/types'
import { chartToTable } from './chart'

const STATUS_LABEL: Record<AgentResult['status'], string> = {
  verified: '已核验',
  analysis: '综合分析',
  denied: '权限不足',
  not_found: '没有找到依据',
  clarify: '需要澄清',
}

function citationIndex(citations: Citation[]): Map<string, number> {
  return new Map(citations.map((citation, index) => [citation.id, index + 1]))
}

function inline(text: string, citations: Citation[]): string {
  const index = citationIndex(citations)
  return String(text ?? '').replace(/\[\[([^\]]+)\]\]/g, (_, id: string) => {
    const number = index.get(id)
    return number ? `[${number}]` : ''
  })
}

function escapeCell(value: string | number): string {
  return String(value).replace(/\|/g, '\\|').replace(/\n/g, ' ')
}

function markdownTable(spec: TableSpec, citations: Citation[]): string {
  const header = `| ${spec.columns.map(escapeCell).join(' | ')} |`
  const divider = `| ${spec.columns.map(() => '---').join(' | ')} |`
  const rows = spec.rows.map(
    (row) => `| ${row.map((cell) => escapeCell(cell)).join(' | ')} |`,
  )
  return [header, divider, ...rows].join('\n')
}

function blockToMarkdown(block: Block, citations: Citation[]): string[] {
  switch (block.type) {
    case 'headline':
      return [`## ${inline(block.text, citations)}`]
    case 'subheading':
      return [`### ${inline(block.text, citations)}`]
    case 'metrics':
      return block.items.flatMap((item) => {
        const value = `${item.value}${item.unit || ''}`
        const delta = item.delta ? `（${item.delta}）` : ''
        return [`- **${item.label}**：${value}${delta}`]
      })
    case 'paragraph':
      if (block.segments && block.segments.length) {
        const text = block.segments
          .map((segment) => (segment.bold ? `**${segment.text}**` : segment.text))
          .join('')
        return [inline(text, citations)]
      }
      return [inline(block.text, citations)]
    case 'chart': {
      const table = chartToTable(block.spec)
      const title = block.spec.title || '图表数据'
      return [
        `### ${title}${block.spec.unit ? `（${block.spec.unit}）` : ''}`,
        markdownTable(table, citations),
      ]
    }
    case 'table':
      return [block.spec.title ? `### ${block.spec.title}` : '', markdownTable(block.spec, citations)]
    case 'progress': {
      const unit = block.unit ? ` ${block.unit}` : ''
      return [
        block.title ? `### ${block.title}` : '',
        ...block.items.map((item) => {
          const rate = typeof item.rate === 'number' ? item.rate : item.budget > 0 ? (item.actual / item.budget) * 100 : 0
          return `- **${item.label}**：预算 ${item.budget}${unit}，实际 ${item.actual}${unit}，执行率 ${rate.toFixed(1)}%`
        }),
      ]
    }
    case 'caveat':
      return [`> **${block.title || '口径'}** ${inline(block.text, citations)}`]
    case 'clarify':
      return [
        block.question,
        ...block.options.map(
          (option) =>
            `- ${option.label}${option.description ? `：${option.description}` : ''}`,
        ),
      ]
    case 'chips':
      return block.items.map((item) => `- ${item}`)
    default:
      return []
  }
}

export function answerToMarkdown(result: AgentResult): string {
  const firstHeadline = result.blocks.find(
    (block): block is Extract<Block, { type: 'headline' }> => block.type === 'headline',
  )
  const title = result.title || (firstHeadline ? firstHeadline.text : '回答')
  const lines: string[] = [
    `# ${inline(title, result.citations)}`,
    '',
    `状态：${STATUS_LABEL[result.status]}`,
  ]

  if (result.scope) {
    const scope = [
      result.scope.period,
      result.scope.metric,
      result.scope.grain ? `${result.scope.grain}粒度` : undefined,
      result.scope.source,
      result.scope.note,
    ]
      .filter(Boolean)
      .join(' · ')
    if (scope) lines.push(`口径：${scope}`)
  }

  lines.push('')
  for (const block of result.blocks) {
    if (block === firstHeadline && title === block.text) continue
    const rendered = blockToMarkdown(block, result.citations)
    if (rendered.length) {
      lines.push(...rendered, '')
    }
  }

  if (result.followUps?.length) {
    lines.push('## 继续追问')
    lines.push(...result.followUps.map((question) => `- ${question}`), '')
  }

  if (result.citations.length) {
    lines.push('## 引用')
    result.citations.forEach((citation, index) => {
      const meta = [citation.source, citation.section, citation.effectiveDate]
        .filter(Boolean)
        .join(' · ')
      lines.push(`${index + 1}. **${citation.title}**${meta ? `（${meta}）` : ''}`)
      if (citation.snippet) lines.push(`   ${citation.snippet}`)
    })
  }

  return `${lines.join('\n').trim()}\n`
}

function plainTable(spec: TableSpec): string[] {
  const clean = (value: string | number) => String(value).replace(/\s*\n\s*/g, ' ').trim()
  const rows = [
    spec.columns.map(clean),
    ...spec.rows.map((row) => row.map(clean)),
  ]
  return rows.map((row) => row.join(' | '))
}

function blockToPlainText(block: Block, citations: Citation[]): string[] {
  switch (block.type) {
    case 'headline':
      return [inline(block.text, citations)]
    case 'subheading':
      return [inline(block.text, citations)]
    case 'metrics':
      return block.items.map((item) => {
        const value = `${item.value}${item.unit || ''}`
        const delta = item.delta ? `（${item.delta}）` : ''
        return `${item.label}：${value}${delta}`
      })
    case 'paragraph': {
      const text =
        block.segments && block.segments.length
          ? block.segments.map((segment) => segment.text).join('')
          : block.text
      return [inline(text, citations)]
    }
    case 'chart': {
      const title = block.spec.title || '图表数据'
      return [
        `${title}${block.spec.unit ? `（${block.spec.unit}）` : ''}`,
        ...plainTable(chartToTable(block.spec)),
      ]
    }
    case 'table':
      return [...(block.spec.title ? [block.spec.title] : []), ...plainTable(block.spec)]
    case 'progress': {
      const unit = block.unit ? ` ${block.unit}` : ''
      return [
        ...(block.title ? [block.title] : []),
        ...block.items.map((item) => {
          const rate =
            typeof item.rate === 'number'
              ? item.rate
              : item.budget > 0
                ? (item.actual / item.budget) * 100
                : 0
          return `${item.label}：预算 ${item.budget}${unit}，实际 ${item.actual}${unit}，执行率 ${rate.toFixed(1)}%`
        }),
      ]
    }
    case 'caveat':
      return [`${block.title ? `${block.title}：` : ''}${inline(block.text, citations)}`]
    case 'clarify':
      return [
        block.question,
        ...block.options.map(
          (option) => `${option.label}${option.description ? `：${option.description}` : ''}`,
        ),
      ]
    case 'chips':
      return [block.items.join(' · ')]
    default:
      return []
  }
}

export function answerToPlainText(result: AgentResult): string {
  const sections: string[] = []
  if (result.title && !result.blocks.some((block) => block.type === 'headline')) {
    sections.push(inline(result.title, result.citations))
  }
  for (const block of result.blocks) {
    const lines = blockToPlainText(block, result.citations).filter((line) => line !== '')
    if (lines.length) sections.push(lines.join('\n'))
  }
  return sections.join('\n\n').trim()
}

function csvEscape(value: string | number): string {
  const text = String(value)
  return /[",\n\r]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text
}

function tableToCsv(spec: TableSpec): string {
  return [
    spec.columns.map(csvEscape).join(','),
    ...spec.rows.map((row) => row.map(csvEscape).join(',')),
  ].join('\n')
}

export function answerToCsv(result: AgentResult): string {
  const sections: string[] = []
  result.blocks.forEach((block) => {
    if (block.type === 'chart') {
      sections.push(`# ${block.spec.title || '图表数据'}`)
      sections.push(tableToCsv(chartToTable(block.spec)))
    } else if (block.type === 'table') {
      sections.push(`# ${block.spec.title || '明细'}`)
      sections.push(tableToCsv(block.spec))
    } else if (block.type === 'metrics') {
      sections.push('# 指标')
      sections.push(
        tableToCsv({
          columns: ['指标', '值', '单位', '变化'],
          rows: block.items.map((item) => [
            item.label,
            item.value,
            item.unit || '',
            item.delta || '',
          ]),
        }),
      )
    }
  })

  if (!sections.length) {
    const text = result.blocks
      .map((block) => {
        if (
          block.type === 'headline' ||
          block.type === 'subheading' ||
          block.type === 'paragraph' ||
          block.type === 'caveat'
        ) {
          return block.text
        }
        return ''
      })
      .filter(Boolean)
      .join('\n')
    return `${csvEscape('内容')}\n${csvEscape(text)}`
  }

  return `${sections.join('\n\n')}\n`
}

export function answerToJson(result: AgentResult): string {
  return `${JSON.stringify(result, null, 2)}\n`
}

export function answerFileBase(result: AgentResult): string {
  const firstHeadline = result.blocks.find(
    (block) => block.type === 'headline' || block.type === 'subheading',
  )
  const raw =
    result.title ||
    (firstHeadline ? firstHeadline.text : '') ||
    'answer'
  const base = raw
    .replace(/\[\[[^\]]+\]\]/g, '')
    .replace(/[\\/:*?"<>|]/g, '')
    .replace(/\s+/g, ' ')
    .trim()
    .slice(0, 36)
  return base || 'answer'
}

export function downloadFile(filename: string, content: string, mime: string): void {
  const blob = new Blob([content], { type: mime })
  const url = URL.createObjectURL(blob)
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = filename
  anchor.style.display = 'none'
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  window.setTimeout(() => URL.revokeObjectURL(url), 0)
}

export function downloadAnswer(
  result: AgentResult,
  format: 'md' | 'json' | 'csv',
): void {
  const base = answerFileBase(result)
  if (format === 'md') {
    downloadFile(`${base}.md`, answerToMarkdown(result), 'text/markdown;charset=utf-8')
  } else if (format === 'json') {
    downloadFile(`${base}.json`, answerToJson(result), 'application/json;charset=utf-8')
  } else {
    downloadFile(`${base}.csv`, answerToCsv(result), 'text/csv;charset=utf-8')
  }
}
