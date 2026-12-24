import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { useWorkspace } from '@/Workspace'
import { getProviderMetrics, saveDelivery } from '@/services/api'
import { formatDateTimeShortIST } from '@/utils/dateUtils'

const labels = {delivered:'Delivered',hard_bounce:'Hard bounce',soft_bounce:'Soft bounce'}

export function ProviderMetrics(){
  const [open,setOpen] = useState(false)
  const query = useQuery({queryKey:['emails','provider-metrics'],enabled:open,
    queryFn:({signal})=>getProviderMetrics(signal),staleTime:15000})
  return <details className="card !py-3 text-sm" onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary className="cursor-pointer font-semibold">Delivery by provider <span className="font-normal text-[var(--foreground-muted)]"> &middot; Workspace reports over 30 days</span></summary>
    <p className="my-3 text-[var(--foreground-muted)]">Agreement compares Safe with delivery and Unsafe with hard bounces. It excludes temporary failures, Risky and Unknown. Reported samples may not represent the entire list.</p>
    {query.isError ? <button onClick={()=>query.refetch()}>Reports unavailable. Retry</button> :
      query.isLoading ? 'Loading reports...' : !query.data?.length ?
      'No reported outcomes yet. Expand an address to record its delivery result.' :
      <div className="overflow-x-auto"><table className="w-full text-left tabular-nums whitespace-nowrap">
        <thead><tr>{['Provider','Reports','Delivered','Hard bounces','Soft bounces','Safe bounced','Unsafe delivered','Agreement'].map(t=><th className="py-2 pr-5" key={t}>{t}</th>)}</tr></thead>
        <tbody>{query.data.map(r=><tr className="border-t" key={r.provider}>
          {['provider','reports','delivered','hard_bounce','soft_bounce','safe_bounced','unsafe_delivered'].map(k=>
            <td key={k} className="py-2 pr-5">{r[k]}</td>)}
          <td>{r.comparable ? (100*r.matched/r.comparable).toFixed(1)+'% ('+r.matched+'/'+r.comparable+')' : 'N/A'}</td>
        </tr>)}</tbody>
      </table></div>}
  </details>
}

export function DeliveryHistory({row}){
  const admin = useWorkspace()?.user?.role==='admin'
  const client = useQueryClient()
  const [saving,setSaving] = useState(false)
  const history = row.delivery_history
  const current = history && history.checked_at === ((row.smtp_outcome && row.smtp_checked_at) || row.verified_at)
  async function record(outcome){
    if(!outcome || saving) return
    setSaving(true)
    try {
      await saveDelivery(row,outcome)
      toast.success(outcome==='clear'?'Report removed':'Delivery report saved')
    } catch(error) {
      toast.error(error.response?.status===409?'Verification changed. Review the latest result.':'Could not save delivery report.')
    } finally {
      await client.invalidateQueries({queryKey:['emails']})
      setSaving(false)
    }
  }
  return <div className="mt-4 border-t pt-3 flex flex-wrap items-center justify-between gap-3">
    <div><p className="font-medium">Delivery history &middot; 30 days</p>
      {history ? <>
        <p>{history.delivered} delivered &middot; {history.hard_bounce} hard bounces &middot; {history.soft_bounce} soft bounces</p>
        <p className="text-xs text-[var(--foreground-muted)]">Latest check with feedback &middot; {labels[history.latest]} &middot; Reported {formatDateTimeShortIST(history.recorded_at)} IST</p>
      </> : <p className="text-[var(--foreground-muted)]">No delivery reports for this address.</p>}
    </div>
    {admin && row.verified_at && <label className="grid gap-1">Report actual delivery for this check
      <select className="rounded-lg border p-2 bg-[var(--card)]" disabled={saving}
        value={current?history.latest:''} onChange={e=>record(e.target.value)}>
        <option value="" disabled>Select outcome</option>
        {Object.entries(labels).map(([value,label])=><option key={value} value={value}>{label}</option>)}
        {current && <option value="clear">Remove this report</option>}
      </select>
    </label>}
  </div>
}
