import { useEffect, useRef, useState } from 'react'
import { Repeat2 } from 'lucide-react'
import * as echarts from 'echarts'
import type { ChartSpec } from '../api/types'
import type { ChartFilter } from '../lib/chart'
import { supportsCategoryFilter } from '../lib/chart'

interface Props {
  spec: ChartSpec
  height?: number | string
  filter?: ChartFilter | null
  onSelect?: (filter: ChartFilter | null) => void
}

const PALETTE = ['#0f6b61', '#c2712d', '#4f6f9f', '#8a5a9e', '#7c8b3d', '#b05a6a', '#4b8f8a', '#9a7b4f']

function fmtNumber(value: number): string {
  if (!Number.isFinite(value)) return '—'
  if (Math.abs(value) >= 10000) return (value / 10000).toFixed(1) + '万'
  return Number.isInteger(value) ? value.toLocaleString('zh-CN') : value.toFixed(1)
}

export function ChartView({ spec, height = 220, filter = null, onSelect }: Props) {
  const ref = useRef<HTMLDivElement>(null)
  const onSelectRef = useRef(onSelect)
  const [styleIndex, setStyleIndex] = useState<number | null>(null)
  const styleOptions = spec.chartOptions || []
  const specKey = `${spec.title || ''}|${spec.type}|${spec.categories.join('|')}|${spec.series
    .map((item) => `${item.name}:${item.data.join(',')}`)
    .join(';')}`
  useEffect(() => {
    setStyleIndex(null)
  }, [specKey])
  const pickedStyle =
    styleIndex != null && styleOptions.length
      ? styleOptions[styleIndex % styleOptions.length]
      : undefined
  const activeType = pickedStyle?.type || spec.type
  const styleLabel =
    pickedStyle?.label || styleOptions.find((option) => option.type === activeType)?.label || activeType
  const cycleStyle = () => {
    if (styleOptions.length <= 1) return
    const current = Math.max(
      0,
      styleOptions.findIndex((option) => option.type === activeType),
    )
    setStyleIndex((current + 1) % styleOptions.length)
  }

  useEffect(() => {
    onSelectRef.current = onSelect
  }, [onSelect])

  useEffect(() => {
    if (!ref.current) return
    const chart = echarts.init(ref.current, undefined, { renderer: 'canvas' })
    let disposed = false
    const unit = spec.unit || ''
    const categories = spec.categories || []
    const selected = filter?.category
    const chartType = activeType

    const pieItems = () => {
      if (spec.items?.length) return spec.items
      const first = spec.series[0]?.data || []
      return categories.map((name, index) => ({ name, value: first[index] ?? 0 }))
    }

    const itemTooltip = {
      trigger: 'item',
      backgroundColor: '#fffdf8',
      borderColor: '#e4e0d6',
      textStyle: { color: '#15181d', fontSize: 12 },
      formatter: (params: unknown) => {
        const item = params as {
          name?: string
          seriesName?: string
          value?: number | number[] | { value?: number }
          marker?: string
        }
        const raw = item.value
        let value: number[] | number | undefined
        if (Array.isArray(raw)) value = raw
        else if (typeof raw === 'object' && raw) value = raw.value
        else value = raw as number | undefined
        const display = Array.isArray(value)
          ? value.map((v) => fmtNumber(Number(v))).join(' / ')
          : fmtNumber(Number(value ?? 0))
        const name = item.name || ''
        const series = item.seriesName && item.seriesName !== name ? `${item.seriesName} · ` : ''
        return `${item.marker || ''}${series}${name ? `<b>${name}</b>：` : ''}<b>${display}</b> ${unit}`
      },
    }

    const axisTooltip = {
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
    }

    let option: Record<string, unknown>
    if (chartType === 'donut' || chartType === 'pie') {
      const data = pieItems().map((entry, index) => ({
        ...entry,
        itemStyle: {
          color: PALETTE[index % PALETTE.length],
          opacity: selected && entry.name !== selected ? 0.28 : 1,
          borderRadius: chartType === 'donut' ? 4 : 0,
          borderColor: '#fffdf8',
          borderWidth: 2,
        },
      }))
      option = {
        animationDuration: 480,
        tooltip: itemTooltip,
        legend: { bottom: 0, icon: 'circle', itemWidth: 9, itemHeight: 9, textStyle: { color: '#5c626b', fontSize: 11 } },
        series: [
          {
            name: spec.series[0]?.name || spec.title || '占比',
            type: 'pie',
            radius: chartType === 'donut' ? ['50%', '74%'] : ['0%', '70%'],
            center: ['50%', '46%'],
            avoidLabelOverlap: true,
            itemStyle: { borderRadius: chartType === 'donut' ? 4 : 0, borderColor: '#fffdf8', borderWidth: 2 },
            label: { color: '#5c626b', fontSize: 11, formatter: '{b}\n{d}%' },
            labelLine: { length: 8, length2: 6 },
            data,
          },
        ],
      }
    } else if (chartType === 'funnel') {
      const items = pieItems()
        .map((entry, index) => ({
          ...entry,
          itemStyle: {
            color: PALETTE[index % PALETTE.length],
            opacity: selected && entry.name !== selected ? 0.28 : 1,
          },
        }))
      option = {
        animationDuration: 480,
        tooltip: itemTooltip,
        legend: { bottom: 0, icon: 'circle', itemWidth: 9, itemHeight: 9, textStyle: { color: '#5c626b', fontSize: 11 } },
        series: [
          {
            name: spec.series[0]?.name || spec.title || '漏斗',
            type: 'funnel',
            left: '10%',
            right: '10%',
            top: 10,
            bottom: 34,
            minSize: '20%',
            sort: 'descending',
            gap: 2,
            label: { show: true, position: 'inside', color: '#fff', fontSize: 11 },
            data: items,
          },
        ],
      }
    } else if (chartType === 'gauge') {
      const value = spec.gauge?.value ?? spec.series[0]?.data?.[0] ?? 0
      const max = spec.gauge?.max ?? Math.max(value, 1) * 1.25
      const min = spec.gauge?.min ?? 0
      option = {
        animationDuration: 480,
        tooltip: itemTooltip,
        series: [
          {
            type: 'gauge',
            min,
            max,
            startAngle: 210,
            endAngle: -30,
            radius: '78%',
            progress: { show: true, width: 14, itemStyle: { color: PALETTE[0] } },
            axisLine: { lineStyle: { width: 14, color: [[1, '#eee9df']] } },
            axisTick: { show: false },
            splitLine: { show: false },
            axisLabel: { color: '#8b9098', fontSize: 10, distance: 14 },
            pointer: { show: false },
            anchor: { show: false },
            title: { show: !!spec.gauge?.name, offsetCenter: [0, '28%'], color: '#6c727c', fontSize: 11 },
            detail: {
              valueAnimation: true,
              offsetCenter: [0, '2%'],
              formatter: (v: number) => `${fmtNumber(v)}${unit}`,
              color: '#15181d',
              fontSize: 22,
              fontWeight: 600,
            },
            data: [{ value, name: spec.gauge?.name || spec.series[0]?.name || spec.title || '' }],
          },
        ],
      }
    } else if (chartType === 'scatter') {
      const points = spec.points?.length
        ? spec.points
        : categories.map((name, index) => ({
            name,
            x: index + 1,
            y: spec.series[0]?.data[index] ?? 0,
          }))
      option = {
        animationDuration: 480,
        grid: { left: 48, right: 20, top: 24, bottom: 42, containLabel: false },
        tooltip: itemTooltip,
        xAxis: {
          type: 'value',
          axisLabel: { color: '#7b818a', fontSize: 10, formatter: (v: number) => fmtNumber(v) },
          splitLine: { lineStyle: { color: '#f0ede6' } },
          axisLine: { lineStyle: { color: '#e4e0d6' } },
        },
        yAxis: {
          type: 'value',
          name: spec.series[0]?.name || '',
          nameTextStyle: { color: '#8b9098', fontSize: 10 },
          axisLabel: { color: '#7b818a', fontSize: 10, formatter: (v: number) => fmtNumber(v) },
          splitLine: { lineStyle: { color: '#f0ede6' } },
          axisLine: { show: false },
        },
        series: [
          {
            name: spec.series[0]?.name || '散点',
            type: 'scatter',
            symbolSize: 10,
            data: points.map((point) => ({ name: point.name, value: [point.x, point.y] })),
            itemStyle: { color: PALETTE[0], opacity: 0.78 },
          },
        ],
      }
    } else if (chartType === 'radar') {
      const max = Math.max(
        1,
        ...spec.series.flatMap((series) => series.data.map((value) => Math.abs(Number(value) || 0))),
      )
      option = {
        animationDuration: 480,
        tooltip: itemTooltip,
        legend: { bottom: 0, icon: 'roundRect', itemWidth: 9, itemHeight: 9, textStyle: { color: '#5c626b', fontSize: 11 } },
        radar: {
          indicator: categories.map((name) => ({ name, max: max * 1.12 })),
          radius: '62%',
          center: ['50%', '47%'],
          splitLine: { lineStyle: { color: '#e8e4da' } },
          splitArea: { areaStyle: { color: ['#fffdf8', '#faf8f2'] } },
          axisLine: { lineStyle: { color: '#e4e0d6' } },
          axisName: { color: '#5c626b', fontSize: 11 },
        },
        series: [
          {
            type: 'radar',
            data: spec.series.map((series, index) => ({
              name: series.name,
              value: series.data,
              areaStyle: { opacity: 0.12, color: PALETTE[index % PALETTE.length] },
              lineStyle: { color: PALETTE[index % PALETTE.length], width: 2 },
              itemStyle: { color: PALETTE[index % PALETTE.length] },
            })),
          },
        ],
      }
    } else if (chartType === 'heatmap' && spec.heatmap) {
      const xData = spec.heatmap.x?.length ? spec.heatmap.x : categories
      const yData = spec.heatmap.y || []
      const data = spec.heatmap.data || []
      const values = data.map((item) => item[2])
      const min = values.length ? Math.min(...values) : 0
      const max = values.length ? Math.max(...values) : 1
      option = {
        animationDuration: 480,
        grid: { left: 72, right: 20, top: 20, bottom: 46, containLabel: false },
        tooltip: {
          ...itemTooltip,
          formatter: (params: unknown) => {
            const item = params as { value?: [number, number, number]; marker?: string }
            const value = item.value || [0, 0, 0]
            const x = xData[value[0]] ?? ''
            const y = yData[value[1]] ?? ''
            return `${item.marker || ''}<b>${x}</b> · ${y}：<b>${fmtNumber(value[2])}</b> ${unit}`
          },
        },
        xAxis: {
          type: 'category',
          data: xData,
          axisLabel: { color: '#5c626b', fontSize: 10, interval: 0, rotate: xData.length > 6 ? 24 : 0, overflow: 'truncate', width: 72 },
          splitArea: { show: true },
          axisTick: { show: false },
          axisLine: { lineStyle: { color: '#e4e0d6' } },
        },
        yAxis: {
          type: 'category',
          data: yData,
          axisLabel: { color: '#5c626b', fontSize: 10, width: 64, overflow: 'truncate' },
          splitArea: { show: true },
          axisTick: { show: false },
          axisLine: { show: false },
        },
        visualMap: {
          min,
          max: max === min ? min + 1 : max,
          calculable: false,
          orient: 'horizontal',
          left: 'center',
          bottom: 2,
          itemWidth: 10,
          itemHeight: 90,
          textStyle: { color: '#7b818a', fontSize: 10 },
          inRange: { color: ['#edf5f2', '#9bc9c0', '#0f6b61'] },
        },
        series: [
          {
            name: spec.series[0]?.name || spec.title || '热力',
            type: 'heatmap',
            data,
            label: { show: data.length <= 24, color: '#2b3138', fontSize: 9, formatter: (p: { value?: number[] }) => fmtNumber(Number((p.value || [])[2] || 0)) },
            emphasis: { itemStyle: { shadowBlur: 6, shadowColor: 'rgba(0,0,0,.16)' } },
          },
        ],
      }
    } else {
      const horizontal = !!spec.horizontal || chartType === 'horizontalBar'
      const isLine = chartType === 'line' || chartType === 'area'
      const stacked = chartType === 'stackedBar'
      const series = spec.series.map((item, index) => ({
        name: item.name,
        type: isLine ? 'line' : 'bar',
        stack: stacked ? 'total' : undefined,
        data: isLine
          ? item.data
          : item.data.map((value, pointIndex) => ({
              value,
              itemStyle: {
                opacity: selected && categories[pointIndex] !== selected ? 0.28 : 1,
              },
            })),
        smooth: isLine,
        symbolSize: isLine ? 6 : undefined,
        barMaxWidth: 34,
        itemStyle: {
          color: PALETTE[index % PALETTE.length],
          borderRadius: !isLine ? (horizontal ? [0, 5, 5, 0] : [5, 5, 0, 0]) : 0,
        },
        lineStyle: isLine ? { width: 2.5, color: PALETTE[index % PALETTE.length] } : undefined,
        areaStyle: chartType === 'area'
          ? {
              color: new echarts.graphic.LinearGradient(0, 0, 0, 1, [
                { offset: 0, color: 'rgba(15,107,97,.20)' },
                { offset: 1, color: 'rgba(15,107,97,.01)' },
              ]),
            }
          : undefined,
        label: !isLine
          ? {
              show: categories.length <= 10,
              position: horizontal ? 'right' : 'top',
              color: '#5c626b',
              fontSize: 10,
              formatter: (p: { value: number | { value?: number } }) => {
                const raw = p.value
                return fmtNumber(typeof raw === 'object' && raw ? Number(raw.value ?? 0) : Number(raw))
              },
            }
          : undefined,
      }))
      option = {
        animationDuration: 480,
        grid: {
          left: horizontal ? 92 : 46,
          right: horizontal ? 38 : 18,
          top: spec.series.length > 1 ? 38 : 20,
          bottom: horizontal ? 18 : 46,
          containLabel: false,
        },
        tooltip: axisTooltip,
        legend: spec.series.length > 1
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
              axisLabel: { color: '#5c626b', fontSize: 11, interval: 0, rotate: categories.length > 6 ? 26 : 0, width: 86, overflow: 'truncate' },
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
    }

    chart.setOption(option as echarts.EChartsOption)
    const handleClick = (params: unknown) => {
      if (!onSelectRef.current || !supportsCategoryFilter(chartType)) return
      const p = params as {
        componentType?: string
        name?: string
        seriesName?: string
        value?: number | number[] | { value?: number }
      }
      if (p.componentType !== 'series' || !p.name) return
      const raw = p.value
      const value = Array.isArray(raw)
        ? Number(raw[raw.length - 1])
        : typeof raw === 'object' && raw
          ? Number(raw.value)
          : Number(raw)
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
  }, [spec, filter, activeType])

  const ariaLabel =
    `${spec.title || '图表'}${spec.unit ? `，单位${spec.unit}` : ''}；` +
    `${spec.categories.length} 个类别：${spec.categories.slice(0, 8).join('、')}` +
    `${spec.categories.length > 8 ? '等' : ''}`
  const showFilter = Boolean(onSelect) && supportsCategoryFilter(activeType)

  return (
    <div className="chart-shell">
      <div
        ref={ref}
        className="chart-canvas"
        style={{ height }}
        role="img"
        aria-label={ariaLabel}
      />
      {showFilter && onSelect && (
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
      {styleOptions.length > 1 && (
        <div className="chart-style-row">
          <span>图表样式</span>
          <button
            type="button"
            className="chart-style-button"
            onClick={cycleStyle}
            title={`切换图表样式（当前：${styleLabel}）`}
            aria-label={`切换图表样式，当前${styleLabel}`}
          >
            <Repeat2 size={12} aria-hidden="true" />
            {styleLabel}
          </button>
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
