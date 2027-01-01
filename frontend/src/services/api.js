import axios from 'axios'
import { sessionHeaders, checkSession, workspaceFetch } from './session'

const isDevelopment = () => {
  return import.meta.env.MODE === 'development'
}

// Single axios instance with interceptors, retry queue, and method overrides
const apiEnhanced = axios.create({
  baseURL: (import.meta.env.VITE_API_URL || '').replace(/\/$/, '').replace(/\/api\/v1$/, '') + '/api/v1',
  timeout: 65000,  // allow the 55s inner and 60s outer proxies to report errors first
})

// Request interceptor
apiEnhanced.interceptors.request.use(
  (config) => {
    Object.assign(config.headers, sessionHeaders())
    if (isDevelopment()) {
      console.debug(`[API Request] ${config.method.toUpperCase()}`)
    }
    return config
  },
  (error) => {
    return Promise.reject(error)
  }
)

// Response interceptor
apiEnhanced.interceptors.response.use(
  (response) => {
    if (isDevelopment()) {
      console.debug(`[API Response] ${response.config.method.toUpperCase()}`, {
        status: response.status,
      })
    }
    return response
  },
  (error) => {
    if (isDevelopment()) {
      console.error(`[API Error] ${error.config?.method?.toUpperCase() || 'UNKNOWN'}`, {
        status: error.response?.status,
        code: error.code,
      })
    }

    if (error.response) {
      checkSession(error.response)
      const message =
        error.response.data?.detail ||
        error.response.data?.message ||
        error.response.data?.error ||
        `HTTP ${error.response.status}: ${error.response.statusText}`

      const enhancedError = new Error(message)
      enhancedError.status = error.response.status
      return Promise.reject(enhancedError)
    } else if (error.request) {
      const enhancedError = new Error('Network error: No response received')
      enhancedError.code = 'NETWORK_ERROR'
      return Promise.reject(enhancedError)
    } else {
      const enhancedError = new Error(error.message || 'Request failed')
      enhancedError.code = 'REQUEST_ERROR'
      return Promise.reject(enhancedError)
    }
  }
)

// Retry queue for GET requests (idempotent)
const retryQueue = new Map()

const getRetryKey = (config) => {
  if ((config.method || 'get').toLowerCase() !== 'get') return null

  const base = config.baseURL
    ? new URL(config.baseURL, window.location.origin).href
    : window.location.origin

  const url = new URL(config.url, base)

  if (config.params) {
    Object.entries(config.params).forEach(([key, value]) => {
      if (value !== undefined && value !== null && value !== '') {
        url.searchParams.set(key, value)
      }
    })
  }

  url.searchParams.delete('_t')

  return `${config.method}:${url.toString()}`
}

const axiosRequest = async (config) => {
  const retryKey = getRetryKey({ ...config, baseURL: apiEnhanced.defaults.baseURL })

  if (config.signal) return apiEnhanced.request(config)
  if (retryKey && retryQueue.has(retryKey)) {
    return retryQueue.get(retryKey)
  }

  const promise = apiEnhanced.request(config)
    .then(response => {
      if (retryKey) retryQueue.delete(retryKey)
      return response
    })
    .catch(error => {
      if (retryKey) retryQueue.delete(retryKey)
      throw error
    })

  if (retryKey) {
    retryQueue.set(retryKey, promise)
  }

  return promise
}

// Override instance methods to use the retry queue
apiEnhanced.get = (url, config) => axiosRequest({ ...config, method: 'get', url })
apiEnhanced.post = (url, data, config) => axiosRequest({ ...config, method: 'post', url, data })
apiEnhanced.put = (url, data, config) => axiosRequest({ ...config, method: 'put', url, data })
apiEnhanced.delete = (url, config) => axiosRequest({ ...config, method: 'delete', url })

import { getStatusBucket } from '@/utils/statusBucket';

const normalizeStatus = (email) => {
  // Use the same bucket logic as backend's bucket_case()
  // Backend: disposable -> unsafe; safe + catch_all -> risky
  return getStatusBucket({
    status: email.status,
    disposable: email.disposable,
    role_based: email.role_based,
    catch_all: email.catch_all,
  });
}

const normalizeEmail = (email) => ({
  ...email,
  normalized_status: normalizeStatus(email),
})


// ── Verification ─────────────────────────────────────────────────────────────

export const verifyEmail = (email, forceFresh = false) =>
  apiEnhanced.post('/verify-email', { email }, { params: { force_fresh: forceFresh } }).then((r) => normalizeEmail(r.data))

export const readVerificationStatus = (email, signal) =>
  apiEnhanced.post('/verify-email/status', { email }, { signal }).then(({data}) =>
    data.row ? {...data, row:normalizeEmail(data.row)} : data)

export const previewBulk = (file) => {
  const form = new FormData()
  form.append('file',file)
  return apiEnhanced.post('/bulk-preview',form,{headers:{'Content-Type':'multipart/form-data'}}).then(r=>r.data)
}

export const bulkUpload = (file, forceFresh = false, splitMultiple = false) => {
  const form = new FormData()
  form.append('file', file)
  return apiEnhanced.post('/bulk-upload', form, {
    headers: { 'Content-Type': 'multipart/form-data' },
    params: { force_fresh: forceFresh, split_multiple: splitMultiple },
  }).then((r) => r.data)
}

// ── Jobs ───────────────────────────────────────────────────────────────────

export const liveStatus = signal =>
  apiEnhanced.get('/dashboard/live', {signal, timeout:10000}).then(r=>r.data)

export const getJobRetries = (jobId,signal) =>
  apiEnhanced.get('/jobs/'+encodeURIComponent(jobId)+'/retries',{signal}).then(r=>r.data)

export const getJobActivity = (jobId, params, signal) =>
  apiEnhanced.get('/jobs/'+encodeURIComponent(jobId)+'/activity', {params,signal}).then(r=>r.data)

export const getJobStatus = (jobId) =>
  apiEnhanced.get(`/jobs/${encodeURIComponent(jobId)}`).then((r) => r.data)

export const listJobs = (params, signal) =>
  apiEnhanced.get('/jobs', { params, signal }).then((r) => r.data)

// filter: 'all' | 'safe' | 'risky' | 'unsafe'
export const exportJobResults = (jobId, filter = 'all') =>
  `${apiEnhanced.defaults.baseURL}/jobs/${jobId}/export${filter && filter !== 'all' ? `?filter=${filter}` : ''}`

export async function downloadJobResults(jobId, filter, filename) {
  const latest = filter === 'latest'
  const url = latest ? exportJobResults(jobId)+'?latest=true' : exportJobResults(jobId, filter)
  const response = await workspaceFetch(url, {cache:'no-store'})
  if (!response.ok) {
    const error = new Error('Download failed. Please retry.')
    error.status = response.status
    throw error
  }
  const missing = response.headers.get('X-Original-Available') === 'no'
  const available = Number(response.headers.get('X-Available-Results'))
  const total = Number(response.headers.get('X-Job-Total'))
  const stem = (filename || 'upload').replace(/\.(csv|xlsx?)$/i,'')
  const prefix = filter === 'all' ? '' : filter+'_'
  const href = URL.createObjectURL(await response.blob())
  const link = document.createElement('a')
  link.href = href
  link.download = prefix+(missing?'results_only_':'verified_')+stem+'.csv'
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(()=>URL.revokeObjectURL(href),30000)
  return {missing,available,total}
}

export const restoreJobOriginal = (jobId,file) => {
  const body = new FormData()
  body.append('file',file)
  return apiEnhanced.post('/jobs/'+jobId+'/original',body)
}

export async function deleteJob(jobId) {
  const url = '/jobs/' + encodeURIComponent(jobId)
  let response = await apiEnhanced.delete(url, {params:{allow_pending:true}})
  while (response.status === 202) {
    response = await apiEnhanced.get(url + '/deletion')
  }
  return response.data
}

// Requests graceful cancellation of an in-progress/pending job. Backend only
// flips a `cancel_requested` flag — the job's status becomes 'cancelled'
// asynchronously once the background worker observes it (poll getJobStatus).
export const cancelJob = (jobId) =>
  apiEnhanced.post(`/jobs/${jobId}/cancel`).then((r) => r.data)

// Retry a failed or pending bulk job. Resets job to 'processing' and re-queues
// with the same file/params.
export const retryJob = (jobId) =>
  apiEnhanced.post(`/jobs/${jobId}/retry`).then((r) => r.data)

// ── Dashboard ────────────────────────────────────────────────────────────────

export const getOverview = signal => apiEnhanced.get('/dashboard/overview', {signal}).then(r => r.data)
export const getActivity = (days,signal) => apiEnhanced.get('/dashboard/activity', { params: { days }, signal }).then(r => r.data)

export const getSmtpHealth = signal =>
  apiEnhanced.get('/admin/smtp-health', {signal}).then(r=>r.data)

export const getProviderMetrics = signal =>
  apiEnhanced.get('/emails/provider-metrics', {signal}).then(r => r.data)

export const saveDelivery = (row, outcome) =>
  apiEnhanced.post('/emails/feedback', {email:row.email, verified_at:row.verified_at, outcome})

export const getEmailRows = (params, signal) =>
  apiEnhanced.get('/emails/rows', { params, signal }).then(r => r.data.map(normalizeEmail))

export const getEmailInsights = (params, signal) =>
  apiEnhanced.get('/emails/insights', { params, signal }).then(r => r.data)

export const deleteEmail = (email) =>
  apiEnhanced.delete('/emails', { params: { email } }).then((r) => r.data)

export const exportEmails = (params) => {
  const qs = new URLSearchParams(Object.entries(params).filter(([, v]) => v != null && v !== '')).toString()
  return `${apiEnhanced.defaults.baseURL}/emails/export?${qs}`
}

// FIX (audit #31): fetch+blob download with real error handling instead of
// a bare window.open() on a GET URL, which silently fails with a blank tab
// on server errors.
async function saveExport(url, filename) {
  // Stream into a user-selected file where available. Preserve the existing
  // download and HTTP error handling on browsers without the file API.
  let handle
  if (window.showSaveFilePicker && window.isSecureContext) {
    try {
      handle = await window.showSaveFilePicker({ suggestedName: filename })
    } catch (error) {
      if (error.name === 'AbortError') return
      if (error.name !== 'SecurityError') throw error
    }
  }
  const response = await workspaceFetch(url)
  if (!response.ok) throw new Error(`Export failed (HTTP ${response.status})`)
  if (handle && response.body) {
    await response.body.pipeTo(await handle.createWritable())
    return
  }
  const href = URL.createObjectURL(await response.blob())
  const link = document.createElement('a')
  link.href = href
  link.download = filename
  document.body.appendChild(link)
  link.click()
  link.remove()
  setTimeout(() => URL.revokeObjectURL(href), 1000)
}

export const downloadEmailsExport = (params) =>
  saveExport(exportEmails(params), (params.preset || 'emails') + '-export.csv')

export const toolRequest = (path, method='get', data) =>
  apiEnhanced({url:'/tools/'+path,method,data}).then(response=>response.data)
export const downloadComparison = params =>
  saveExport(apiEnhanced.defaults.baseURL+'/tools/compare?'+new URLSearchParams({...params,download:true}), 'comparison.csv')

// ── Domains ───────────────────────────────────────────────────────────────
// listDomains forwards whatever params object it's given (page, size,
// search, sort_by, sort_order, and now risk_filter/mx_status/flags/
// min_emails for server-side filtering — fixes audit #2).

export const listDomains = (params, signal) =>
  apiEnhanced.get('/domains/report', { params, signal }).then((r) => r.data)

export const getDomainDetails = (domain, signal, job_id) =>
  apiEnhanced.get('/domains/details', { params: {domain,job_id}, signal }).then(r=>r.data)

// FIX (audit #3): real bulk-delete wiring — previously this button called an
// empty function. Deletes the domain(s) and every email under them.
export const getDomainAge = (domain, signal) =>
  apiEnhanced.get('/domains/age', { params: { domain }, signal }).then(r => r.data)

export const bulkDeleteDomains = (domains) =>
  apiEnhanced.post('/domains/delete', { domains }).then((r) => r.data)

// FIX (audit #8): full server-side export (not just the current page),
// respecting the same search/filter params as the table.
export const exportDomainsUrl = (params) => {
  const qs = new URLSearchParams(Object.entries(params).filter(([, v]) => v != null && v !== '')).toString()
  return `${apiEnhanced.defaults.baseURL}/domains/report?download=true&${qs}`
}

export const downloadDomainsExport = (params) =>
  saveExport(exportDomainsUrl(params), 'domains-export.csv')

// ── Admin — auth ──────────────────────────────────────────────────────────

export const listApiKeys = () =>
  apiEnhanced.get('/admin/api-keys').then((r) => r.data)

export const createApiKey = (payload) =>
  apiEnhanced.post('/admin/api-keys', payload).then((r) => r.data)

export const activateApiKey = (prefix) =>
  apiEnhanced.post(`/admin/api-keys/${prefix}/activate`, {}).then((r) => r.data)

export const deleteApiKey = (prefix) =>
  apiEnhanced.delete(`/admin/api-keys/${encodeURIComponent(prefix)}`)

export const revokeApiKey = (prefix) =>
  apiEnhanced.post(`/admin/api-keys/${prefix}/revoke`, {}).then((r) => r.data)

export const getApiKeyUsage = (prefix, days = 30) =>
  apiEnhanced.get(`/admin/api-keys/${prefix}/usage`, {
    params: { days },
  }).then((r) => r.data)

// ── Notifications ────────────────────────────────────────────────────────
// Organization in-app notifications powering the header bell.
export const listNotifications = (params) =>
  apiEnhanced.get('/notifications', { params }).then((r) => r.data)

export const markNotificationRead = (id) =>
  apiEnhanced.post(`/notifications/${id}/read`).then((r) => r.data)

export const markAllNotificationsRead = () =>
  apiEnhanced.post('/notifications/read-all').then((r) => r.data)

export const deleteNotification = (id) =>
  apiEnhanced.delete(`/notifications/${id}`).then((r) => r.data)

export const clearAllNotifications = () =>
  apiEnhanced.delete('/notifications/clear-all').then((r) => r.data)
