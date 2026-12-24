import { useState } from 'react'
import { restoreJobOriginal } from '@/services/api'
import { ChevronRight, RotateCcw, CircleStop, FileSpreadsheet } from 'lucide-react'
import toast from 'react-hot-toast'
import BulkStatusBadge from './BulkStatusBadge'
import JobActionsMenu from './JobActionsMenu'
import JobDownloadMenu from './JobDownloadMenu'
import ReuseMetricsPanel from './ReuseMetricsPanel'
import { calculateJobStats, isJobActive } from '@/utils/jobUtils'
import { formatDateTimeShortIST, formatDurationShort } from '@/utils/dateUtils'

export default function JobCard({job,onTrack,expanded,onToggleExpand,onRetry,onDelete,onCancel,isCancelling}){
  const [missing,setMissing]=useState(null)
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
  return <article className="border-t first:border-t-0">
    <div className="flex flex-wrap items-center gap-3 p-4">
      <button type="button" className="flex items-center gap-3 text-left flex-1 min-w-0 basis-full lg:basis-0 hover:text-[var(--primary)]"
        onClick={()=>onToggleExpand(job.job_id)} aria-expanded={expanded}>
        <ChevronRight size={18} className={'shrink-0 '+(expanded?'rotate-90':'')}/>
        <FileSpreadsheet size={21} className="shrink-0 text-[var(--primary)] hidden sm:block"/>
        <span className="min-w-0 flex-1">
          <span title={name} className="block truncate text-sm font-semibold">{name}</span>
          <span className="mt-1 block text-xs text-[var(--foreground-muted)]">{formatDateTimeShortIST(job.created_at)} IST{duration && ' / '+duration}</span>
        </span>
        <BulkStatusBadge status={job.status}/>
      </button>
      {onTrack && <button type="button" onClick={()=>onTrack(job.job_id)} className="text-sm font-semibold text-[var(--primary)] hover:underline">{active?"Track live":"Results"}</button>}
      <dl className="grid grid-cols-5 w-full sm:w-auto sm:min-w-80 gap-2 text-center">
        {[[s.total,'Unique',''],[s.safe,'Safe','text-emerald-700 dark:text-emerald-400'],[s.risky,'Risky','text-amber-700 dark:text-amber-400'],[s.unknown,'Unknown','text-slate-500'],[s.unsafe,'Unsafe','text-red-600 dark:text-red-400']].map(([n,label,color])=>
          <div key={label}><dt className="text-xs text-[var(--foreground-muted)]">{label}</dt>
            <dd className={'font-semibold tabular-nums '+color}>{n.toLocaleString()}</dd></div>)}
      </dl>
      <div className="flex items-center gap-2 sm:ml-auto lg:w-44 lg:justify-end">
        {job.status==='completed' && <JobDownloadMenu jobId={job.job_id} fileName={job.file_name} onMissing={setMissing}/>}
        {job.status==='failed' && <button className="inline-flex gap-1 items-center text-sm font-medium" onClick={()=>onRetry(job.job_id)}><RotateCcw size={16}/>Retry</button>}
        {active ? <button disabled={stopping} className="inline-flex items-center gap-1 text-sm disabled:opacity-50" onClick={()=>onCancel(job.job_id)}>
          <CircleStop size={16}/>{stopping?'Stopping...':'Cancel'}
        </button> : <JobActionsMenu jobId={job.job_id} onCopyId={copy} onDelete={onDelete}/>}
      </div>
    </div>
    {(active || s.remaining>0 || s.unclassified>0) && <div className="px-4 pb-3 text-sm">
      <div className="flex justify-between gap-2 flex-wrap">
        <span>{s.processed.toLocaleString()} of {s.total.toLocaleString()} processed{active && s.total>0?' ('+s.progress+'%)':''}</span>
        {active && !stopping && job.estimated_time_remaining>0 && <span>{formatDurationShort(null,null,job.estimated_time_remaining)} remaining</span>}
        {s.unclassified>0 && <span>{s.unclassified.toLocaleString()} unclassified</span>}
      </div>
      {active && <progress className="block w-full mt-2 h-2 accent-[var(--primary)]" max={s.total || 1} value={s.total?s.processed:undefined} aria-label={'Verification progress for '+name}/>}
    </div>}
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
    {expanded && <section className="bg-[var(--background)] p-4 border-t">
      <ReuseMetricsPanel job={job}/>
      <button className="text-xs mt-3 underline break-all" onClick={copy}>Copy job ID &middot; {job.job_id}</button>
    </section>}
  </article>
}
