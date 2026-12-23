import { useRef, type ReactNode } from 'react'
import {
  AlertTriangle,
  BadgeCheck,
  CircleHelp,
  Download,
  FileText,
  Filter,
  RotateCcw,
  ScanSearch,
  ShieldAlert,
  Sparkles,
  X,
} from 'lucide-react'
import type { AgentResult, Block, Citation, TableSpec } from '../api/types'
import type { ChartFilter } from '../lib/chart'
import { filterChart, filterTableSpec } from '../lib/chart'
import { downloadAnswer } from '../lib/exporters'
import { InlineText, RefChips } from './InlineText'
import { ChartView } from './ChartView'

const STATUS_META = {
  verified: { label: '已核验', icon: BadgeCheck, className: 'is-verified' },
  analysis: { label: '综合分析', icon: Sparkles, className: 'is-analysis' },
  denied: { label: '权限不足', icon: ShieldAlert, className: 'is-denied' },
  not_found: { label: '没有找到依据', icon: ScanSearch, className: 'is-empty' },
  clarify: { label: '需要澄清', icon: CircleHelp, className: 'is-clarify' },
} as const

interface Props {
  result: AgentResult
  onCitation: (id: string) => void
  onAsk: (question: string) => void
  onOpenWorkbench?: () => void
  onRegenerate?: () => void
  filter?: ChartFilter | null
  onFilterChange?: (filter: ChartFilter | null) => void
  children?: ReactNode
}

function ScopeTags({ result }: { result: AgentResult }) {
  const scope = result.scope
  if (!scope) return null
  const tags = [
    scope.period,
    scope.metric,
    scope.grain ? `${scope.grain}粒度` : undefined,
    scope.source,
  ].filter(Boolean) as string[]
  if (!tags.length && !scope.note) return null
  return (
    <div className="scope-tags">
      {tags.map((tag) => (
        <span key={tag} className="scope-tag">
          {tag}
        </span>
      ))}
      {scope.note && (
        <span className="scope-tag scope-note" title={scope.note}>
          口径说明
        </span>
      )}
    </div>
  )
}

function AnswerExportMenu({ result }: { result: AgentResult }) {
  const ref = useRef<HTMLDetailsElement>(null)
  const close = () => {
    if (ref.current) ref.current.open = false
  }

  return (
    <details className="export-menu" ref={ref}>
      <summary className="text-action export-summary" aria-label="导出回答">
        <Download size={13} />
        导出
      </summary>
      <div className="export-pop" role="menu" aria-label="导出格式">
        <button
          type="button"
          role="menuitem"
          onClick={() => {
            downloadAnswer(result, 'md')
            close()
          }}
        >
          Markdown（.md）
        </button>
        <button
          type="button"
          role="menuitem"
          onClick={() => {
            downloadAnswer(result, 'json')
            close()
          }}
        >
          JSON（.json）
        </button>
        <button
          type="button"
          role="menuitem"
          onClick={() => {
            downloadAnswer(result, 'csv')
            close()
          }}
        >
          CSV（表格 / 图表）
        </button>
      </div>
    </details>
  )
}

function FilterBar({
  filter,
  onClear,
}: {
  filter: ChartFilter
  onClear: () => void
}) {
  return (
    <div className="filter-bar" role="status" aria-live="polite">
      <Filter size={14} aria-hidden="true" />
      <span>当前筛选</span>
      <strong>{filter.category}</strong>
      {filter.value != null && (
        <small>
          {filter.seriesName || '数值'} {filter.value.toLocaleString('zh-CN')}
        </small>
      )}
      <button type="button" className="filter-clear" onClick={onClear}>
        <X size={13} aria-hidden="true" />
        清除筛选
      </button>
    </div>
  )
}

function TableView({
  spec,
  title,
  citations,
  onCitation,
  refs,
  note,
}: {
  spec: TableSpec
  title?: string
  citations: Citation[]
  onCitation: (id: string) => void
  refs?: string[]
  note?: string
}) {
  return (
    <div className="answer-table">
      {(title || spec.title) && <div className="table-title">{title || spec.title}</div>}
      {note && <div className="table-filter-note">{note}</div>}
      <div className="table-scroll">
        <table>
          <thead>
            <tr>
              {spec.columns.map((column) => (
                <th key={column} scope="col">
                  {column}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {spec.rows.length ? (
              spec.rows.map((row, rowIndex) => (
                <tr key={rowIndex}>
                  {row.map((cell, cellIndex) => (
                    <td key={cellIndex}>{cell}</td>
                  ))}
                </tr>
              ))
            ) : (
              <tr>
                <td colSpan={spec.columns.length} className="table-empty">
                  没有匹配筛选的行
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
      <div className="table-foot">
        <RefChips
          refs={refs || spec.refs}
          citations={citations}
          onOpen={onCitation}
        />
      </div>
    </div>
  )
}

export function renderBlock(
  block: Block,
  index: number,
  citations: Citation[],
  onCitation: (id: string) => void,
  onAsk: (question: string) => void,
  filter: ChartFilter | null = null,
  onFilterChange?: (filter: ChartFilter | null) => void,
) {
  const refs = 'refs' in block ? block.refs : undefined
  switch (block.type) {
    case 'headline':
      return (
        <h2 className="answer-headline" key={index}>
          <InlineText text={block.text} citations={citations} onOpen={onCitation} />
        </h2>
      )
    case 'subheading':
      return (
        <h3 className="answer-subheading" key={index}>
          <InlineText text={block.text} citations={citations} onOpen={onCitation} />
        </h3>
      )
    case 'metrics':
      return (
        <div className="metric-grid" key={index}>
          {block.items.map((item) => (
            <div className="metric-card" key={item.label}>
              <div className="metric-head">
                <div className="metric-label">{item.label}</div>
                {item.period && <span className="metric-period">{item.period}</span>}
              </div>
              <div className="metric-value">
                {item.value}
                {item.unit && <span className="metric-unit">{item.unit}</span>}
              </div>
              {typeof item.progress === 'number' && (
                <div
                  className="metric-progress"
                  role="progressbar"
                  aria-valuenow={Math.round(item.progress)}
                  aria-valuemin={0}
                  aria-valuemax={100}
                >
                  <span style={{ width: `${Math.max(0, Math.min(100, item.progress))}%` }} />
                </div>
              )}
              {item.target && <div className="metric-target">{item.target}</div>}
              {item.delta && (
                <div className={`metric-delta trend-${item.trend || 'flat'}`}>
                  {item.delta}
                </div>
              )}
              <RefChips refs={item.refs} citations={citations} onOpen={onCitation} />
            </div>
          ))}
        </div>
      )
    case 'progress': {
      const unit = block.unit ? ` ${block.unit}` : ''
      return (
        <div className="progress-card" key={index}>
          {block.title && <div className="progress-title">{block.title}</div>}
          <div className="progress-list">
            {block.items.map((item) => {
              const rate =
                typeof item.rate === 'number' && Number.isFinite(item.rate)
                  ? item.rate
                  : item.budget > 0
                    ? (item.actual / item.budget) * 100
                    : 0
              const diff = item.actual - item.budget
              return (
                <div className="progress-row" key={item.label}>
                  <div className="progress-row-head">
                    <strong>{item.label}</strong>
                    <span>
                      {item.actual.toLocaleString('zh-CN')} / {item.budget.toLocaleString('zh-CN')}
                      {unit}
                    </span>
                  </div>
                  <div className="progress-track" aria-hidden="true">
                    <span
                      className={`progress-fill ${rate > 100 ? 'is-over' : ''}`}
                      style={{ width: `${Math.max(0, Math.min(100, rate))}%` }}
                    />
                  </div>
                  <div className="progress-meta">
                    <span>执行率 {rate.toFixed(1)}%</span>
                    <small>
                      {diff >= 0 ? '高于预算 ' : '低于预算 '}
                      {Math.abs(diff).toLocaleString('zh-CN', { maximumFractionDigits: 1 })}
                      {unit}
                    </small>
                  </div>
                </div>
              )
            })}
          </div>
          <RefChips refs={refs} citations={citations} onOpen={onCitation} />
        </div>
      )
    }
    case 'paragraph':
      return (
        <p className="answer-paragraph" key={index}>
          {block.segments && block.segments.length > 0 ? (
            block.segments.map((segment, segmentIndex) =>
              segment.bold ? (
                <strong className="answer-bold" key={segmentIndex}>
                  <InlineText text={segment.text} citations={citations} onOpen={onCitation} />
                </strong>
              ) : (
                <span key={segmentIndex}>
                  <InlineText text={segment.text} citations={citations} onOpen={onCitation} />
                </span>
              ),
            )
          ) : (
            <InlineText text={block.text} citations={citations} onOpen={onCitation} />
          )}
          <RefChips refs={refs} citations={citations} onOpen={onCitation} />
        </p>
      )
    case 'chart': {
      const filtered = filter ? filterChart(block.spec, filter) : null
      return (
        <figure className="answer-figure" key={index}>
          <div className="figure-head">
            <span>{block.spec.title || '数据图表'}</span>
            <span className="figure-unit">{block.spec.unit}</span>
          </div>
          <ChartView
            spec={block.spec}
            height={246}
            filter={filter}
            onSelect={onFilterChange}
          />
          {filtered && filter && (
            <div className="chart-filter-result">
              <TableView
                spec={{ ...filtered, title: undefined, refs: [] }}
                title={`筛选结果 · ${filter.category}`}
                citations={citations}
                onCitation={onCitation}
              />
            </div>
          )}
          <figcaption className="figure-foot">
            <span>数据来自工具结果 · 点击图表或分类按钮联动筛选</span>
            <RefChips refs={refs || block.spec.refs} citations={citations} onOpen={onCitation} />
          </figcaption>
        </figure>
      )
    }
    case 'table': {
      const filtered = filter ? filterTableSpec(block.spec, filter) : block.spec
      const title = block.spec.title
        ? `${block.spec.title}${filter ? ` · 筛选：${filter.category}` : ''}`
        : filter
          ? `筛选：${filter.category}`
          : undefined
      return (
        <TableView
          key={index}
          spec={filtered}
          title={title}
          citations={citations}
          onCitation={onCitation}
          refs={refs || block.spec.refs}
          note={filter ? '仅显示包含当前筛选类别的行；清除筛选可恢复全部。' : undefined}
        />
      )
    }
    case 'caveat':
      return (
        <aside className="answer-caveat" key={index}>
          <AlertTriangle size={15} />
          <div>
            {block.title && <strong>{block.title}</strong>}
            <span>{block.text}</span>
            <RefChips refs={refs} citations={citations} onOpen={onCitation} />
          </div>
        </aside>
      )
    case 'clarify':
      return (
        <div className="clarify-card" key={index}>
          <div className="clarify-question">{block.question}</div>
          <div className="clarify-options">
            {block.options.map((option) => (
              <button
                type="button"
                key={option.value}
                className="clarify-option"
                onClick={() => onAsk(option.value)}
              >
                <span>{option.label}</span>
                {option.description && <small>{option.description}</small>}
              </button>
            ))}
          </div>
        </div>
      )
    case 'chips':
      return (
        <div className="answer-chip-row" key={index}>
          {block.items.map((item) => (
            <button type="button" key={item} className="soft-chip" onClick={() => onAsk(item)}>
              {item}
            </button>
          ))}
        </div>
      )
    default:
      return null
  }
}

export function AnswerView({
  result,
  onCitation,
  onAsk,
  onOpenWorkbench,
  onRegenerate,
  filter = null,
  onFilterChange,
  children,
}: Props) {
  const meta = STATUS_META[result.status]
  const Icon = meta.icon
  const hasVisuals = result.blocks.some((b) => b.type === 'chart' || b.type === 'table')

  return (
    <article className={`answer ${meta.className}`} aria-label={`回答 · ${meta.label}`}>
      <header className="answer-head">
        <span className="answer-status">
          <Icon size={15} aria-hidden="true" />
          {meta.label}
        </span>
        <ScopeTags result={result} />
        {result.citations.length > 0 && (
          <span className="answer-source-count">
            <FileText size={13} aria-hidden="true" />
            {result.citations.length} 条来源
          </span>
        )}
        <div className="answer-head-actions">
          {hasVisuals && onOpenWorkbench && (
            <button type="button" className="text-action" onClick={onOpenWorkbench}>
              在工作区打开
            </button>
          )}
          {onRegenerate && (
            <button type="button" className="text-action" onClick={onRegenerate}>
              <RotateCcw size={13} aria-hidden="true" />
              重新生成
            </button>
          )}
          <AnswerExportMenu result={result} />
        </div>
      </header>

      <div className="answer-body">
        {filter && onFilterChange && (
          <FilterBar filter={filter} onClear={() => onFilterChange(null)} />
        )}
        {children ??
          result.blocks
            .map((block, index) => ({ block, index }))
            .filter(
              ({ block }) =>
                !(
                  result.visualsInWorkbench &&
                  (block.type === 'chart' || block.type === 'table')
                ),
            )
            .map(({ block, index }) =>
              renderBlock(
                block,
                index,
                result.citations,
                onCitation,
                onAsk,
                filter,
                onFilterChange,
              ),
            )}
      </div>

      {!children && result.followUps && result.followUps.length > 0 && (
        <div className="follow-ups">
          <span className="follow-label">继续追问</span>
          <div className="follow-list">
            {result.followUps.map((question) => (
              <button
                type="button"
                className="follow-chip"
                key={question}
                onClick={() => onAsk(question)}
              >
                {question}
              </button>
            ))}
          </div>
        </div>
      )}
    </article>
  )
}
