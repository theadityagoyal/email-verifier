import { Mail, ShieldCheck, AlertTriangle, ShieldX, Clock, AlertCircle } from 'lucide-react'

export const statuses = {safe:'Safe',risky:'Risky',unsafe:'Unsafe',unknown:'Unknown',processing:'Processing',error:'Errors'}
export const reasons = {
  smtp_rejected:'Mailbox rejected', catch_all:'Catch-all', disposable:'Disposable address',
  role_based:'Role account', domain_not_found:'Domain not found', invalid_syntax:'Invalid format',
  mx_missing:'No mail servers', mailbox_full:'Mailbox full', temp_failure:'Temporary failure or block',
  rate_limited:'SMTP rate limit',
  unconfirmed:'Mailbox unconfirmed', provider_risk:'High-risk provider', unknown:'Other inconclusive responses',
}

export const indicators = {
  all:[Mail,'text-[var(--primary)] bg-violet-500/10'],
  safe:[ShieldCheck,'text-emerald-700 dark:text-emerald-400 bg-emerald-500/10'],
  risky:[AlertTriangle,'text-amber-800 dark:text-amber-300 bg-amber-500/15'],
  unsafe:[ShieldX,'text-red-700 dark:text-red-400 bg-red-500/10'],
  unknown:[AlertCircle,'text-slate-600 dark:text-slate-300 bg-slate-500/10'],
  processing:[Clock,'text-blue-700 dark:text-blue-300 bg-blue-500/10'],
  error:[AlertCircle,'text-purple-700 dark:text-purple-300 bg-purple-500/10'],
}

export function totalOf(counts){
  return counts && Object.keys(statuses).reduce((sum,key)=>sum+(counts[key] ?? 0),0)
}

// Allocate tenths by largest remainder so rounded shares add up to 100%.
export function shares(counts){
  const keys = ['safe','risky','unsafe']
  const total = keys.reduce((sum,k)=>sum+(counts?.[k] ?? 0),0)
  if (!total) return {}
  const parts = keys.map(k=>{
    const scaled = (counts[k] ?? 0)*1000
    return {k,units:Math.floor(scaled/total),remainder:scaled%total}
  })
  const left = 1000-parts.reduce((sum,p)=>sum+p.units,0)
  parts.sort((a,b)=>b.remainder-a.remainder)
  return Object.fromEntries(parts.map(({k,units},i)=>[k,(units+Number(i<left))/10]))
}

export default function EmailInsights({data,status,reason,preset,change}){
  const c = data?.counts
  const total = totalOf(c)
  const rates = shares(c)
  const classified = c && c.safe+c.risky+c.unsafe
  const counts = {}
  for (const group of (status ? [status] : Object.keys(statuses))) {
    for (const [key,n] of Object.entries(data?.reasons?.[group] || {})) counts[key]=(counts[key] || 0)+n
  }
  const common = Object.entries(counts).sort((a,b)=>b[1]-a[1]).slice(0,3)
  const secondary = ['processing','error'].filter(k=>c?.[k] || status===k)
  return <section aria-label="Matching addresses by result" className="space-y-3">
    <div className="grid grid-cols-2 lg:grid-cols-5 gap-3">
      {['all','safe','risky','unsafe','unknown'].map(key=>{
        const [Icon,color] = indicators[key]
        const active = key===(status || 'all')
        const n = key==='all'?total:c?.[key]
        const pct = rates[key]
        const share = pct==null ? null : pct===0 && n ? '<0.1%' : pct===100 && n<classified ? '>99.9%' : pct.toFixed(1)+'%'
        return <button key={key} aria-pressed={active} onClick={()=>change({status:active || key==='all'?'':key})}
          className={'card !p-3 sm:!p-4 text-left flex items-center gap-3 hover:border-[var(--primary)] '+(active?'!border-[var(--primary)] ring-1 ring-[var(--primary)]':'')}>
          <span className={'rounded-xl p-2 hidden sm:inline-flex '+color}><Icon size={21} aria-hidden="true"/></span>
          <span className="min-w-0">
            <span className="text-sm font-medium text-[var(--foreground-secondary)]">{statuses[key] || (preset?'All matches':'All addresses')}</span>
            <span className="flex flex-wrap items-baseline gap-x-2 tabular-nums">
              <strong className="text-xl xl:text-2xl tracking-tight">{n?.toLocaleString() ?? '\u2014'}</strong>
              {share && <span className="text-sm text-[var(--foreground-muted)]" title="Share of classified addresses">{share}</span>}
            </span>
          </span>
        </button>
      })}
    </div>
    {secondary.length>0 && <div className="flex flex-wrap gap-3 items-center text-sm">
      <span>{classified?.toLocaleString() ?? '...'} classified. Percentages exclude pending checks and errors.</span>
      {secondary.map(k=><button className="underline" key={k} aria-pressed={status===k} onClick={()=>change({status:k===status?'':k})}>{statuses[k]} ({c?.[k] ?? 0})</button>)}
    </div>}
    {!reason && common.length>0 && <div className="flex flex-wrap items-center gap-2 text-sm">
      <span className="font-medium text-[var(--foreground-secondary)] mr-1">Common issues</span>
      {common.map(([key,n])=><button key={key} className="bg-[var(--card)] border rounded-full px-3 py-1 hover:border-[var(--primary)] hover:text-[var(--primary)]" onClick={()=>change({reason:key})}>
        {reasons[key]} ({n.toLocaleString()})
      </button>)}
    </div>}
  </section>
}
