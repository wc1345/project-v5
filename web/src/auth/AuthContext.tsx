import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react'
import * as api from '../api/client'
import type { User } from '../api/types'

interface AuthState {
  user: User | null
  loading: boolean
  login: (username: string, password: string) => Promise<User>
  logout: () => Promise<void>
}

const AuthContext = createContext<AuthState | null>(null)

export function AuthProvider({ children }: { children: ReactNode }) {
  const [user, setUser] = useState<User | null>(() => {
    try {
      const raw = localStorage.getItem(api.USER_KEY)
      return raw ? (JSON.parse(raw) as User) : null
    } catch {
      return null
    }
  })
  const [loading, setLoading] = useState(true)

  useEffect(() => {
    let cancelled = false
    const token = api.getToken()
    if (!token) {
      setLoading(false)
      return
    }
    api.me()
      .then((next) => {
        if (cancelled) return
        setUser(next)
        localStorage.setItem(api.USER_KEY, JSON.stringify(next))
      })
      .catch(() => {
        if (cancelled) return
        api.clearToken()
        setUser(null)
      })
      .finally(() => {
        if (!cancelled) setLoading(false)
      })
    return () => {
      cancelled = true
    }
  }, [])

  const login = useCallback(async (username: string, password: string) => {
    const out = await api.login(username, password)
    api.setToken(out.token)
    localStorage.setItem(api.USER_KEY, JSON.stringify(out.user))
    setUser(out.user)
    return out.user
  }, [])

  const logout = useCallback(async () => {
    try {
      await api.logout()
    } catch {
      // token 已失效也照常退出
    }
    api.clearToken()
    setUser(null)
  }, [])

  const value = useMemo(
    () => ({ user, loading, login, logout }),
    [user, loading, login, logout],
  )

  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>
}

export function useAuth(): AuthState {
  const ctx = useContext(AuthContext)
  if (!ctx) throw new Error('useAuth 必须在 AuthProvider 内使用')
  return ctx
}
