import type { ActivityStep, AgentResult } from '../api/types'

export type ChatMessage =
  | { id: string; role: 'user'; text: string }
  | {
      id: string
      role: 'assistant'
      question: string
      pending?: boolean
      cancelled?: boolean
      status?: string
      statusDetail?: string
      result?: AgentResult
      error?: string
      activities?: ActivityStep[]
      startedAt?: number
      finishedAt?: number
      ui?: string
      uiExpected?: boolean
      uiStreaming?: boolean
      uiFailed?: boolean
    }

export interface StoredSession {
  id: string
  title: string
  createdAt: number
  updatedAt: number
  activeAnswerId: string | null
  messages: ChatMessage[]
}

export interface ChatStore {
  sessions: StoredSession[]
  activeSessionId: string
}

const SESSION_KEY_PREFIX = 'v5_ui_sessions_v1:'
const ACTIVE_KEY_PREFIX = 'v5_ui_active_session_v1:'
const LEGACY_MESSAGES_KEY = 'v5_ui_messages'
const LEGACY_ANSWER_KEY = 'v5_ui_active_answer'

function makeId(prefix: string): string {
  const random =
    typeof crypto !== 'undefined' && 'randomUUID' in crypto
      ? crypto.randomUUID()
      : `${Date.now()}-${Math.random().toString(36).slice(2, 8)}`
  return `${prefix}-${random}`
}

export function createSession(): StoredSession {
  const now = Date.now()
  return {
    id: makeId('s'),
    title: '新对话',
    createdAt: now,
    updatedAt: now,
    activeAnswerId: null,
    messages: [],
  }
}

export function createMessageId(prefix: 'u' | 'a'): string {
  return makeId(prefix)
}

export function deriveTitle(messages: ChatMessage[]): string {
  const first = messages.find((message) => message.role === 'user')
  if (!first || first.role !== 'user') return '新对话'
  const compact = first.text.replace(/\s+/g, ' ').trim()
  if (!compact) return '新对话'
  return compact.length > 26 ? `${compact.slice(0, 26)}…` : compact
}

function sanitizeMessages(value: unknown): ChatMessage[] {
  if (!Array.isArray(value)) return []
  return value
    .filter((item): item is ChatMessage => Boolean(item && typeof item === 'object' && 'role' in item))
    .map((message) => {
      if (message.role !== 'assistant') return message
      if (message.pending) {
        return {
          ...message,
          pending: false,
          error: '上次请求已中断，请重试。',
          uiStreaming: false,
          uiFailed: true,
        }
      }
      if (message.uiStreaming) {
        return { ...message, uiStreaming: false, uiFailed: true }
      }
      return message
    })
}

function sanitizeSession(value: unknown): StoredSession | null {
  if (!value || typeof value !== 'object') return null
  const raw = value as Partial<StoredSession>
  if (typeof raw.id !== 'string') return null
  const messages = sanitizeMessages(raw.messages)
  return {
    id: raw.id,
    title: typeof raw.title === 'string' && raw.title ? raw.title : deriveTitle(messages),
    createdAt: typeof raw.createdAt === 'number' ? raw.createdAt : Date.now(),
    updatedAt: typeof raw.updatedAt === 'number' ? raw.updatedAt : Date.now(),
    activeAnswerId: typeof raw.activeAnswerId === 'string' ? raw.activeAnswerId : null,
    messages,
  }
}

function storageKeys(username: string) {
  return {
    sessions: `${SESSION_KEY_PREFIX}${username}`,
    active: `${ACTIVE_KEY_PREFIX}${username}`,
  }
}

function readActiveId(username: string, sessions: StoredSession[]): string {
  const { sessions: sessionsKey, active: activeKey } = storageKeys(username)
  const saved = localStorage.getItem(activeKey)
  if (saved && sessions.some((session) => session.id === saved)) return saved
  const latest = [...sessions].sort((a, b) => b.updatedAt - a.updatedAt)[0]
  return latest?.id ?? sessions[0]?.id ?? ''
}

export function loadChatStore(username: string): ChatStore {
  const { sessions: sessionsKey } = storageKeys(username)
  let sessions: StoredSession[] = []

  try {
    const raw = localStorage.getItem(sessionsKey)
    if (raw) {
      const parsed = JSON.parse(raw) as unknown
      if (Array.isArray(parsed)) {
        sessions = parsed
          .map(sanitizeSession)
          .filter((session): session is StoredSession => Boolean(session))
      }
    }
  } catch {
    sessions = []
  }

  // 从旧的单会话 sessionStorage 迁移一次，避免升级后丢对话
  if (!sessions.length) {
    try {
      const legacyRaw = sessionStorage.getItem(LEGACY_MESSAGES_KEY)
      const legacyMessages = legacyRaw ? sanitizeMessages(JSON.parse(legacyRaw)) : []
      if (legacyMessages.length) {
        const now = Date.now()
        const migrated: StoredSession = {
          id: makeId('s'),
          title: deriveTitle(legacyMessages),
          createdAt: now,
          updatedAt: now,
          activeAnswerId: sessionStorage.getItem(LEGACY_ANSWER_KEY),
          messages: legacyMessages,
        }
        sessions = [migrated]
        sessionStorage.removeItem(LEGACY_MESSAGES_KEY)
        sessionStorage.removeItem(LEGACY_ANSWER_KEY)
      }
    } catch {
      // 旧数据损坏时直接新建空会话
    }
  }

  if (!sessions.length) sessions = [createSession()]

  return {
    sessions,
    activeSessionId: readActiveId(username, sessions),
  }
}

export function saveChatStore(username: string, store: ChatStore): void {
  const { sessions: sessionsKey, active: activeKey } = storageKeys(username)
  try {
    localStorage.setItem(sessionsKey, JSON.stringify(store.sessions))
    localStorage.setItem(activeKey, store.activeSessionId)
  } catch {
    // localStorage 配额不足时不影响当前会话
  }
}
