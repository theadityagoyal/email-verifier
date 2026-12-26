import { useEffect, useRef, useState } from 'react'
import { Link } from 'react-router-dom'
import { useQuery } from '@tanstack/react-query'
import { X, Download } from 'lucide-react'
import toast from 'react-hot-toast'
import { getDomainDetails, downloadEmailsExport } from '@/services/api'
import { formatDateTimeIST } from '@/utils/dateUtils'
import DomainAge from '@/components/verify/DomainAge'

const signalLabel = value=>value == null ? 'Unknown' : value ? 'Present' : 'Missing'
export const rate = value=>value == null ? '\u2014' : Number(value.toFixed(1))+'%'

function advice(r){
  if (r.mx_status==='No MX') return 'Check spelling and mail routing before using these addresses.'
  if (r.disposable_count) return 'Review temporary addresses and request permanent contact details.'
  if (r.unsafe_count) return 'Review unsafe addresses first. Confirm corrections before using them.'
  if (r.stale) return 'Recheck results older than 90 days before relying on them.'
  if (r.catch_all_count) return 'A catch-all server can accept unknown recipients. Confirm individual mailboxes.'
  if (r.risky_count) return 'Inspect risky addresses and their verification reasons.'
  if (r.error_count) return 'Review failed checks before judging this domain.'
  if (r.low_sample) return 'Too few results for a domain verdict. Review individual checks.'
  return 'Review individual results when selecting addresses for use.'
}

function Comparison({windows}){
  const periods = [windows.recent,windows.previous].map(r=>{
    const total = r.safe+r.risky+r.unsafe
    return {total, risk:total ? 100*(r.risky+r.unsafe)/total : null}
  })
  return <section>
    <h3 className="font-semibold mb-2">Risk by verification date</h3>
    {periods.map(({total,risk},i)=><div key={i} className="flex justify-between gap-2 py-1">
      <span>{i?'Previous 7 days':'Last 7 days'}</span>
      <span>{total ? rate(risk)+' of '+total.toLocaleString()+' results' : 'No results'}</span>
    </div>)}
    <p className="text-xs text-[var(--foreground-muted)] mt-2">Each address appears once, by its latest saved verification. These groups may contain different addresses.</p>
  </section>
}

export default function DomainPanel({jobId,row,close}){
  const dialog = useRef(null)
  const [busy,setBusy] = useState(false)
  const {domain} = row
  const url = '/emails?domain='+encodeURIComponent(domain)+'&domain_exact=1'+(jobId?'&job_id='+encodeURIComponent(jobId):'')
  const {data,error,refetch} = useQuery({
    queryKey:jobId?['domain-details',domain,jobId]:['domain-details',domain],queryFn:({signal})=>getDomainDetails(domain,signal,jobId),staleTime:30000,
  })
  useEffect(()=>{
    const el = dialog.current
    el.showModal()
    return ()=>el.close()
  },[])
  async function download(){
    setBusy(true)
    try { await downloadEmailsExport({domain,domain_exact:true,job_id:jobId}) }
    catch { toast.error('Could not export emails') }
    finally { setBusy(false) }
  }
  return <dialog ref={dialog} onCancel={close} onClick={e=>{if(e.target===dialog.current)close()}}
    aria-labelledby="domain-title" className="m-0 ml-auto w-full max-w-md h-dvh max-h-none bg-[var(--card)] text-[var(--foreground)] backdrop:bg-black/40">
    <div className="p-5 space-y-5 text-sm min-h-full">
      <header className="flex justify-between gap-3 items-start">
        <div><h2 className="text-xl font-bold break-all" id="domain-title">{domain}</h2>
          <p className="text-xs text-[var(--foreground-muted)] mt-1">Last verified {row.last_verified ? formatDateTimeIST(row.last_verified)+' IST' : 'unknown'}</p>
        </div>
        <button aria-label="Close domain details" onClick={close} className="p-2"><X size={18}/></button>
      </header>
      <div className="rounded-lg bg-[var(--background)] p-3">{advice(row)}</div>
      <div className="flex gap-4 flex-wrap">
        <Link to={url} className="text-[var(--primary)] font-semibold">View all {row.total_emails.toLocaleString()} emails</Link>
        <button disabled={busy} onClick={download} className="inline-flex items-center gap-1"><Download size={14}/>Export emails</button>
      </div>
      <DomainAge domain={domain}/>
      <section>
        <h3 className="font-semibold">Email quality</h3>
        {['safe','risky','unsafe','unknown','processing','error'].map(key=>{
          const count=row[key+'_count']
          const share=row.classified && ['safe','risky','unsafe'].includes(key)?rate(100*count/row.classified):null
          return count>0 && <Link className="flex justify-between border-b py-2 hover:underline capitalize" key={key} to={url+'&status='+key}>
            {key}<span>{count.toLocaleString()} {share && '('+share+')'}</span>
          </Link>
        })}
        <div className="flex gap-3 flex-wrap mt-3">
          {[['disposable','Disposable'],['catch_all','Catch-all'],['role_based','Role accounts']].map(([key,label])=>row[key+'_count']>0 &&
            <Link className="underline" key={key} to={url+'&flagged='+key}>{label} ({row[key+'_count']})</Link>)}
        </div>
        {row.stale>0 && <p className="mt-2">{row.stale} results are over 90 days old.</p>}
      </section>
      {error && <p role="alert">Details unavailable. <button className="underline" onClick={()=>refetch()}>Retry</button></p>}
      {!data && !error && <p role="status">Loading saved checks...</p>}
      {data && <>
        <section><h3 className="font-semibold mb-2">Saved DNS checks</h3>
          <p className="break-all">MX &middot; {data.mx?.length ? data.mx.join(', ') : data.mx==null?'Unknown':'No records'}</p>
          <p>SPF &middot; {signalLabel(data.dns?.spf_valid)}</p>
          <p>DMARC &middot; {signalLabel(data.dns?.dmarc_valid)}</p>
          <p className="mt-1 text-xs text-[var(--foreground-muted)]">SPF and DMARC show record presence only.</p>
        </section>
        {!!data.reasons.length && <section><h3 className="font-semibold mb-2">Common reasons for review</h3>
          {data.reasons.map(r=><p key={r.reason_code} className="flex justify-between capitalize py-1">{r.reason_code.replaceAll('_',' ').toLowerCase()}<span>{r.amount}</span></p>)}
        </section>}
        <Comparison windows={data.windows}/>
      </>}
    </div>
  </dialog>
}
