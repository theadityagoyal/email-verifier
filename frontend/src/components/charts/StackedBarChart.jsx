import { useState } from 'react'
import { statuses, totalOf } from '@/components/pages/EmailInsights'

const colors = {unknown:'bg-slate-400',safe:'bg-emerald-500',risky:'bg-amber-500',unsafe:'bg-red-500',processing:'bg-blue-500',error:'bg-purple-500'}
const day = new Intl.DateTimeFormat('en-IN',{day:'numeric',month:'short',timeZone:'Asia/Kolkata'})
const month = new Intl.DateTimeFormat('en-IN',{month:'short',year:'numeric',timeZone:'Asia/Kolkata'})
const format = date=>day.format(new Date(date))

// Rows contain consecutive IST dates including days without any activity.
export function activityPeriods(data){
  const monthly = data.length>90
  const step = data.length>30 ? 7 : 1
  const periods=[]
  data.forEach((row,i)=>{
    const id = monthly ? row.date.slice(0,7) : Math.floor(i/step)
    if(periods.at(-1)?.id!==id) periods.push({id,start:row.date,total:0})
    const group = periods.at(-1)
    group.end=row.date
    for(const key of Object.keys(statuses)) group[key]=(group[key] || 0)+(row[key] || 0)
    group.total+=totalOf(row)
  })
  return periods.map(group=>({
    ...group,
    label:monthly ? month.format(new Date(group.start)) : group.start===group.end ?
      format(group.start) : format(group.start)+' - '+format(group.end),
  }))
}

export default function StackedBarChart({data}){
  const [selected,setSelected] = useState(null)
  const [mix,setMix] = useState(false)
  const periods=activityPeriods(data)
  const peak=Math.max(...periods.map(p=>p.total))
  if(!(peak>0)) return <p className="text-sm py-12 text-center">No addresses added during this period.</p>
  const current=periods.find(p=>p.start===selected) || periods.find(p=>p.total===peak)
  const keys=Object.keys(colors).filter(key=>periods.some(p=>p[key]))
  return <div className="mt-5">
    <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--foreground-muted)]">
      <div role="group" aria-label="Chart view" className="inline-flex rounded-lg bg-[var(--background)] p-1">
        {['Volume','Result mix'].map((label,i)=><button key={label} type="button" aria-pressed={mix===Boolean(i)}
          onClick={()=>setMix(Boolean(i))}
          className="rounded-md px-3 py-2 font-medium aria-pressed:bg-violet-700 aria-pressed:text-white">{label}</button>)}
      </div>
      <span>{data.length>90?'Monthly':data.length>30?'7-day groups':'Daily'} &middot; IST</span>
    </div>
    <p className="mt-3 text-xs text-[var(--foreground-muted)]">
      {mix?'Each non-empty bar shows 100% of addresses added in that interval.':'Tallest bar · '+peak.toLocaleString()+' addresses'}
    </p>
    <div className="relative flex h-40 mt-2 border-y" role="group" aria-label="Addresses added by date. Select a bar to see its results.">
      <span className="absolute top-1/2 inset-x-0 border-t border-dashed pointer-events-none"/>
      {periods.map(period=><button key={period.start} type="button"
        className="relative flex-1 min-w-0 flex items-end justify-center rounded-t-md hover:bg-[var(--muted)] aria-pressed:bg-[var(--muted)] focus-visible:ring-2 focus-visible:ring-[var(--primary)]"
        onFocus={()=>setSelected(period.start)} onClick={()=>setSelected(period.start)}
        aria-pressed={period===current} aria-label={period.label+', '+period.total.toLocaleString()+' addresses'}>
        <span className="flex flex-col-reverse rounded-t overflow-hidden w-[68%] max-w-9" style={{height:period.total ? (mix?'100%':'max(3px,'+period.total*100/peak+'%)') : '0'}}>
          {keys.map(key=><span key={key} className={colors[key]} style={{flex:period[key]}}/>)}
        </span>
      </button>)}
    </div>
    <div className="flex justify-between text-xs mt-2 text-[var(--foreground-muted)]">
      <span>{format(periods[0].start)}</span><span>{format(periods.at(-1).end)}</span>
    </div>
    <div aria-live="polite" className="text-sm mt-4 p-3 rounded-lg bg-[var(--background)]">
      <div className="flex flex-wrap justify-between gap-2 font-semibold">
        <span>{current.label}</span><span>{current.total.toLocaleString()} added</span>
      </div>
      <div className="mt-2 flex flex-wrap gap-x-4 gap-y-2 tabular-nums text-xs">
        {keys.map(key=><span key={key} className="inline-flex items-center gap-1.5">
          <span className={'size-2 rounded-full '+colors[key]}/>{statuses[key]} <strong>{current[key].toLocaleString()}</strong>
          {mix && current.total>0 && <span>({(100*current[key]/current.total).toFixed(1)}%)</span>}
        </span>)}
      </div>
    </div>
  </div>
}
