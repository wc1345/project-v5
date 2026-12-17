import { useEffect, useMemo, useState } from 'react'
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
import { GraphView } from '../components/GraphView'

type Layout = 'force' | 'circular'

export function GraphPage() {
  const navigate = useNavigate()
  const [params, setParams] = useSearchParams()
  const focusParam = params.get('focus') || '字节跳动'
  const depthParam = Math.max(1, Math.min(3, Number(params.get('depth') || 2)))

  const [focus, setFocus] = useState(focusParam)
  const [focusInput, setFocusInput] = useState(focusParam)
  const [depth, setDepth] = useState(depthParam)
  const [layout, setLayout] = useState<Layout>('force')
  const [graph, setGraph] = useState<GraphData | null>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState('')
  const [selected, setSelected] = useState<GraphNode | null>(null)
  const [activeTypes, setActiveTypes] = useState<Set<string>>(new Set())
  const [suggestions, setSuggestions] = useState<{ id: string; label: string; type: string; typeLabel?: string }[]>([])
  const [fullscreen, setFullscreen] = useState(false)

  useEffect(() => {
    setFocus(focusParam)
    setFocusInput(focusParam)
    setDepth(depthParam)
  }, [focusParam, depthParam])

  useEffect(() => {
    let cancelled = false
    setLoading(true)
    setError('')
    fetchGraph(focus, depth)
      .then((data) => {
        if (cancelled) return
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
  }, [focus, depth])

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
    setParams({ focus: value, depth: String(depth) })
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
                      setFocusInput(item.label)
                      applyFocus(item.label)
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
          <div className="segmented dark">
            {[1, 2, 3].map((value) => (
              <button
                type="button"
                key={value}
                className={depth === value ? 'active' : ''}
                onClick={() => {
                  setDepth(value)
                  setParams({ focus, depth: String(value) })
                }}
              >
                {value} 跳
              </button>
            ))}
          </div>
          <div className="segmented dark">
            {(['force', 'circular'] as Layout[]).map((value) => (
              <button
                type="button"
                key={value}
                className={layout === value ? 'active' : ''}
                onClick={() => setLayout(value)}
              >
                {value === 'force' ? '力导向' : '环形'}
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
            <h2>{focus}</h2>
            <p>
              {graph ? `${graph.stats?.nodes ?? graph.nodes.length} 个节点 · ${graph.stats?.edges ?? graph.edges.length} 条关系` : '加载中…'}
            </p>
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
                  <span className={`type-dot type-${type}`} />
                  <span>{label}</span>
                </label>
              ))}
            </div>
          </div>

          <div className="graph-side-section">
            <span className="eyebrow">提示</span>
            <p className="graph-hint">
              点击节点查看明细；滚轮缩放、拖拽平移；双击节点可继续展开（后续接入）。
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
          {!error && loading && (
            <div className="graph-state">
              <Network size={28} className="spin-slow" />
              <strong>正在加载关系网…</strong>
            </div>
          )}
          {!error && !loading && filtered && (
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
                  dark
                  selectedId={selected?.id}
                  onSelect={setSelected}
                />
              )}
              <div className="graph-toolbar-hint">
                <span>{filtered.nodes.length} 节点</span>
                <span>{filtered.edges.length} 关系</span>
                <span>布局：{layout === 'force' ? '力导向' : '环形'}</span>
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
              {selected.id === graph?.center.id && (
                <p className="detail-note">这是当前视图的中心实体。</p>
              )}
            </>
          ) : (
            <p className="detail-empty">点击图谱里的节点查看属性。</p>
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
