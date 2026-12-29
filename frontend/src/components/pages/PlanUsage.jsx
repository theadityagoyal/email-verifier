import { Link } from 'react-router-dom'
import { ArrowRight, RefreshCw } from 'lucide-react'
import { formatDateTimeShortIST, parseUTC } from '@/utils/dateUtils'

const categories = [
  ['upload.accepted', 'Bulk uploads', 'bg-violet-600'],
  ['verification.requested', 'Single checks', 'bg-sky-500'],
  ['recheck.requested', 'Scheduled checks', 'bg-amber-500'],
  ['crm.verification', 'CRM checks', 'bg-teal-500'],
]
const number = value => value.toLocaleString('en-IN')

export function PlanUsage({plan, refresh, refreshing}) {
  const expiry = parseUTC(plan.expires_at)
  const status = !plan.active ? 'Paused' : expiry && expiry <= new Date() ? 'Expired' : 'Active'
  const rows = categories.map(([key,label,color]) => [label, Number(plan.usage[key] || 0), color])
  const total = Object.values(plan.usage).reduce((sum,n) => sum + Number(n), 0)
  const other = total - rows.reduce((sum,[,n]) => sum+n, 0)
  if (other) rows.push(['Other checks',other,'bg-slate-500'])
  return <div className="grid gap-5 lg:grid-cols-[minmax(0,2fr)_minmax(0,3fr)]">
    <section className="card min-w-0 flex flex-col gap-5">
      <div className="flex flex-wrap items-center gap-2">
        <h2 className="font-semibold text-lg break-all">{plan.name}</h2>
        <span className={'rounded-full px-2.5 py-1 text-xs font-medium '+(status==='Active'
          ? 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
          : 'bg-amber-500/10 text-amber-800 dark:text-amber-300')}>{status}</span>
      </div>
      <div>
        <p className="text-[var(--foreground-muted)]">Credits remaining</p>
        <p className="text-3xl font-bold mt-1 tabular-nums break-all">{plan.credits==null?'Unlimited':number(plan.credits)}</p>
        <p className="mt-2 text-[var(--foreground-muted)]">{expiry?'Expiry · '+formatDateTimeShortIST(plan.expires_at)+' IST':'No expiry'}</p>
      </div>
      {(status!=='Active' || plan.credits===0) && <p role="status">New checks are unavailable. Contact your plan administrator to {status==='Active'?'add credits':'reactivate the plan'}.</p>}
      <Link className="mt-auto border-t pt-4 flex items-center gap-2 font-medium text-[var(--primary)]" to="/tools?tab=activity">View activity log <ArrowRight size={15}/></Link>
    </section>
    <section className="card min-w-0 space-y-4">
      <div className="flex items-center justify-between gap-2">
        <h2 className="font-semibold">Credits used · Last 30 days</h2>
        <button onClick={refresh} disabled={refreshing} aria-label="Refresh usage" title="Refresh usage" className="p-2 rounded-lg hover:bg-[var(--muted)]">
          <RefreshCw size={16} className={refreshing?'animate-spin':''}/>
        </button>
      </div>
      <p className="text-3xl font-bold tabular-nums">{number(total)}</p>
      {total ? <div aria-hidden="true" className="flex h-2 rounded-full overflow-hidden">
        {rows.map(([label,count,color])=><div key={label} className={color} style={{width:100*count/total+'%'}}/>)}
      </div> : <p>No credits used in this period.</p>}
      <dl className="space-y-2">
        {rows.map(([label,count,color])=><div key={label} className="flex items-center justify-between gap-2">
          <dt className="flex gap-2 items-center"><span className={'rounded-full w-2 h-2 '+color}/>{label}</dt>
          <dd className="font-semibold tabular-nums">{number(count)}</dd>
        </div>)}
      </dl>
    </section>
    {plan.recent?.length>0 && <details className="card lg:col-span-2">
      <summary className="cursor-pointer font-medium">Recent credit usage (IST)</summary>
      <ol>{plan.recent.map(({action,units,created_at},i)=><li key={i} className="flex flex-wrap gap-3 justify-between border-t py-2">
        <time>{formatDateTimeShortIST(created_at)}</time>
        <span>{categories.find(([key])=>key===action)?.[1] || 'Other checks'}</span>
        <strong>{number(units)} {units===1?'credit':'credits'}</strong>
      </li>)}</ol>
    </details>}
    <p className="lg:col-span-2 text-[var(--foreground-muted)]">Each accepted check costs one credit, including cached and inconclusive results. Uploads count unique addresses per file. Automatic SMTP retries are free.</p>
  </div>
}
