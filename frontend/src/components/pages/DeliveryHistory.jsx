import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import toast from 'react-hot-toast'
import { useWorkspace } from '@/Workspace'
import { getProviderMetrics, saveDelivery } from '@/services/api'
import { formatDateTimeShortIST } from '@/utils/dateUtils'
import { useActionDialog } from '@/components/ui/ActionDialog'

const labels = {delivered:'Delivered',hard_bounce:'Hard bounce',soft_bounce:'Soft bounce',complaint:'Complaint',trap_report:'Reported spam trap'}

export function ProviderMetrics(){
  const [open,setOpen] = useState(false)
  const query = useQuery({queryKey:['emails','provider-metrics'],enabled:open,
    queryFn:({signal})=>getProviderMetrics(signal),staleTime:15000,refetchInterval:open?60000:false})
  return <details open={open} className="card !py-3 text-sm" onToggle={e=>setOpen(e.currentTarget.open)}>
    <summary className="cursor-pointer font-semibold">Delivery by provider <span className="font-normal text-[var(--foreground-muted)]"> &middot; Workspace reports over 30 days</span></summary>
    <p className="my-3 text-[var(--foreground-muted)]">Agreement compares Safe with delivery and Unsafe with hard bounces. It excludes temporary failures, Risky and Unknown. Reported samples may not represent the entire list.</p>
    {query.isError ? <button onClick={()=>query.refetch()}>Reports unavailable. Retry</button> :
      query.isLoading ? 'Loading reports...' : !query.data?.length ?
      'No reported outcomes yet. Admins can record delivery results by expanding an address in Email List.' :
      <div className="overflow-x-auto"><table className="w-full text-left tabular-nums whitespace-nowrap">
        <thead><tr>{['Provider','Reports','Delivered','Hard bounces','Soft bounces','Complaints','Trap reports','Safe bounced','Unsafe delivered','Agreement'].map(t=><th className="py-2 pr-5" key={t}>{t}</th>)}</tr></thead>
        <tbody>{query.data.map(r=><tr className="border-t" key={r.provider}>
          {['provider','reports','delivered','hard_bounce','soft_bounce','complaint','trap_report','safe_bounced','unsafe_delivered'].map(k=>
            <td key={k} className="py-2 pr-5">{r[k]}</td>)}
          <td>{r.comparable ? (100*r.matched/r.comparable).toFixed(1)+'% ('+r.matched+'/'+r.comparable+')' : 'N/A'}</td>
        </tr>)}</tbody>
      </table></div>}
  </details>
}

export function DeliveryHistory({row}){
  const [ask, dialog] = useActionDialog()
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
    {dialog}
    <div><p className="font-medium">Delivery history &middot; 30 days</p>
      <Assessment row={row}/>
      {history ? <>
        <p>{history.delivered} delivered &middot; {history.hard_bounce} hard bounces &middot; {history.soft_bounce} soft bounces</p>
        <p className="text-xs text-[var(--foreground-muted)]">Latest check with feedback &middot; {labels[history.latest]} &middot; Reported {formatDateTimeShortIST(history.recorded_at)} IST</p>
      </> : <p className="text-[var(--foreground-muted)]">No delivery reports for this address.</p>}
    </div>
    {admin && row.verified_at && <label className="grid gap-1">Report actual delivery for this check
      <select className="rounded-lg border p-2 bg-[var(--card)]" disabled={saving}
        value={current?history.latest:''} onChange={e=>e.target.value==='clear' ? ask({
          title:'Remove delivery report?', subject:row.email, detail:labels[history.latest],
          message:'This removes the reported delivery outcome for this check. The verification result stays available.',
          actionLabel:'Remove report', onConfirm:()=>record('clear'),
        }) : record(e.target.value)}>
        <option value="" disabled>Select outcome</option>
        {Object.entries(labels).map(([value,label])=><option key={value} value={value}>{label}</option>)}
        {current && <option value="clear">Remove this report</option>}
      </select>
    </label>}
  </div>
}

const actions = {reviewed:'No additional warning',confirm:'Confirm before sending',hold:'Hold sending',retry_later:'Retry later'}
const signals = {
  suppressed:'Suppressed by this workspace. Excluded from Safe exports.',
  rate_limited:'Mailbox verification delayed by a temporary limit',
  catch_all_previous_delivery:'Accept-all domain with past delivery',
  catch_all_previous_failure:'Accept-all domain with a hard bounce',
  catch_all_temporary_failure:'Accept-all domain with a temporary failure',
  catch_all_unconfirmed:'Accept-all domain without mailbox evidence',
  frequent_domain_bounces:'Frequent hard bounces on this domain',
  previous_delivery:'Previously delivered', conflicting_evidence:'Conflicting evidence',
  soft_bounce:'Temporary delivery failure', hard_bounce:'Permanent delivery failure',
  disposable:'Disposable address', complaint:'Complaint received', trap_report:'Reported spam trap',
  dns_unavailable:'DNS lookup unavailable',
  gateway_response:'Gateway accepted the request. Confirm the mailbox separately.',
  check_blocked:'SMTP check unavailable',
}

export function Assessment({row}){
  const a = row.assessment
  if(!a || (a.action==='reviewed' && !a.reasons.length)) return null
  return <div className="my-2 rounded-lg border px-3 py-2 text-sm">
    <strong className={a.action==='hold'?'text-red-600':''}>{actions[a.action]}</strong>
    {a.delivery_score!=null && <span> &middot; Delivery score {a.delivery_score}/100</span>}
    {!!a.reasons.length && <p className="mt-1">{a.reasons.map(k=>signals[k] || k).join(' / ')}</p>}
    {a.domain_samples>0 && <p>Domain hard bounces {a.domain_hard_bounces}/{a.domain_samples} reported outcomes in 30 days</p>}
    <p className="text-xs text-[var(--foreground-muted)]">Delivery guidance uses recent reports. Past delivery does not confirm a current mailbox.</p>
  </div>
}
