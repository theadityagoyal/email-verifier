import { refreshAfterDelete } from '@/utils/refreshAfterDelete'
import UploadFilter from '@/components/pages/UploadFilter'
import { useState, useEffect } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { Download, Trash2 } from 'lucide-react'
import toast from 'react-hot-toast'
import { getEmailRows, getEmailInsights, downloadEmailsExport, deleteEmail } from '@/services/api'
import Button from '@/components/ui/Button'
import { useActionDialog } from '@/components/ui/ActionDialog'
import Pagination from '@/components/pages/DomainPagination'
import EmailResults from '@/components/pages/EmailResults'
import EmailInsights, { statuses, reasons, totalOf } from '@/components/pages/EmailInsights'
import EmailFilters, { flags, scores, fields, presets, compatibleResult } from '@/components/pages/EmailFilters'

const refresh = { staleTime:15000, retry:1 }
const known = (values,key)=>Object.hasOwn(values,key)?key:''
const clean = obj=>Object.fromEntries(Object.entries(obj).filter(([,value])=>value!=null && value!==''))

export default function EmailListPage(){
  const [ask, dialog] = useActionDialog()
  const [params,setParams] = useSearchParams()
  const client = useQueryClient()
  const read = key=>params.get(key)?.trim() || ''
  const page = /^[1-9]\d{0,7}$/.test(read('page'))?Number(read('page')):1
  const size = [10,20,50,100].includes(Number(read('size')))?Number(read('size')):20
  const sort = {sort_by:known(fields,read('sort_by')) || 'created_at',sort_order:read('sort_order')==='asc'?'asc':'desc'}
  const preset = known(presets,read('preset'))
  const result = known(statuses,read('status'))
  const filters = clean({
    preset,
    job_id:read('job_id'),search:read('search'),domain:read('domain'),domain_exact:read('domain') && ['1','true'].includes(read('domain_exact'))?'1':'',
    status:compatibleResult(preset,result)?result:'',flagged:known(flags,read('flagged')) || (read('filter')==='flagged'?'any':''),
    reason:known(reasons,read('reason')),score:known(scores,read('score')),
    date_from:read('date_from'),date_to:read('date_to'),
  })
  const [search,setSearch] = useState(filters.search || '')
  const [domain,setDomain] = useState(filters.domain || '')
  const [selected,setSelected] = useState([])
  const [deleting,setDeleting] = useState(false)
  const [exporting,setExporting] = useState(false)
  const pending = search.trim()!==(filters.search || '') || domain.trim()!==(filters.domain || '')
  const invalid = Boolean(filters.date_from && filters.date_to && filters.date_from>filters.date_to)

  function change(patch,replace=false){
    const next = clean({...filters,...sort,size,page:1,...patch})
    if (!compatibleResult(next.preset,next.status)) {
      toast('preset' in patch ? 'Cleared the incompatible result filter.' : 'Cleared the incompatible preset.')
      if ('preset' in patch) delete next.status
      else delete next.preset
    }
    if (!next.domain) delete next.domain_exact
    setSelected([])
    setParams(next,{replace})
  }
  function reset(){
    setSearch('')
    setDomain('')
    setSelected([])
    setParams({...sort,size})
  }
  useEffect(()=>{setSearch(filters.search || '')},[filters.search])
  useEffect(()=>{setDomain(filters.domain || '')},[filters.domain])
  useEffect(()=>{setSelected([])},[params])
  useEffect(()=>{
    if (!pending) return
    const timer=setTimeout(()=>change({search:search.trim(),domain:domain.trim()},true),300)
    return ()=>clearTimeout(timer)
  },[search,domain,params,pending])

  const {score,status,...criteria} = filters
  if(score) [criteria.score_min,criteria.score_max]=score.split('-').map(Number)
  const query = clean({...criteria,status,...sort})
  const summary = useQuery({
    ...refresh,queryKey:['emails','insights',criteria],enabled:!invalid,
    queryFn:({signal})=>getEmailInsights(criteria,signal),
  })
  const request = p=>({
    ...refresh,queryKey:['emails','rows',query,p,size],
    queryFn:({signal})=>getEmailRows({...query,page:p,size},signal),
  })
  const list = useQuery({...request(page),enabled:!invalid,placeholderData:(previous,old)=>old?.queryKey[2]?.job_id===filters.job_id && old?.queryKey[2]?.preset===filters.preset?previous:undefined})
  const counts = summary.data?.counts
  const total = status?counts?.[status]:totalOf(counts)
  const pages = total==null?null:Math.max(1,Math.ceil(total/size))
  const rows = list.data || []
  const updating = pending || list.isPlaceholderData || invalid
  const busy = updating || deleting || !!list.error
  const visibleEmails = new Set(rows.map(row => row.email))
  const checked = selected.filter(name => visibleEmails.has(name))
  const filtered = Object.keys(filters).length>0
  useEffect(()=>{
    if (updating || !pages || list.error || summary.error) return
    if (page>pages) { change({page:pages},true); return }
    if (page<pages && rows.length===size && !criteria.search) {
      const timer=setTimeout(()=>client.prefetchQuery(request(page+1)),650)
      return ()=>clearTimeout(timer)
    }
  },[params,updating,pages,rows.length,list.error,summary.error,client])

  async function download(){
    setExporting(true)
    try { await downloadEmailsExport(query) }
    catch { toast.error('Export failed. Please retry.') }
    finally { setExporting(false) }
  }
  function requestRemoval(){
    if (busy || !checked.length) return
    const label = checked.length === 1 ? 'address' : 'addresses'
    ask({
      title: 'Delete ' + checked.length + ' ' + label + '?',
      subject: checked.join(', '),
      message: 'This permanently removes live results and retries for the selected ' + label + ' across this workspace.',
      kept: 'Original files and saved upload history stay available.',
      actionLabel: 'Delete ' + label, onConfirm: remove,
    })
  }
  async function remove(){
    setDeleting(true)
    const failed=[]
    try {
      for(let i=0;i<checked.length;i+=4){
        const batch=checked.slice(i,i+4)
        const results=await Promise.allSettled(batch.map(deleteEmail))
        results.forEach((r,index)=>{ if(r.status==='rejected') failed.push(batch[index]) })
      }
      setSelected(failed)
      if(failed.length) toast.error(failed.length+' addresses could not be deleted.')
      else toast.success('Selected addresses deleted')
      await refreshAfterDelete(client)
    } finally { setDeleting(false) }
  }

  return <div className="space-y-4 min-w-0">
    {dialog}
    <header className="flex flex-wrap items-center justify-between gap-3">
      <div><h1 className="text-3xl font-bold">Email list</h1>
        <p role="status" className="mt-1 text-sm text-[var(--foreground-muted)]">{updating || list.isLoading?'Finding addresses...':total==null?'Verification results':total.toLocaleString()+(total===1?' matching address':' matching addresses')}</p>
      </div>
      <div className="flex flex-wrap gap-2">
        {!!checked.length && <Button variant="danger" disabled={busy} onClick={requestRemoval}><Trash2 size={16}/>Delete selected ({checked.length})</Button>}
        <select value={preset} aria-label="Email preset" onChange={e=>change({preset:e.target.value})}
          className="border rounded-lg bg-[var(--card)] px-3 py-2 text-sm max-w-full">
          <option value="">No preset</option>
          {Object.entries(presets).map(([key,label])=><option key={key} value={key}>{label}</option>)}
        </select>
        <Button variant="outline" disabled={busy || !rows.length || exporting} onClick={download}>
          <Download size={16}/>{exporting?'Exporting...':filtered?'Export matches':'Export CSV'}
        </Button>
      </div>
    </header>
    <p className="text-xs text-[var(--foreground-muted)]">Presets filter the list and CSV. Safe exports exclude suppressed addresses.
      {preset==='marketing' && ' Marketing review also excludes shared inboxes, disposable and catch-all addresses, and reported soft bounces. Confirm consent before sending.'}
      {['public','custom'].includes(preset) && ' Personal and business are estimates based on the email domain.'}
      {preset==='suppressed' && ' For review only. Do not send to suppressed addresses.'}</p>
    <UploadFilter id={filters.job_id} target="domains" onChange={job_id=>change({job_id})}/>
    {!invalid && <EmailInsights data={summary.data} status={status} reason={filters.reason} preset={preset} change={change}/>}
    {!invalid && summary.error && <p role="alert">Could not refresh counts. <button className="underline" onClick={()=>summary.refetch()}>Retry</button></p>}
    <section className="card !p-0 overflow-hidden" aria-label="Verification results">
      <EmailFilters {...{filters,sort,change,search,setSearch,domain,setDomain,reset,invalid}}/>
      {!invalid && <>

        {list.error && <p role="alert" className="p-4">{list.data ? "Refresh failed. Showing previous results." : "Could not load results."} <button className="underline" onClick={()=>list.refetch()}>Retry</button></p>}
        {list.isLoading ? <div className="p-4 space-y-3" aria-hidden="true">
          {Array.from({length:6},(_,i)=><div key={i} className="h-10 rounded bg-[var(--muted)] motion-safe:animate-pulse"/>)}
        </div> : rows.length ? <div aria-busy={updating} inert={busy?'':undefined} className={busy?'opacity-50 pointer-events-none':''}>
          <EmailResults jobId={filters.job_id} {...{rows,sort,change,selected:checked,setSelected}} byDomain={value=>change({domain:value,domain_exact:'1',search:''})}/>
          {pages && total>0 && page<=pages && <Pagination noun="addresses" page={page} pages={pages} size={size} filteredDomainsLength={total}
            onPageChange={page=>change({page})} onSizeChange={size=>change({size})}/>}
        </div> : !list.error && !updating && <div className="text-center py-12">
          {filtered ? <>No matching addresses. {preset && <>{presets[preset]} has no matches with these filters. <button className="underline mr-3" onClick={()=>change({preset:''})}>Clear preset</button></>}<button className="underline" onClick={reset}>Clear filters</button></>:
            <Link className="underline" to="/bulk">Upload an email list</Link>}
        </div>}
      </>}
    </section>
  </div>
}
