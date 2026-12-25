import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { useLocation, useNavigate } from 'react-router-dom'
import {
  ArrowUpRight,
  Check,
  ChevronRight,
  Clock,
  Copy,
  PanelLeftClose,
  PanelLeftOpen,
  RotateCcw,
  Sparkles,
  Square,
  Trash2,
} from 'lucide-react'
import { useAuth } from '../auth/AuthContext'
import { useDemoAccount } from '../auth/DemoAccountContext'
import { streamAgent, askOnce, cancelAgent, ApiError } from '../api/client'
import type { ActivityStep, AgentResult, HistoryTurn, Role } from '../api/types'
import { TopBar } from '../components/TopBar'
import { Composer } from '../components/Composer'
import { AnswerView } from '../components/AnswerView'
import { ApprovalDraftCard } from '../components/ApprovalDraftCard'
import { ActivityTimeline } from '../components/ActivityTimeline'
import { FunctionBar } from '../components/FunctionBar'
import { HistoryPanel } from '../components/HistoryPanel'
import { InboxDrawer } from '../components/InboxDrawer'
import { AuditDrawer } from '../components/AuditDrawer'
import { Workbench, type WorkbenchTab } from '../components/Workbench'
import { useDemoApprovals } from '../lib/demoApprovals'
import { useDialogA11y } from '../lib/useDialogA11y'
import { ConfirmDialog, type ConfirmDialogPreview } from '../components/ConfirmDialog'
import { OpenUIAnswer } from '../openui/OpenUIAnswer'
import { composeOpenUI } from '../../shared/compose-openui.mjs'
import type { ChartFilter } from '../lib/chart'
import { copyTextToClipboard } from '../lib/clipboard'
import { answerToPlainText } from '../lib/exporters'
import {
  createMessageId,
  createSession,
  deriveTitle,
  loadChatStore,
  saveChatStore,
  type ChatMessage,
  type ChatStore,
} from '../lib/sessions'

const RAIL_MIN = 280
const RAIL_MIN_CONVERSATION = 300
const RAIL_HANDLE = 10


function loadRailWidth(): number {
  const savedPx = Number(localStorage.getItem('v5_ui_rail_width_px'))
  if (Number.isFinite(savedPx) && savedPx >= 240 && savedPx <= 1600) return savedPx
  const legacy = Number(localStorage.getItem('v5_ui_rail_width'))
  const pct = Number.isFinite(legacy) && legacy >= 20 && legacy <= 80 ? legacy : 42
  const base = Math.max(720, window.innerWidth - 264)
  return Math.max(320, Math.round((base * pct) / 100))
}

const REAL_SUGGESTIONS = [
  '我要去北京出差3天，事由是客户现场交付，预计费用3000元',
  '帮我办差旅费报销：上周去北京出差3天，住了2晚住宿花了1500元，高铁往返1200元，出差申请已批',
  '查询出差住宿标准',
  '查询出差审批流程',
  '现在有哪些待我审批的申请？',
]

const SUGGESTIONS: Record<Role, string[]> = {
  real: [],
  boss: [
    '2026 Q3 各产品线营收',
    '2026 Q3 毛利率',
    'Top 5 客户是谁',
    '现在有多少在职员工',
    '2026 Q3 各部门预算执行',
    '各产品线的订单总金额',
  ],
  sales: [
    '我名下合同状态分布',
    '我名下 Top 5 客户',
    '我名下营收、回款和订单金额',
    '我名下有哪些合同？',
    'SOP-CS-004 客户成功流程有哪些要求？',
  ],
  rd: [
    '2026年11月 API 调用量与错误率',
    '2026年11月 GPU 利用率',
    '张北掉卡事故的根因是什么？',
    'HF-054 的故障根因是什么？',
  ],
  admin: [
    '现在有多少在职员工',
    '各部门人数',
    '2026 Q3 各部门预算执行',
    '2026年11月各部门薪酬总成本',
    '孟霖的职级是什么？',
  ],
}

function hasWorkbenchVisual(result: AgentResult): boolean {
  if (result.graph) return true
  if (result.visualsInWorkbench === false) return false
  return result.blocks.some((block) => block.type === 'chart' || block.type === 'table')
}

type UserMessage = Extract<ChatMessage, { role: 'user' }>
type AssistantMessage = Extract<ChatMessage, { role: 'assistant' }>

interface ChatTurn {
  key: string
  user?: UserMessage
  assistant?: AssistantMessage
}

function buildTurns(list: ChatMessage[]): ChatTurn[] {
  const turns: ChatTurn[] = []
  for (let index = 0; index < list.length; index += 1) {
    const message = list[index]
    if (message.role === 'user') {
      const next = list[index + 1]
      if (next && next.role === 'assistant') {
        turns.push({ key: message.id, user: message, assistant: next })
        index += 1
      } else {
        turns.push({ key: message.id, user: message })
      }
    } else {
      turns.push({ key: message.id, assistant: message })
    }
  }
  return turns
}

function buildHistory(list: ChatMessage[], limit = 3): HistoryTurn[] {
  const turns: HistoryTurn[] = []
  for (const message of list) {
    if (message.role !== 'assistant' || !message.result || !message.question) continue
    const headline = message.result.blocks.find((block) => block.type === 'headline')
    const answer =
      headline && headline.type === 'headline' ? headline.text : ''
    turns.push({ question: message.question, answer })
  }
  return turns.slice(-limit)
}

function pickTab(result: AgentResult): WorkbenchTab {
  const hasVisual = result.blocks.some((block) => block.type === 'chart' || block.type === 'table')
  if (hasVisual && result.visualsInWorkbench !== false) return 'data'
  if (result.graph) return 'graph'
  if (hasVisual) return 'data'
  return 'sources'
}

function formatActivityDuration(value: number): string {
  if (!Number.isFinite(value) || value <= 0) return ''
  if (value < 1000) return `${Math.max(1, Math.round(value))}ms`
  const seconds = value / 1000
  if (seconds < 60) return `${seconds < 10 ? seconds.toFixed(1) : Math.round(seconds)}s`
  const minutes = Math.floor(seconds / 60)
  const rest = Math.round(seconds % 60)
  return rest ? `${minutes}分${rest}秒` : `${minutes}分`
}

function ThinkingLog({ message }: { message: Extract<ChatMessage, { role: 'assistant' }> }) {
  const steps = message.activities || []
  if (!steps.length) return null
  const totalMs =
    message.startedAt && message.finishedAt
      ? message.finishedAt - message.startedAt
      : steps.reduce((sum, step) => sum + (step.elapsedMs || 0), 0)
  const durationText = formatActivityDuration(totalMs)
  return (
    <details className="activity-log">
      <summary>
        <span className="activity-log-icon" aria-hidden="true">
          <Sparkles size={13} />
        </span>
        <span>查看思考过程</span>
        <span className="activity-log-meta">
          <span className="activity-log-count">{steps.length} 步</span>
          {durationText && (
            <span className="activity-log-time">
              <Clock size={11} aria-hidden="true" />
              {durationText}
            </span>
          )}
        </span>
        <ChevronRight size={14} className="activity-log-chevron" aria-hidden="true" />
      </summary>
      <ActivityTimeline steps={steps} compact />
    </details>
  )
}

export function ChatPage() {
  const { user, logout } = useAuth()
  const { account } = useDemoAccount()
  const demo = useDemoApprovals(account.uid)
  const navigate = useNavigate()
  const location = useLocation()
  const username = `${user?.username || 'guest'}:${account.uid}`

  const [store, setStore] = useState<ChatStore>(() => loadChatStore(username))
  const storeUserRef = useRef(username)
  useEffect(() => {
    if (storeUserRef.current === username) return
    storeUserRef.current = username
    setStore(loadChatStore(username))
    setInput('')
  }, [username])

  useEffect(() => {
    const state = location.state as { openHistory?: boolean } | null
    if (!state?.openHistory) return
    setHistoryOpen('modal')
    navigate(location.pathname, { replace: true, state: null })
  }, [location, navigate])
  const { sessions, activeSessionId } = store
  const activeSession = sessions.find((session) => session.id === activeSessionId) ?? sessions[0]
  const messages = activeSession?.messages ?? []

  const [input, setInput] = useState('')
  const [busy, setBusy] = useState(false)
  const [stopping, setStopping] = useState(false)
  const [railOpen, setRailOpen] = useState(false)
  const [railTab, setRailTab] = useState<WorkbenchTab>('data')
  const [sidebarCollapsed, setSidebarCollapsed] = useState(
    () => localStorage.getItem('v5_chat_sidebar_collapsed') === '1',
  )
  const [historyOpen, setHistoryOpen] = useState<'popover' | 'modal' | null>(null)
  const [inboxOpen, setInboxOpen] = useState(false)
  const [auditOpen, setAuditOpen] = useState(false)
  const historyPopoverRef = useRef<HTMLDivElement>(null)
  const historyModalRef = useRef<HTMLDivElement>(null)
  const closeHistory = useCallback(() => setHistoryOpen(null), [])
  useDialogA11y(historyOpen === 'popover', historyPopoverRef, closeHistory)
  useDialogA11y(historyOpen === 'modal', historyModalRef, closeHistory)
  const [activeCitationId, setActiveCitationId] = useState<string | undefined>()
  const [filter, setFilter] = useState<ChartFilter | null>(null)
  const [railWidth, setRailWidth] = useState(loadRailWidth)
  const [copiedKey, setCopiedKey] = useState<string | null>(null)
  const [toast, setToast] = useState<{ id: number; text: string; tone: 'success' | 'error' } | null>(
    null,
  )
  const [confirmRequest, setConfirmRequest] = useState<{
    title: string
    description: string
    confirmLabel: string
    preview?: ConfirmDialogPreview
    onConfirm: () => void
  } | null>(null)

  const dragRef = useRef<'rail' | null>(null)
  const workspaceRef = useRef<HTMLElement>(null)
  const shellRef = useRef<HTMLDivElement>(null)
  const scrollRef = useRef<HTMLDivElement>(null)
  const endRef = useRef<HTMLDivElement>(null)
  const copyResetRef = useRef<number | null>(null)
  const toastResetRef = useRef<number | null>(null)
  const streamRef = useRef<{
    controller: AbortController
    requestId?: string
    sessionId: string
    cancelledByUser: boolean
  } | null>(null)
  const activeAnswerId = activeSession?.activeAnswerId ?? null

  const activeMessage = useMemo(() => {
    if (activeAnswerId) {
      const selected = messages.find(
        (message) => message.id === activeAnswerId && message.role === 'assistant',
      )
      if (selected && selected.role === 'assistant' && selected.result) return selected
    }
    for (let index = messages.length - 1; index >= 0; index -= 1) {
      const message = messages[index]
      if (message.role === 'assistant' && message.result) return message
    }
    return null
  }, [messages, activeAnswerId])

  const activeResult = activeMessage?.result ?? null
  const effectiveActiveId = activeMessage?.id ?? null
  const turns = useMemo(() => buildTurns(messages), [messages])

  const showToast = (text: string, tone: 'success' | 'error' = 'success') => {
    setToast({ id: Date.now(), text, tone })
    if (toastResetRef.current) window.clearTimeout(toastResetRef.current)
    toastResetRef.current = window.setTimeout(() => setToast(null), 2000)
  }

  const handleCopy = async (key: string, text: string) => {
    const ok = await copyTextToClipboard(text)
    if (!ok) {
      showToast('复制失败，请手动选择文本复制', 'error')
      return
    }
    setCopiedKey(key)
    if (copyResetRef.current) window.clearTimeout(copyResetRef.current)
    copyResetRef.current = window.setTimeout(() => {
      setCopiedKey((current) => (current === key ? null : current))
    }, 1800)
    showToast('复制成功')
  }

  useEffect(
    () => () => {
      if (copyResetRef.current) window.clearTimeout(copyResetRef.current)
      if (toastResetRef.current) window.clearTimeout(toastResetRef.current)
    },
    [],
  )

  const stopStream = () => {
    const run = streamRef.current
    if (!run || run.cancelledByUser) return
    run.cancelledByUser = true
    setStopping(true)
    void cancelAgent(run.requestId, run.sessionId).catch(() => {})
    run.controller.abort()
  }

  const scrollToAnswerStart = (messageId: string) => {
    window.setTimeout(() => {
      const scroller = scrollRef.current
      const el = scroller?.querySelector(`[data-message-id="${messageId}"]`) as HTMLElement | null
      if (!scroller || !el) return
      const top =
        el.getBoundingClientRect().top - scroller.getBoundingClientRect().top + scroller.scrollTop
      scroller.scrollTo({ top: Math.max(0, top - 12), behavior: 'smooth' })
    }, 90)
  }

  useEffect(() => {
    saveChatStore(username, store)
  }, [store, username])

  useEffect(() => {
    const last = messages[messages.length - 1]
    if (last && last.role === 'assistant' && last.uiExpected && !last.uiFailed) return
    const scroller = scrollRef.current
    if (scroller) {
      scroller.scrollTo({ top: scroller.scrollHeight, behavior: 'smooth' })
    }
  }, [messages])

  useEffect(() => {
    if (!messages.length) return
    const last = [...messages].reverse().find(
      (message) => message.role === 'assistant' && message.result,
    )
    if (last && last.role === 'assistant') scrollToAnswerStart(last.id)
    // 切换会话/恢复会话时定位到最近答案开头
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeSessionId])

  const clampRailWidth = (value: number) => {
    const width = workspaceRef.current?.getBoundingClientRect().width ?? window.innerWidth
    const max = Math.max(RAIL_MIN, width - RAIL_HANDLE - RAIL_MIN_CONVERSATION)
    return Math.round(Math.min(max, Math.max(RAIL_MIN, value)))
  }

  useEffect(() => {
    const move = (event: PointerEvent) => {
      if (dragRef.current !== 'rail') return
      const rect = workspaceRef.current?.getBoundingClientRect()
      if (!rect) return
      const max = Math.max(RAIL_MIN, rect.width - RAIL_HANDLE - RAIL_MIN_CONVERSATION)
      setRailWidth(Math.round(Math.min(max, Math.max(RAIL_MIN, rect.right - event.clientX))))
    }
    const stop = () => {
      if (!dragRef.current) return
      dragRef.current = null
      document.body.classList.remove('is-resizing')
      delete document.body.dataset.resize
    }
    const resize = () => {
      if (window.matchMedia('(max-width: 1120px)').matches) return
      setRailWidth((value) => clampRailWidth(value))
    }
    resize()
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', stop)
    window.addEventListener('pointercancel', stop)
    window.addEventListener('resize', resize)
    return () => {
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', stop)
      window.removeEventListener('pointercancel', stop)
      window.removeEventListener('resize', resize)
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  useEffect(() => {
    localStorage.setItem('v5_ui_rail_width_px', String(Math.round(railWidth)))
  }, [railWidth])

  useEffect(() => {
    localStorage.setItem('v5_chat_sidebar_collapsed', sidebarCollapsed ? '1' : '0')
  }, [sidebarCollapsed])

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      if (streamRef.current) {
        event.preventDefault()
        stopStream()
        return
      }
      if (railOpen) setRailOpen(false)
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [railOpen])

  const updateSessionMessages = (
    sessionId: string,
    updater: (messages: ChatMessage[]) => ChatMessage[],
  ) => {
    setStore((prev) => ({
      ...prev,
      sessions: prev.sessions.map((session) => {
        if (session.id !== sessionId) return session
        const nextMessages = updater(session.messages)
        return {
          ...session,
          messages: nextMessages,
          title: deriveTitle(nextMessages),
          updatedAt: Date.now(),
        }
      }),
    }))
  }

  const updateAssistant = (
    sessionId: string,
    messageId: string,
    patch: Partial<Extract<ChatMessage, { role: 'assistant' }>>,
  ) => {
    updateSessionMessages(sessionId, (list) =>
      list.map((message) =>
        message.id === messageId && message.role === 'assistant'
          ? { ...message, ...patch }
          : message,
      ),
    )
  }

  const updateActivity = (sessionId: string, messageId: string, activity: ActivityStep) => {
    updateSessionMessages(sessionId, (list) =>
      list.map((message) => {
        if (message.role !== 'assistant' || message.id !== messageId) return message
        const prev = message.activities || []
        const index = prev.findIndex((item) => item.stepId === activity.stepId)
        const next =
          index >= 0
            ? prev.map((item, itemIndex) =>
                itemIndex === index ? { ...item, ...activity } : item,
              )
            : [...prev, activity]
        next.sort((a, b) => (a.seq ?? 9999) - (b.seq ?? 9999))
        return { ...message, activities: next.slice(-60) }
      }),
    )
  }

  const setSessionActiveAnswer = (sessionId: string, answerId: string | null) => {
    setStore((prev) => ({
      ...prev,
      sessions: prev.sessions.map((session) =>
        session.id === sessionId ? { ...session, activeAnswerId: answerId } : session,
      ),
    }))
  }

  const focusInput = () => {
    window.setTimeout(() => document.getElementById('v5-input')?.focus(), 0)
  }

  const runStream = async ({
    question,
    sessionId,
    assistantId,
    history,
  }: {
    question: string
    sessionId: string
    assistantId: string
    history: HistoryTurn[]
  }) => {
    setBusy(true)
    setStopping(false)
    const controller = new AbortController()
    const runState = {
      controller,
      requestId: undefined as string | undefined,
      sessionId,
      cancelledByUser: false,
    }
    streamRef.current = runState

    const finish = (result: AgentResult, uiExpected = false) => {
      updateAssistant(sessionId, assistantId, {
        pending: false,
        result,
        status: undefined,
        statusDetail: undefined,
        uiExpected,
        ui: uiExpected ? '' : undefined,
        uiStreaming: uiExpected,
        uiFailed: false,
        finishedAt: Date.now(),
      })
      setSessionActiveAnswer(sessionId, assistantId)
      setRailTab(pickTab(result))
      setRailOpen(hasWorkbenchVisual(result) && window.matchMedia('(min-width: 1121px)').matches)
      scrollToAnswerStart(assistantId)
    }

    let finalResult: AgentResult | null = null
    const streamError = { message: '' }
    let uiBuffer = ''
    let uiExpected = false
    let uiDone = false
    let localUi: string | null = null
    try {
      const result = await streamAgent(
        question,
        {
          onRequestId: (requestId) => {
            if (streamRef.current === runState) runState.requestId = requestId
          },
          onStatus: (label, detail) => {
            updateAssistant(sessionId, assistantId, { status: label, statusDetail: detail })
          },
          onActivity: (activity) => {
            updateActivity(sessionId, assistantId, activity)
          },
          onResult: (result, meta) => {
            finalResult = result
            if (meta?.ui === false) {
              uiExpected = false
              finish(result, false)
            } else if (meta?.ui === true) {
              uiExpected = true
              finish(result, true)
            } else {
              // 服务端只给结构化结果、没有 ui 事件时，体验层本地做确定性编排
              uiExpected = true
              uiDone = true
              localUi = composeOpenUI(result)
              uiBuffer = localUi
              finish(result, true)
              updateAssistant(sessionId, assistantId, {
                ui: localUi,
                uiStreaming: false,
                uiFailed: false,
              })
            }
          },
          onUiChunk: (delta) => {
            uiBuffer += delta
            updateAssistant(sessionId, assistantId, {
              ui: uiBuffer,
              uiStreaming: true,
              uiFailed: false,
            })
          },
          onUiDone: () => {
            uiDone = true
            updateAssistant(sessionId, assistantId, { uiStreaming: false })
          },
          onError: (err) => {
            streamError.message = err.message
          },
        },
        controller.signal,
        sessionId,
        history,
      )
      if (!finalResult) {
        finalResult = result
        finish(result, false)
      }
      if (uiExpected) {
        if (!uiBuffer) {
          updateAssistant(sessionId, assistantId, {
            uiExpected: false,
            uiStreaming: false,
            uiFailed: true,
          })
        } else if (localUi === null && (!uiDone || streamError.message)) {
          updateAssistant(sessionId, assistantId, {
            uiStreaming: false,
            uiFailed: true,
          })
        }
      }
    } catch (err) {
      const aborted =
        runState.cancelledByUser ||
        (err instanceof DOMException && err.name === 'AbortError') ||
        (err instanceof ApiError && err.code === 'CANCELLED')
      if (aborted) {
        if (finalResult) {
          finish(finalResult, uiExpected)
          return
        }
        updateSessionMessages(sessionId, (list) =>
          list.map((message) => {
            if (message.id !== assistantId || message.role !== 'assistant') return message
            return {
              ...message,
              pending: false,
              cancelled: true,
              status: undefined,
              statusDetail: undefined,
              finishedAt: Date.now(),
              uiExpected: false,
              uiStreaming: false,
              uiFailed: false,
              activities: (message.activities || []).map((step) =>
                step.status === 'running'
                  ? { ...step, status: 'cancelled' as const }
                  : step,
              ),
            }
          }),
        )
        return
      }
      if (err instanceof ApiError && err.status === 401) {
        navigate('/login')
        return
      }
      // 服务端明确报错（模型网络中断/超时/失败…）：直接显示原因，不自动重问一遍，避免重复提问
      if (err instanceof ApiError && err.code) {
        updateAssistant(sessionId, assistantId, {
          pending: false,
          error: err.message,
          status: undefined,
          statusDetail: undefined,
          uiStreaming: false,
          uiFailed: true,
        })
        return
      }
      // SSE 不可用时回退一次性接口
      try {
        const fallback = await askOnce(question, sessionId, history)
        finalResult = fallback
        finish(fallback, false)
      } catch (fallbackErr) {
        const message =
          streamError.message ||
          (fallbackErr instanceof TypeError
            ? '网络连接中断，请检查网络后重试'
            : fallbackErr instanceof Error
              ? fallbackErr.message
              : '查询失败')
        updateAssistant(sessionId, assistantId, {
          pending: false,
          error: message,
          status: undefined,
          statusDetail: undefined,
          uiStreaming: false,
          uiFailed: true,
        })
      }
    } finally {
      if (streamRef.current === runState) streamRef.current = null
      setStopping(false)
      setBusy(false)
    }
  }

  const send = async (raw: string) => {
    const question = raw.trim()
    if (!question || busy) return
    const sessionId = activeSessionId
    if (!sessionId) return
    if (window.matchMedia('(max-width: 1120px)').matches) {
      setRailOpen(false)
    }

    const history = buildHistory(messages)
    const userId = createMessageId('u')
    const assistantId = createMessageId('a')
    const userMessage: ChatMessage = { id: userId, role: 'user', text: question }
    const assistantMessage: ChatMessage = {
      id: assistantId,
      role: 'assistant',
      question,
      pending: true,
      status: '正在理解问题',
      activities: [],
      startedAt: Date.now(),
    }

    updateSessionMessages(sessionId, (list) => [...list, userMessage, assistantMessage])
    setInput('')
    setActiveCitationId(undefined)
    setFilter(null)
    void runStream({ question, sessionId, assistantId, history })
  }

  const regenerate = (messageId: string) => {
    if (busy) return
    const sessionId = activeSessionId
    if (!sessionId) return
    const index = messages.findIndex(
      (message) => message.id === messageId && message.role === 'assistant',
    )
    if (index < 0) return
    const target = messages[index]
    if (target.role !== 'assistant' || !target.question) return
    if (window.matchMedia('(max-width: 1120px)').matches) {
      setRailOpen(false)
    }

    const history = buildHistory(messages.slice(0, index))
    updateAssistant(sessionId, messageId, {
      pending: true,
      cancelled: false,
      error: undefined,
      status: '正在理解问题',
      statusDetail: undefined,
      result: undefined,
      activities: [],
      startedAt: Date.now(),
      finishedAt: undefined,
      uiExpected: false,
      ui: undefined,
      uiStreaming: false,
      uiFailed: false,
    })
    setActiveCitationId(undefined)
    setFilter(null)
    void runStream({ question: target.question, sessionId, assistantId: messageId, history })
  }

  const openCitation = (id: string) => {
    setActiveCitationId(id)
    setRailTab('sources')
    setRailOpen(true)
  }

  const openCitationFrom = (messageId: string, citationId: string) => {
    if (messageId !== effectiveActiveId) setFilter(null)
    setSessionActiveAnswer(activeSessionId, messageId)
    openCitation(citationId)
  }

  const openWorkbenchFor = (messageId: string) => {
    const message = messages.find((item) => item.id === messageId)
    if (!message || message.role !== 'assistant' || !message.result) return
    if (messageId !== effectiveActiveId) setFilter(null)
    setSessionActiveAnswer(activeSessionId, messageId)
    setRailOpen(true)
    setRailTab(pickTab(message.result))
  }

  const openGraphFor = (messageId: string) => {
    const message = messages.find((item) => item.id === messageId)
    if (!message || message.role !== 'assistant' || !message.result?.graph) return
    if (messageId !== effectiveActiveId) setFilter(null)
    setSessionActiveAnswer(activeSessionId, messageId)
    setRailOpen(true)
    setRailTab('graph')
  }

  const handleFilterChange = (messageId: string, next: ChartFilter | null) => {
    if (!messageId) return
    setSessionActiveAnswer(activeSessionId, messageId)
    setFilter(next)
    if (next && window.matchMedia('(min-width: 1121px)').matches) {
      setRailOpen(true)
      setRailTab('data')
    }
  }

  const selectSession = (id: string) => {
    if (busy) return
    setStore((prev) => ({ ...prev, activeSessionId: id }))
    setFilter(null)
    setActiveCitationId(undefined)
    setRailOpen(false)
  }

  const newSession = () => {
    if (busy) return
    if (activeSession && activeSession.messages.length === 0) {
      focusInput()
      return
    }
    const next = createSession()
    setStore((prev) => ({
      sessions: [...prev.sessions, next],
      activeSessionId: next.id,
    }))
    setFilter(null)
    setActiveCitationId(undefined)
    setRailOpen(false)
    focusInput()
  }

  const performDeleteSession = (id: string) => {
    setStore((prev) => {
      const remaining = prev.sessions.filter((session) => session.id !== id)
      const nextSessions = remaining.length ? remaining : [createSession()]
      if (prev.activeSessionId !== id) {
        return { ...prev, sessions: nextSessions }
      }
      const next = [...nextSessions].sort((a, b) => b.updatedAt - a.updatedAt)[0]
      return { sessions: nextSessions, activeSessionId: next.id }
    })
    if (id === activeSessionId) {
      setFilter(null)
      setActiveCitationId(undefined)
      setRailOpen(false)
    }
  }

  const deleteSession = (id: string) => {
    if (busy) return
    const target = sessions.find((session) => session.id === id)
    if (!target) return
    const turns = buildTurns(target.messages).length
    setConfirmRequest({
      title: '删除这个对话？',
      description: '该对话下的全部问答记录将一并删除，删除后无法恢复。',
      confirmLabel: '删除对话',
      preview: {
        label: '对话',
        content: target.title || '新对话',
        meta: turns > 0 ? `${turns} 轮问答` : '暂无问答记录',
      },
      onConfirm: () => {
        setConfirmRequest(null)
        performDeleteSession(id)
      },
    })
  }

  const performClearHistory = () => {
    const next = createSession()
    setStore({ sessions: [next], activeSessionId: next.id })
    setFilter(null)
    setActiveCitationId(undefined)
    setRailOpen(false)
    focusInput()
  }

  const clearHistory = () => {
    if (busy) return
    const nonEmpty = sessions.filter((session) => session.messages.length > 0)
    const totalTurns = sessions.reduce(
      (sum, session) => sum + buildTurns(session.messages).length,
      0,
    )
    setConfirmRequest({
      title: '清空全部对话历史？',
      description: '所有对话及其问答记录都会被删除，删除后无法恢复。',
      confirmLabel: '清空历史',
      preview: {
        label: '影响范围',
        content: `共 ${nonEmpty.length || sessions.length} 个对话`,
        meta: `${totalTurns} 轮问答将一并删除`,
      },
      onConfirm: () => {
        setConfirmRequest(null)
        performClearHistory()
      },
    })
  }

  const performDeleteTurn = (turn: ChatTurn) => {
    const ids = [turn.user?.id, turn.assistant?.id].filter((id): id is string => Boolean(id))
    if (!ids.length) return
    const sessionId = activeSessionId
    if (!sessionId) return
    const removeIds = new Set(ids)
    const remaining = messages.filter((message) => !removeIds.has(message.id))
    setStore((prev) => ({
      ...prev,
      sessions: prev.sessions.map((session) => {
        if (session.id !== sessionId) return session
        const nextMessages = session.messages.filter((message) => !removeIds.has(message.id))
        let nextActive = session.activeAnswerId
        if (
          !nextActive ||
          removeIds.has(nextActive) ||
          !nextMessages.some((message) => message.id === nextActive)
        ) {
          nextActive =
            [...nextMessages]
              .reverse()
              .find((message) => message.role === 'assistant' && message.result)?.id ?? null
        }
        return {
          ...session,
          messages: nextMessages,
          title: deriveTitle(nextMessages),
          updatedAt: Date.now(),
          activeAnswerId: nextActive,
        }
      }),
    }))
    setFilter(null)
    setActiveCitationId(undefined)
    if (!remaining.length) setRailOpen(false)
    showToast('已删除本轮问答')
  }

  const deleteTurn = (turn: ChatTurn) => {
    if (busy) return
    const ids = [turn.user?.id, turn.assistant?.id].filter((id): id is string => Boolean(id))
    if (!ids.length) return
    const previewSource = turn.user?.text || turn.assistant?.question || ''
    const rawPreview = previewSource.replace(/\s+/g, ' ').trim()
    const preview =
      rawPreview.length > 120 ? `${rawPreview.slice(0, 120)}…` : rawPreview
    setConfirmRequest({
      title: '删除这一轮问答？',
      description: '问题和对应回答将一并删除，删除后无法恢复。',
      confirmLabel: '删除本轮',
      preview: {
        label: '问题',
        content: preview || '这一轮问答',
        meta:
          turn.user && turn.assistant
            ? '包含 1 条问题 + 1 条回答'
            : turn.user
              ? '包含 1 条问题'
              : '包含 1 条回答',
      },
      onConfirm: () => {
        setConfirmRequest(null)
        performDeleteTurn(turn)
      },
    })
  }

  const openFullGraph = (focus?: string) => {
    const target = focus || activeResult?.graph?.center.id || activeResult?.graph?.center.label || activeResult?.title || '字节跳动'
    navigate(`/graph?focus=${encodeURIComponent(target)}&depth=auto`)
  }

  if (!user) return null

  const isEmpty = messages.length === 0
  const lastAssistantId = [...messages].reverse().find((message) => message.role === 'assistant')?.id
  const pending = [...messages].reverse().find(
    (message): message is Extract<ChatMessage, { role: 'assistant' }> =>
      message.role === 'assistant' && Boolean(message.pending),
  )
  const liveMessage = pending
    ? pending.status || '正在处理'
    : busy
      ? '正在处理'
      : activeResult
        ? '回答已更新'
        : ''

  const functionBarNode = (
    <FunctionBar
      historyOpen={historyOpen === 'popover'}
      onToggleHistory={() => setHistoryOpen((value) => (value === 'popover' ? null : 'popover'))}
      workspaceOpen={railOpen}
      onToggleWorkspace={() => setRailOpen((value) => !value)}
      todoCount={demo.todoCount}
      noticeUnread={demo.noticeUnread}
      onOpenInbox={() => setInboxOpen(true)}
      onOpenApprovals={() => navigate('/approvals')}
      onOpenDashboard={() => navigate('/dashboard')}
      onQuickAction={(prompt) => {
        setInput(prompt)
        requestAnimationFrame(() => {
          const el = document.getElementById('v5-input') as HTMLTextAreaElement | null
          el?.focus()
          el?.select()
        })
      }}
      canAudit={account.canAudit}
      onOpenAudit={() => setAuditOpen(true)}
      synthetic={account.domain === 'synthetic'}
    />
  )

  return (
    <div className="app-shell">
      <a className="skip-link" href="#v5-main">
        跳到主要内容
      </a>
      <TopBar
        onOpenHistory={() => setHistoryOpen('modal')}
        onLogout={async () => {
          await logout()
          navigate('/login', { replace: true })
        }}
      />

      <div className="shell-body" ref={shellRef}>
        <main
          className="workspace"
          id="v5-main"
          ref={workspaceRef}
          tabIndex={-1}
          aria-busy={busy}
          style={{ ['--rail-width' as string]: `${railWidth}px` }}
        >
          <aside
            className={`chat-sidebar ${sidebarCollapsed ? 'collapsed' : ''}`}
            aria-label="功能侧栏"
          >
            <div className="chat-sidebar-head">
              {!sidebarCollapsed && <span className="chat-sidebar-title">工作台</span>}
              <button
                type="button"
                className="sidebar-collapse-btn"
                onClick={() => setSidebarCollapsed((value) => !value)}
                aria-label={sidebarCollapsed ? '展开侧栏' : '收起侧栏'}
                title={sidebarCollapsed ? '展开侧栏' : '收起侧栏'}
              >
                {sidebarCollapsed ? (
                  <PanelLeftOpen size={16} aria-hidden="true" />
                ) : (
                  <PanelLeftClose size={16} aria-hidden="true" />
                )}
              </button>
            </div>
            {functionBarNode}
          </aside>
          <section className="conversation" aria-label="对话">
            <div className="conversation-scroll" ref={scrollRef}>
              {isEmpty ? (
                <div className="idle">
                  <div className="idle-inner">
                    <span className="eyebrow">ASK ANYTHING</span>
                    <h1>今天想从数据里知道什么？</h1>
                    <p>
                      我会把取数、证据和可视化整理成一个回答；不确定的地方会直接说明。
                    </p>
                    <Composer
                      id="v5-input"
                      value={input}
                      onChange={setInput}
                      onSend={() => send(input)}
                      busy={busy}
                      variant="idle"
                      placeholder="问一个关于公司数据的问题，或说：我要去北京出差3天…"
                    />
                    <div className="suggestions">
                      {(account.domain === 'real' ? REAL_SUGGESTIONS : SUGGESTIONS[account.role]).map((question) => (
                        <button
                          type="button"
                          className="suggestion-chip"
                          key={question}
                          onClick={() => send(question)}
                        >
                          {question}
                          <ArrowUpRight size={13} aria-hidden="true" />
                        </button>
                      ))}
                    </div>
                    <div className="idle-foot">
                      <span>只读查询</span>
                      <span>·</span>
                      <span>权限随角色</span>
                      <span>·</span>
                      <span>结果可回溯</span>
                    </div>
                  </div>
                </div>
              ) : (
                <div className="message-list">
                  {turns.map((turn) => {
                    const userMessage = turn.user
                    const assistantMessage = turn.assistant
                    const questionKey = `question:${turn.key}`
                    const answerKey = `answer:${turn.key}`
                    const answerText = assistantMessage?.result
                      ? answerToPlainText(assistantMessage.result)
                      : ''
                    return (
                      <div className="qa-turn" key={turn.key} data-turn-id={turn.key}>
                        {userMessage && (
                          <div className="message user-message">
                            <div className="user-message-body">
                              <div className="user-bubble">{userMessage.text}</div>
                              <div className="message-actions user-message-actions">
                                <button
                                  type="button"
                                  className={`message-action${copiedKey === questionKey ? ' is-copied' : ''}`}
                                  aria-label={copiedKey === questionKey ? '已复制问题' : '复制问题'}
                                  title="复制问题"
                                  onClick={() => void handleCopy(questionKey, userMessage.text)}
                                >
                                  {copiedKey === questionKey ? (
                                    <Check size={13} aria-hidden="true" />
                                  ) : (
                                    <Copy size={13} aria-hidden="true" />
                                  )}
                                  {copiedKey === questionKey ? '已复制' : '复制'}
                                </button>
                                {!assistantMessage && (
                                  <button
                                    type="button"
                                    className="message-action is-danger"
                                    aria-label="删除这一轮问答"
                                    title={busy ? '回答生成中，暂不能删除' : '删除这一轮问答'}
                                    onClick={() => deleteTurn(turn)}
                                    disabled={busy}
                                  >
                                    <Trash2 size={13} aria-hidden="true" />
                                    删除
                                  </button>
                                )}
                              </div>
                            </div>
                          </div>
                        )}
                        {assistantMessage && (
                          <div
                            className="message assistant-message"
                            data-message-id={assistantMessage.id}
                          >
                            {assistantMessage.pending ? (
                              <div className="answer answer-pending">
                                {assistantMessage.activities && assistantMessage.activities.length > 0 ? (
                                  <ActivityTimeline
                                    steps={assistantMessage.activities}
                                    live
                                    startedAt={assistantMessage.startedAt}
                                  />
                                ) : (
                                  <div className="thinking-line">
                                    <span className="thinking-dot" />
                                    <strong>{assistantMessage.status || '正在处理'}</strong>
                                    {assistantMessage.statusDetail && (
                                      <small>{assistantMessage.statusDetail}</small>
                                    )}
                                  </div>
                                )}
                                <div className="skeleton skeleton-line" />
                                <div className="skeleton skeleton-line short" />
                                <div className="skeleton skeleton-card" />
                              </div>
                            ) : assistantMessage.cancelled ? (
                              <div className="answer answer-cancelled">
                                <ThinkingLog message={assistantMessage} />
                                <div className="cancelled-banner" role="status">
                                  <span className="cancelled-mark" aria-hidden="true">
                                    <Square size={9} fill="currentColor" />
                                  </span>
                                  <div className="cancelled-copy">
                                    <strong>已停止生成</strong>
                                    <small>这次回答已中断，可以重新提问或继续追问。</small>
                                  </div>
                                  <button
                                    type="button"
                                    className="primary-ghost"
                                    onClick={() => regenerate(assistantMessage.id)}
                                    disabled={busy}
                                  >
                                    <RotateCcw size={13} aria-hidden="true" />
                                    重新提问
                                  </button>
                                </div>
                              </div>
                            ) : assistantMessage.error ? (
                              <div className="answer answer-error">
                                <strong>查询失败</strong>
                                <p>{assistantMessage.error}</p>
                                <button
                                  type="button"
                                  className="primary-ghost"
                                  onClick={() => regenerate(assistantMessage.id)}
                                  disabled={busy}
                                >
                                  重试
                                </button>
                              </div>
                            ) : assistantMessage.result ? (
                              <>
                                <ThinkingLog message={assistantMessage} />
                                {assistantMessage.uiExpected && !assistantMessage.uiFailed ? (
                                  <OpenUIAnswer
                                    result={assistantMessage.result}
                                    ui={assistantMessage.ui || ''}
                                    streaming={Boolean(assistantMessage.uiStreaming)}
                                    onCitation={(id) => openCitationFrom(assistantMessage.id, id)}
                                    onAsk={send}
                                    onOpenWorkbench={() => openWorkbenchFor(assistantMessage.id)}
                                    onOpenGraph={() => openGraphFor(assistantMessage.id)}
                                    onRegenerate={
                                      assistantMessage.id === lastAssistantId && !busy
                                        ? () => regenerate(assistantMessage.id)
                                        : undefined
                                    }
                                    filter={assistantMessage.id === effectiveActiveId ? filter : null}
                                    onFilterChange={(next) =>
                                      handleFilterChange(assistantMessage.id, next)
                                    }
                                  />
                                ) : (
                                  <AnswerView
                                    result={assistantMessage.result}
                                    onCitation={(id) => openCitationFrom(assistantMessage.id, id)}
                                    onAsk={send}
                                    onOpenWorkbench={() => openWorkbenchFor(assistantMessage.id)}
                                    onRegenerate={
                                      assistantMessage.id === lastAssistantId && !busy
                                        ? () => regenerate(assistantMessage.id)
                                        : undefined
                                    }
                                    filter={assistantMessage.id === effectiveActiveId ? filter : null}
                                    onFilterChange={(next) =>
                                      handleFilterChange(assistantMessage.id, next)
                                    }
                                  />
                                )}
                                {assistantMessage.result.approvalDraft && (
                                  <ApprovalDraftCard draft={assistantMessage.result.approvalDraft} />
                                )}
                              </>
                            ) : null}
                            <div className="message-actions assistant-message-actions">
                              {answerText && (
                                <button
                                  type="button"
                                  className={`message-action${copiedKey === answerKey ? ' is-copied' : ''}`}
                                  aria-label={copiedKey === answerKey ? '已复制回答' : '复制回答'}
                                  title="复制回答"
                                  onClick={() => void handleCopy(answerKey, answerText)}
                                >
                                  {copiedKey === answerKey ? (
                                    <Check size={13} aria-hidden="true" />
                                  ) : (
                                    <Copy size={13} aria-hidden="true" />
                                  )}
                                  {copiedKey === answerKey ? '已复制' : '复制回答'}
                                </button>
                              )}
                              <button
                                type="button"
                                className="message-action is-danger"
                                aria-label="删除这一轮问答"
                                title={busy ? '回答生成中，暂不能删除' : '删除这一轮问答'}
                                onClick={() => deleteTurn(turn)}
                                disabled={busy}
                              >
                                <Trash2 size={13} aria-hidden="true" />
                                删除
                              </button>
                            </div>
                          </div>
                        )}
                      </div>
                    )
                  })}
                  <div ref={endRef} />
                </div>
              )}
            </div>

            {!isEmpty && (
              <div className="composer-dock">
                <Composer
                  id="v5-input"
                  value={input}
                  onChange={setInput}
                  onSend={() => send(input)}
                  onStop={stopStream}
                  stopping={stopping}
                  busy={busy}
                  placeholder="继续问，或说：我要去北京出差3天…"
                />
              </div>
            )}
          </section>

          {railOpen && (
            <>
              <div
                className="resize-handle"
                role="separator"
                aria-label="调整工作区宽度"
                aria-orientation="vertical"
                aria-valuemin={RAIL_MIN}
                aria-valuemax={Math.max(
                  RAIL_MIN,
                  Math.round((workspaceRef.current?.getBoundingClientRect().width ?? window.innerWidth) - RAIL_HANDLE - RAIL_MIN_CONVERSATION),
                )}
                aria-valuenow={Math.round(railWidth)}
                tabIndex={0}
                onKeyDown={(event) => {
                  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
                  event.preventDefault()
                  setRailWidth((value) =>
                    clampRailWidth(value + (event.key === 'ArrowLeft' ? 24 : -24)),
                  )
                }}
                onDoubleClick={() => {
                  const width = workspaceRef.current?.getBoundingClientRect().width ?? window.innerWidth
                  setRailWidth(clampRailWidth(Math.round(width * 0.42)))
                }}
                onPointerDown={(event) => {
                  dragRef.current = 'rail'
                  document.body.classList.add('is-resizing')
                  document.body.dataset.resize = 'rail'
                  event.preventDefault()
                }}
              >
                <span />
              </div>
              <div className="workbench-shell">
                <Workbench
                  result={activeResult}
                  tab={railTab}
                  onTab={setRailTab}
                  activeCitationId={activeCitationId}
                  onCitation={openCitation}
                  onClose={() => setRailOpen(false)}
                  onOpenGraph={openFullGraph}
                  filter={filter}
                  onFilterChange={(next) => handleFilterChange(effectiveActiveId ?? '', next)}
                />
              </div>
            </>
          )}
        </main>
      </div>

      <ConfirmDialog
        open={Boolean(confirmRequest)}
        title={confirmRequest?.title || ''}
        description={confirmRequest?.description || ''}
        confirmLabel={confirmRequest?.confirmLabel}
        preview={confirmRequest?.preview}
        onCancel={() => setConfirmRequest(null)}
        onConfirm={() => confirmRequest?.onConfirm()}
      />

      {historyOpen === 'popover' && (
        <div className="history-popover-layer" role="dialog" aria-label="历史对话">
          <button
            type="button"
            className="history-popover-backdrop"
            aria-label="关闭历史对话"
            onClick={() => setHistoryOpen(null)}
          />
          <div className="history-popover-card" ref={historyPopoverRef}>
            <HistoryPanel
              sessions={sessions}
              activeSessionId={activeSessionId}
              busy={busy}
              onSelect={selectSession}
              onNew={() => {
                newSession()
                setHistoryOpen(null)
              }}
              onDelete={deleteSession}
              onClear={clearHistory}
              onClose={closeHistory}
            />
          </div>
        </div>
      )}

      {historyOpen === 'modal' && (
        <div className="modal-overlay" role="presentation" onClick={() => setHistoryOpen(null)}>
          <div className="modal-card history-modal" ref={historyModalRef} role="dialog" aria-modal="true" aria-label="历史对话管理" onClick={(event) => event.stopPropagation()}>
            <HistoryPanel
              sessions={sessions}
              activeSessionId={activeSessionId}
              busy={busy}
              variant="modal"
              onSelect={selectSession}
              onNew={() => {
                newSession()
                setHistoryOpen(null)
              }}
              onDelete={deleteSession}
              onClear={clearHistory}
              onClose={closeHistory}
            />
          </div>
        </div>
      )}

      <InboxDrawer
        open={inboxOpen}
        uid={account.uid}
        onClose={() => setInboxOpen(false)}
        onOpenApproval={(requestId) => {
          setInboxOpen(false)
          navigate(`/approvals?id=${encodeURIComponent(requestId)}`)
        }}
      />
      {account.canAudit && (
        <AuditDrawer open={auditOpen} uid={account.uid} onClose={() => setAuditOpen(false)} />
      )}

      <div
        className={`copy-toast${toast ? ' show' : ''}${toast?.tone === 'error' ? ' is-error' : ''}`}
        role="status"
        aria-live="polite"
        aria-atomic="true"
      >
        {toast?.tone !== 'error' && <Check size={13} aria-hidden="true" />}
        <span>{toast?.text || ''}</span>
      </div>

      <div className="sr-only" role="status" aria-live="polite" aria-atomic="true">
        {liveMessage}
      </div>
    </div>
  )
}
