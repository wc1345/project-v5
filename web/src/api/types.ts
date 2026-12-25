export type Role = 'boss' | 'sales' | 'rd' | 'admin' | 'real'

export interface User {
  uid?: string
  username: string
  display: string
  role: Role
  roleLabel: string
  domain?: 'real' | 'synthetic'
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
  period?: string
  target?: string
  progress?: number
  refs?: string[]
}

export type ChartType =
  | 'bar'
  | 'horizontalBar'
  | 'line'
  | 'area'
  | 'donut'
  | 'pie'
  | 'stackedBar'
  | 'groupedBar'
  | 'scatter'
  | 'radar'
  | 'heatmap'
  | 'funnel'
  | 'gauge'

export interface ChartOption {
  type: ChartType
  label: string
}

export interface ChartSpec {
  type: ChartType
  title?: string
  categories: string[]
  series: { name: string; data: number[] }[]
  unit?: string
  horizontal?: boolean
  refs?: string[]
  chartOptions?: ChartOption[]
  items?: { name: string; value: number }[]
  points?: { name?: string; x: number; y: number }[]
  heatmap?: { x: string[]; y: string[]; data: [number, number, number][] }
  gauge?: { value: number; min?: number; max?: number; name?: string }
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
    mode?: 'related' | 'full' | string
    auto_depth?: boolean
    degree_1hop?: number
    folded?: number
    by_depth?: Record<string, number>
    truncated?: boolean
    question_entities?: string[]
  }
  meta?: {
    mode?: 'related' | 'full' | string
    focus?: string
    availableModes?: string[]
    questionEntities?: string[]
  }
}

export interface ClarifyOption {
  label: string
  value: string
  description?: string
}

export interface ProgressItem {
  label: string
  budget: number
  actual: number
  rate?: number
}

export type Block =
  | { type: 'headline'; text: string; refs?: string[] }
  | { type: 'subheading'; text: string; level?: number; refs?: string[] }
  | { type: 'metrics'; items: Metric[]; refs?: string[] }
  | { type: 'paragraph'; text: string; segments?: TextSegment[]; refs?: string[] }
  | { type: 'chart'; spec: ChartSpec; refs?: string[] }
  | { type: 'table'; spec: TableSpec; refs?: string[] }
  | { type: 'progress'; title?: string; items: ProgressItem[]; unit?: string; refs?: string[] }
  | { type: 'caveat'; title?: string; text: string; refs?: string[] }
  | { type: 'clarify'; question: string; options: ClarifyOption[]; refs?: string[] }
  | { type: 'chips'; items: string[]; refs?: string[] }

export interface TextSegment {
  text: string
  bold?: boolean
}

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

export type LayoutTemplate = 'overview' | 'comparison' | 'investigation' | 'report'

export interface UiRecipe {
  visualComponent?: 'chart' | 'table'
  chartType?: ChartType
  visualPlacement?: 'workbench' | 'inline'
  visualPosition?: 'after_summary' | 'end'
  layoutTemplate?: LayoutTemplate
  reason?: string
  source?: 'model' | 'fallback' | string
}

export interface ApprovalDraftStep {
  seq: number
  approverUid?: string
  approverName?: string
  roleLabel?: string
  status?: string
  comment?: string
  decidedAt?: string
}

export interface ApprovalFieldSpec {
  key: string
  label: string
  type: 'text' | 'number' | 'date' | 'select' | string
  required?: boolean
  aliases?: string[]
  options?: string[]
  placeholder?: string
}

export interface ApprovalDraft {
  id: string
  kind?: string
  title?: string
  applicantUid?: string
  applicantName?: string
  applicantDept?: string
  fields?: Record<string, string | number>
  basis?: { chunkId?: string; doc?: string; clause?: string; quote?: string }[]
  amount?: number | null
  status?: string
  steps?: ApprovalDraftStep[]
  attachments?: { id?: string; name: string; kind?: string }[]
  requiredAttachments?: string[]
  fieldSpec?: ApprovalFieldSpec[]
  missingFields?: string[]
  linkRequestId?: string
  events?: { at?: string; actor?: string; action?: string; detail?: string }[]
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
  approvalDraft?: ApprovalDraft
  debug?: DebugInfo
  /** 为 true 时 chart/table 块只在右侧「数据」工作区展示，不进答案区（砚台体验层用） */
  visualsInWorkbench?: boolean
  /** 本次回答的 OpenUI 展示配方（组件/图表类型/位置）；缺失时走确定性默认渲染 */
  uiRecipe?: UiRecipe
}

export interface ActivityStep {
  stepId: string
  seq?: number
  kind: 'phase' | 'reasoning' | 'tool' | 'answer' | 'note'
  status: 'running' | 'done' | 'error' | 'cancelled'
  label: string
  tool?: string
  detail?: string
  reasoning?: string
  elapsedMs?: number
  rows?: number | null
  ts?: string
  requestId?: string
}

export interface AgentEvent {
  type: 'start' | 'status' | 'activity' | 'result' | 'ui' | 'cancelled' | 'done' | 'error'
  label?: string
  detail?: string
  result?: AgentResult
  requestId?: string
  message?: string
  code?: string
  /** result 事件：本次是否还会跟随 ui 事件 */
  ui?: boolean
  /** activity 事件：执行步骤 */
  stepId?: string
  seq?: number
  kind?: ActivityStep['kind']
  status?: ActivityStep['status']
  tool?: string
  reasoning?: string
  elapsedMs?: number
  rows?: number | null
  ts?: string
  /** ui 事件：OpenUI Lang 增量 */
  delta?: string
  /** ui 事件：界面文本是否已经发完 */
  done?: boolean
}
