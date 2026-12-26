import { ListChecks, ShieldCheck, Clock3, Database } from 'lucide-react'
import { summarizeJobs } from '@/utils/jobUtils'
import { percent } from '@/utils/metrics'

export default function TopStatsRow({jobs}){
  if(!jobs.length) return null
  const s=summarizeJobs(jobs)
  const items=[
    [ListChecks,'Processed',s.processed.toLocaleString(),'Across '+jobs.length+' matching uploads'],
    [ShieldCheck,'Safe share',percent(s.safe,s.classified) ?? 'N/A',s.safe.toLocaleString()+' of '+s.classified.toLocaleString()+' classified'],
    [Clock3,'Pending retries',s.pending.toLocaleString(),s.unknown.toLocaleString()+' unknown results'],
    [Database,'Cache hit rate',s.rate==null?'N/A':s.rate.toFixed(1)+'%',s.reused.toLocaleString()+' reused of '+s.tracked.toLocaleString()+' tracked'],
  ]
  return <div className="card !p-0 grid sm:grid-cols-2 xl:grid-cols-4 divide-y sm:divide-y-0 sm:divide-x divide-[var(--border)]">
    {items.map(([Icon,label,value,note])=><div key={label} className="px-4 py-3 flex items-center gap-3">
      <span className="p-2 rounded-lg bg-violet-500/10 text-[var(--primary)]"><Icon size={18}/></span>
      <div><div className="text-sm font-medium">{label}</div>
        <div className="flex flex-wrap items-baseline gap-x-2"><strong className="text-xl tabular-nums">{value}</strong>
          <span className="text-xs text-[var(--foreground-muted)]">{note}</span></div>
      </div>
    </div>)}
  </div>
}
