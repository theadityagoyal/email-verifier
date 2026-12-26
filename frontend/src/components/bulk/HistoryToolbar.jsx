import { Search, CalendarDays, ArrowDownWideNarrow, ListFilter } from 'lucide-react'
const control='h-10 text-sm w-full bg-[var(--background)] rounded-lg border pl-9 pr-2'
export default function HistoryToolbar({tracking,search,onSearchChange,dateFilter,onDateFilterChange,statusFilter,onStatusFilterChange,sortBy,onSortChange,reset}){
  const menus=[
    ['Status',ListFilter,statusFilter,onStatusFilterChange,{all:'All statuses',processing:'Processing',pending:'Pending',completed:'Completed',failed:'Failed',cancelled:'Cancelled'}],
    ['Upload date',CalendarDays,dateFilter,onDateFilterChange,{all:'All dates',today:'Today',yesterday:'Yesterday',last7:'Last 7 days',month:'This month'}],
    ['Sort uploads',ArrowDownWideNarrow,sortBy,onSortChange,{status:'Active first',newest:'Newest first',oldest:'Oldest first',volume:'Largest first',az:'Name A to Z',za:'Name Z to A'}],
  ]
  return <div className="flex flex-wrap items-center gap-2">
    <label className="relative flex-auto basis-full lg:basis-52">
      <Search size={16} className="absolute left-3 top-3 text-[var(--foreground-muted)]"/>
      <input type="search" aria-label="Search upload history" placeholder="Search filename or paste upload ID to track" value={search} onChange={e=>onSearchChange(e.target.value)} className={control}/>
    </label>
    {!tracking && menus.map(([label,Icon,value,update,choices])=><label key={label} className="relative flex-1 min-w-36 lg:flex-none lg:w-44">
      <Icon size={16} className="absolute left-3 top-3 text-[var(--foreground-muted)] pointer-events-none"/>
      <select aria-label={label} className={control} value={value} onChange={e=>update(e.target.value)}>
        {Object.entries(choices).map(([key,name])=><option key={key} value={key}>{name}</option>)}
      </select>
    </label>)}
    {(search || statusFilter!=='all' || dateFilter!=='all') && <button className="text-sm text-[var(--primary)] px-2" onClick={tracking?()=>onSearchChange(""):reset}>{tracking?"Back to uploads":"Reset"}</button>}
  </div>
}
