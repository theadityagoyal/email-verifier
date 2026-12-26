import { Globe, ShieldAlert, MailX, Timer, Inbox, History } from 'lucide-react'

const cards = [
  ['all','All domains','addresses',Globe,{}],
  ['high','High risk','risky or unsafe',ShieldAlert,{risk_filter:'High Risk'}],
  ['missing','No MX','addresses',MailX,{mx_status:'No MX'}],
  ['temporary','Disposable','temporary',Timer,{provider:'Disposable'}],
  ['catch','Catch-all','catch-all',Inbox,{flags:'Catch All'}],
  ['old','Checks over 90 days old','older emails',History,{age:'stale'}],
]

export default function DomainStats({ overview, active, choose }) {
  return <div className="grid grid-cols-2 md:grid-cols-3 xl:grid-cols-6 gap-2" aria-label="Quick filters across all domains">
    {cards.map(([key,label,caption,Icon,filters])=>{
      const selected = Object.keys(active).filter(key=>key!=="job_id").length === Object.keys(filters).length && Object.entries(filters).every(([k,v])=>active[k] === v)
      const counts = overview?.[key]
      return <button key={key} aria-pressed={selected} onClick={()=>choose(filters)}
        className={'card !p-3 text-left hover:border-[var(--primary)] '+(selected?'!border-[var(--primary)] ring-1 ring-[var(--primary)]':'')}>
        <div className="flex items-center gap-1.5 text-sm font-medium"><Icon size={16} className="text-[var(--primary)] shrink-0"/>{label}</div>
        <div className="my-1 text-2xl font-semibold tabular-nums">{counts?.[0].toLocaleString() ?? '\u2014'}{key==='old' && counts && <span className="text-xs font-normal"> {counts[0]===1?'domain':'domains'}</span>}</div>
        <div className="text-xs text-[var(--foreground-muted)]">{counts ? counts[1].toLocaleString()+' '+(key==='old'?(counts[1]===1?'email to recheck':'emails to recheck'):caption) : ' '}</div>
      </button>
    })}
  </div>
}
