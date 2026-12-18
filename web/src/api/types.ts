export type Role = 'boss' | 'sales' | 'rd' | 'admin'

export interface User {
  username: string
  display: string
  role: Role
  roleLabel: string
  employeeId?: string
}

export interface HistoryTurn {
  question: string
  answer?: string
}

export interface Citation {
  id: string
  title: string
  source: string
  section?: string
  snippet?: string
  effectiveDate?: string
  rows?: number
  kind?: 'table' | 'document' | 'graph' | 'metric'
}

export interface Metric {
  label: string
  value: string
  unit?: string
  delta?: string
  trend?: 'up' | 'down' | 'flat'
  refs?: string[]
}

export interface ChartSpec {
  type: 'bar' | 'line'
  title?: string
  categories: string[]
  series: { name: string; data: number[] }[]
  unit?: string
  horizontal?: boolean
  refs?: string[]
}

export interface TableSpec {
  title?: string
  columns: string[]
  rows: (string | number)[][]
  refs?: string[]
}

export interface GraphNode {
  id: string
  label: string
  type: string
  typeLabel?: string
  depth?: number
  props?: Record<string, string>
  agg?: boolean
  count?: number
}

export interface GraphEdge {
  id: string
  source: string
  target: string
  label: string
}

export interface GraphData {
  center: { id: string; label: string; type: string; typeLabel?: string }
  nodes: GraphNode[]
  edges: GraphEdge[]
  stats?: {
    nodes: number
    edges: number
    depth?: number
    auto_depth?: boolean
    degree_1hop?: number
    folded?: number
    by_depth?: Record<string, number>
    truncated?: boolean
  }
}

export interface ClarifyOption {
  label: string
  value: string
  description?: string
}

export type Block =
  | { type: 'headline'; text: string; refs?: string[] }
  | { type: 'metrics'; items: Metric[]; refs?: string[] }
  | { type: 'paragraph'; text: string; refs?: string[] }
  | { type: 'chart'; spec: ChartSpec; refs?: string[] }
  | { type: 'table'; spec: TableSpec; refs?: string[] }
  | { type: 'caveat'; title?: string; text: string; refs?: string[] }
  | { type: 'clarify'; question: string; options: ClarifyOption[]; refs?: string[] }
  | { type: 'chips'; items: string[]; refs?: string[] }

export interface Scope {
  period?: string
  metric?: string
  grain?: string
  source?: string
  note?: string
}

export type AnswerStatus = 'verified' | 'analysis' | 'denied' | 'not_found' | 'clarify'

export interface DebugStep {
  step: number
  tool: string
  rows?: number
  ms?: number
  ok?: boolean
  note?: string
}

export interface DebugInfo {
  trace?: DebugStep[]
  answerSource?: string
  mode?: string
  requestId?: string
}

export interface AgentResult {
  id: string
  status: AnswerStatus
  title?: string
  blocks: Block[]
  citations: Citation[]
  scope?: Scope
  followUps?: string[]
  graph?: GraphData
  debug?: DebugInfo
  /** 为 true 时 chart/table 块只在右侧「数据」工作区展示，不进答案区（Yuxi 体验服务用） */
  visualsInWorkbench?: boolean
}

export interface AgentEvent {
  type: 'status' | 'result' | 'ui' | 'done' | 'error'
  label?: string
  detail?: string
  result?: AgentResult
  requestId?: string
  message?: string
  code?: string
  /** result 事件：本次是否还会跟随 ui 事件 */
  ui?: boolean
  /** ui 事件：OpenUI Lang 增量 */
  delta?: string
  /** ui 事件：界面文本是否已经发完 */
  done?: boolean
}
