import { ApiError, apiFetch } from './client'
import { demoPolicySearch, type PolicyHit } from '../lib/demoPolicies'

/**
 * 制度检索：优先调用后端真实制度检索（v5_real）；后端未接入/接口不存在时回退本地真实制度脱敏摘录。
 */
export async function searchPolicies(query: string): Promise<{ items: PolicyHit[]; fallback: boolean }> {
  const q = query.trim()
  if (!q) return { items: [], fallback: false }
  try {
    const data = await apiFetch<{ items?: PolicyHit[] } | PolicyHit[]>(
      `/api/policies/search?q=${encodeURIComponent(q)}`,
    )
    const items = Array.isArray(data) ? data : data.items || []
    return { items, fallback: false }
  } catch (err) {
    if (err instanceof ApiError && (err.status === 404 || err.status === 405 || err.status === 501 || err.status === 0)) {
      return { items: demoPolicySearch(q), fallback: true }
    }
    throw err
  }
}
