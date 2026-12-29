import { useState } from 'react'
import { Search, SlidersHorizontal, X, ArrowDownWideNarrow, ArrowUpNarrowWide, ChevronDown } from 'lucide-react'
import { reasons, statuses } from './EmailInsights'

export const flags = {any:'Any flag',disposable:'Disposable',role_based:'Role account',catch_all:'Catch-all'}
export const scores = {'76-100':'76 to 100','46-75':'46 to 75','0-45':'0 to 45'}
export const presets = {
  safe:'Safe emails', marketing:'Safe · marketing review',
  public:'Safe · personal (public providers)', custom:'Safe · business (custom domains)',
  individual:'Safe · exclude role and disposable accounts',
  retry:'Unknown and errors', invalid:'Unsafe', suppressed:'Suppressed · review only',
}

export function compatibleResult(preset,status){
  if (!preset || !status) return true
  if (preset==='retry') return status==='unknown' || status==='error'
  if (preset==='invalid') return status==='unsafe'
  if (preset==='suppressed') return status!=='safe'
  return status==='safe'
}

export const fields = {created_at:'Date added',verified_at:'Verification date',email:'Email address',score:'Score',status:'Result'}
const orders = {
  created_at:['Recently added','Oldest added'],
  verified_at:['Recently verified','Oldest verified'],
  email:['Email Z to A','Email A to Z'],
  status:['Result Z to A','Result A to Z'],
  score:['Highest score','Lowest score'],
}
const control = 'h-10 w-full rounded-lg border bg-[var(--background)] px-3 text-sm text-[var(--foreground)]'
function Select({label,choices,value,onChange,placeholder}){
  return <label className="flex flex-col gap-1.5">{label}
    <select className={control} value={value || ''} onChange={e=>onChange(e.target.value)}>
      {placeholder && <option value="">{placeholder}</option>}
      {Object.entries(choices).map(([k,v])=><option key={k} value={k}>{v}</option>)}
    </select>
  </label>
}

export default function EmailFilters({filters,sort,change,search,setSearch,domain,setDomain,reset,invalid}){
  const [more,setMore] = useState(false)
  const chips = {
    preset:presets[filters.preset],
    status:statuses[filters.status],domain:filters.domain && (filters.domain_exact?'Exact domain ':'Domain contains ')+filters.domain,
    flagged:flags[filters.flagged],reason:reasons[filters.reason],score:filters.score && 'Score '+scores[filters.score],
    date_from:filters.date_from && 'From '+filters.date_from,date_to:filters.date_to && 'Through '+filters.date_to,
  }
  const applied = Object.entries(chips).filter(([,v])=>v)
  return <div className="p-4 space-y-3 text-xs font-medium">
    <div className="flex flex-wrap items-center gap-3">
      <label className="relative w-full md:flex-1 md:min-w-52">
        <span className="sr-only">Search by email or domain</span>
        <Search size={17} className="absolute left-3 top-3 text-[var(--foreground-muted)]"/>
        <input type="search" className={control+' !pl-10'} placeholder="Search email or domain" value={search} onChange={e=>setSearch(e.target.value)}/>
      </label>
      <div className="w-full sm:w-44">
        <Select label={<span className="sr-only">Result</span>} choices={statuses} value={filters.status}
          placeholder="All results" onChange={status=>change({status})}/>
      </div>
      <button className={'border rounded-lg h-10 px-4 flex items-center gap-2 text-sm '+(more?'border-[var(--primary)] text-[var(--primary)]':'')} aria-expanded={more} onClick={()=>setMore(!more)}>
        <SlidersHorizontal size={16}/>Filters
      </button>
      <label className="relative flex-1 sm:flex-none sm:w-56">
        <span className="sr-only">Sort results</span>
        {sort.sort_order==='desc'? <ArrowDownWideNarrow size={17} className="absolute left-3 top-3 pointer-events-none"/>:<ArrowUpNarrowWide size={17} className="absolute left-3 top-3 pointer-events-none"/>}
        <select className={control+' !pl-10 !pr-8 appearance-none cursor-pointer'} value={sort.sort_by+'-'+sort.sort_order}
          onChange={e=>{const [sort_by,sort_order]=e.target.value.split('-');change({sort_by,sort_order})}}>
          {Object.entries(orders).map(([key,names])=><optgroup label={fields[key]} key={key}>
            <option value={key+'-desc'}>{names[0]}</option>
            <option value={key+'-asc'}>{names[1]}</option>
          </optgroup>)}
        </select>
        <ChevronDown size={15} className="absolute right-3 top-3 pointer-events-none"/>
      </label>
    </div>
    {more && <div className="grid gap-3 grid-cols-2 lg:grid-cols-3 border-t pt-3">
      <Select label="Primary reason" choices={reasons} placeholder="All reasons" value={filters.reason} onChange={reason=>change({reason})}/>
      <label>{filters.domain_exact?'Exact domain':'Domain contains'}
        <input className={control+' mt-1.5'} value={domain} placeholder="example.com" onChange={e=>setDomain(e.target.value)}/></label>
      <Select label="Address flags" choices={flags} placeholder="All addresses" value={filters.flagged} onChange={flagged=>change({flagged})}/>
      <Select label="Score" choices={scores} placeholder="All scores" value={filters.score} onChange={score=>change({score})}/>
      <label>Verified from (IST)<input type="date" className={control+' mt-1.5'} value={filters.date_from || ''} onChange={e=>change({date_from:e.target.value})}/></label>
      <label>Verified through (IST)<input type="date" className={control+' mt-1.5'} value={filters.date_to || ''} onChange={e=>change({date_to:e.target.value})}/></label>
    </div>}
    {invalid && <p role="alert" className="text-error">Choose an end date on or after the start date.</p>}
    {(applied.length>0 || filters.search) && <div className="flex flex-wrap items-center gap-2">
      {applied.map(([key,value])=><button className="inline-flex items-center gap-1 border rounded-full py-1 px-3 break-all" key={key}
        onClick={()=>change({[key]:''})}>{value}<X size={13}/></button>)}
      <button className="text-[var(--primary)] text-sm" onClick={reset}>Clear all filters</button>
    </div>}
  </div>
}
