import { byokState } from './stores/byok'

export interface ApiError {
  status: number
  code: string
  message: string
  details?: any
  requestId?: string
}

let activeProjectId: number | null = null

export function setActiveProjectId(pid: number | null) {
  activeProjectId = pid
}

export function getActiveProjectId(): number | null {
  return activeProjectId
}

/**
 * Unified HTTP/JSON client using HttpOnly SameSite=Strict session cookies (`credentials: 'include'`).
 * Zero JWT storage in sessionStorage/localStorage.
 */
export async function apiFetch<T = any>(
  path: string,
  options: RequestInit & { attachByok?: boolean } = {}
): Promise<T> {
  const { attachByok = false, ...fetchOpts } = options
  const headers = new Headers(fetchOpts.headers || {})

  if (activeProjectId !== null && !headers.has('X-Project-ID')) {
    headers.set('X-Project-ID', String(activeProjectId))
  }

  // Only forward BYOK headers on explicit LLM/review calls, and NEVER send baseUrl without apiKey
  if (attachByok && byokState.apiKey.trim()) {
    headers.set('X-LLM-API-Key', byokState.apiKey.trim())
    if (byokState.baseUrl.trim()) {
      headers.set('X-LLM-Base-URL', byokState.baseUrl.trim())
    }
    if (byokState.model.trim()) {
      headers.set('X-LLM-Model', byokState.model.trim())
    }
  }

  if (!(fetchOpts.body instanceof FormData) && fetchOpts.body && !headers.has('Content-Type')) {
    headers.set('Content-Type', 'application/json')
  }

  const resp = await fetch(path, {
    ...fetchOpts,
    headers,
    credentials: 'include',
  })
  const requestId = resp.headers.get('X-Request-ID') || ''

  if (!resp.ok) {
    let errBody: any = null
    try {
      errBody = await resp.json()
    } catch {
      errBody = null
    }
    const errObj: ApiError = {
      status: resp.status,
      code: errBody?.error?.code || `HTTP_${resp.status}`,
      message: errBody?.error?.message || resp.statusText || '请求失败',
      details: errBody?.error?.details,
      requestId: errBody?.error?.request_id || requestId,
    }
    throw errObj
  }

  const ct = resp.headers.get('content-type') || ''
  if (ct.includes('application/json')) {
    return (await resp.json()) as T
  }
  return (await resp.blob()) as unknown as T
}
