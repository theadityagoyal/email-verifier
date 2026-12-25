import { ChevronDown, SlidersHorizontal } from 'lucide-react'
import { calculateJobStats } from '@/utils/jobUtils'

export default function ReuseMetricsPanel({job}){
  const s=calculateJobStats(job)
  const metrics=[
    ['Input addresses',s.total+s.duplicates],['Duplicates skipped',s.duplicates],
    ['Processed',s.processed],['Classified',s.classified],
    ['Unclassified',s.unclassified],['Not processed',s.remaining],
    ['Fully reused',s.tracked?s.reused:null],['DNS checks saved',s.tracked?job.dns_checks_saved:null],
    ['SMTP checks saved',s.tracked?job.smtp_checks_saved:null],
  ]
  return <details className="group text-sm border-t first:border-t-0">
    <summary className="flex gap-2 items-center cursor-pointer py-4 font-medium">
      <SlidersHorizontal size={15} className="text-[var(--foreground-muted)]"/>
      Upload details
      <span className="ml-auto text-xs font-normal text-[var(--foreground-muted)]">
        {s.processed>0 && (100*s.classified/s.processed).toFixed(1)+'% classified'}
      </span>
      <ChevronDown size={15} className="transition-transform group-open:rotate-180"/>
    </summary>
    <dl className="grid sm:grid-cols-2 lg:grid-cols-3 gap-x-8 gap-y-2 text-sm">
      {metrics.map(([name,n])=><div key={name} className="flex justify-between gap-3">
        <dt className="text-[var(--foreground-muted)]">{name}</dt>
        <dd className="font-medium tabular-nums">{n?.toLocaleString() ?? 'N/A'}</dd></div>)}
    </dl>
    <p className="py-4 text-xs text-[var(--foreground-muted)]">
      {job.force_fresh?'Fresh checks':'Standard checks'} &middot; {s.rate==null?'Cache data unavailable':s.rate.toFixed(1)+'% cache hit rate'}
    </p>
  </details>
}
