import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useNavigate, useSearchParams } from 'react-router-dom'
import {
  ArrowLeft,
  Expand,
  Network,
  Search,
  Shrink,
  X,
} from 'lucide-react'
import { fetchGraph, searchEntities } from '../api/client'
import type { GraphData, GraphNode } from '../api/types'
import { GraphView, TYPE_COLOR, type GraphLayout } from '../components/GraphView'

type DepthSetting = number | 'auto'
const LAYOUTS: { value: GraphLayout; label: string }[] = [
  { value: 'radial', label: '径向' },
  { value: 'force', label: '力导向' },
  { value: 'circular', label: '环形' },
]

function parseDepth(value: string | null): DepthSetting {
  if (!value || value === 'auto' || value === '0') return 'auto'
  const num = Number(value)
  return Number.isFinite(num) && num >= 1 && num <= 3 ? Math.round(num) : 'auto'
}

export function GraphPage() {
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const focusParam = params.get('focus') || '字节跳动'
  const depthParam = parseDepth(params.get('depth'))

  const [focus, setFocus] = useState(focusParam)
  const [focusInput, setFocusInput] = useState(focusParam)
  const [depth, setDepth] = useState<DepthSetting>(depthParam)
  const [layout, setLayout] = useState<GraphLayout>('radial')
  const [expandType, setExpandType] = useState('')
  const [graph, setGraph] = useState<GraphData | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [selected, setSelected] = useState<GraphNode | null>(null)
  const [activeTypes, setActiveTypes] = useState<Set<string>>(new Set())
  const [suggestions, setSuggestions] = useState<{ id: string; label: string; type: string; typeLabel?: string }[]>([])
  const [fullscreen, setFullscreen] = useState(false)
  const [history, setHistory] = useState<{ focus: string; depth: DepthSetting }[]>([])
  const graphCacheRef = useRef<Map<string, GraphData>>(new Map())

  useEffect(() => {
    setFocus(focusParam)
    setFocusInput(focusParam)
    setDepth(depthParam)
    setExpandType('')
  }, [focusParam, depthParam])

  useEffect(() => {
    let cancelled = false
    setError('')
    const cacheKey = `${focus}|${depth}|${expandType || ''}`
    const cached = graphCacheRef.current.get(cacheKey)
    if (cached) {
      setGraph(cached)
      setActiveTypes(new Set(cached.nodes.map((node) => node.type)))
      setSelected(cached.nodes.find((node) => node.id === cached.center.id) || null)
      setLoading(false)
      return () => {
        cancelled = true
      }
    }
    setLoading(true)
    fetchGraph(focus, depth, expandType || undefined)
      .then((data) => {
        if (cancelled) return
        graphCacheRef.current.set(cacheKey, data)
        setGraph(data)
        setActiveTypes(new Set(data.nodes.map((node) => node.type)))
        setSelected(data.nodes.find((node) => node.id === data.center.id) || null)
      })
      .catch((err) => {
        if (cancelled) return
        setError(err instanceof Error ? err.message : '加载图谱失败')
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [focus, depth, expandType])

  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      const target = event.target as HTMLElement | null
      if (target && ['INPUT', 'TEXTAREA'].includes(target.tagName)) return
      if (document.fullscreenElement) {
        document.exitFullscreen().catch(() => undefined)
      } else {
        navigate('/chat')
      }
    }
    window.addEventListener('keydown', handler)
    return () => window.removeEventListener('keydown', handler)
  }, [navigate])

  useEffect(() => {
    const handler = () => setFullscreen(Boolean(document.fullscreenElement))
    document.addEventListener('fullscreenchange', handler)
    return () => document.removeEventListener('fullscreenchange', handler)
  }, [])

  useEffect(() => {
    const q = focusInput.trim()
    if (!q || q === focus) {
      setSuggestions([])
      return
    }
    let cancelled = false
    const timer = window.setTimeout(() => {
      searchEntities(q)
        .then((out) => {
          if (!cancelled) setSuggestions(out.items)
        })
        .catch(() => {
          if (!cancelled) setSuggestions([])
        })
    }, 180)
    return () => {
      cancelled = true
      window.clearTimeout(timer)
    }
  }, [focusInput, focus])

  const filtered = useMemo(() => {
    if (!graph) return null
    const nodes = graph.nodes.filter((node) => activeTypes.has(node.type))
    const ids = new Set(nodes.map((node) => node.id))
    return {
      ...graph,
      nodes,
      edges: graph.edges.filter((edge) => ids.has(edge.source) && ids.has(edge.target)),
    }
  }, [graph, activeTypes])

  const types = useMemo(() => {
    if (!graph) return []
    const seen = new Map<string, string>()
    graph.nodes.forEach((node) => {
      if (!seen.has(node.type)) seen.set(node.type, node.typeLabel || node.type)
    })
    return Array.from(seen.entries())
  }, [graph])

  const applyFocus = (nextFocus: string) => {
    const value = nextFocus.trim()
    if (!value) return
    setSuggestions([])
    setExpandType('')
    setFocus(value)
    setFocusInput(value)
    setParams({ focus: value, depth: String(depth) })
  }

  const jumpToNode = useCallback((node: GraphNode) => {
    setHistory((stack) => [...stack, { focus, depth }])
    setSuggestions([])
    setExpandType('')
    setFocus(node.id)
    setFocusInput(node.label)
    setParams({ focus: node.id, depth: String(depth) })
  }, [depth, focus, setParams])

  const goBack = () => {
    setHistory((stack) => {
      if (!stack.length) return stack
      const prev = stack[stack.length - 1]
      setFocus(prev.focus)
      setFocusInput(prev.focus)
      setDepth(prev.depth)
      setExpandType('')
      setParams({ focus: prev.focus, depth: String(prev.depth) })
      return stack.slice(0, -1)
    })
  }

  const toggleType = (type: string) => {
    setActiveTypes((current) => {
      const next = new Set(current)
      if (next.has(type)) next.delete(type)
      else next.add(type)
      return next
    })
  }

  const toggleFullscreen = () => {
    if (document.fullscreenElement) {
      document.exitFullscreen().catch(() => undefined)
    } else {
      document.documentElement.requestFullscreen().catch(() => undefined)
    }
  }

  const stats = graph?.stats
  const depthLabel = stats?.auto_depth || depth === 'auto'
    ? `自动（实际 ${stats?.depth ?? '…'} 跳）`
    : `${depth} 跳`

  return (
    <div className="graph-page">
      <a className="skip-link" href="#v5-graph-stage">
        跳到图谱
      </a>
      <header className="graph-topbar">
        <div className="graph-topbar-left">
          <button type="button" className="icon-button light" onClick={() => navigate('/chat')} aria-label="返回对话">
            <ArrowLeft size={18} />
          </button>
          <div className="graph-title">
            <span className="eyebrow">KNOWLEDGE GRAPH</span>
            <strong>关系图谱</strong>
          </div>
          <div className="graph-focus-search">
            <Search size={15} />
            <input
              value={focusInput}
              onChange={(event) => setFocusInput(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === 'Enter') applyFocus(focusInput)
              }}
              placeholder="搜索实体，回车聚焦…"
              aria-label="搜索图谱实体"
            />
            {suggestions.length > 0 && (
              <div className="graph-suggestions">
                {suggestions.map((item) => (
                  <button
                    type="button"
                    key={item.id}
                    onClick={() => {
                      applyFocus(item.id)
                      setFocusInput(item.label)
                    }}
                  >
                    <span>{item.label}</span>
                    <small>{item.typeLabel || item.type}</small>
                  </button>
                ))}
              </div>
            )}
          </div>
        </div>

        <div className="graph-topbar-right">
          <div className="segmented dark" aria-label="展开跳数">
            {(['auto', 1, 2, 3] as DepthSetting[]).map((value) => (
              <button
                type="button"
                key={String(value)}
                className={String(depth) === String(value) ? 'active' : ''}
                onClick={() => {
                  setDepth(value)
                  setExpandType('')
                  setParams({ focus, depth: String(value) })
                }}
              >
                {value === 'auto' ? '自动' : `${value} 跳`}
              </button>
            ))}
          </div>
          <div className="segmented dark" aria-label="图谱布局">
            {LAYOUTS.map((item) => (
              <button
                type="button"
                key={item.value}
                className={layout === item.value ? 'active' : ''}
                onClick={() => setLayout(item.value)}
              >
                {item.label}
              </button>
            ))}
          </div>
          <button type="button" className="icon-button light" onClick={toggleFullscreen} aria-label={fullscreen ? '退出浏览器全屏' : '浏览器全屏'}>
            {fullscreen ? <Shrink size={17} /> : <Expand size={17} />}
          </button>
        </div>
      </header>

      <div className="graph-body">
        <aside className="graph-sidebar">
          <div className="graph-side-section">
            <span className="eyebrow">当前视图</span>
            <h2>{graph?.center.label || focus}</h2>
            <p>
              {graph
                ? `${graph.stats?.nodes ?? graph.nodes.length} 个节点 · ${graph.stats?.edges ?? graph.edges.length} 条关系 · ${depthLabel}`
                : '加载中…'}
            </p>
            {history.length > 0 && (
              <button type="button" className="dark-ghost-button" onClick={goBack}>
                返回上一个视图
              </button>
            )}
          </div>

          <div className="graph-side-section">
            <div className="graph-side-title">
              <span>类型</span>
              <button type="button" className="text-action" onClick={() => graph && setActiveTypes(new Set(graph.nodes.map((node) => node.type)))}>
                全选
              </button>
            </div>
            <div className="type-list">
              {types.map(([type, label]) => (
                <label key={type} className="type-row">
                  <input
                    type="checkbox"
                    checked={activeTypes.has(type)}
                    onChange={() => toggleType(type)}
                  />
                  <span
                    className={`type-dot type-${type}`}
                    style={{ background: TYPE_COLOR[type] || TYPE_COLOR.default }}
                  />
                  <span>{label}</span>
                </label>
              ))}
            </div>
          </div>

          {expandType && (
            <div className="graph-side-section">
              <span className="eyebrow">已展开折叠类型</span>
              <p className="graph-hint">
                {expandType}
                <button
                  type="button"
                  className="text-action"
                  onClick={() => setExpandType('')}
                  style={{ marginLeft: 8 }}
                >
                  收起
                </button>
              </p>
            </div>
          )}

          <div className="graph-side-section">
            <span className="eyebrow">提示</span>
            <p className="graph-hint">
              点击节点以它为中心跳转；点击「+N」聚合节点展开该类；滚轮缩放、拖拽平移。
              自动模式会在邻居较少时展开到 3 跳。
            </p>
          </div>

          <div className="graph-side-actions">
            <button type="button" className="dark-ghost-button" onClick={() => navigate('/chat')}>
              <ArrowLeft size={15} />
              回到对话
            </button>
          </div>
        </aside>

        <section className="graph-stage" id="v5-graph-stage" tabIndex={-1} aria-label="关系图谱画布">
          {error && (
            <div className="graph-state">
              <strong>图谱加载失败</strong>
              <p>{error}</p>
              <button type="button" className="primary-ghost" onClick={() => setFocus(`${focus} `)}>
                重试
              </button>
            </div>
          )}
          {!error && loading && !filtered && (
            <div className="graph-state">
              <Network size={28} className="spin-slow" />
              <strong>正在加载关系网…</strong>
            </div>
          )}
          {!error && filtered && (
            <>
              {filtered.nodes.length === 0 ? (
                <div className="graph-state">
                  <strong>当前类型筛选下没有节点</strong>
                  <p>在左侧重新勾选类型。</p>
                </div>
              ) : (
                <GraphView
                  data={filtered}
                  height="100%"
                  layout={layout}
                  selectedId={selected?.id}
                  onSelect={setSelected}
                  onDrill={jumpToNode}
                  onExpand={(node) => setExpandType(node.type)}
                />
              )}
              {loading && (
                <div className="graph-canvas-loading" role="status">
                  <Network size={14} className="spin-slow" aria-hidden="true" />
                  正在加载关系网…
                </div>
              )}
              <div className="graph-toolbar-hint">
                <span>{filtered.nodes.length} 节点</span>
                <span>{filtered.edges.length} 关系</span>
                <span>{depthLabel}</span>
                <span>布局：{LAYOUTS.find((item) => item.value === layout)?.label || layout}</span>
                {stats?.folded ? <span>折叠 {stats.folded} 个</span> : null}
              </div>
            </>
          )}
        </section>

        <aside className="graph-detail">
          <span className="eyebrow">节点详情</span>
          {selected ? (
            <>
              <h2>{selected.label}</h2>
              <div className="detail-type">
                <span className={`type-dot type-${selected.type}`} />
                {selected.typeLabel || selected.type}
              </div>
              <dl className="detail-props">
                <div>
                  <dt>ID</dt>
                  <dd>{selected.id}</dd>
                </div>
                <div>
                  <dt>层级</dt>
                  <dd>{selected.depth === 0 ? '中心' : `${selected.depth} 跳`}</dd>
                </div>
                {Object.entries(selected.props || {}).map(([key, value]) => (
                  <div key={key}>
                    <dt>{key}</dt>
                    <dd>{value}</dd>
                  </div>
                ))}
              </dl>
              {selected.agg ? (
                <>
                  <p className="detail-note">
                    这是一组被折叠的{selected.typeLabel || selected.type}节点，共 {selected.count ?? selected.props?.count ?? '若干'} 个。
                  </p>
                  <button
                    type="button"
                    className="dark-ghost-button"
                    onClick={() => setExpandType(selected.type)}
                  >
                    展开这一组
                  </button>
                </>
              ) : selected.id !== graph?.center.id ? (
                <button
                  type="button"
                  className="dark-ghost-button"
                  onClick={() => jumpToNode(selected)}
                >
                  以它为中心跳转
                </button>
              ) : (
                <p className="detail-note">这是当前视图的中心实体。</p>
              )}
            </>
          ) : (
            <p className="detail-empty">点击图谱里的节点查看属性，并可直接以它为中心跳转。</p>
          )}
          <button type="button" className="dark-ghost-button detail-close" onClick={() => setSelected(null)}>
            <X size={14} />
            取消选中
          </button>
        </aside>
      </div>
    </div>
  )
}
