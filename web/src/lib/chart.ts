import type { ChartSpec, TableSpec } from '../api/types'

export interface ChartFilter {
  category: string
  seriesName?: string
  value?: number
}

export function supportsCategoryFilter(type: ChartSpec['type']): boolean {
  return !['scatter', 'radar', 'heatmap', 'gauge'].includes(type)
}

export function chartToTable(spec: ChartSpec): TableSpec {
  const columns = ['类别', ...spec.series.map((series) => series.name)]
  const rows = spec.categories.map((category, index) => [
    category,
    ...spec.series.map((series) => series.data[index]),
  ])
  return {
    title: spec.title,
    columns,
    rows,
    refs: spec.refs,
  }
}

export function filterRowsByCategory(
  rows: (string | number)[][],
  category: string,
): (string | number)[][] {
  const needle = category.toLowerCase()
  return rows.filter((row) =>
    row.some((cell) => String(cell).toLowerCase().includes(needle)),
  )
}

export function filterTableSpec(spec: TableSpec, filter: ChartFilter | null): TableSpec {
  if (!filter) return spec
  return { ...spec, rows: filterRowsByCategory(spec.rows, filter.category) }
}

export function filterChart(spec: ChartSpec, filter: ChartFilter | null): TableSpec {
  const table = chartToTable(spec)
  return filterTableSpec(table, filter)
}
