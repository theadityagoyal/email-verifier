import { calculateJobStats } from '@/utils/jobUtils'

export default function ReuseMetricsPanel({job}){
  const s=calculateJobStats(job)
  const metrics=[
    ['Input addresses',s.total+s.duplicates],['Duplicates skipped',s.duplicates],['Unique addresses',s.total],
    ['Unclassified',s.unclassified],['Not processed',s.remaining],
    ['Fully reused',s.tracked?s.reused:null],['DNS checks saved',s.tracked?job.dns_checks_saved:null],
    ['SMTP checks saved',s.tracked?job.smtp_checks_saved:null],
  ]
  return <div className="space-y-3">
    <dl className="grid grid-cols-2 md:grid-cols-4 gap-3">
      {metrics.map(([name,n])=><div key={name}><dt className="text-xs text-[var(--foreground-muted)]">{name}</dt>
        <dd className="font-semibold tabular-nums">{n?.toLocaleString() ?? 'N/A'}</dd></div>)}
    </dl>
    <p className="text-sm">{job.force_fresh?'Fresh checks requested. ':''}
      {s.rate==null?'No cache data available.':<><strong>{s.rate.toFixed(1)}% cache hit rate</strong> &middot; {s.reused.toLocaleString()} of {s.processed.toLocaleString()} processed addresses reused all applicable checks. Partial reuse only counts toward checks saved.</>}
    </p>
  </div>
}
