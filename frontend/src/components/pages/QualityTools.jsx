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
  return useQuery({queryKey:['tools',path],queryFn:()=>toolRequest(path),enabled,retry:false,staleTime:10000})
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

export function Providers(){
  const query = useTool('providers')
  return <>
    <section className="card space-y-4">
      <h2 className="text-lg font-semibold">Provider intelligence</h2>
    <p>Latest saved results grouped by the provider in SMTP diagnostics. Cooldown and local capacity explain why checks were delayed. See SMTP health for current pauses.</p>
      <State query={query}/>
      {query.data?.length===0 && <p>Verify an address to start this report.</p>}
      {!!query.data?.length && <div className="overflow-x-auto"><table className="w-full text-left whitespace-nowrap tabular-nums">
        <thead><tr>{['Provider','Addresses','Safe','Unknown','Rate limited','Cooldown','Local capacity'].map(h=><th key={h} className="py-3 pr-6">{h}</th>)}</tr></thead>
        <tbody>{query.data.map(row=><tr key={row.provider} className="border-t">{['provider','addresses','safe','unknown','limited','cooldown','capacity'].map(k=>
          <td key={k} className={'py-3 pr-6 '+(k==='limited' && row[k]>0?'font-semibold text-amber-700 dark:text-amber-400':'')}>{row[k].toLocaleString()}</td>)}</tr>)}</tbody>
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
  const query=useTool(compare?'compare?'+new URLSearchParams(params):'quality?job_id='+encodeURIComponent(before),!!before && (!compare || !!after))
  const data=query.data
  const c=data?.counts || {}
  return <section className="card space-y-4 print-report">
    <h2 className="text-lg font-semibold">{compare?'Compare lists':'List quality report'}</h2>
    <p>Choose {compare?'two completed uploads':'a completed upload'} with saved first-pass results. Retries do not change the original snapshot.</p>
    {compare && <h3 className="font-semibold">Previous list</h3>}
    <UploadFilter id={before} onChange={setBefore}/>
    {compare && <><h3 className="font-semibold">New list</h3><UploadFilter id={after} onChange={setAfter}/></>}
    <State query={query}/>
    {data && (compare ? <>
      <Metrics values={{Common:data.common,Added:c.added||0,Removed:c.removed||0,'Changed result':c.changed||0,Unchanged:c.unchanged||0,
        'Previous duplicates':data.duplicates[0],'New duplicates':data.duplicates[1]}}/>
      <button className={primary} onClick={()=>downloadComparison(params).catch(()=>toast.error('Comparison export failed'))}>Download comparison CSV</button>
    </> : <>
      <h3 className="font-medium break-all">{data.name}</h3>
      <Metrics values={{Addresses:data.total,'Safe share':data.safe_share+'%',Coverage:data.coverage+'%',Duplicates:data.duplicates,
        Safe:c.safe||0,Risky:c.risky||0,Unsafe:c.unsafe||0,Unknown:c.unknown||0,Errors:c.error||0,'Currently suppressed':data.suppressed}}/>
      <p>Safe share uses all first-pass results. Coverage includes Safe, Risky and Unsafe. Suppression reflects current live records.</p>
      {!!c.unknown && <p>Check pending retries before using the latest list.</p>}
      {!!c.unsafe && <p>Review unsafe addresses for spelling mistakes and permanent rejections.</p>}
      <div className="flex gap-4 items-center no-print"><button className={primary} onClick={()=>window.print()}>Print or save PDF</button>
        <Link className="underline" to={'/emails?job_id='+encodeURIComponent(before)}>Review latest results</Link></div>
    </>)}
  </section>
}
