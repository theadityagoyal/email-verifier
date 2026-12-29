export function providerState(provider,health) {
  const neutral='bg-slate-100 text-slate-700'
  const paused='bg-red-100 text-red-800'
  if (!health) return {label:'Unavailable',color:neutral}
  if (health.paused) return {label:'Paused',color:paused}
  // Only platform admins receive the live provider list. An empty list
  // indicates no limits, while null means the caller cannot see them.
  if (!Array.isArray(health.providers)) return {label:'Unavailable',color:neutral}
  if (['Other','Unknown'].includes(provider)) return {label:'Unclassified',color:neutral}
  const lane=provider==='Google Workspace'?'Google':provider
  const status=health.providers.find(item=>item.provider===lane)
  if (status?.remaining_seconds>0) return {
    label:(status.reason==='rate_limited'?'Cooldown':'Paused')+' '+Math.ceil(status.remaining_seconds/60)+' min',
    color:paused,
  }
  if (status?.slowdown>1) return {label:'Limited',color:'bg-amber-100 text-amber-900'}
  return {label:'No active limits',color:'bg-emerald-100 text-emerald-800'}
}
