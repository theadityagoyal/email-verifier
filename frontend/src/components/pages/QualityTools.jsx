import { reportMetrics, recommendations, explanation, downloadReport } from '@/utils/qualityReport'
import { useSmtpHealth } from '@/components/SmtpHealth'
import { providerState } from '@/utils/providerState'
import { useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { toolRequest, downloadComparison } from '@/services/api'
import { useActionDialog } from '@/components/ui/ActionDialog'
import UploadFilter from './UploadFilter'
import { ProviderMetrics } from './DeliveryHistory'
import { formatDateTimeShortIST } from '@/utils/dateUtils'

export const field = 'rounded-lg border bg-[var(--card)] p-2.5 text-sm max-w-full'
export const primary = 'rounded-lg bg-violet-700 hover:bg-violet-800 text-white px-4 py-2.5 font-medium disabled:opacity-50'

export function useTool(path, enabled=true) {
  return useQuery({queryKey:['tools',path],queryFn:()=>toolRequest(path),enabled,retry:false,staleTime:10000,refetchInterval:path==="management"?30000:false})
}
export function useChange() {
  const client = useQueryClient()
  return useMutation({
    mutationFn:({path,method='post',data})=>toolRequest(path,method,data),
    onSuccess:(_,request)=>{
      client.invalidateQueries({queryKey:['tools']})
      if(request.path.startsWith('suppressions')){
        for(const key of ['emails','recent-verifications']) client.invalidateQueries({queryKey:[key]})
      }
      toast.success('Changes saved')
    },
    onError:error=>toast.error(error.message),
  })
}
export function State({query}) {
  if(query.isError && query.error.status===409) return <p role="alert" className="text-error">{query.error.message}</p>
  if(query.isError) return <p role="alert" className="text-error">{query.error.message} <button className="underline" onClick={()=>query.refetch()}>Retry</button></p>
  return query.isLoading ? <p role="status">Loading…</p> : null
}

export function Metrics({values}) {
  return <dl className="grid grid-cols-2 gap-3 lg:grid-cols-4">
    {Object.entries(values).map(([key,value])=><div key={key} className="rounded-xl p-4 border bg-[var(--background)]">
      <dt className="text-xs text-[var(--foreground-muted)]">{key}</dt>
      <dd className="mt-1 text-xl font-semibold tabular-nums">{value?.toLocaleString() ?? '—'}</dd>
    </div>)}
  </dl>
}

export function Benchmark(){
  const [days,setDays]=useState(30)
  const query=useTool('benchmark?days='+days)
  const data=query.data
  const rate=n=>n==null?'No sample':n+'%'
  return <section className="card space-y-4 min-w-0">
    <div className="flex flex-wrap justify-between gap-3 items-center">
      <h2 className="font-semibold text-lg">Verification benchmark</h2>
      <select aria-label="Benchmark period" className={field} value={days} onChange={e=>setDays(Number(e.target.value))}>
        {[7,30,90,365].map(n=><option key={n} value={n}>Last {n} days</option>)}
      </select>
    </div>
    <State query={query}/>
    {data && <>
      <p>Latest saved result per address. Google includes Workspace. Microsoft includes Outlook.</p>
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        {Object.entries(data.providers).map(([name,row])=><article key={name} className="rounded-xl border p-4 space-y-2">
          <h3 className="font-semibold">{name}</h3>
          <div className="text-2xl font-bold tabular-nums">{rate(row.unknown_pct)}</div>
          <p>{row.unknown.toLocaleString()} unknown of {row.checked.toLocaleString()}</p>
          {row.paused>0 && <p className="text-amber-700 dark:text-amber-300">{row.paused} deferred by provider pauses</p>}
          {row.limited>0 && <p>{row.limited} rate limited</p>}
        </article>)}
      </div>
      <Metrics values={{'Comparable outcomes':data.comparable,'Reported agreement':rate(data.agreement_pct),
        'Safe hard bounce rate':rate(data.safe_bounce_pct),'Unsafe delivered':data.outcomes.unsafe_delivered}}/>
      <p>{data.comparable?'Only Safe and Unsafe checks with confirmed delivery or hard bounce feedback count. This sample may be biased.':'No confirmed delivery or hard bounce comparisons yet. Record delivery outcomes in Email List to measure agreement.'}</p>
    </>}
  </section>
}

export function Providers({admin=false}){
  const query = useTool('providers')
  const health=useSmtpHealth(admin)
  return <>
    <Benchmark/>
    <section className="card space-y-4">
      <h2 className="text-lg font-semibold">Provider intelligence</h2>
    <p>Latest saved results grouped by the provider in SMTP diagnostics. Unknown rates and delay counts reflect saved results. Only platform administrators can see live provider limits.</p>
      <State query={query}/>
      {query.data?.length===0 && <p>Verify an address to start this report.</p>}
      {!!query.data?.length && <div className="overflow-x-auto"><table className="w-full text-left whitespace-nowrap tabular-nums">
        <thead><tr>{['Provider','Live status','Addresses','Safe','Unknown','Unknown %','Rate limited','Cooldown','Local capacity'].map(h=><th key={h} className="py-3 pr-6">{h}</th>)}</tr></thead>
        <tbody>{query.data.map(row=>{
          const state=providerState(row.provider,admin && !health.isError ? health.data : null)
          return <tr key={row.provider} className="border-t">
            <th className="py-3 pr-6">{row.provider}</th>
            <td className="pr-6"><span className={'rounded-full px-2 py-1 text-xs font-semibold '+state.color}>{state.label}</span></td>
            {[row.addresses,row.safe,row.unknown,(100*row.unknown/row.addresses).toFixed(1)+'%',row.limited,row.cooldown,row.capacity].map((value,i)=>
              <td key={i} className="py-3 pr-6">{value.toLocaleString()}</td>)}
          </tr>
        })}</tbody>
      </table></div>}
      <Link className="inline-block text-[var(--primary)] underline" to="/emails?reason=rate_limited">Review all rate-limited addresses</Link>
    </section>
    <ProviderMetrics/>
  </>
}

export function Suppressions({admin}){
  const [page,setPage]=useState(1)
  const [search,setSearch]=useState('')
  const [ask,dialog]=useActionDialog()
  const query=useTool('suppressions?'+new URLSearchParams({page,search}))
  const update=useChange()
  function add(event){
    event.preventDefault()
    const form=event.currentTarget
    update.mutate({path:'suppressions',data:Object.fromEntries(new FormData(form))},
      {onSuccess:()=>{form.reset();setPage(1);setSearch('')}})
  }
  return <section className="card space-y-4">
    {dialog}
    <h2 className="text-lg font-semibold">Suppression list</h2>
    <p>Safe exports exclude these addresses and exact domains, including future uploads. Hard bounces, complaints and trap reports add permanent entries. Clearing a report does not release the block.</p>
    {admin && <form onSubmit={add} className="flex flex-wrap gap-2">
      <input className={field+' flex-auto'} aria-label="Email or exact domain" name="target" required maxLength={255} placeholder="person@example.com or example.com"/>
      <select name="reason" aria-label="Suppression reason" className={field}>
        <option value="manual">Manual block</option><option value="unsubscribe">Unsubscribed</option>
        <option value="hard_bounce">Hard bounce</option><option value="complaint">Complaint</option><option value="trap_report">Reported trap</option>
      </select>
      <button disabled={update.isPending} className={primary}>Add suppression</button>
    </form>}
    <input type="search" className={field} value={search} aria-label="Find suppression" placeholder="Search suppressions" onChange={e=>{setSearch(e.target.value);setPage(1)}}/>
    <State query={query}/>
    {query.data?.items.length===0 && <p>No matching suppressions.</p>}
    {query.data?.items.map(row=><div key={row.id} className="border-t pt-3 flex items-center flex-wrap gap-3">
      <strong className="break-all mr-auto">{row.target}</strong>
      <span>{row.reason.replaceAll('_',' ')}</span>
      <span className="text-[var(--foreground-muted)]">{formatDateTimeShortIST(row.created_at)} IST</span>
      {admin && <button className="text-error underline" disabled={update.isPending} onClick={()=>ask({
        title:'Release suppression?',subject:row.target,message:'Future Safe exports may include this contact. Confirm that the block no longer applies and you have permission to contact them.',
        actionLabel:'Release',onConfirm:()=>update.mutate({path:'suppressions/'+row.id,method:'delete'},{onSuccess:()=>setPage(1)})
      })}>Release</button>}
    </div>)}
    <div className="flex gap-4"><button disabled={page===1} className="disabled:opacity-40" onClick={()=>setPage(page-1)}>Previous</button>
      {page}<button disabled={!query.data?.more} className="disabled:opacity-40" onClick={()=>setPage(page+1)}>Next</button></div>
  </section>
}

export function Reports({compare=false,initial=''}){
  const [before,setBefore]=useState(initial)
  const [after,setAfter]=useState('')
  const params={before,after}
  const query=useTool(compare?'compare?'+new URLSearchParams(params):'quality?job_id='+encodeURIComponent(before),!!before && (!compare || (!!after && before!==after)))
  const data=query.data
  const c=data?.counts || {}
  return <section className="card space-y-4 print-report">
    <h2 className="text-lg font-semibold">{compare?'Compare lists':'List quality report'}</h2>
    <p>Choose {compare?'two completed uploads':'a completed upload'}. Older uploads without a complete snapshot use current results.</p>
    {compare && <h3 className="font-semibold">Previous list</h3>}
    <UploadFilter completedOnly id={before} onChange={setBefore}/>
    {compare && <><h3 className="font-semibold">New list</h3><UploadFilter completedOnly id={after} onChange={setAfter}/></>}
    {compare && before && before===after && <p role="alert">Choose two different uploads.</p>}
    <State query={query}/>
    {data && compare && data.sources?.includes('current') && <aside role="status">
      {data.sources.map((source,i)=><p key={i}>{i?'New':'Previous'} list uses {source==='current'?'current results':'first-pass results'} ({data.common+(i?c.added||0:c.removed||0)} of {data.originals[i]} addresses).</p>)}
      Missing records can affect added and removed counts. Changes do not show historical trends.
    </aside>}
    {data && (compare ? <>
      <Metrics values={{Common:data.common,Added:c.added||0,Removed:c.removed||0,'Changed result':c.changed||0,Unchanged:c.unchanged||0,
        'Previous duplicates':data.duplicates[0],'New duplicates':data.duplicates[1]}}/>
      <button className={primary} onClick={()=>downloadComparison(params).catch(()=>toast.error('Comparison export failed'))}>Download comparison CSV</button>
    </> : <>
      <h3 className="font-medium break-all">{data.name}</h3>
      {data.source==='current' && <p role="status">Current results for {data.total} of {data.original} addresses. Original results unavailable.</p>}
      <Metrics values={reportMetrics(data)}/>
      <p>{explanation(data)} Coverage includes Safe, Risky and Unsafe. Counts may overlap.</p>
      <h3 className="font-semibold">Recommended actions</h3>
      {!recommendations(data).length && <p>No flagged actions for this upload.</p>}
      {recommendations(data).map(([label,count,filter])=>{
        const search=new URLSearchParams({job_id:before})
        if(filter) search.set(['unsafe','unknown','error'].includes(filter)?'status':'reason',filter)
        return <Link key={label} className="flex justify-between gap-3 border-b pb-2 hover:underline"
          to={filter===null?'/tools?tab=suppressions':'/emails?'+search}>
          {label}<strong>{count.toLocaleString()}</strong>
        </Link>
      })}
      <p>Links open current records, including any later retries.</p>
      <div className="flex flex-wrap gap-4 items-center no-print">
        {['pdf','csv'].map(format=><button key={format} className={primary}
          onClick={()=>downloadReport(data,format).catch(()=>toast.error('Report download failed'))}>
          Download {format.toUpperCase()}</button>)}
        <Link className="underline" to={'/emails?job_id='+encodeURIComponent(before)}>Review latest results</Link></div>
    </>)}
  </section>
}
