import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowUpRight, HelpCircle, Mail, ShieldCheck, AlertTriangle, ShieldX, Upload, Search } from 'lucide-react'
import SmtpHealth from '@/components/SmtpHealth'
import { useWorkspace } from '@/Workspace'
import { ProviderMetrics } from '@/components/pages/DeliveryHistory'
import { getOverview, getActivity, getProviderMetrics, listDomains } from '@/services/api'
import StackedBarChart from '@/components/charts/StackedBarChart'
import { shares, totalOf } from '@/components/pages/EmailInsights'

const metrics = [
  ['total', 'All addresses', Mail, 'text-[var(--primary)]'],
  ['safe', 'Safe', ShieldCheck, 'text-emerald-600 dark:text-emerald-400'],
  ['risky', 'Risky', AlertTriangle, 'text-amber-700 dark:text-amber-400'],
  ['unknown', 'Unknown', HelpCircle, 'text-slate-500'],
  ['unsafe', 'Unsafe', ShieldX, 'text-red-600 dark:text-red-400'],
]
const flags = [
  ['disposable', 'Disposable', 'Temporary email providers'],
  ['role_based', 'Role accounts', 'Shared addresses such as support@'],
  ['catch_all', 'Catch-all', 'Mailbox could not be confirmed'],
]

function LoadError({ retry }) {
  return <p role="alert" className="text-error">Could not refresh this section.
    <button className="ml-2 underline" onClick={() => retry()}>Retry</button>
  </p>
}

export default function DashboardPage() {
  const [days, setDays] = useState(7)
  const user = useWorkspace()?.user
  const summary = useQuery({
    queryKey: ['dashboard-stats', 'overview'],
    queryFn: ({signal})=>getOverview(signal),
    staleTime: 10000,
    refetchInterval: query => query.state.data?.active_job ? 15000 : 60000,
  })
  const chart = useQuery({
    queryKey: ['dashboard-stats', 'activity', days],
    queryFn: ({signal})=>getActivity(days,signal),
    staleTime: 60000,
    refetchInterval: 120000,
  })
  const quality = useQuery({queryKey:['emails','provider-metrics'],
    queryFn:({signal})=>getProviderMetrics(signal),staleTime:15000,refetchInterval:60000})
  const client = useQueryClient()
  const canWarmDomains = !!summary.data?.total && !summary.data?.active_job
  useEffect(() => {
    if (!canWarmDomains || navigator.connection?.saveData) return
    // Reuse the exact Domains page request, including any in-flight fetch.
    const timer = setTimeout(() => {
      if (document.hidden) return
      const sort = {sort_by:'priority',sort_order:'desc'}
      client.prefetchQuery({
        queryKey:['domains','report',sort,1,20],
        queryFn:({signal})=>listDomains({...sort,page:1,size:20},signal),
        staleTime:60000, retry:false,
      })
    }, 1500)
    return () => clearTimeout(timer)
  }, [client, canWarmDomains])
  const data = summary.data
  const job = data?.active_job
  const buckets = data?.buckets
  const classified = buckets ? buckets.safe + buckets.risky + buckets.unsafe : 0
  const rates = shares(buckets)
  const added = chart.data?.reduce((sum, d) => sum + totalOf(d), 0)

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-center justify-between gap-4">
        <div>
          <h1 className="text-3xl font-bold">Email overview</h1>
          <p className="mt-1 text-sm text-[var(--foreground-muted)]">Current verification results across all saved addresses.</p>
        </div>
        <div className="flex flex-wrap gap-3">
          <Link to="/bulk" className="inline-flex gap-2 items-center rounded-xl border px-4 py-2 text-sm font-medium hover:bg-[var(--muted)]"><Upload size={16} />Bulk upload</Link>
          <Link to="/verify" className="inline-flex gap-2 items-center rounded-xl bg-violet-700 hover:bg-violet-800 text-white px-4 py-2 text-sm font-medium"><Search size={16} />Verify email</Link>
        </div>
      </header>

      {summary.isError && <LoadError retry={summary.refetch} />}
      {job && <Link to={'/bulk?job_id='+encodeURIComponent(job.job_id)} className="card flex flex-wrap items-center gap-4 hover:border-[var(--primary)]">
        <div className="min-w-0 flex-auto">
          <p className="font-medium break-all">{job.file_name || 'Bulk upload'}</p>
          <p className="mt-1 text-sm text-[var(--foreground-muted)]">{job.total>0 ?
            job.processed.toLocaleString()+' of '+job.total.toLocaleString()+' processed' : 'Preparing addresses'}</p>
          <progress className="w-full h-2 mt-2 accent-violet-600" aria-label="Upload progress" max={job.total || 1} value={job.total?job.processed:undefined}/>
        </div>
        <span className="inline-flex items-center gap-1 text-sm font-semibold text-[var(--primary)]">Track live <ArrowUpRight size={16}/></span>
      </Link>}

      <section aria-label="Email results" className="grid grid-cols-2 lg:grid-cols-5 gap-4">
        {metrics.map(([key, label, Icon, color]) => {
          const value = key === 'total' ? data?.total : buckets?.[key]
          return <Link key={key} to={key === 'total' ? '/emails' : '/emails?status=' + key} className="card space-y-2 max-sm:!p-3 hover:border-[var(--primary)]">
            <div className="flex items-center gap-2 text-sm font-medium">
              <Icon size={18} className={color} />{label}<ArrowUpRight size={15} className="ml-auto text-[var(--foreground-muted)]" />
            </div>
            <p className="text-2xl sm:text-3xl font-bold tabular-nums">{summary.isLoading ? <span className="block h-8 rounded bg-[var(--muted)] animate-pulse" aria-label="Loading"/> : value?.toLocaleString() ?? '-'}</p>
            {data && <p className="text-xs text-[var(--foreground-muted)]">
              {key === 'unknown' ? 'Inconclusive checks' : key === 'total' ? classified.toLocaleString() + ' classified' : classified ? rates[key].toFixed(1) + '% of classified' : 'No classified addresses'}
            </p>}
          </Link>
        })}
      </section>
      {buckets && (buckets.unknown>0 || buckets.unsafe>0 || buckets.risky>0) && <section className="card space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="font-semibold">Recommended actions</h2>
          <Link className="underline text-sm" to="/tools?tab=providers">Check provider health</Link>
        </div>
        <div className="grid gap-3 lg:grid-cols-3">
          {[
            ['unsafe','Check spelling and permanent failures','Keep these out of recipient lists.'],
            ['unknown','Review inconclusive checks','Check provider cooldowns and pending retries before rechecking.'],
            ['risky','Confirm recipients','Review catch-all responses and delivery history.'],
          ].filter(([key])=>buckets[key]>0).map(([key,title,advice])=>
            <Link key={key} to={'/emails?status='+key} className="rounded-xl border p-3 text-sm hover:border-[var(--primary)]">
              <span className="font-semibold">{buckets[key].toLocaleString()} {key} · {title}</span>
              <span className="mt-1 block text-[var(--foreground-muted)]">{advice}</span>
            </Link>)}
        </div>
      </section>}
      <section aria-label="Delivery monitoring" className="space-y-3">
        {quality.isError && <LoadError retry={quality.refetch}/>}
        {quality.data?.filter(r=>r.complaint || r.trap_report || r.safe_bounced || r.unsafe_delivered).map(r=>
          <div role="status" className="rounded-lg border border-amber-400 p-3 text-sm" key={r.provider}>
            <strong>{r.provider} &middot; Review delivery reports</strong>
            <p>Last 30 days &middot; {r.safe_bounced} Safe addresses bounced, {r.unsafe_delivered} Unsafe addresses delivered,
              {' '}{r.complaint} complaints and {r.trap_report} reported traps.</p>
            <Link className="underline" to="/tools?tab=suppressions">Review suppression list</Link>
          </div>)}
        <ProviderMetrics/>
      </section>
      {buckets && (buckets.processing > 0 || buckets.error > 0) && <div className="flex flex-wrap gap-5 text-sm">
        {['processing', 'error'].filter(key => buckets[key] > 0).map(key =>
          <Link key={key} className="underline" to={'/emails?status=' + key}>{buckets[key].toLocaleString()} {key === 'error' ? 'verification errors' : 'processing'}</Link>)}
      </div>}

      {data?.total>0 && <section className="card space-y-2">
        <div className="flex flex-wrap justify-between gap-2">
          <h2 className="font-semibold">Verification coverage</h2>
          <Link className="underline text-sm" to="/bulk">View upload retries</Link>
        </div>
        <progress className="w-full h-2 accent-violet-600" aria-label="Classified addresses" value={classified} max={data.total}/>
        <p className="text-sm">{classified.toLocaleString()} of {data.total.toLocaleString()} classified ({(100*classified/data.total).toFixed(1)}%). Unknown addresses and errors are excluded from the classified count.</p>
      </section>}
      {user?.role==='admin' && <SmtpHealth/>}
      <div className="overview-panels">
        <section className="card min-w-0">
          <div className="flex items-center justify-between gap-3 flex-wrap">
            <h2 className="font-semibold text-lg">Addresses added</h2>
            <select aria-label="Chart period" className="text-sm rounded-lg px-3 py-2 border bg-[var(--card)]" value={days} onChange={e => setDays(Number(e.target.value))}>
              {[7, 30, 90, 365].map(n => <option key={n} value={n}>Last {n} days</option>)}
            </select>
          </div>
          {chart.isError && <LoadError retry={chart.refetch} />}
          {chart.isLoading && <p className="py-12 min-h-72" role="status">Loading activity...</p>}
          {chart.data && <><p className="mt-1 mb-4 text-sm text-[var(--foreground-muted)]"><strong className="text-[var(--foreground)]">{added.toLocaleString()}</strong> added in this period. Select a bar for the current results.</p>
            {added > 0 ? <StackedBarChart key={days} data={chart.data} /> : <p>No addresses added during this period.</p>}</>}
        </section>

        {summary.isLoading && <div className="card min-h-60 animate-pulse" aria-label="Loading flags"/>}
        {data && <section className="card">
          <h2 className="font-semibold text-lg">Review flags</h2>
          <p className="mt-1 text-sm text-[var(--foreground-muted)]">{data.flagged?.toLocaleString()} addresses flagged. Some have more than one flag.</p>
          <div className="divide-y mt-3">
            {flags.map(([key, title, note]) => <Link key={key} to={'/emails?flagged=' + key} className="flex items-center justify-between gap-3 py-4 hover:text-[var(--primary)]">
              <div><p className="font-medium">{title}</p><p className="text-xs mt-1 text-[var(--foreground-muted)]">{note}</p></div>
              <strong className="tabular-nums">{data.flags[key].toLocaleString()}</strong>
            </Link>)}
          </div>
          <Link className="inline-flex items-center gap-1 mt-4 text-sm font-medium text-[var(--primary)]" to="/emails?flagged=any">View flagged addresses <ArrowUpRight size={15} /></Link>
        </section>}
      </div>
    </div>
  )
}
