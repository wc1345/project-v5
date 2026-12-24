import { useEffect, useMemo, useRef, useState } from 'react'
import {
  ArrowLeft,
  BarChart3,
  ExternalLink,
  Filter,
  Network,
  Quote,
  X,
} from 'lucide-react'
import { fetchGraph } from '../api/client'
import type { AgentResult, Citation, GraphData, GraphNode } from '../api/types'
import type { ChartFilter } from '../lib/chart'
import { filterChart, filterTableSpec } from '../lib/chart'
import { ChartView } from './ChartView'
import { GraphView } from './GraphView'

export type WorkbenchTab = 'data' | 'graph' | 'sources'

interface Props {
  result: AgentResult | null
  tab: WorkbenchTab
  onTab: (tab: WorkbenchTab) => void
  activeCitationId?: string
  onCitation: (id: string) => void
  onClose: () => void
  onOpenGraph: (focus?: string) => void
  filter?: ChartFilter | null
  onFilterChange?: (filter: ChartFilter | null) => void
}

const TAB_ORDER: WorkbenchTab[] = ['data', 'graph', 'sources']

function EmptyPanel({
  icon,
  title,
  description,
}: {
  icon: React.ReactNode
  title: string
  description: string
}) {
  return (
    <div className="panel-empty">
      <span className="panel-empty-icon" aria-hidden="true">
        {icon}
      </span>
      <strong>{title}</strong>
      <p>{description}</p>
    </div>
  )
}

function SourceItem({
  citation,
  index,
  active,
  onClick,
}: {
  citation: Citation
  index: number
  active: boolean
  onClick: () => void
}) {
  return (
    <button
      type="button"
      className={`source-item ${active ? 'active' : ''}`}
      aria-current={active ? 'true' : undefined}
      onClick={onClick}
    >
      <span className="source-index">[{index}]</span>
      <span className="source-main">
        <span className="source-title">{citation.title}</span>
        <span className="source-meta">
          {citation.source}
          {citation.section ? ` · ${citation.section}` : ''}
          {citation.rows != null ? ` · ${citation.rows} 行` : ''}
        </span>
        {citation.snippet && <span className="source-snippet">{citation.snippet}</span>}
      </span>
    </button>
  )
}

function SmallTable({
  columns,
  rows,
}: {
  columns: string[]
  rows: (string | number)[][]
}) {
  return (
    <div className="table-scroll">
      <table>
        <thead>
          <tr>
            {columns.map((column) => (
              <th key={column} scope="col">
                {column}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {rows.length ? (
            rows.map((row, rowIndex) => (
              <tr key={rowIndex}>
                {row.map((cell, cellIndex) => (
                  <td key={cellIndex}>{cell}</td>
                ))}
              </tr>
            ))
          ) : (
            <tr>
              <td colSpan={columns.length} className="table-empty">
                没有匹配筛选的行
              </td>
            </tr>
          )}
        </tbody>
      </table>
    </div>
  )
}

export function Workbench({
  result,
  tab,
  onTab,
  activeCitationId,
  onCitation,
  onClose,
  onOpenGraph,
  filter = null,
  onFilterChange,
}: Props) {
  const sourceRefs = useRef<Record<string, HTMLDivElement | null>>({})
  const [graph, setGraph] = useState<GraphData | null>(result?.graph ?? null)
  const [relatedGraph, setRelatedGraph] = useState<GraphData | null>(result?.graph ?? null)
  const [graphMode, setGraphMode] = useState<'related' | 'full'>(
    result?.graph ? 'related' : 'full',
  )
  const [graphHistory, setGraphHistory] = useState<GraphData[]>([])
  const [graphLoading, setGraphLoading] = useState(false)
  const [graphError, setGraphError] = useState('')
  const [selectedNode, setSelectedNode] = useState<GraphNode | null>(null)
  const graphReqRef = useRef(0)
  const graphCacheRef = useRef<Map<string, GraphData>>(new Map())

  useEffect(() => {
    graphReqRef.current += 1
    graphCacheRef.current.clear()
    const initial = result?.graph ?? null
    setGraph(initial)
    setRelatedGraph(initial)
    setGraphMode(initial ? 'related' : 'full')
    setGraphHistory([])
    setGraphLoading(false)
    setGraphError('')
    setSelectedNode(null)
  }, [result])

  const loadWorkbenchGraph = async (
    focus: string,
    options: {
      depth?: number | 'auto'
      expandType?: string
      pushHistory?: boolean
      mode?: 'related' | 'full'
    } = {},
  ) => {
    const { depth = 'auto', expandType, pushHistory = true, mode } = options
    const requestId = graphReqRef.current + 1
    graphReqRef.current = requestId
    const cacheKey = `${focus}|${depth}|${expandType || ''}|${mode || ''}`
    const cached = graphCacheRef.current.get(cacheKey)
    if (pushHistory && graph) {
      setGraphHistory((stack) => [...stack, graph])
    }
    if (mode) setGraphMode(mode)
    setGraphError('')
    setSelectedNode(null)
    if (cached) {
      setGraph(cached)
      setGraphLoading(false)
      return
    }
    setGraphLoading(true)
    try {
      const data = await fetchGraph(focus, depth, expandType, mode)
      if (requestId !== graphReqRef.current) return
      graphCacheRef.current.set(cacheKey, data)
      setGraph(data)
    } catch (err) {
      if (requestId !== graphReqRef.current) return
      setGraphError(err instanceof Error ? err.message : '加载图谱失败')
      if (pushHistory) {
        setGraphHistory((stack) => stack.slice(0, -1))
      }
    } finally {
      if (requestId === graphReqRef.current) setGraphLoading(false)
    }
  }

  const showRelatedGraph = () => {
    if (!relatedGraph || graphLoading) return
    graphReqRef.current += 1
    setGraph(relatedGraph)
    setGraphMode('related')
    setGraphHistory([])
    setGraphLoading(false)
    setGraphError('')
    setSelectedNode(null)
  }

  const showFullGraph = () => {
    if (!graph || graphLoading) return
    const focus = graph.center.id
    setGraphHistory([])
    void loadWorkbenchGraph(focus, { depth: 'auto', mode: 'full', pushHistory: false })
  }

  const drillToNode = (node: GraphNode) => {
    if (!graph || node.id === graph.center.id) return
    void loadWorkbenchGraph(node.id, { depth: 'auto', mode: 'full' })
  }

  const expandAggregate = (node: GraphNode) => {
    if (!graph) return
    void loadWorkbenchGraph(graph.center.id, {
      depth: 'auto',
      expandType: node.type,
      mode: 'full',
    })
  }

  const goBackGraph = () => {
    if (!graphHistory.length) return
    const previous = graphHistory[graphHistory.length - 1]
    graphReqRef.current += 1
    setGraphHistory((stack) => stack.slice(0, -1))
    setGraph(previous)
    setGraphMode(previous.meta?.mode === 'related' ? 'related' : 'full')
    setGraphLoading(false)
    setGraphError('')
    setSelectedNode(null)
  }

  const openFullGraph = () => {
    onOpenGraph(graph?.center.id)
  }

  const visualBlocks = useMemo(
    () =>
      (result?.blocks || []).filter(
        (block): block is Extract<typeof block, { type: 'chart' | 'table' }> =>
          block.type === 'chart' || block.type === 'table',
      ),
    [result],
  )
  const chartCount = visualBlocks.filter((b) => b.type === 'chart').length
  const tableCount = visualBlocks.filter((b) => b.type === 'table').length

  useEffect(() => {
    if (tab === 'sources' && activeCitationId) {
      const el = sourceRefs.current[activeCitationId]
      const scroller = el?.closest('.workbench-body') as HTMLElement | null
      if (!el || !scroller) return
      const top =
        scroller.scrollTop +
        (el.getBoundingClientRect().top - scroller.getBoundingClientRect().top) -
        scroller.clientHeight / 2 +
        el.offsetHeight / 2
      scroller.scrollTo({ top: Math.max(0, top), behavior: 'smooth' })
    }
  }, [tab, activeCitationId])

  const onTabKeyDown = (event: React.KeyboardEvent, current: WorkbenchTab) => {
    if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return
    event.preventDefault()
    const index = TAB_ORDER.indexOf(current)
    const nextIndex =
      event.key === 'ArrowRight'
        ? (index + 1) % TAB_ORDER.length
        : (index - 1 + TAB_ORDER.length) % TAB_ORDER.length
    const next = TAB_ORDER[nextIndex]
    onTab(next)
    window.requestAnimationFrame(() => {
      document.getElementById(`workbench-tab-${next}`)?.focus()
    })
  }

  return (
    <aside className="workbench" aria-label="工作区">
      <header className="workbench-head">
        <div className="workbench-tabs" role="tablist" aria-label="工作区视图">
          <button
            type="button"
            role="tab"
            id="workbench-tab-data"
            aria-controls="workbench-panel-data"
            aria-selected={tab === 'data'}
            tabIndex={tab === 'data' ? 0 : -1}
            className={tab === 'data' ? 'active' : ''}
            onKeyDown={(event) => onTabKeyDown(event, 'data')}
            onClick={() => onTab('data')}
          >
            数据
            {(chartCount > 0 || tableCount > 0) && <em>{chartCount + tableCount}</em>}
          </button>
          <button
            type="button"
            role="tab"
            id="workbench-tab-graph"
            aria-controls="workbench-panel-graph"
            aria-selected={tab === 'graph'}
            tabIndex={tab === 'graph' ? 0 : -1}
            className={tab === 'graph' ? 'active' : ''}
            onKeyDown={(event) => onTabKeyDown(event, 'graph')}
            onClick={() => onTab('graph')}
          >
            图谱
            {result?.graph && <em>{result.graph.stats?.nodes ?? result.graph.nodes.length}</em>}
          </button>
          <button
            type="button"
            role="tab"
            id="workbench-tab-sources"
            aria-controls="workbench-panel-sources"
            aria-selected={tab === 'sources'}
            tabIndex={tab === 'sources' ? 0 : -1}
            className={tab === 'sources' ? 'active' : ''}
            onKeyDown={(event) => onTabKeyDown(event, 'sources')}
            onClick={() => onTab('sources')}
          >
            来源
            {result?.citations.length ? <em>{result.citations.length}</em> : null}
          </button>
        </div>
        <button type="button" className="icon-button" onClick={onClose} aria-label="关闭工作区">
          <X size={16} />
        </button>
      </header>

      <div
        className="workbench-body"
        id={`workbench-panel-${tab}`}
        role="tabpanel"
        aria-labelledby={`workbench-tab-${tab}`}
        tabIndex={0}
      >
        {!result ? (
          <EmptyPanel
            icon={<BarChart3 size={28} />}
            title="还没有可查看的内容"
            description="问一个问题，图表、图谱和来源会出现在工作区。"
          />
        ) : tab === 'data' ? (
          visualBlocks.length ? (
            <div className="data-stack">
              {filter && onFilterChange && (
                <div className="filter-bar workbench-filter" role="status">
                  <Filter size={14} aria-hidden="true" />
                  <span>筛选</span>
                  <strong>{filter.category}</strong>
                  <button
                    type="button"
                    className="filter-clear"
                    onClick={() => onFilterChange(null)}
                  >
                    <X size={13} aria-hidden="true" />
                    清除
                  </button>
                </div>
              )}
              {visualBlocks.map((block, index) =>
                block.type === 'chart' ? (
                  <section className="workbench-card" key={index}>
                    <header>
                      <span>{block.spec.title || '图表'}</span>
                      <small>{block.spec.unit}</small>
                    </header>
                    <ChartView
                      spec={block.spec}
                      height={310}
                      filter={filter}
                      onSelect={onFilterChange}
                    />
                    {filter && (
                      <div className="workbench-filter-table">
                        <div className="table-title">筛选结果 · {filter.category}</div>
                        <SmallTable
                          columns={filterChart(block.spec, filter).columns}
                          rows={filterChart(block.spec, filter).rows}
                        />
                      </div>
                    )}
                  </section>
                ) : (
                  <section className="workbench-card" key={index}>
                    <header>
                      <span>
                        {block.spec.title || '明细'}
                        {filter ? ` · 筛选：${filter.category}` : ''}
                      </span>
                      <small>
                        {(filter ? filterTableSpec(block.spec, filter) : block.spec).rows.length} 行
                      </small>
                    </header>
                    <SmallTable
                      columns={(filter ? filterTableSpec(block.spec, filter) : block.spec).columns}
                      rows={(filter ? filterTableSpec(block.spec, filter) : block.spec).rows}
                    />
                  </section>
                ),
              )}
              {result.scope?.note && (
                <p className="workbench-note">口径：{result.scope.note}</p>
              )}
            </div>
          ) : (
            <EmptyPanel
              icon={<BarChart3 size={28} />}
              title="这个答案没有图表"
              description="它更适合直接阅读。需要看证据，切到“来源”。"
            />
          )
        ) : tab === 'graph' ? (
          result.graph || graph ? (
            <div className="graph-panel">
              <div className="graph-panel-head">
                <div>
                  <span className="eyebrow">关系视图</span>
                  <strong>{graph?.center.label || result.graph?.center.label}</strong>
                </div>
                <div className="graph-panel-actions">
                  <div className="graph-mode-switch" role="group" aria-label="图谱视图模式">
                    <button
                      type="button"
                      className={graphMode === 'related' ? 'active' : ''}
                      aria-pressed={graphMode === 'related'}
                      disabled={!relatedGraph || graphLoading}
                      onClick={showRelatedGraph}
                    >
                      相关视图
                    </button>
                    <button
                      type="button"
                      className={graphMode === 'full' ? 'active' : ''}
                      aria-pressed={graphMode === 'full'}
                      disabled={!graph || graphLoading}
                      onClick={showFullGraph}
                    >
                      全貌
                    </button>
                  </div>
                  {graphHistory.length > 0 && (
                    <button
                      type="button"
                      className="primary-ghost"
                      onClick={goBackGraph}
                      disabled={graphLoading}
                    >
                      <ArrowLeft size={14} aria-hidden="true" />
                      返回
                    </button>
                  )}
                  <button type="button" className="primary-ghost" onClick={openFullGraph}>
                    <ExternalLink size={14} aria-hidden="true" />
                    全屏
                  </button>
                </div>
              </div>
              <div className="graph-panel-body">
                {graph && (
                  <GraphView
                    data={graph}
                    height={430}
                    selectedId={selectedNode?.id}
                    onSelect={setSelectedNode}
                    onDrill={drillToNode}
                    onExpand={expandAggregate}
                  />
                )}
                {graphLoading && (
                  <div className="graph-panel-loading" role="status">
                    <Network size={20} className="spin-slow" aria-hidden="true" />
                    正在加载关系网…
                  </div>
                )}
                {graphError && (
                  <div className="graph-panel-loading graph-panel-error" role="alert">
                    <span>{graphError}</span>
                    <button
                      type="button"
                      className="primary-ghost"
                      onClick={() => {
                        if (graph) void loadWorkbenchGraph(graph.center.id, { depth: 'auto', pushHistory: false })
                      }}
                    >
                      重试
                    </button>
                  </div>
                )}
              </div>
              <div className="graph-panel-foot">
                <span>
                  {graph
                    ? `${graph.stats?.nodes ?? graph.nodes.length} 个节点 · ${graph.stats?.edges ?? graph.edges.length} 条关系 · ${
                        graphMode === 'related' ? '相关视图（已过滤无关节点）' : '全貌（当前节点全部关系）'
                      }`
                    : '暂无可展示的关系'}
                </span>
                <button type="button" className="text-action" onClick={openFullGraph}>
                  点击节点可跳转 · 在独立图谱中继续
                </button>
              </div>
            </div>
          ) : (
            <EmptyPanel
              icon={<Network size={28} />}
              title="这个答案没有关系图"
              description="可以打开全库图谱，按实体继续探索。"
            />
          )
        ) : result.citations.length ? (
          <div className="source-list">
            <div className="source-list-head">
              <span className="eyebrow">引用与证据</span>
              <span>{result.citations.length} 条</span>
            </div>
            {result.citations.map((citation, index) => (
              <div
                key={citation.id}
                ref={(el) => {
                  sourceRefs.current[citation.id] = el
                }}
              >
                <SourceItem
                  citation={citation}
                  index={index + 1}
                  active={citation.id === activeCitationId}
                  onClick={() => onCitation(citation.id)}
                />
              </div>
            ))}
            <div className="source-list-foot">
              <Quote size={14} aria-hidden="true" />
              所有来源均来自工具结果，不由前端生成。
            </div>
          </div>
        ) : (
          <EmptyPanel
            icon={<Quote size={28} />}
            title="没有引用"
            description="这个回答没有可展示的来源。"
          />
        )}
      </div>
    </aside>
  )
}
