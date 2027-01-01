import RetryProgress from './RetryProgress'
import { Link } from 'react-router-dom'
import { useState } from 'react'
import { restoreJobOriginal } from '@/services/api'
import { ChevronRight, ArrowUpRight, CheckCircle2, Clock3, RotateCcw, CircleStop, FileSpreadsheet } from 'lucide-react'
import toast from 'react-hot-toast'
import BulkStatusBadge from './BulkStatusBadge'
import JobActionsMenu from './JobActionsMenu'
import { useActionDialog } from '@/components/ui/ActionDialog'
import JobDownloadMenu from './JobDownloadMenu'
import ReuseMetricsPanel from './ReuseMetricsPanel'
import { calculateJobStats, isJobActive } from '@/utils/jobUtils'
import { formatDateTimeShortIST, formatDurationShort } from '@/utils/dateUtils'

export default function JobCard({job,serial,tracking,onTrack,expanded,onToggleExpand,onRetry,onDelete,onCancel,isCancelling}){
  const [missing,setMissing]=useState(null)
  const [ask, dialog] = useActionDialog()
  const [restoring,setRestoring]=useState(false)
  async function restore(event){
    const file=event.target.files?.[0]
    event.target.value=''
    if(!file || restoring) return
    setRestoring(true)
    try {
      await restoreJobOriginal(job.job_id,file)
      setMissing(null)
      toast.success('Original attached. Download again to include all columns.')
    } catch(err) {
      toast.error(err.message || 'Could not attach this file.')
    } finally {setRestoring(false)}
  }
  const s=calculateJobStats(job)
  const active=isJobActive(job)
  const stopping=isCancelling || job.cancel_requested
  const name=job.file_name || 'Upload '+job.job_id.slice(0,8)
  const duration=job.started_at && (active || job.completed_at) ? formatDurationShort(job.started_at,job.completed_at) : null
  async function copy(){
    try { await navigator.clipboard.writeText(job.job_id); toast.success('Job ID copied') }
    catch { toast.error('Could not copy job ID') }
  }
  const pending = job.retry_pending || 0
  const stats = [
    ['Unique',s.total,''],
    ['Safe',s.safe,'bg-emerald-500'],
    ['Risky',s.risky,'bg-amber-500'],
    ['Unsafe',s.unsafe,'bg-rose-500'],
    ['Unknown',s.unknown,'bg-slate-400'],
  ]
  const toggle = () => onToggleExpand(job.job_id)
  return <article className="border-t first:border-t-0">
    {dialog}
    <div className="p-4 sm:p-5 space-y-4">
      <div className="flex flex-wrap items-center gap-x-5 gap-y-3">
        <button type="button" onClick={toggle} aria-expanded={!!expanded}
          className="flex flex-1 basis-64 min-w-0 items-center gap-3 text-left group">
          <span className="grid place-items-center shrink-0 rounded-xl h-10 w-10 bg-violet-500/10 text-[var(--primary)]">
            {serial ? <strong className="tabular-nums text-sm"><span className="sr-only">Serial number </span>#{serial}</strong> : <FileSpreadsheet size={21} aria-hidden="true"/>}
          </span>
          <span className="min-w-0">
            <span title={name} className="block truncate font-semibold group-hover:text-[var(--primary)]">{name}</span>
            <span className="block mt-1 text-xs text-[var(--foreground-muted)]">{formatDateTimeShortIST(job.created_at)} IST{duration && <> &middot; {duration}</>}</span>
          </span>
          <ChevronRight size={16} aria-hidden="true" className={'shrink-0 text-[var(--foreground-muted)] transition-transform '+(expanded?'rotate-90':'')}/>
        </button>
        <div className="flex items-center flex-wrap gap-2 sm:ml-auto">
          {s.processed>0 && <Link className="inline-flex items-center gap-1 rounded-lg border border-emerald-600 text-emerald-700 dark:text-emerald-400 px-3 h-9 text-sm font-semibold"
            to={'/emails?job_id='+encodeURIComponent(job.job_id)+'&preset=marketing'}>
            Marketing review <ArrowUpRight size={15} aria-hidden="true"/>
          </Link>}
          {s.processed>0 && <Link className="inline-flex items-center gap-1.5 rounded-lg bg-violet-700 hover:bg-violet-800 text-white px-3 h-9 text-sm font-semibold" to={'/emails?job_id='+job.job_id}>
            Latest results <ArrowUpRight size={15} aria-hidden="true"/>
          </Link>}
          {job.status==='completed' && <JobDownloadMenu jobId={job.job_id} fileName={job.file_name} onMissing={setMissing}/>}
          {job.status==='failed' && <button className="inline-flex gap-1 items-center text-sm font-medium" onClick={()=>onRetry(job.job_id)}><RotateCcw size={16}/>Retry</button>}
          {active ? <button disabled={stopping} className="inline-flex items-center gap-1 text-sm disabled:opacity-50" onClick={()=>ask({
            title:'Cancel upload?', subject:name, detail:formatDateTimeShortIST(job.created_at)+' IST',
            icon:CircleStop, actionLabel:'Cancel upload', cancelLabel:'Keep running',
            message:'Checks that have not started will be skipped. Checks already running may still finish.',
            kept:'Results for processed addresses will be kept.',
            onConfirm:()=>onCancel(job.job_id),
          })}>
            <CircleStop size={16}/>{stopping?'Stopping...':'Cancel'}
          </button> : <JobActionsMenu jobId={job.job_id} fileName={job.file_name} createdAt={job.created_at} onCopyId={copy} onDelete={onDelete}/>}
        </div>
      </div>
      <p className="text-xs text-[var(--foreground-muted)]">First pass totals. Marketing review uses current safe results and excludes suppressed addresses.</p>
      <dl aria-label="First pass results" className="grid grid-cols-2 sm:grid-cols-5 gap-y-3 rounded-xl bg-[var(--background)] px-4 py-3">
        {stats.map(([label,value,dot],i)=>
          <div key={label} className={i?'sm:pl-5 sm:border-l':'col-span-2 sm:col-span-1 max-sm:flex max-sm:justify-between max-sm:items-center max-sm:border-b max-sm:pb-2'}>
            <dt className="flex items-center gap-1.5 text-xs text-[var(--foreground-muted)]">
              {dot && <span className={'h-2 w-2 rounded-full '+dot}/>}{label}
            </dt>
            <dd className="text-lg font-semibold tabular-nums tracking-tight">{value.toLocaleString()}</dd>
          </div>)}
      </dl>
      {active && <div className="space-y-2">
        <div className="flex justify-between flex-wrap gap-2 text-xs text-[var(--foreground-muted)]">
          <span>{s.processed.toLocaleString()} of {s.total.toLocaleString()} processed {s.total>0 && '('+s.progress+'%)'}</span>
          {!stopping && job.estimated_time_remaining>0 && <span>{formatDurationShort(null,null,job.estimated_time_remaining)} remaining</span>}
        </div>
        <progress className="block w-full h-2 accent-violet-600" max={s.total || 1} value={s.total?s.processed:undefined} aria-label={'Verification progress for '+name}/>
      </div>}
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 text-sm">
        {job.status==='completed' && pending>0 ?
          <span className="inline-flex items-center gap-1.5 text-xs text-[var(--foreground-muted)]"><CheckCircle2 size={15} className="text-emerald-600"/>First pass complete</span> :
          <BulkStatusBadge size="sm" status={job.status}/>}
        {pending>0 && !tracking && <button type="button" onClick={toggle} aria-expanded={!!expanded}
          className="inline-flex items-center gap-1.5 font-medium text-xs px-2.5 py-1 rounded-full bg-amber-500/10 text-amber-800 dark:text-amber-300">
          <Clock3 size={13}/>{pending.toLocaleString()} checks pending
        </button>}
        {pending>0 && tracking && <span className="text-xs text-[var(--foreground-muted)]">{pending.toLocaleString()} checks pending</span>}
        {job.error_count>0 && <Link className="text-xs hover:underline text-rose-700 dark:text-rose-400" to={'/emails?status=error&job_id='+job.job_id}>{job.error_count} check errors</Link>}
        {job.status==='completed' && <Link className="underline text-xs" to={'/tools?tab=quality&job_id='+encodeURIComponent(job.job_id)}>Quality report</Link>}
        {onTrack && <button type="button" onClick={()=>onTrack(job.job_id)} className="ml-auto inline-flex gap-1 items-center text-xs font-semibold text-[var(--primary)] hover:underline">
          {active?'Track live':'Original results'}<ChevronRight size={14}/>
        </button>}
      </div>
    </div>
    {job.status==='failed' && <p className="px-4 pb-3 text-error text-sm break-words">{job.error_message || 'Verification stopped. Retry this upload.'}</p>}
    {missing && <div className="mx-4 mb-4 rounded-lg border p-3 text-sm flex flex-wrap items-center gap-3" role="status">
      <div className="flex-1 min-w-48">
        <strong>Original file missing</strong>
        <p>{missing.available.toLocaleString()} of {s.total.toLocaleString()} results available. {missing.available>0?'The CSV uses the latest saved scores and statuses, which can differ from the original totals. ':''}Attach the same file to restore its columns without rechecking addresses.</p>
      </div>
      <label className="cursor-pointer text-[var(--primary)] font-semibold underline focus-within:ring-2">
        {restoring?'Attaching...':'Attach original'}
        <input type="file" className="sr-only" accept=".csv,.xls,.xlsx" disabled={restoring} onChange={restore}/>
      </label>
    </div>}
    {(expanded || tracking) && <section className="border-t px-4 sm:px-5">
      {job.job_id && <RetryProgress id={job.job_id} oldest={job.retry_oldest_due_seconds}/>}
      {expanded && <ReuseMetricsPanel job={job}/>}
    </section>}
  </article>
}
