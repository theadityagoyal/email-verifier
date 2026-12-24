const root = (import.meta.env?.VITE_API_URL || '').replace(/\/$/, '').replace(/\/api\/v1$/, '') + '/api/v1'

export function sessionHeaders() {
  const token = sessionStorage.getItem('workspaceToken')
  return token ? { Authorization: 'Bearer ' + token } : {}
}

export function forgetSession() {
  sessionStorage.removeItem('workspaceToken')
  sessionStorage.removeItem('adminToken')
  localStorage.removeItem('adminToken')
  window.location.replace('/login')
}

export function checkSession(response) {
  // A separate admin challenge must not end the dashboard session.
  if (response.status === 401 && response.headers.get('www-authenticate') === 'Bearer') forgetSession()
}

export async function workspaceFetch(url, options = {}) {
  const response = await fetch(url, { ...options, headers: { ...sessionHeaders(), ...options.headers } })
  checkSession(response)
  return response
}

export async function auth(action, payload) {
  const response = await workspaceFetch(root + '/auth/' + action, {
    method: payload || action === 'logout' ? 'POST' : 'GET',
    headers: payload ? { 'Content-Type': 'application/json' } : {},
    body: payload && JSON.stringify(payload),
    signal: AbortSignal.timeout(12000),
    cache: 'no-store',
  })
  if (response.status === 204) return
  const data = await response.json()
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Check your login details.')
  return data
}
