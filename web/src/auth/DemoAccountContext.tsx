import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react'
import { useAuth } from './AuthContext'
import {
  DEFAULT_REAL_ACCOUNT_UID,
  DEMO_ACCOUNTS,
  findAccountByLogin,
  findDemoAccount,
  loadDemoAccountUid,
  saveDemoAccountUid,
  type DemoAccount,
} from '../lib/demoAccounts'

interface DemoAccountState {
  account: DemoAccount
  accounts: DemoAccount[]
  switchAccount: (uid: string) => Promise<void>
}

const DemoAccountContext = createContext<DemoAccountState | null>(null)

function resolveAccountUid(user: { uid?: string; username?: string; role?: string } | null): string {
  if (!user) return ''
  if (user.uid) {
    const byUid = DEMO_ACCOUNTS.find((item) => item.uid === user.uid)
    if (byUid) return byUid.uid
  }
  const loginKey = user.username || ''
  const byLogin = findAccountByLogin(loginKey, user.role as never)
  return byLogin?.uid || ''
}

export function DemoAccountProvider({ children }: { children: ReactNode }) {
  const { user, login } = useAuth()
  const username = user?.username || 'guest'
  const [uid, setUid] = useState<string>(() => {
    if (!user) return ''
    return resolveAccountUid(user) || loadDemoAccountUid(username) || DEFAULT_REAL_ACCOUNT_UID
  })

  useEffect(() => {
    if (!user) {
      setUid('')
      return
    }
    const resolved = resolveAccountUid(user)
    if (resolved) {
      setUid(resolved)
      if (user.username && user.domain) saveDemoAccountUid(user.username, resolved)
      return
    }
    setUid((prev) => prev || loadDemoAccountUid(username) || DEFAULT_REAL_ACCOUNT_UID)
  }, [user, username])

  const switchAccount = useCallback(
    async (nextUid: string) => {
      const target = findDemoAccount(nextUid)
      setUid(target.uid)
      if (user?.username) saveDemoAccountUid(user.username, target.uid)
      // 统一走登录接口切换（真实后端 / mock 均支持演示密码 Demo12345）；失败时保留本地 UI 切换
      try {
        await login(target.uid, 'Demo12345')
      } catch {
        // mock/离线环境无该账号时保持本地演示切换
      }
    },
    [login, user],
  )

  const account = useMemo(() => findDemoAccount(uid || DEMO_ACCOUNTS[0].uid), [uid])

  const value = useMemo(
    () => ({ account, accounts: DEMO_ACCOUNTS, switchAccount }),
    [account, switchAccount],
  )
  return <DemoAccountContext.Provider value={value}>{children}</DemoAccountContext.Provider>
}

export function useDemoAccount(): DemoAccountState {
  const ctx = useContext(DemoAccountContext)
  if (!ctx) throw new Error('useDemoAccount 必须在 DemoAccountProvider 内使用')
  return ctx
}
