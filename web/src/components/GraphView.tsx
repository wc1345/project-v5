import { useEffect, useRef } from 'react'
import * as echarts from 'echarts'
import type { GraphData, GraphEdge, GraphNode } from '../api/types'

export type GraphLayout = 'radial' | 'force' | 'circular'

function escapeHtml(value: unknown): string {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

const TYPE_COLOR: Record<string, string> = {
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
  const handlersRef = useRef({ onSelect, onDrill, onExpand, data })
  handlersRef.current = { onSelect, onDrill, onExpand, data }

  useEffect(() => {
    if (!ref.current) return
    const chart = echarts.init(ref.current, undefined, { renderer: 'canvas' })
    let disposed = false
    const types = Array.from(new Set(data.nodes.map((n) => n.type)))
    const textColor = dark ? '#e7efe9' : '#303640'
    const muted = dark ? 'rgba(231,239,233,.55)' : '#7b818a'
    const lineColor = dark ? 'rgba(173,203,190,.58)' : '#9c9586'
    const edgeText = dark ? 'rgba(231,239,233,.82)' : '#625d53'
    const positions = layout === 'radial' ? radialPositions(data.nodes, data.edges, data.center.id) : {}

    const seriesData = data.nodes.map((node) => {
      const isCenter = node.id === data.center.id
      const isSelected = node.id === selectedId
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
          borderColor: isSelected ? '#f0b35a' : isCenter ? (dark ? '#f8f5ec' : '#15181d') : (dark ? '#0e1414' : '#fffdf8'),
          borderWidth: isCenter ? 4 : isSelected ? 3 : 2,
          borderType: isAgg ? 'dashed' : 'solid',
          shadowBlur: isCenter ? 18 : 6,
          shadowColor: dark ? 'rgba(0,0,0,.45)' : 'rgba(21,24,29,.14)',
        },
        label: {
          show: compact ? isCenter || (node.depth || 1) <= 1 : true,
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
        width: compact ? 1.8 : 2.4,
        opacity: 0.95,
        curveness: 0.06,
      },
    }))

    const option = {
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
            const edge = data.edges.find((item) => item.id === edgeId)
            const sourceNode = data.nodes.find((item) => item.id === edge?.source)
            const targetNode = data.nodes.find((item) => item.id === edge?.target)
            const rel = edge?.label || String(p.data?.rel || '关系')
            const path = sourceNode && targetNode
              ? `<div style="margin-top:4px;color:${muted}">${escapeHtml(sourceNode.label)} → ${escapeHtml(targetNode.label)}</div>`
              : ''
            return `<b>${escapeHtml(rel)}</b>${path}`
          }
          const raw = p.data as Record<string, unknown> | undefined
          const nodeId = String(raw?.nodeId || raw?.id || '')
          const fullNode = data.nodes.find((item) => item.id === nodeId)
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
          draggable: true,
          nodeScaleRatio: 1,
          scaleLimit: { min: 0.35, max: 3 },
          data: seriesData,
          links: seriesLinks,
          categories: types.map((type) => ({
            name: type,
            itemStyle: { color: TYPE_COLOR[type] || TYPE_COLOR.default },
          })),
          force: layout === 'force' ? {
            repulsion: compact ? 100 : 260,
            gravity: 0.06,
            edgeLength: compact ? [40, 90] : [70, 150],
            layoutAnimation: true,
          } : undefined,
          edgeSymbol: ['none', 'arrow'],
          edgeSymbolSize: 6,
          edgeLabel: {
            show: !compact && data.edges.length > 0,
            formatter: (params: unknown) => {
              const payload = params as { data?: { rel?: string } }
              return String(payload.data?.rel || '')
            },
            color: edgeText,
            fontSize: 9.5,
            backgroundColor: dark ? 'rgba(14,20,20,.78)' : 'rgba(255,253,248,.94)',
            padding: [1, 4],
            borderRadius: 3,
          },
          emphasis: {
            focus: 'adjacency',
            lineStyle: { width: 2.2, color: '#2f6fed' },
          },
          blur: {
            itemStyle: { opacity: 0.2 },
            label: { opacity: 0.2 },
            lineStyle: { opacity: 0.05 },
          },
        },
      ],
    }

    chart.setOption(option as echarts.EChartsOption, true)
    chart.on('click', (params: unknown) => {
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
    observer.observe(ref.current)
    return () => {
      disposed = true
      observer.disconnect()
      chart.off('click')
      chart.dispose()
    }
  }, [data, compact, dark, layout, selectedId])

  return (
    <div
      ref={ref}
      className="graph-canvas"
      style={{ height }}
      role="img"
      aria-label={`关系图：${data.center.label}，${data.nodes.length} 个节点，${data.edges.length} 条关系`}
    />
  )
}
