import { Search, X, SlidersHorizontal } from 'lucide-react'
import { useState } from 'react'
import { useActionDialog } from '@/components/ui/ActionDialog'
import toast from 'react-hot-toast'

const field = 'mt-1 block w-full min-w-0 rounded-lg border border-[var(--border)] bg-[var(--background)] text-[var(--foreground)] px-2 h-10 text-sm'
const definitions = {
  risk_filter:['Risk level','All levels',{'Healthy':'Low (under 10%)','Watch':'Review (10% to <30%)','High Risk':'High (30% or more)','Low Sample':'Under 5 results'}],
  quality:['Email quality','All results',{Unsafe:'Has unsafe',Risky:'Has risky',Safe:'All safe'}],
  mx_status:['Mail servers','Any MX status',{Valid:'MX found','No MX':'No MX found',Unknown:'Unknown'}],
  provider:['Domain type','All types',{Public:'Public provider',Custom:'Custom / other',Disposable:'Disposable'}],
  flags:['Address flags','Any flag',{'Role Based':'Role accounts','Catch All':'Catch-all',Disposable:'Disposable'}],
  volume:['Email volume','Any volume',{'1-10':'1 to 10','11-50':'11 to 50','51-100':'51 to 100','101+':'101 or more'}],
  age:['Contains checks from','Any time',{recent:'Last 7 days',month_count:'Last 30 days',stale:'Over 90 days ago'}],
}
export const options = Object.fromEntries(Object.entries(definitions).map(([key,d])=>[key,Object.keys(d[2])]))
import { useWorkspace } from '@/Workspace'
function loadViews(storage){
  try {
    const items = JSON.parse(localStorage.getItem(storage))
    return Array.isArray(items) ? items.filter(v=>typeof v?.name==='string' && v.query) : []
  } catch { return [] }
}

export default function DomainFilters({ filters, query, change, choose, search, setSearch, minimum, setMinimum, reset, dirty, pending }) {
  const [expanded,setExpanded] = useState(false)
  const [ask, dialog] = useActionDialog()
  const workspace = useWorkspace()
  const storage = 'domains.saved.v2.' + workspace?.user.organization_id
  const [saved,setSaved] = useState(() => loadViews(storage))
  function store(items){
    try { localStorage.setItem(storage, JSON.stringify(items)); setSaved(items) }
    catch { toast.error('Cannot save views on this device') }
  }
  function save(){
    ask({
      title:'Save domain view', inputLabel:'View name', actionLabel:'Save view',
      message:'Save the current filters and sorting in this browser.',
      validate:name=>saved.some(v=>v.name===name) ? 'Choose a different name' : '',
      onConfirm:name=>store([...saved,{name,query}]),
    })
  }
  function select(key){
    const [label,all,values] = definitions[key]
    return <label key={key}>{label}
      <select className={field} value={filters[key] || ''} onChange={e=>{
        if(key==='volume') {setMinimum(''); change({volume:e.target.value,min_emails:''})}
        else change({[key]:e.target.value})
      }}>
        <option value="">{all}</option>
        {Object.entries(values).map(([value,name])=><option key={value} value={value}>{name}</option>)}
      </select>
    </label>
  }
  function clear(key){
    if (key==='search') setSearch('')
    if (key==='min_emails') setMinimum('')
    change({[key]:''})
  }
  return <div className="space-y-3 text-xs font-medium">
    {dialog}
    <div className="grid grid-cols-2 gap-3 lg:grid-cols-[1.5fr_1fr_1fr_1fr_auto] items-end">
      <label className="col-span-2 lg:col-span-1">Search domains
        <div className="relative"><Search size={16} className="absolute top-3 left-3 text-[var(--foreground-muted)]"/>
          <input type="search" className={field+' !pl-9'} placeholder="example.com" value={search} onChange={e=>setSearch(e.target.value)}/>
        </div>
      </label>
      {['risk_filter','quality','mx_status'].map(select)}
      <button aria-expanded={expanded} className="flex items-center justify-center gap-2 border rounded-lg px-3 h-10 text-sm" onClick={()=>setExpanded(!expanded)}>
        <SlidersHorizontal size={15}/>{expanded?'Fewer filters':'More filters'}
      </button>
    </div>
    {expanded && <div className="grid gap-3 grid-cols-2 lg:grid-cols-5">
      {['provider','flags','volume','age'].map(select)}
      <label>Min. emails
        <input className={field} inputMode="numeric" placeholder="Any" value={minimum}
          onChange={e=>{if (/^\d{0,9}$/.test(e.target.value)) {if(filters.volume) change({volume:''}); setMinimum(e.target.value)}}}/>
      </label>
    </div>}
    {(dirty || saved.length>0) && <div className="flex flex-wrap gap-2 items-center">
      {Object.entries(filters).filter(([key])=>key!=="job_id").map(([key,v])=><button key={key} className="inline-flex gap-1 items-center rounded-full border px-3 py-1 break-all" onClick={()=>clear(key)}>
        {definitions[key]?.[2][v] || (key==='search'?'Search ':'Minimum ')+v}<X size={13}/>
      </button>)}
      {dirty && <><button className="text-[var(--primary)] p-1" onClick={reset}>Clear all</button>
        <button disabled={pending} className="underline p-1" onClick={save}>Save view</button></>}
      {saved.length>0 && <span className="text-[var(--foreground-muted)]">Saved views</span>}
      {saved.map((v,i)=><div key={v.name} className="inline-flex gap-2 border rounded-lg px-2 py-1">
        <button className="max-w-40 truncate" onClick={()=>choose(v.query)}>{v.name}</button>
        <button aria-label={'Remove view '+v.name} onClick={()=>ask({
          title:'Remove saved view?', subject:v.name, actionLabel:'Remove view',
          message:'This removes the saved filters and sorting from this browser. Your domains and emails stay available.',
          onConfirm:()=>store(saved.filter((_,j)=>j!==i)),
        })}><X size={14}/></button>
      </div>)}
    </div>}
  </div>
}
