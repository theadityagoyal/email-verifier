import { Link } from 'react-router-dom'
import { ArrowRight, ChevronRight, History } from 'lucide-react'
import StatusBadge from '@/components/ui/StatusBadge'
import { relativeTime, formatDateTimeShortIST } from '@/utils/dateUtils'

export default function RecentVerificationsList({query,busy,selected,onSelect}){
  return <aside className="card no-print min-w-0 !p-0 overflow-hidden">
    <div className="p-5">
      <h2 className="font-semibold flex items-center gap-2"><History size={18} className="text-[var(--primary)]"/>Recent checks</h2>
      <p className="text-sm text-[var(--foreground-muted)] mt-1">Select an address to review its saved result.</p>
    </div>
    {query.isLoading?<p role="status" className="px-5 pb-5 text-sm">Loading recent checks...</p>:
      query.isError?<p role="alert" className="px-5 pb-5 text-sm">Could not load checks. <button className="underline" onClick={()=>query.refetch()}>Retry</button></p>:
      !query.data?.length?<p className="px-5 pb-5 text-sm">Your first result will appear here.</p>:
      query.data.map(row=><button key={row.email} type="button" aria-pressed={selected===row.email} disabled={busy}
        onClick={()=>onSelect(row)} className="text-left w-full border-t px-5 py-3.5 hover:bg-[var(--card-hover)] aria-pressed:bg-[var(--background)] disabled:opacity-60">
        <span className="flex gap-2 justify-between items-center text-sm font-medium">
          <span className="break-all">{row.email}</span><ChevronRight size={16} className="text-[var(--foreground-muted)] shrink-0"/>
        </span>
        <span className="flex mt-2 gap-2 items-center flex-wrap text-xs text-[var(--foreground-muted)]">
          <StatusBadge email={row} showIcon={false}/>
          {row.score!=null && !['processing','error','uncertain'].includes(row.status) && <span className="tabular-nums">{row.score}/100</span>}
          {row.verified_at && <span className="ml-auto" title={formatDateTimeShortIST(row.verified_at)+' IST'}>{relativeTime(row.verified_at)}</span>}
        </span>
      </button>)}
    <Link to="/emails" className="flex items-center justify-between border-t text-sm font-semibold text-[var(--primary)] p-5">View email list <ArrowRight size={16}/></Link>
  </aside>
}
