import { useQuery } from '@tanstack/react-query'
import { ChevronDown, Clock3, RefreshCw } from 'lucide-react'
import { getJobRetries } from '@/services/api'
import { useElapsed } from '@/hooks/useElapsed'
import { remaining } from '@/utils/liveRefresh'

function duration(seconds) {
  const mins=Math.max(1,Math.ceil(seconds/60))
  if(mins<60) return mins+' min'
  const hours=Math.floor(mins/60)
  if(hours>=24) return Math.floor(hours/24)+'d '+hours%24+'h'
  return hours+'h '+mins%60+'m'
}

export function RetrySummary({data,oldest=0,updatedAt}) {
  const elapsed = useElapsed(updatedAt, data.pending > 0)
  const eta = remaining(data.eta_seconds, elapsed)
  const total=data.pending+data.finished
  if(!total && !data.superseded) return null
  const cooling=data.providers.some(x=>x.cooling)
  const progress=total ? 100*data.finished/total : 0
  const estimate=data.paused ? 'Retries paused' :
    eta > 0 ? 'About '+duration(eta)+' left' :
    cooling ? 'Provider cooldown' : data.recovering ? 'Gradually resuming checks' : 'Estimating time'
  return <section aria-label="Retry progress" className="py-4 text-sm">
    <div className="flex items-center justify-between flex-wrap gap-2">
      <h3 className="flex items-center gap-2 font-semibold">
        <RefreshCw size={15} className="text-[var(--primary)]"/>Background checks
      </h3>
      {data.pending>0 && <span className="flex items-center gap-1.5 text-xs text-[var(--foreground-secondary)]">
        <Clock3 size={14}/>{estimate}
      </span>}
    </div>
    {total>0 && <>
      {data.pending>0 && data.awaiting_first_check!=null && <p className="text-sm mt-2">
        {data.awaiting_first_check.toLocaleString()} waiting for a first mailbox check &middot; {data.awaiting_retry.toLocaleString()} waiting for a retry
      </p>}
      <div className="progress-track mt-3" role="progressbar" aria-label="Finished retries"
        aria-valuemin={0} aria-valuemax={total} aria-valuenow={data.finished}>
        <div className="progress-fill progress-fill--primary" style={{width:progress+'%',minWidth:data.finished?'3px':0}}/>
      </div>
      <div className="mt-2 flex flex-wrap gap-2 justify-between text-xs text-[var(--foreground-muted)] tabular-nums">
        <span>{data.finished.toLocaleString()} of {total.toLocaleString()} finished</span>
        <span>{data.recent_finished.toLocaleString()} finished in the last 15 min</span>
      </div>
    </>}
    <details className="group mt-4 rounded-xl border bg-[var(--background)]">
      <summary className="cursor-pointer flex flex-wrap items-center gap-2 px-4 py-3 font-medium">
        Retry details
        <span className="text-xs text-[var(--foreground-muted)] font-normal ml-auto">
          {data.providers.length>0 && data.providers.length+' provider'+(data.providers.length===1?'':'s')}
        </span>
        <ChevronDown size={15} className="group-open:rotate-180 transition-transform"/>
      </summary>
      <div className="border-t mx-4 pb-3">
        {data.providers.length>0 && <table className="w-full tabular-nums text-right text-xs">
          <thead className="text-[var(--foreground-muted)]">
            <tr>{['Provider','Pending','Due','Eligible','Cooling down','Next eligible'].map((label,i)=>
              <th scope="col" key={label} className={'py-3 font-medium '+(!i?'text-left':i>1 && i<5?'hidden md:table-cell':'pl-2')}>{label}</th>)}</tr>
          </thead>
          <tbody>{data.providers.map(p=><tr key={p.provider} className="border-t">
            <th scope="row" className="py-3 text-left font-medium">
              {p.provider}
              <div className="md:hidden mt-1 font-normal text-[var(--foreground-muted)]">
                {p.due.toLocaleString()} due &middot; {p.eligible.toLocaleString()} eligible &middot; {p.cooling.toLocaleString()} cooling
              </div>
            </th>
            {[p.pending,p.due,p.eligible,p.cooling].map((value,i)=><td key={i} className={i?'hidden md:table-cell':'pl-2 font-semibold'}>{value.toLocaleString()}</td>)}
            <td className="pl-2"><span className="tabular-nums">{p.next_seconds==null?'Paused':
              p.next_seconds>elapsed ? duration(p.next_seconds-elapsed) : p.next_seconds?'Due':'Now'}</span></td>
          </tr>)}</tbody>
        </table>}
        <div className="border-t first:border-t-0 pt-3 text-xs text-[var(--foreground-muted)] space-y-2">
          <p>{data.pending.toLocaleString()} pending &middot; {data.exhausted.toLocaleString()} exhausted &middot; {data.superseded.toLocaleString()} superseded
            {oldest>0 && <> &middot; Oldest overdue by {duration(oldest)}</>}
          </p>
          {data.pending>0 && !data.paused && <p>
            {cooling || data.recovering ? 'Finish time uncertain while providers limit checks. ' :
            eta>0 ? 'Estimated time at the current pace is '+duration(eta)+'. ' : 'Waiting for more completed retries. '}
          </p>}
          <p>Keep unknown addresses out of campaigns. A finished check can still be inconclusive.</p>
        </div>
      </div>
    </details>
  </section>
}

export default function RetryProgress({id,oldest}) {
  const query=useQuery({queryKey:['jobs','retries',id],queryFn:({signal})=>getJobRetries(id,signal),
    staleTime:10000,retry:1})
  if(query.isError && !query.data) return <button className="underline" onClick={()=>query.refetch()}>Retry progress unavailable. Refresh</button>
  return query.data ? <RetrySummary data={query.data} oldest={oldest} updatedAt={query.dataUpdatedAt}/> : <p>Loading retry progress...</p>
}
