import { useEffect, useRef } from 'react'
import * as echarts from 'echarts'
import type { ChartSpec } from '../api/types'
import type { ChartFilter } from '../lib/chart'

interface Props {
  spec: ChartSpec
  height?: number | string
  filter?: ChartFilter | null
  onSelect?: (filter: ChartFilter | null) => void
}

const PALETTE = ['#0f6b61', '#c2712d', '#4f6f9f', '#8a5a9e', '#7c8b3d', '#b05a6a']

function fmtNumber(value: number): string {
  if (Math.abs(value) >= 10000) return (value / 10000).toFixed(1) + '万'
  return Number.isInteger(value) ? value.toLocaleString('zh-CN') : value.toFixed(1)
}

export function ChartView({ spec, height = 220, filter = null, onSelect }: Props) {
  const ref = useRef<HTMLDivElement>(null)
  const onSelectRef = useRef(onSelect)

  useEffect(() => {
    onSelectRef.current = onSelect
  }, [onSelect])

  useEffect(() => {
    if (!ref.current) return
    const chart = echarts.init(ref.current, undefined, { renderer: 'canvas' })
    let disposed = false
    const unit = spec.unit || ''
    const categories = spec.categories
    const horizontal = !!spec.horizontal
    const selected = filter?.category

    const series = spec.series.map((item, index) => ({
      name: item.name,
      type: spec.type,
      data:
        spec.type === 'bar'
          ? item.data.map((value, pointIndex) => ({
              value,
              itemStyle: {
                opacity: selected && categories[pointIndex] !== selected ? 0.28 : 1,
              },
            }))
          : item.data,
      smooth: spec.type === 'line',
      symbolSize: spec.type === 'line' ? 6 : undefined,
      barMaxWidth: 34,
      itemStyle: {
        color: PALETTE[index % PALETTE.length],
        borderRadius: spec.type === 'bar' ? (horizontal ? [0, 5, 5, 0] : [5, 5, 0, 0]) : 0,
      },
      lineStyle: spec.type === 'line' ? { width: 2.5, color: PALETTE[index % PALETTE.length] } : undefined,
      areaStyle:
        spec.type === 'line'
          ? {
              color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
                { offset: 0, color: 'rgba(15,107,97,.20)' },
                { offset: 1, color: 'rgba(15,107,97,.01)' },
              ]),
            }
          : undefined,
      label:
        spec.type === 'bar'
          ? {
              show: categories.length <= 10,
              position: horizontal ? 'right' : 'top',
              color: '#5c626b',
              fontSize: 10,
              formatter: (p: { value: number }) => fmtNumber(p.value),
            }
          : undefined,
    }))

    const option = {
      animationDuration: 480,
      grid: {
        left: horizontal ? 92 : 46,
        right: horizontal ? 38 : 18,
        top: spec.series.length > 1 ? 38 : 20,
        bottom: horizontal ? 18 : 46,
        containLabel: false,
      },
      tooltip: {
        trigger: 'axis',
        axisPointer: { type: 'shadow' },
        backgroundColor: '#fffdf8',
        borderColor: '#e4e0d6',
        textStyle: { color: '#15181d', fontSize: 12 },
        formatter: (params: unknown) => {
          const items = Array.isArray(params) ? params : [params]
          const first = items[0] as { name?: string; axisValue?: string }
          const title = first?.name ?? first?.axisValue ?? ''
          const rows = items
            .map((p) => {
              const item = p as { marker?: string; seriesName?: string; value?: number | { value?: number } }
              const raw = item.value
              const value = typeof raw === 'object' && raw ? Number(raw.value) : Number(raw)
              return `${item.marker || ''}${item.seriesName || ''}：<b>${fmtNumber(value || 0)}</b> ${unit}`
            })
            .join('<br/>')
          return `<div style="font-weight:600;margin-bottom:4px">${title}</div>${rows}`
        },
      },
      legend:
        spec.series.length > 1
          ? { top: 6, right: 8, icon: 'roundRect', itemWidth: 9, itemHeight: 9, textStyle: { color: '#5c626b', fontSize: 11 } }
          : undefined,
      xAxis: horizontal
        ? {
            type: 'value',
            axisLabel: { color: '#7b818a', fontSize: 10, formatter: (v: number) => fmtNumber(v) },
            splitLine: { lineStyle: { color: '#f0ede6' } },
            axisLine: { show: false },
          }
        : {
            type: 'category',
            data: categories,
            axisLabel: {
              color: '#5c626b',
              fontSize: 11,
              interval: 0,
              rotate: categories.length > 6 ? 26 : 0,
              width: 86,
              overflow: 'truncate',
            },
            axisTick: { show: false },
            axisLine: { lineStyle: { color: '#e4e0d6' } },
          },
      yAxis: horizontal
        ? {
            type: 'category',
            data: categories,
            axisLabel: { color: '#5c626b', fontSize: 11, width: 92, overflow: 'truncate' },
            axisTick: { show: false },
            axisLine: { show: false },
          }
        : {
            type: 'value',
            axisLabel: { color: '#7b818a', fontSize: 10, formatter: (v: number) => fmtNumber(v) },
            splitLine: { lineStyle: { color: '#f0ede6' } },
            axisLine: { show: false },
          },
      series,
    }

    chart.setOption(option as echarts.EChartsOption)
    const handleClick = (params: unknown) => {
      if (!onSelectRef.current) return
      const p = params as {
        componentType?: string
        name?: string
        seriesName?: string
        value?: number | { value?: number }
      }
      if (p.componentType !== 'series' || !p.name) return
      const raw = p.value
      const value = typeof raw === 'object' && raw ? Number(raw.value) : Number(raw)
      onSelectRef.current({
        category: String(p.name),
        seriesName: p.seriesName,
        value: Number.isFinite(value) ? value : undefined,
      })
    }
    chart.on('click', handleClick)

    const observer = new ResizeObserver(() => {
      if (!disposed && !chart.isDisposed()) chart.resize()
    })
    observer.observe(ref.current)
    return () => {
      disposed = true
      observer.disconnect()
      chart.off('click', handleClick)
      chart.dispose()
    }
  }, [spec, filter])

  const ariaLabel =
    `${spec.title || '图表'}${spec.unit ? `，单位${spec.unit}` : ''}；` +
    `${spec.categories.length} 个类别：${spec.categories.slice(0, 8).join('、')}` +
    `${spec.categories.length > 8 ? '等' : ''}`

  return (
    <div className="chart-shell">
      <div
        ref={ref}
        className="chart-canvas"
        style={{ height }}
        role="img"
        aria-label={ariaLabel}
      />
      {onSelect && (
        <div className="chart-categories" role="group" aria-label={`${spec.title || '图表'}分类筛选`}>
          {spec.categories.map((category, index) => {
            const value = spec.series[0]?.data[index]
            const active = filter?.category === category
            return (
              <button
                type="button"
                key={category}
                className={`chart-category ${active ? 'active' : ''}`}
                aria-pressed={active}
                onClick={() =>
                  onSelect(
                    active
                      ? null
                      : {
                          category,
                          seriesName: spec.series[0]?.name,
                          value,
                        },
                  )
                }
              >
                {category}
                {value != null && <small>{fmtNumber(value)}</small>}
              </button>
            )
          })}
        </div>
      )}
      <table className="sr-only">
        <caption>{spec.title || '图表数据'}</caption>
        <thead>
          <tr>
            <th scope="col">类别</th>
            {spec.series.map((item) => (
              <th scope="col" key={item.name}>
                {item.name}
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {spec.categories.map((category, rowIndex) => (
            <tr key={category}>
              <th scope="row">{category}</th>
              {spec.series.map((item) => (
                <td key={item.name}>
                  {item.data[rowIndex]} {spec.unit}
                </td>
              ))}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}
