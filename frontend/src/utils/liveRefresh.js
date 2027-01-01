export const liveKey = ['workspace-live']

export function refreshInterval(status) {
  return status?.active ? 5000 : status?.pending || status?.cooling ? 15000 : 60000
}

export function changedScopes(previous, current) {
  const keys = new Set([...Object.keys(previous), ...Object.keys(current)])
  return new Set([...keys].filter(k => JSON.stringify(previous[k]) !== JSON.stringify(current[k])))
}

export function affected([group, part], changes) {
  const has = (...keys) => keys.some(key => changes.has(key))
  switch (group) {
    case 'dashboard-stats':
      return has('results','day') || (part === 'overview' && has('jobs'))
    case 'jobs':
      return part === 'retries' ? has('jobs','retries','due','health') : has('jobs','retries','due')
    case 'job-activity': return has('jobs')
    case 'notifications-list': return has('notifications')
    case 'admin-api-keys': return has('keys','usage')
    case 'admin-api-key-usage': return has('keys','usage','day')
    case 'members': return has('members')
    case 'smtp-health': return has('health','identity')
    case 'verification-status': return has('results','retries','health','due')
    case 'emails':
    case 'recent-verifications':
    case 'domains':
    case 'domain-details':
    case 'domains-overview': return has('results','suppression','day')
    case 'tools': {
      const tool = part?.split('?')[0]
      if (tool === 'activity') return has('activity')
      if (tool === 'suppressions') return has('suppression')
      if (tool === 'management' || tool === 'plan') return has('plan','usage','activity','day','jobs')
      if (tool === 'operations') return has('operations')
      return has('results','jobs','day','suppression')
    }
    default: return false
  }
}

// Don't cancel slow reports on every status tick. If a commit arrived during
// a fetch, coalesce all such changes into one trailing refresh.
const trailing = new WeakSet()
export function refreshChanged(client, changes) {
  const predicate = q => {
    if (q.queryKey[0] === liveKey[0]) return false
    const error = q.state.error
    const retry = error && (!error.status || error.status >= 500 || error.status === 429)
    return !!retry || (q.state.isInvalidated && q.state.fetchStatus==='idle' && q.isActive()) ||
      affected(q.queryKey, changes)
  }
  for (const query of client.getQueryCache().findAll({predicate,fetchStatus:'fetching'})) {
    if (trailing.has(query) || !query.promise) continue
    trailing.add(query)
    const refresh = () => {
      trailing.delete(query)
      if (client.getQueryCache().get(query.queryHash) !== query) return
      client.invalidateQueries({queryKey:query.queryKey, exact:true,
        refetchType:typeof document!=='undefined' && document.hidden ? 'none' : 'active'}, {cancelRefetch:false})
    }
    query.promise.then(refresh, refresh)
  }
  return client.invalidateQueries({predicate}, {cancelRefetch:false})
}

const uploadScopes = new Set(['jobs','retries','results','notifications','plan'])
export function uploadChanged(client) {
  return client.invalidateQueries({predicate:q => q.queryKey[0] === liveKey[0] ||
    affected(q.queryKey, uploadScopes)})
}

export const remaining = (seconds, elapsed) => seconds == null ? null : Math.max(0, seconds - elapsed)
