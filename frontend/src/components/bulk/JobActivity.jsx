import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Activity, RefreshCw } from 'lucide-react'
import { getJobActivity } from '@/services/api'
import { calculateJobStats, isJobActive } from '@/utils/jobUtils'
import EmailResults from '@/components/pages/EmailResults'
import JobCard from './JobCard'

const duration = s => s < 60 ? s+'s' : Math.floor(s/60)+'m '+s%60+'s'
const action = 'text-sm font-semibold text-[var(--primary)] disabled:opacity-40'

export default function JobActivity({id, visible, onSnapshot, ...actions}){
  const [input,setInput] = useState('')
  const [search,setSearch] = useState('')
  const [offset,setOffset] = useState(0)
  const [anchor,setAnchor] = useState(null)
  useEffect(()=>{
    if(input.trim()===search) return
    const timer=setTimeout(()=>{setSearch(input.trim()); setOffset(0); setAnchor(null)},300)
    return ()=>clearTimeout(timer)
  },[input,search])

  const {data,error,refetch,isFetching} = useQuery({
    queryKey:['job-activity',id,search,offset,anchor],
    queryFn:({signal})=>getJobActivity(id,{search,offset,snapshot_id:anchor},signal),
    placeholderData:(previous,old)=>old?.queryKey[2]===search?previous:undefined,
    retry:(count,err)=>err.status!==404 && count<1,
    refetchInterval:q=>visible && q.state.data ? (isJobActive(q.state.data.job) ? 2000 : q.state.data.job.retry_pending ? 30000 : false) : false,
    staleTime:0,
  })
  useEffect(()=>{
    if(data?.job && !isFetching && !error) onSnapshot(id,data.job)
  },[id,data?.job,error,isFetching,onSnapshot])
  if(error?.status===404) return <p role="alert">Upload ID not found. Check the ID or return to uploads.</p>
  if(!data && !error) return <p role="status">Loading upload activity...</p>
  return <div className="card !p-0">
    {error && <p role="alert" className="p-4 text-warning">Could not refresh activity. <button onClick={()=>refetch()} className="underline">Retry</button></p>}
    {data && <>
      <JobCard tracking job={data.job} {...actions}/>
      {(isJobActive(data.job) || error) && <ActivitySummary data={data} stale={!!error}/>}
      <div className="flex items-center gap-3 flex-wrap p-4 border-t">
        <h3 className="font-semibold mr-auto">Original results</h3>
        <input type="search" className="rounded-lg border px-3 py-2 text-sm bg-[var(--background)] max-w-full"
          placeholder="Find email in results" aria-label="Find email in results" value={input} onChange={e=>setInput(e.target.value)}/>
        <button className={action} disabled={isFetching} aria-label="Refresh activity" onClick={()=>refetch()}><RefreshCw size={17}/></button>
      </div>
      {data.results.length ? <EmailResults jobId={id} rows={data.results}/> :
        <p className="p-4 text-sm">{search || offset ? 'No matching results.' : isJobActive(data.job) ? 'Waiting for results...' : 'No results remain linked to this upload.'}</p>}
      {(offset>0 || data.has_more) && <div className="flex items-center justify-between p-4 border-t text-sm">
        <button className={action} disabled={!offset || isFetching} onClick={()=>setOffset(offset-20)}>Previous</button>
        Page {offset/20+1}
        {anchor!=null && <button className={action} onClick={()=>{setOffset(0);setAnchor(null)}}>Show latest</button>}
        <button className={action} disabled={!data.has_more || isFetching} onClick={()=>{setAnchor(data.snapshot_id);setOffset(offset+20)}}>Next</button>
      </div>}
    </>}
  </div>
}

export function ActivitySummary({data,stale}){
  const {job,running,seconds_since_update:age}=data
  const active=isJobActive(job)
  const {remaining,processed}=calculateJobStats(job)
  return <section className="p-4 border-t bg-[var(--background)] text-sm">
    <div className="flex gap-x-5 gap-y-2 items-center flex-wrap tabular-nums">
      <h3 className="flex items-center gap-2 font-semibold"><Activity size={17} className="text-[var(--primary)]"/>
        {stale?'Last known activity':active?'Live activity':'Upload summary'}</h3>
      <span>{processed.toLocaleString()} processed</span>
      <span>{remaining.toLocaleString()} {active?'remaining':'not processed'}</span>
      {active && <span>{running.length} in progress</span>}
      {active && !stale && age!=null && <span className={age>=30?'text-warning':'text-[var(--foreground-muted)]'}>Last job update {duration(age)} ago</span>}
    </div>
    {active && !running.length && <p className="mt-2">{job.status==='pending'?'Waiting to start':remaining?'No active checks reported':'Finishing upload'}</p>}
    {active && running.length>0 && <div className="mt-3 rounded-lg border bg-[var(--card)] max-h-52 overflow-auto">
      <div className="sticky top-0 bg-[var(--card)] px-3 py-2 font-medium">Current checks &middot; longest running first</div>
      {running.map(row=><div key={row.email} className="border-t grid sm:grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] gap-1 px-3 py-2">
        <span className="break-all">{row.email}</span>
        <span>{row.stage} &middot; {duration(row.stage_seconds)}</span>
        <span className="tabular-nums">{duration(row.elapsed_seconds)} total</span>
      </div>)}
    </div>}
  </section>
}
