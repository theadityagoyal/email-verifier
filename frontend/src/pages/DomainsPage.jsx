import { refreshAfterDelete } from '@/utils/refreshAfterDelete'
import UploadFilter from '@/components/pages/UploadFilter'
import { useState, useEffect } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { listDomains, bulkDeleteDomains, downloadDomainsExport } from '@/services/api'
import DomainHeader from '@/components/pages/DomainHeader'
import { useActionDialog } from '@/components/ui/ActionDialog'
import DomainStats from '@/components/pages/DomainStats'
import DomainAnalytics from '@/components/pages/DomainAnalytics'
import DomainFilters, { options } from '@/components/pages/DomainFilters'
import DomainTable, { columns } from '@/components/pages/DomainTable'
import DomainPagination from '@/components/pages/DomainPagination'

const sorts = [['priority','Priority'], ...columns, ['first_seen','First seen']]
const fields = sorts.map(([key])=>key)
const defaultColumns = fields.slice(1,8)
const columnKey = 'domains.columns.v1'

function initialColumns(){
  try {
    const saved = JSON.parse(localStorage.getItem(columnKey))
    if (Array.isArray(saved)) return ['domain','total_emails',...fields.slice(3).filter(key=>saved.includes(key))]
  } catch { return defaultColumns }
  return defaultColumns
}
const refresh = { staleTime: 60000, refetchInterval: 60000, retry: 1 }
const defaultSort = {sort_by:'priority',sort_order:'desc'}

export default function DomainsPage() {
  const [ask, dialog] = useActionDialog()
  const [params, setParams] = useSearchParams()
  const client = useQueryClient()
  const [visible,setVisible] = useState(initialColumns)
  const [showColumns,setShowColumns] = useState(false)
  function updateColumns(next){
    setVisible(next)
    try { localStorage.setItem(columnKey, JSON.stringify(next)) }
    catch { toast.error('Column choices could not be saved') }
  }
  const filters = {}
  if(params.get('job_id')) filters.job_id=params.get('job_id')
  for (const [key,values] of Object.entries(options)) {
    if (values.includes(params.get(key))) filters[key] = params.get(key)
  }
  if (params.get('search')?.trim()) filters.search = params.get('search').trim()
  if (/^[1-9]\d{0,8}$/.test(params.get('min_emails'))) filters.min_emails = params.get('min_emails')
  const sort_by = fields.includes(params.get('sort_by')) ? params.get('sort_by') : defaultSort.sort_by
  const sort_order = params.get('sort_order') === 'asc' ? 'asc' : 'desc'
  const page = /^[1-9]\d{0,8}$/.test(params.get('page')) ? Number(params.get('page')) : 1
  const size = [10,20,50,100].includes(Number(params.get('size'))) ? Number(params.get('size')) : 20
  const query = { ...filters, sort_by, sort_order }
  const [search,setSearch] = useState(filters.search || '')
  const [minimum,setMinimum] = useState(filters.min_emails || '')
  const [selected,setSelected] = useState([])
  const [isDeleting,setDeleting] = useState(false)
  const [isExporting,setExporting] = useState(false)
  const filtered = Object.keys(filters).length > 0
  const pending = search.trim() !== (filters.search || '') || Number(minimum) !== Number(filters.min_emails || 0)

  function change(patch, replace=false) {
    const next = { ...query, size, page:1, ...patch }
    for (const key in next) if (!next[key]) delete next[key]
    setSelected([])
    setParams(next,{replace})
  }
  function choose(preset) {
    setSearch('')
    setMinimum('')
    setSelected([])
    setParams({...defaultSort, size, ...preset})
  }
  useEffect(()=>{
    setSearch(filters.search || '')
    setMinimum(filters.min_emails || '')
  },[filters.search,filters.min_emails])
  useEffect(()=>{
    if (!pending) return
    const timer = setTimeout(()=>change({search:search.trim(),min_emails:Number(minimum) || ''},true),300)
    return ()=>clearTimeout(timer)
  },[search,minimum,params,pending])

  const request = current=>({
    ...refresh, queryKey:['domains','report',query,current,size],
    queryFn:({signal})=>listDomains({...query,page:current,size},signal),
  })
  const list = useQuery({...request(page),placeholderData:(previous,old)=>old?.queryKey[2]?.job_id===filters.job_id?previous:undefined})
  const updating = pending || list.isPlaceholderData
  const rows = list.data?.items || []
  const total = list.data?.total || 0
  const pages = list.data?.pages || 1
  const visibleDomains = new Set(rows.map(row => row.domain))
  const checked = filters.job_id ? [] : selected.filter(name => visibleDomains.has(name))
  useEffect(()=>{ if (!list.isPlaceholderData && list.data && page>pages) change({page:pages},true) },[page,pages,list.data,list.isPlaceholderData])
  useEffect(()=>{
    if (isDeleting || updating || list.error || page>=pages) return
    const timer = setTimeout(()=>client.prefetchQuery(request(page+1)),400)
    return ()=>clearTimeout(timer)
  },[params,updating,pages,list.error,client,isDeleting])
  useEffect(()=>{ setSelected([]) },[params])
  async function exportRows() {
    setExporting(true)
    try { await downloadDomainsExport(query) }
    catch { toast.error('Could not export domains. Please retry.') }
    finally { setExporting(false) }
  }
  function requestRemoval() {
    if (isDeleting || updating || !checked.length) return
    const chosen = new Set(checked)
    const count = rows.reduce((n,row)=>n+(chosen.has(row.domain)?row.total_emails:0),0)
    const label = checked.length === 1 ? 'domain' : 'domains'
    ask({
      title: 'Delete ' + checked.length + ' ' + label + '?',
      subject: checked.join(', '),
      detail: count.toLocaleString() + (count === 1 ? ' email currently listed' : ' emails currently listed'),
      message: 'This permanently removes all email results and retries for the selected ' + label + ' across every upload in this workspace.',
      kept: 'Original files and saved upload history stay available.',
      actionLabel: 'Delete ' + label, onConfirm: remove,
    })
  }
  async function remove() {
    setDeleting(true)
    try {
      const result = await bulkDeleteDomains(checked)
      toast.success(result.emails_deleted+' emails removed')
      setSelected([])
      await refreshAfterDelete(client)
    } catch { toast.error('Could not delete domains.') }
    finally { setDeleting(false) }
  }

  return <div className="space-y-4 min-w-0">
    {dialog}
    <DomainHeader selectedLength={checked.length} onDeleteSelected={requestRemoval} onExport={exportRows}
      isDeleting={isDeleting} isExporting={isExporting} disabled={updating || !rows.length || !total || !!list.error || isDeleting} filtered={filtered}/>
    <UploadFilter id={filters.job_id} target="emails" onChange={job_id=>change({job_id})}/>
    <DomainStats overview={list.data?.overview} active={filters} choose={preset=>choose(filters.job_id?{job_id:filters.job_id,...preset}:preset)}/>

    {filters.age==='stale' && <p className="text-sm text-[var(--foreground-muted)]">
      These domains have at least one email last checked more than 90 days ago. Counts include all emails in each domain. This filter does not start a new check.
    </p>}
    <section className="card !p-0 overflow-hidden" aria-label="Domain results">
      <div className="p-4 space-y-4">
        <DomainFilters query={query} choose={choose} pending={pending} filters={filters} change={change} search={search} setSearch={setSearch}
          minimum={minimum} setMinimum={value=>setMinimum(value.replace(/^0+/,''))} reset={()=>choose({})} dirty={filtered || pending}/>
        <div className="flex flex-wrap justify-between items-center gap-2">
          <div role="status" className="text-sm font-semibold">
            {updating || list.isLoading ? 'Finding domains...' : list.data ? total.toLocaleString()+(filtered?' matching domains':' domains')+(list.isFetching?' (refreshing)':'') : ''}
          </div>
          <div className="flex items-center flex-wrap gap-3 text-sm">
            <label>Sort by <select className="rounded-lg border bg-[var(--background)] px-2 py-1.5" value={sort_by} onChange={e=>change({sort_by:e.target.value,sort_order:e.target.value==='domain'?'asc':'desc'})}>
              {sorts.map(([key,label])=><option key={key} value={key}>{label}</option>)}
            </select></label>
            <button className="underline" onClick={()=>change({sort_order:sort_order==='asc'?'desc':'asc'})}>{sort_order==='asc'?'Ascending':'Descending'}</button>
            <button className="border rounded-lg py-1.5 px-2" aria-expanded={showColumns} onClick={()=>setShowColumns(!showColumns)}>Columns</button>
          </div>
        </div>
        {showColumns && <div className="flex flex-wrap gap-4 text-sm">
          {columns.slice(2).map(([key,label])=><label className="flex gap-1 items-center" key={key}>
            <input type="checkbox" checked={visible.includes(key)} onChange={()=>updateColumns(visible.includes(key)?visible.filter(k=>k!==key):[...visible,key])}/>{label}
          </label>)}
          <button className="underline" onClick={()=>updateColumns(defaultColumns)}>Restore defaults</button>
        </div>}
        <div className="flex flex-wrap gap-2 justify-between text-xs text-[var(--foreground-muted)]">
          <span>Select a domain for DNS checks and failure reasons. Select a count to see its emails.</span>
          <DomainAnalytics/>
        </div>
      </div>
      {list.error && <p className="p-4 text-error" role="alert">{list.data?'Showing previous results.':'Could not load domains.'} <button className="underline" onClick={()=>list.refetch()}>Retry</button></p>}
      {list.isLoading ? <div className="px-4 pb-4 space-y-3" aria-hidden="true">
        {Array.from({length:Math.min(size,12)},(_,i)=><div key={i} className="rounded-lg bg-[var(--muted)] h-10 motion-safe:animate-pulse"/>)}
      </div> : rows.length ? <div aria-busy={updating} inert={updating ? "" : undefined} className={updating ? "opacity-50 pointer-events-none" : ""}>
        <DomainTable jobId={filters.job_id} visible={visible} rows={rows} selected={checked} setSelected={setSelected} sortBy={sort_by} sortOrder={sort_order}
          onSort={(field,order)=>change({sort_by:field,sort_order:order || "asc"})}/>
        <DomainPagination page={page} pages={pages} filteredDomainsLength={total} size={size}
          onPageChange={page=>change({page})} onSizeChange={size=>change({size})}/>
      </div> : !list.error && <div className="p-10 text-center">
        {filtered ? <>No domains match these filters. <button className="underline" onClick={()=>choose({})}>Show all domains</button></>
          : <Link to="/bulk" className="underline">Upload emails to see domains</Link>}
      </div>}
    </section>
  </div>
}
