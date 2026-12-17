import { useEffect, useRef } from 'react'
import * as echarts from 'echarts'
import type { GraphData, GraphNode } from '../api/types'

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

interface Props {
  data: GraphData
  height?: number | string
  compact?: boolean
  dark?: boolean
  selectedId?: string
  layout?: 'force' | 'circular'
  onSelect?: (node: GraphNode | null) => void
}

export function GraphView({
  data,
  height = 320,
  compact = false,
  dark = false,
  selectedId,
  layout = 'force',
  onSelect,
}: Props) {
  const ref = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!ref.current) return
    const chart = echarts.init(ref.current, undefined, { renderer: 'canvas' })
    let disposed = false
    const types = Array.from(new Set(data.nodes.map((n) => n.type)))
    const textColor = dark ? '#e7efe9' : '#303640'
    const muted = dark ? 'rgba(231,239,233,.55)' : '#7b818a'
    const lineColor = dark ? 'rgba(173,203,190,.34)' : '#d9d4c8'

    const seriesData = data.nodes.map((node) => {
      const isCenter = node.id === data.center.id
      const isSelected = node.id === selectedId
      const size = isCenter ? (compact ? 42 : 62) : Math.max(16, 34 - (node.depth || 1) * 4)
      return {
        id: node.id,
        name: node.label,
        nodeId: node.id,
        type: node.type,
        depth: node.depth,
        props: node.props,
        symbolSize: size,
        itemStyle: {
          color: TYPE_COLOR[node.type] || TYPE_COLOR.default,
          borderColor: isSelected ? '#f0b35a' : isCenter ? (dark ? '#f8f5ec' : '#15181d') : (dark ? '#0e1414' : '#fffdf8'),
          borderWidth: isCenter ? 4 : isSelected ? 3 : 2,
          shadowBlur: isCenter ? 18 : 6,
          shadowColor: dark ? 'rgba(0,0,0,.45)' : 'rgba(21,24,29,.14)',
        },
        label: {
          show: compact ? isCenter || (node.depth || 1) <= 1 : true,
          color: isCenter ? '#fffdf8' : textColor,
          fontSize: isCenter ? 12 : 10.5,
          fontWeight: isCenter ? 600 : 400,
          position: isCenter ? 'inside' : 'right',
          formatter: () => (node.label.length > 12 ? node.label.slice(0, 12) + '…' : node.label),
        },
      }
    })

    const seriesLinks = data.edges.map((edge) => ({
      source: edge.source,
      target: edge.target,
      lineStyle: {
        color: lineColor,
        width: 1.1,
        curveness: 0.06,
      },
      label: {
        show: !compact && data.edges.length <= 8,
        formatter: edge.label,
        color: muted,
        fontSize: 9,
        backgroundColor: dark ? 'rgba(14,20,20,.72)' : 'rgba(255,253,248,.92)',
        padding: [1, 4],
        borderRadius: 3,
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
            return `<b>${String(p.data?.label || '关系')}</b>`
          }
          const node = p.data as (GraphNode & { type?: string }) | undefined
          const props = (node?.props || {}) as Record<string, string>
          const lines = Object.entries(props)
            .slice(0, 4)
            .map(([k, v]) => `${k}：${v}`)
          return `<div style="font-weight:600;margin-bottom:4px">${String(node?.label || '')}</div>` +
            `<div style="color:${muted}">${node?.type || ''}</div>` +
            (lines.length ? `<div style="margin-top:4px">${lines.join('<br/>')}</div>` : '')
        },
      },
      series: [
        {
          type: 'graph',
          layout,
          roam: true,
          draggable: true,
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
          edgeSymbolSize: 4,
          labelLayout: { hideOverlap: true },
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
      const p = params as { dataType?: string; data?: GraphNode }
      if (p.dataType === 'node' && p.data) {
        onSelect?.(data.nodes.find((n) => n.id === p.data?.id) || null)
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
  }, [data, compact, dark, layout, onSelect, selectedId])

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
