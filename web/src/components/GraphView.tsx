import { useEffect, useRef } from 'react'
import { Minus, Plus, RotateCcw } from 'lucide-react'
import * as echarts from 'echarts'
import type { GraphData, GraphEdge, GraphNode } from '../api/types'

export type GraphLayout = 'radial' | 'force' | 'circular'

const DENSE_NODE_THRESHOLD = 40
const DENSE_EDGE_THRESHOLD = 40
const DRAG_THRESHOLD_PX = 6

function escapeHtml(value: unknown): string {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

export const TYPE_COLOR: Record<string, string> = {
  // 真实企业域（ontology/real_ontology.json 的 8 类节点，一类型一色）
  Department: '#2563eb',
  Employee: '#0f766e',
  Position: '#d97706',
  GovernanceRole: '#7c3aed',
  PolicyDocument: '#be123c',
  PolicyClause: '#0e7490',
  ApprovalScenario: '#65a30d',
  PolicyRule: '#a16207',
  // 模拟域
  customer: '#2f6fed',
  contract: '#8b5e3c',
  order: '#c2712d',
  invoice: '#9a6b9e',
  project: '#3f7d6c',
  task: '#6b7280',
  employee: '#0f6b61',
  department: '#4f6f9f',
  team: '#5f8f7a',
  product_line: '#b45309',
  gpu_cluster: '#7c5cbf',
  hardware_failure: '#b42318',
  metric: '#c2712d',
  doc: '#5c626b',
  default: '#7b818a',
}

/** 径向布局：中心 + 一跳圆环 + 二/三跳按父节点扇形展开（参考本体智能体 v2）。 */
function radialPositions(
  nodes: GraphNode[],
  edges: GraphEdge[],
  centerId: string,
): Record<string, [number, number]> {
  const pos: Record<string, [number, number]> = {}
  const byDepth: Record<number, GraphNode[]> = {}
  const center = nodes.find((node) => node.id === centerId) || nodes[0]
  if (!center) return pos
  for (const node of nodes) {
    if (node.id === center.id) continue
    const depth = node.depth || 1
    ;(byDepth[depth] = byDepth[depth] || []).push(node)
  }
  pos[center.id] = [0, 0]
  const radius: Record<number, number> = { 1: 190, 2: 330, 3: 455 }
  const d1 = byDepth[1] || []
  const n1 = Math.max(d1.length, 1)
  const angleOf: Record<string, number> = {}
  d1.forEach((node, index) => {
    const angle = -Math.PI / 2 + (index * 2 * Math.PI) / n1
    pos[node.id] = [radius[1] * Math.cos(angle), radius[1] * Math.sin(angle)]
    angleOf[node.id] = angle
  })
  const depthOf: Record<string, number> = { [center.id]: 0 }
  nodes.forEach((node) => {
    depthOf[node.id] = node.depth || 0
  })
  const parentOf: Record<string, string> = {}
  for (const edge of edges) {
    const ds = depthOf[edge.source] ?? 1
    const dt = depthOf[edge.target] ?? 1
    if (ds < dt) parentOf[edge.target] = edge.source
    else if (dt < ds) parentOf[edge.source] = edge.target
  }
  for (const depth of [2, 3]) {
    const groups: Record<string, GraphNode[]> = {}
    for (const node of byDepth[depth] || []) {
      let parent = parentOf[node.id]
      if (!parent || !(parent in pos)) parent = center.id
      ;(groups[parent] = groups[parent] || []).push(node)
    }
    Object.entries(groups).forEach(([parentId, kids]) => {
      const base = parentId === center.id
        ? 0
        : angleOf[parentId] ?? Math.atan2(pos[parentId][1], pos[parentId][0])
      const half = Math.min(Math.PI / 2, Math.max(0.3, (Math.PI / n1) * 0.85))
      const step = kids.length === 1 ? 0 : (2 * half) / (kids.length - 1)
      kids.forEach((node, index) => {
        const angle = base - half + step * index
        const rad = radius[depth] || 455
        pos[node.id] = [rad * Math.cos(angle), rad * Math.sin(angle)]
      })
    })
  }
  return pos
}

interface Props {
  data: GraphData
  height?: number | string
  compact?: boolean
  dark?: boolean
  selectedId?: string
  layout?: GraphLayout
  onSelect?: (node: GraphNode | null) => void
  onDrill?: (node: GraphNode) => void
  onExpand?: (node: GraphNode) => void
}

export function GraphView({
  data,
  height = 320,
  compact = false,
  dark = false,
  selectedId,
  layout = 'force',
  onSelect,
  onDrill,
  onExpand,
}: Props) {
  const ref = useRef<HTMLDivElement>(null)
  const chartRef = useRef<echarts.ECharts | null>(null)
  const selectionRef = useRef<{ apply: (id?: string) => void } | null>(null)
  const selectedIdRef = useRef(selectedId)
  selectedIdRef.current = selectedId
  const handlersRef = useRef({ onSelect, onDrill, onExpand, data })
  handlersRef.current = { onSelect, onDrill, onExpand, data }
  const dragRef = useRef({ tracking: false, moved: false, startX: 0, startY: 0 })

  useEffect(() => {
    if (!ref.current) return
    const container = ref.current
    const chart = echarts.init(container, undefined, {
      renderer: 'canvas',
      devicePixelRatio: Math.min(window.devicePixelRatio || 1, 2),
    })
    chartRef.current = chart
    let disposed = false
    const dense =
      data.nodes.length > DENSE_NODE_THRESHOLD || data.edges.length > DENSE_EDGE_THRESHOLD
    const types = Array.from(new Set(data.nodes.map((n) => n.type)))
    const textColor = dark ? '#e7efe9' : '#303640'
    const muted = dark ? 'rgba(231,239,233,.55)' : '#7b818a'
    const lineColor = dark ? 'rgba(173,203,190,.58)' : '#9c9586'
    const edgeText = dark ? 'rgba(231,239,233,.82)' : '#625d53'
    const positions = layout === 'radial' ? radialPositions(data.nodes, data.edges, data.center.id) : {}

    const nodeIndex = new Map(data.nodes.map((node, index) => [node.id, index]))
    const nodeMap = new Map(data.nodes.map((node) => [node.id, node]))
    const edgeMap = new Map(data.edges.map((edge) => [edge.id, edge]))
    let appliedSelected: string | undefined

    const applySelection = (id?: string) => {
      if (disposed || chart.isDisposed()) return
      if (appliedSelected && appliedSelected !== id) {
        const previous = nodeIndex.get(appliedSelected)
        if (previous != null) {
          chart.dispatchAction({ type: 'unselect', seriesIndex: 0, dataIndex: previous })
        }
      }
      appliedSelected = undefined
      if (!id) return
      const index = nodeIndex.get(id)
      if (index == null) return
      chart.dispatchAction({ type: 'select', seriesIndex: 0, dataIndex: index })
      appliedSelected = id
    }
    const controller = { apply: applySelection }
    selectionRef.current = controller

    const showLabelForNode = (node: GraphNode, isCenter: boolean) => {
      if (compact || dense) return isCenter || (node.depth || 1) <= 1
      return true
    }

    const seriesData = data.nodes.map((node) => {
      const isCenter = node.id === data.center.id
      const isAgg = Boolean(node.agg)
      const size = isCenter ? (compact ? 42 : 62) : isAgg ? 26 : Math.max(16, 34 - (node.depth || 1) * 4)
      const [x, y] = positions[node.id] || [0, 0]
      const angle = layout === 'radial' ? Math.atan2(y, x) : 0
      const base = {
        id: node.id,
        name: node.label,
        nodeId: node.id,
        type: node.type,
        depth: node.depth,
        props: node.props,
        agg: isAgg,
        count: node.count,
        symbol: isAgg ? 'roundRect' : 'circle',
        symbolSize: size,
        itemStyle: {
          color: isAgg ? (dark ? '#3b4744' : '#e8e6df') : (TYPE_COLOR[node.type] || TYPE_COLOR.default),
          borderColor: isCenter ? (dark ? '#f8f5ec' : '#15181d') : (dark ? '#0e1414' : '#fffdf8'),
          borderWidth: isCenter ? 4 : 2,
          borderType: isAgg ? 'dashed' : 'solid',
          shadowBlur: dense ? 0 : isCenter ? 18 : 6,
          shadowColor: dark ? 'rgba(0,0,0,.45)' : 'rgba(21,24,29,.14)',
        },
        label: {
          show: showLabelForNode(node, isCenter),
          color: isCenter ? '#fffdf8' : isAgg ? muted : textColor,
          fontSize: isCenter ? 12 : isAgg ? 9.5 : 10.5,
          fontWeight: isCenter ? 600 : 400,
          position: isCenter ? 'inside' : (layout === 'radial' && Math.cos(angle) < 0 ? 'left' : 'right'),
          formatter: () => (node.label.length > 12 ? node.label.slice(0, 12) + '…' : node.label),
        },
      }
      return layout === 'radial' ? { ...base, x, y } : base
    })

    const seriesLinks = data.edges.map((edge) => ({
      source: edge.source,
      target: edge.target,
      edgeId: edge.id,
      rel: edge.label,
      lineStyle: {
        color: lineColor,
        width: compact ? 1.8 : dense ? 1.6 : 2.4,
        opacity: dense ? 0.72 : 0.95,
        curveness: 0.06,
      },
    }))

    const edgeLabelFormatter = (params: unknown) => {
      const payload = params as { data?: { rel?: string } }
      return String(payload.data?.rel || '')
    }
    const edgeLabelStyle = {
      formatter: edgeLabelFormatter,
      color: edgeText,
      fontSize: 9.5,
      backgroundColor: dark ? 'rgba(14,20,20,.78)' : 'rgba(255,253,248,.94)',
      padding: [1, 4],
      borderRadius: 3,
    }

    const option = {
      animation: !dense,
      animationDuration: dense ? 0 : 600,
      animationDurationUpdate: dense ? 0 : 250,
      backgroundColor: 'transparent',
      tooltip: {
        trigger: 'item',
        backgroundColor: dark ? '#17211f' : '#fffdf8',
        borderColor: dark ? 'rgba(231,239,233,.18)' : '#e4e0d6',
        textStyle: { color: textColor, fontSize: 12 },
        extraCssText: 'box-shadow:0 8px 24px rgba(0,0,0,.16);border-radius:8px;',
        formatter: (params: unknown) => {
          const p = params as { dataType?: string; data?: Record<string, unknown> }
          if (p.dataType === 'edge') {
            const edgeId = String(p.data?.edgeId || '')
            const edge = edgeMap.get(edgeId)
            const sourceNode = edge ? nodeMap.get(edge.source) : undefined
            const targetNode = edge ? nodeMap.get(edge.target) : undefined
            const rel = edge?.label || String(p.data?.rel || '关系')
            const path = sourceNode && targetNode
              ? `<div style="margin-top:4px;color:${muted}">${escapeHtml(sourceNode.label)} → ${escapeHtml(targetNode.label)}</div>`
              : ''
            return `<b>${escapeHtml(rel)}</b>${path}`
          }
          const raw = p.data as Record<string, unknown> | undefined
          const nodeId = String(raw?.nodeId || raw?.id || '')
          const fullNode = nodeMap.get(nodeId)
          const props = (fullNode?.props || {}) as Record<string, string>
          const lines = Object.entries(props)
            .slice(0, 8)
            .map(([k, v]) => `${escapeHtml(k)}：${escapeHtml(v)}`)
          const hint = fullNode?.agg
            ? '<br/><span style="opacity:.65">点击展开这一组</span>'
            : nodeId !== data.center.id
              ? '<br/><span style="opacity:.65">点击以它为中心跳转</span>'
              : ''
          return `<div style="font-weight:600;margin-bottom:4px">${escapeHtml(fullNode?.label || raw?.name || '')}</div>` +
            `<div style="color:${muted}">${escapeHtml(fullNode?.typeLabel || fullNode?.type || '')}</div>` +
            (lines.length ? `<div style="margin-top:4px">${lines.join('<br/>')}</div>` : '') +
            hint
        },
      },
      series: [
        {
          type: 'graph',
          layout: layout === 'radial' ? 'none' : layout,
          roam: true,
          selectedMode: 'single',
          draggable: false,
          nodeScaleRatio: 1,
          scaleLimit: { min: 0.35, max: 3 },
          data: seriesData,
          links: seriesLinks,
          categories: types.map((type) => ({
            name: type,
            itemStyle: { color: TYPE_COLOR[type] || TYPE_COLOR.default },
          })),
          force: layout === 'force' ? {
            repulsion: compact ? 100 : dense ? 180 : 260,
            gravity: 0.06,
            edgeLength: compact ? [40, 90] : [70, 150],
            layoutAnimation: !dense,
          } : undefined,
          edgeSymbol: ['none', 'arrow'],
          edgeSymbolSize: 6,
          edgeLabel: {
            ...edgeLabelStyle,
            show: !compact && !dense && data.edges.length > 0,
          },
          select: {
            itemStyle: { borderColor: '#f0b35a', borderWidth: 3 },
            label: { fontWeight: 600 },
          },
          emphasis: {
            focus: 'adjacency',
            itemStyle: { borderColor: '#f0b35a', borderWidth: 3 },
            label: { show: true },
            edgeLabel: {
              ...edgeLabelStyle,
              show: dense,
            },
            lineStyle: { width: 2.2, color: '#2f6fed' },
          },
          blur: dense
            ? undefined
            : {
                itemStyle: { opacity: 0.2 },
                label: { opacity: 0.2 },
                lineStyle: { opacity: 0.05 },
              },
        },
      ],
    }

    chart.setOption(option as echarts.EChartsOption, true)
    applySelection(selectedIdRef.current)

    const drag = dragRef.current
    const onPointerDown = (event: PointerEvent) => {
      if (event.pointerType === 'mouse' && event.button !== 0) return
      drag.tracking = true
      drag.moved = false
      drag.startX = event.clientX
      drag.startY = event.clientY
    }
    const onPointerMove = (event: PointerEvent) => {
      if (!drag.tracking) return
      if (Math.hypot(event.clientX - drag.startX, event.clientY - drag.startY) > DRAG_THRESHOLD_PX) {
        drag.moved = true
      }
    }
    const onPointerUp = () => {
      drag.tracking = false
    }
    container.addEventListener('pointerdown', onPointerDown, true)
    window.addEventListener('pointermove', onPointerMove, true)
    window.addEventListener('pointerup', onPointerUp, true)
    window.addEventListener('pointercancel', onPointerUp, true)

    chart.on('click', (params: unknown) => {
      if (dragRef.current.moved) return
      const p = params as { dataType?: string; data?: GraphNode & { agg?: boolean } }
      if (p.dataType !== 'node' || !p.data) return
      const { onSelect: select, onDrill: drill, onExpand: expand, data: latest } = handlersRef.current
      const node = latest.nodes.find((item) => item.id === p.data?.id) || p.data
      select?.(node)
      if (node.agg) {
        expand?.(node)
      } else if (node.id !== latest.center.id) {
        drill?.(node)
      }
    })

    const observer = new ResizeObserver(() => {
      if (!disposed && !chart.isDisposed()) chart.resize()
    })
    observer.observe(container)
    return () => {
      disposed = true
      observer.disconnect()
      container.removeEventListener('pointerdown', onPointerDown, true)
      window.removeEventListener('pointermove', onPointerMove, true)
      window.removeEventListener('pointerup', onPointerUp, true)
      window.removeEventListener('pointercancel', onPointerUp, true)
      chart.off('click')
      chart.dispose()
      if (chartRef.current === chart) chartRef.current = null
      if (selectionRef.current === controller) selectionRef.current = null
    }
  }, [data, compact, dark, layout])

  useEffect(() => {
    const chart = chartRef.current
    if (!chart || chart.isDisposed()) return
    selectionRef.current?.apply(selectedId)
  }, [selectedId])

  const zoomBy = (factor: number) => {
    const chart = chartRef.current
    if (!chart || chart.isDisposed()) return
    chart.dispatchAction({
      type: 'graphRoam',
      seriesIndex: 0,
      zoom: factor,
      originX: chart.getWidth() / 2,
      originY: chart.getHeight() / 2,
    })
  }

  const resetView = () => {
    const chart = chartRef.current
    if (!chart || chart.isDisposed()) return
    chart.dispatchAction({ type: 'restore' })
    window.requestAnimationFrame(() => {
      selectionRef.current?.apply(selectedIdRef.current)
    })
  }

  return (
    <div className="graph-canvas-shell" style={{ height }}>
      <div
        ref={ref}
        className="graph-canvas"
        role="img"
        aria-label={`关系图：${data.center.label}，${data.nodes.length} 个节点，${data.edges.length} 条关系`}
      />
      <div className="graph-zoom-controls" role="group" aria-label="图谱视图控制">
        <button
          type="button"
          className="graph-zoom-button"
          aria-label="放大图谱"
          title="放大"
          onClick={() => zoomBy(1.25)}
        >
          <Plus size={15} aria-hidden="true" />
        </button>
        <button
          type="button"
          className="graph-zoom-button"
          aria-label="缩小图谱"
          title="缩小"
          onClick={() => zoomBy(0.8)}
        >
          <Minus size={15} aria-hidden="true" />
        </button>
        <button
          type="button"
          className="graph-zoom-button"
          aria-label="重置视图"
          title="重置视图"
          onClick={resetView}
        >
          <RotateCcw size={14} aria-hidden="true" />
        </button>
      </div>
    </div>
  )
}
