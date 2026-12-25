import { useEffect, useRef, useState } from 'react'
import {
  BarChart3,
  BookOpen,
  ChevronDown,
  ClipboardCheck,
  History,
  ListTodo,
  PanelRightClose,
  PanelRightOpen,
  Plus,
  Search,
  ShieldCheck,
} from 'lucide-react'
import { REQUEST_MENU } from '../lib/demoAccounts'
import { searchPolicies } from '../api/policies'
import type { PolicyHit } from '../lib/demoPolicies'

interface Props {
  historyOpen?: boolean
  onToggleHistory: () => void
  workspaceOpen: boolean
  onToggleWorkspace: () => void
  todoCount: number
  noticeUnread?: number
  onOpenInbox: () => void
  onOpenApprovals: () => void
  onOpenDashboard?: () => void
  onQuickAction: (prompt: string) => void
  canAudit?: boolean
  onOpenAudit?: () => void
  synthetic?: boolean
}

const QUICK_POLICY = ['出差住宿标准', '出差审批流程', '差旅请款上限', '资金调拨审批']

export function FunctionBar({
  historyOpen,
  onToggleHistory,
  workspaceOpen,
  onToggleWorkspace,
  todoCount,
  noticeUnread = 0,
  onOpenInbox,
  onOpenApprovals,
  onOpenDashboard,
  onQuickAction,
  canAudit,
  onOpenAudit,
  synthetic,
}: Props) {
  const [openMenu, setOpenMenu] = useState<'request' | 'policy' | null>(null)
  const [policyText, setPolicyText] = useState('')
  const [policyLoading, setPolicyLoading] = useState(false)
  const [policyError, setPolicyError] = useState('')
  const [policyResults, setPolicyResults] = useState<PolicyHit[] | null>(null)
  const [policyFallback, setPolicyFallback] = useState(false)
  const rootRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    if (!openMenu) return
    const onPointerDown = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpenMenu(null)
    }
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setOpenMenu(null)
    }
    document.addEventListener('pointerdown', onPointerDown)
    document.addEventListener('keydown', onKeyDown)
    return () => {
      document.removeEventListener('pointerdown', onPointerDown)
      document.removeEventListener('keydown', onKeyDown)
    }
  }, [openMenu])

  const runPolicySearch = async (value: string) => {
    const query = value.trim()
    if (!query || policyLoading) return
    setPolicyLoading(true)
    setPolicyError('')
    try {
      const out = await searchPolicies(query)
      setPolicyResults(out.items)
      setPolicyFallback(out.fallback)
    } catch (err) {
      setPolicyError(err instanceof Error ? err.message : '制度检索失败')
      setPolicyResults(null)
    } finally {
      setPolicyLoading(false)
    }
  }

  const askPolicy = (value: string) => {
    const query = value.trim()
    if (!query) return
    setPolicyText(query)
    void runPolicySearch(query)
  }

  return (
    <div className="function-bar" ref={rootRef} role="toolbar" aria-label="工作区功能">
      <div className="function-bar-group">
        <button
          type="button"
          className={`function-btn ${historyOpen ? 'is-on' : ''}`}
          onClick={onToggleHistory}
          aria-haspopup="dialog"
          aria-expanded={Boolean(historyOpen)}
          aria-label="历史对话"
        >
          <History size={14} aria-hidden="true" />
          <span className="fn-label">历史对话</span>
        </button>

        <button
          type="button"
          className={`function-btn ${workspaceOpen ? 'is-on' : ''}`}
          onClick={onToggleWorkspace}
          aria-pressed={workspaceOpen}
          aria-label="工作区"
        >
          {workspaceOpen ? <PanelRightClose size={14} aria-hidden="true" /> : <PanelRightOpen size={14} aria-hidden="true" />}
          <span className="fn-label">工作区</span>
        </button>

        {!synthetic && onOpenDashboard && (
          <button type="button" className="function-btn" onClick={onOpenDashboard} aria-label="真实看板">
            <BarChart3 size={14} aria-hidden="true" />
            <span className="fn-label">真实看板</span>
          </button>
        )}

        {!synthetic && (
          <>
            <button
              type="button"
              className="function-btn has-badge"
              onClick={onOpenInbox}
              title={noticeUnread > 0 ? `待审批 ${todoCount} 条 · 未读通知 ${noticeUnread} 条` : `待审批 ${todoCount} 条`}
              aria-label="待办"
            >
              <ListTodo size={14} aria-hidden="true" />
              <span className="fn-label">待办</span>
              {todoCount > 0 && <span className="fn-badge">{todoCount > 99 ? '99+' : todoCount}</span>}
              {noticeUnread > 0 && <span className="fn-dot" aria-label={`有 ${noticeUnread} 条未读通知`} />}
            </button>

            <button type="button" className="function-btn" onClick={onOpenApprovals} aria-label="审批中心">
              <ClipboardCheck size={14} aria-hidden="true" />
              <span className="fn-label">审批中心</span>
            </button>

            <div className="function-popover-anchor">
              <button
                type="button"
                className={`function-btn ${openMenu === 'request' ? 'is-on' : ''}`}
                onClick={() => setOpenMenu((value) => (value === 'request' ? null : 'request'))}
                aria-haspopup="menu"
                aria-expanded={openMenu === 'request'}
                aria-label="发起申请"
              >
                <Plus size={14} aria-hidden="true" />
                <span className="fn-label">发起申请</span>
                <ChevronDown size={12} aria-hidden="true" />
              </button>
              {openMenu === 'request' && (
                <div className="function-popover request-popover" role="menu" aria-label="发起申请">
                  <span className="popover-title">选择申请类型（自动填入指令，可再编辑）</span>
                  <div className="request-menu-grid">
                    {REQUEST_MENU.map((item) => (
                      <button
                        type="button"
                        role="menuitem"
                        key={item.kind}
                        className="request-menu-item"
                        onClick={() => {
                          onQuickAction(item.prompt)
                          setOpenMenu(null)
                        }}
                      >
                        {item.label}
                      </button>
                    ))}
                  </div>
                  <p className="popover-note">制度未覆盖的场景（如业务招待费、公章）将提示“制度缺口，转人工”。</p>
                </div>
              )}
            </div>
          </>
        )}

        {!synthetic && (
        <div className="function-popover-anchor">
          <button
            type="button"
            className={`function-btn ${openMenu === 'policy' ? 'is-on' : ''}`}
            onClick={() => setOpenMenu((value) => (value === 'policy' ? null : 'policy'))}
            aria-haspopup="dialog"
            aria-expanded={openMenu === 'policy'}
            aria-label="制度检索"
          >
            <BookOpen size={14} aria-hidden="true" />
            <span className="fn-label">制度检索</span>
          </button>
          {openMenu === 'policy' && (
            <div className="function-popover policy-popover" role="dialog" aria-label="制度检索">
              <span className="popover-title">检索真实制度（带条款引用）</span>
              <form
                className="policy-search-row"
                onSubmit={(event) => {
                  event.preventDefault()
                  askPolicy(policyText)
                }}
              >
                <Search size={14} aria-hidden="true" />
                <input
                  value={policyText}
                  onChange={(event) => setPolicyText(event.target.value)}
                  placeholder="例如：出差住宿标准"
                  aria-label="制度检索关键词"
                  autoFocus
                />
                <button type="submit" className="policy-search-submit" disabled={!policyText.trim() || policyLoading}>
                  {policyLoading ? '检索中…' : '查询'}
                </button>
              </form>
              <div className="policy-quick-list">
                {QUICK_POLICY.map((item) => (
                  <button type="button" key={item} className="policy-quick-chip" onClick={() => askPolicy(item)} disabled={policyLoading}>
                    {item}
                  </button>
                ))}
              </div>
              {policyError && <p className="policy-error">{policyError}</p>}
              {policyResults && (
                <div className="policy-results" aria-live="polite">
                  {policyResults.length ? (
                    policyResults.map((hit, index) => (
                      <div className="policy-result-item" key={`${hit.doc}-${hit.clause}-${index}`}>
                        <strong>《{hit.doc}》{hit.clause}</strong>
                        <p>“{hit.quote}”</p>
                      </div>
                    ))
                  ) : (
                    <p className="policy-empty">未在真实制度中找到依据，不编造回答；可联系制度归口或补充关键词。</p>
                  )}
                  {policyFallback && policyResults.length > 0 && (
                    <p className="popover-note">当前为本地真实制度脱敏摘录；接入后端检索后自动切换。</p>
                  )}
                </div>
              )}
              <p className="popover-note">只依据真实制度回答；无依据或制度缺口会明确说明，不编造。</p>
            </div>
          )}
        </div>
        )}

        {canAudit && onOpenAudit && (
          <button type="button" className="function-btn" onClick={onOpenAudit} aria-label="审计 / A2A">
            <ShieldCheck size={14} aria-hidden="true" />
            <span className="fn-label">审计 / A2A</span>
          </button>
        )}
      </div>
    </div>
  )
}
