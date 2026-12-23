import type {
  ActivityStep,
  AgentEvent,
  AgentResult,
  GraphData,
  HistoryTurn,
  User,
} from './types'

const TOKEN_KEY = 'v5_ui_token'
export const USER_KEY = 'v5_ui_user'

export function getToken(): string {
  return localStorage.getItem(TOKEN_KEY) || ''
}

export function setToken(token: string): void {
  if (token) localStorage.setItem(TOKEN_KEY, token)
  else localStorage.removeItem(TOKEN_KEY)
}

export function clearToken(): void {
  localStorage.removeItem(TOKEN_KEY)
  localStorage.removeItem(USER_KEY)
}

export class ApiError extends Error {
  status: number
  code?: string
  constructor(message: string, status = 0, code?: string) {
    super(message)
    this.name = 'ApiError'
    this.status = status
    this.code = code
  }
}

async function readError(res: Response): Promise<ApiError> {
  let message = `HTTP ${res.status}`
  let code: string | undefined
  try {
    const data = await res.json()
    message =
      data?.error?.message ||
      data?.detail ||
      data?.message ||
      message
    code = data?.error?.code
  } catch {
    // ignore
  }
  return new ApiError(message, res.status, code)
}

export async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers || {})
  headers.set('Accept', 'application/json')
  if (init.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }
  const token = getToken()
  if (token) headers.set('Authorization', `Bearer ${token}`)

  const res = await fetch(path, { ...init, headers })
  if (!res.ok) throw await readError(res)
  if (res.status === 204) return undefined as T
  return (await res.json()) as T
}

export async function login(username: string, password: string): Promise<{ token: string; user: User }> {
  return apiFetch('/api/auth/login', {
    method: 'POST',
    body: JSON.stringify({ username, password }),
  })
}

export async function me(): Promise<User> {
  return apiFetch('/api/auth/me')
}

export async function logout(): Promise<void> {
  await apiFetch('/api/auth/logout', { method: 'POST' })
}

export async function health(): Promise<{ ok: boolean; service: string; time: string }> {
  return apiFetch('/api/health')
}

export async function askOnce(
  question: string,
  sessionId = 'ui',
  history: HistoryTurn[] = [],
): Promise<AgentResult> {
  return apiFetch('/api/agent/ask', {
    method: 'POST',
    body: JSON.stringify({ question, sessionId, history }),
  })
}

export interface StreamHandlers {
  onRequestId?: (requestId: string) => void
  onStatus?: (label: string, detail?: string) => void
  onActivity?: (activity: ActivityStep) => void
  onResult?: (result: AgentResult, meta?: { ui?: boolean }) => void
  onUiChunk?: (delta: string) => void
  onUiDone?: () => void
  onDone?: (requestId?: string) => void
  onError?: (error: ApiError) => void
}

function dispatchFrame(
  block: string,
  handlers: StreamHandlers,
  sink: { result?: AgentResult; requestId?: string; error?: ApiError; cancelled?: string },
): void {
  let event = 'message'
  const dataLines: string[] = []
  for (const line of block.split('\n')) {
    if (line.startsWith('event:')) event = line.slice(6).trim()
    else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim())
  }
  if (!dataLines.length) return
  let payload: AgentEvent
  try {
    payload = JSON.parse(dataLines.join('\n')) as AgentEvent
  } catch {
    return
  }
  const type = payload.type || event

  if (type === 'start') {
    if (payload.requestId) {
      sink.requestId = payload.requestId
      handlers.onRequestId?.(payload.requestId)
    }
  } else if (type === 'status') {
    handlers.onStatus?.(payload.label || '处理中', payload.detail)
  } else if (type === 'activity' && payload.stepId) {
    handlers.onActivity?.({
      stepId: payload.stepId,
      seq: payload.seq,
      kind: payload.kind || 'phase',
      status: payload.status || 'running',
      label: payload.label || '处理中',
      tool: payload.tool,
      detail: payload.detail,
      reasoning: payload.reasoning,
      elapsedMs: payload.elapsedMs,
      rows: payload.rows,
      ts: payload.ts,
      requestId: payload.requestId,
    })
  } else if (type === 'result' && payload.result) {
    sink.result = payload.result
    handlers.onResult?.(payload.result, { ui: payload.ui })
  } else if (type === 'ui') {
    if (payload.done) handlers.onUiDone?.()
    else if (payload.delta) handlers.onUiChunk?.(payload.delta)
  } else if (type === 'cancelled') {
    sink.cancelled = payload.message || '已停止生成'
  } else if (type === 'done') {
    sink.requestId = payload.requestId
  } else if (type === 'error') {
    const err = new ApiError(payload.message || '流式请求失败', 0, payload.code)
    sink.error = err
    handlers.onError?.(err)
  }
}

export async function cancelAgent(requestId?: string, sessionId?: string): Promise<{ ok: boolean; cancelled?: boolean }> {
  return apiFetch('/api/agent/cancel', {
    method: 'POST',
    body: JSON.stringify({ requestId: requestId || '', sessionId: sessionId || '' }),
  })
}

export async function streamAgent(
  question: string,
  handlers: StreamHandlers,
  signal?: AbortSignal,
  sessionId = 'ui',
  history: HistoryTurn[] = [],
): Promise<AgentResult> {
  const token = getToken()
  const res = await fetch('/api/agent/stream', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      Accept: 'text/event-stream',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify({ question, sessionId, history }),
    signal,
  })

  if (!res.ok) throw await readError(res)
  if (!res.body) throw new ApiError('当前浏览器不支持流式响应')

  const reader = res.body.getReader()
  const decoder = new TextDecoder()
  const sink: { result?: AgentResult; requestId?: string; error?: ApiError; cancelled?: string } = {}
  let buffer = ''

  try {
    for (;;) {
      const { value, done } = await reader.read()
      if (done) break
      buffer += decoder.decode(value, { stream: true })
      const frames = buffer.split(/\n\n/)
      buffer = frames.pop() || ''
      for (const frame of frames) dispatchFrame(frame, handlers, sink)
    }
  } finally {
    reader.releaseLock()
  }

  if (!sink.result) {
    if (sink.cancelled) throw new ApiError(sink.cancelled, 0, 'CANCELLED')
    // 服务端明确发了 error 事件就原样抛出，不要退化成“流式响应不完整”再触发一次自动重问
    if (sink.error) throw sink.error
    throw new ApiError('流式响应不完整，未收到结果')
  }
  handlers.onDone?.(sink.requestId)
  return sink.result
}

export async function fetchGraph(
  focus: string,
  depth: number | 'auto' = 'auto',
  expandType?: string,
  mode?: 'related' | 'full',
): Promise<GraphData> {
  const depthPart = depth === 'auto' ? 'auto' : String(depth)
  const expandPart = expandType ? `&expand_type=${encodeURIComponent(expandType)}` : ''
  const modePart = mode ? `&mode=${encodeURIComponent(mode)}` : ''
  return apiFetch(
    `/api/graph/neighbors?focus=${encodeURIComponent(focus)}&depth=${depthPart}${expandPart}${modePart}`,
  )
}

export async function searchEntities(q: string): Promise<{ items: { id: string; label: string; type: string; typeLabel?: string }[] }> {
  return apiFetch(`/api/graph/search?q=${encodeURIComponent(q)}`)
}
