import { Fragment, useState } from 'react'
import { ChevronRight, Copy, Check } from 'lucide-react'
import toast from 'react-hot-toast'
import { Link } from 'react-router-dom'
import { statuses, indicators } from './EmailInsights'
import { formatDateTimeShortIST } from '@/utils/dateUtils'
import { getVerificationReason } from '@/utils/verificationReason'
import { getStatusBucket } from '@/utils/statusBucket'
import { CHECK_DEFS, resolveCheckStatus, reasonLabel, guidance } from '@/components/verify/statusConfig'
import { DeliveryHistory } from './DeliveryHistory'
import SortHeader from './SortHeader'
import RetryTiming from '@/components/verify/RetryTiming'
import ScoreExplanation from '@/components/verify/ScoreExplanation'
import DomainSuggestion from '@/components/verify/DomainSuggestion'

function Result({row}){
  const key=getStatusBucket(row)
  const [Icon,color]=indicators[key]
  return <span className={'inline-flex items-center gap-1.5 rounded-lg font-semibold text-sm px-2.5 py-1 '+color}>
    <Icon size={16} aria-hidden="true"/>{statuses[key]}
  </span>
}

function Verified({value}){
  if(!value) return <span className="text-[var(--foreground-muted)]">Not verified</span>
  const [day,time] = formatDateTimeShortIST(value).split(', ')
  return <time dateTime={value+'Z'} className="inline-flex flex-wrap gap-x-2 items-baseline tabular-nums">
    <span>{day}</span><span className="text-[var(--foreground-muted)] text-xs">{time}</span>
  </time>
}

const advice = {
  error:'Retry this address before using it.',
  processing:'Wait for verification to finish.',
  unknown:'This address could not be confirmed. Check again later.',
  risky:'Confirm the recipient before using this address.',
  unsafe:'Check the spelling or request a corrected address.',
  safe:'No high-risk signals were found in the last check.',
}

function Details({jobId,row,reason,byDomain}){
  const status = getStatusBucket(row)
  const history = row.delivery_history
  const recommendation = row.assessment?.action==='hold' ? 'Hold sending. Review the delivery warnings before using this address.'
    : history?.latest==='hard_bounce' ? 'Recent hard bounce. Pause sending until the recipient confirms the address.'
    : history?.latest==='soft_bounce' ? 'Temporary delivery failure reported. Check again before resending.'
    : row.catch_all && history?.latest==='delivered' ? 'Previously delivered. The current accept-all response still leaves this mailbox unconfirmed.'
    : row.sub_status==='smtp_ambiguous_trusted'
    ? 'This saved result is inconclusive. Recheck before relying on the original rating.'
    : advice[status]
  const complete = status!=='error' && status!=='processing'
  return <tr><td colSpan={7} className="bg-[var(--background)] p-4">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div><p className="font-medium">{recommendation}</p>
        <p className="mt-1 text-[var(--foreground-muted)]">{reason.fullReason}</p>
      </div>
      {row.domain && <div className="flex flex-wrap gap-3">
        {byDomain && <button className="underline" onClick={()=>byDomain(row.domain)}>Filter to this domain</button>}
        <Link className="underline" to={'/domains?search='+encodeURIComponent(row.domain)+(jobId?"&job_id="+encodeURIComponent(jobId):"")}>Domain report</Link>
      </div>}
    </div>
    <DomainSuggestion email={row.email}/>
    {complete && <RetryTiming row={row}/>}
    {complete && <div className="mt-3"><ScoreExplanation row={row}/></div>}
    {complete && <dl className="mt-4 grid grid-cols-2 md:grid-cols-3 xl:grid-cols-5 gap-3">
      {CHECK_DEFS.map(def=>{
        const label = resolveCheckStatus(def.key,row).label
        return <div key={def.key}><dt className="text-xs text-[var(--foreground-muted)]">{def.title}</dt>
          <dd className="font-medium">{label}</dd></div>
      })}
    </dl>}
    {complete && <DeliveryHistory row={row}/>}
  </td></tr>
}

export default function EmailResults({jobId,rows,selected=[],setSelected,byDomain,sort,change}){
  const [open,setOpen] = useState('')
  const [copied,setCopied] = useState('')
  const all = rows.length>0 && rows.every(r=>selected.includes(r.email))
  const header = (label,field)=>!sort ? <th className="px-4 text-sm font-semibold text-[var(--foreground-muted)]">{label}</th> : <SortHeader className="!text-sm !normal-case !tracking-normal" label={label} field={field} sortBy={sort.sort_by} sortOrder={sort.sort_order}
    onSort={(key,order)=>change({sort_by:key,sort_order:order || 'asc'})}/>
  async function copy(value){
    try { await navigator.clipboard.writeText(value); setCopied(value); toast.success('Address copied'); setTimeout(()=>setCopied(old=>old===value?'':old),1600) }
    catch { toast.error('Copy unavailable. Select the address to copy it.') }
  }
  return <div className="overflow-auto max-h-[68vh] max-[850px]:max-h-none">
    <table className="email-results w-full text-left text-sm table-fixed">
      <colgroup className="max-[850px]:hidden"><col style={{width:setSelected?'3rem':'0'}}/><col/><col style={{width:'14%'}}/><col style={{width:'10%'}}/><col style={{width:'19%'}}/><col style={{width:'18%'}}/><col style={{width:'4rem'}}/></colgroup>
      <thead className="sticky top-0 bg-[var(--background)] z-10">
        <tr>
          <th className={setSelected?"pl-4":""}>{setSelected && <input type="checkbox" checked={all} aria-label="Select this page" onChange={()=>setSelected(all?[]:rows.map(r=>r.email))}/>}</th>
          {header('Email address','email')}{header('Result','status')}{header('Score','score')}
          <th className="px-4 text-sm font-semibold text-[var(--foreground-muted)]">Reason</th>
          {header('Verified (IST)','verified_at')}
          <th className="text-center text-sm text-[var(--foreground-muted)]">Copy</th>
        </tr>
      </thead>
      <tbody>{rows.map(row=>{
        const name = row.email
        const expanded = open===name
        const trace = row.smtp_diagnostics
        const reason = getStatusBucket(row)==='unknown' && (trace?.policy_detail || ['checks_paused','provider_paused','non_public_mx','rate_cooldown','rate_limited','local_capacity'].includes(trace?.reason))
          ? {shortReason:reasonLabel(row),fullReason:guidance(row)} : getVerificationReason(row)
        return <Fragment key={name}>
          <tr className={'email-result border-t hover:bg-[var(--card-hover)] '+(selected.includes(name)||expanded?'bg-[var(--card-hover)]':'')}>
            <td className={setSelected?"pl-4":""}>{setSelected && <input type="checkbox" checked={selected.includes(name)} aria-label={'Select '+name}
              onChange={()=>setSelected(old=>old.includes(name)?old.filter(v=>v!==name):[...old,name])}/>}</td>
            <td className="pl-4 pr-2 py-4">
              <button aria-expanded={expanded} className="flex w-full items-center gap-2 text-left font-semibold hover:text-[var(--primary)]"
                onClick={()=>setOpen(expanded?'':name)}>
                <ChevronRight size={17} className={'shrink-0 '+(expanded?'rotate-90 text-[var(--primary)]':'text-[var(--foreground-muted)]')}/>
                <span className="min-w-0 break-all">{name}</span>
              </button>
              <div className="ml-6 mt-1 flex flex-wrap items-center gap-x-2 text-xs text-[var(--foreground-muted)]">
                <span title={row.provider_source==='smtp'?'Detected from the responding mail server':'Based on saved mail routing records'}>
                  {row.smtp_diagnostics?.gateway?'Gateway':'Provider'} {row.mail_provider || (row.smtp_diagnostics?.provider!=='Other' && row.smtp_diagnostics?.provider) || 'unknown'}
                  {row.provider_source==='mx'?' (MX)':''}
                </span>
                {row.assessment?.reasons?.includes('suppressed') && <strong className="text-red-600">Suppressed</strong>}
                {!!row.delivery_history?.complaint && <strong className="text-red-600">Complaint</strong>}
                {!!row.delivery_history?.trap_report && <strong className="text-red-600">Reported spam trap</strong>}
                {row.delivery_history?.latest==='hard_bounce' && <strong className="text-red-600">Hard bounce</strong>}
                {row.delivery_history?.latest==='soft_bounce' && <strong className="text-amber-600">Soft bounce</strong>}
              </div>
            </td>
            <td className="px-4"><Result row={row}/></td>
            <td className="px-4 font-semibold tabular-nums whitespace-nowrap">
              {row.score==null || ['processing','error','unknown'].includes(getStatusBucket(row)) ? <span aria-label="No score">&mdash;</span> :
                <span aria-label={row.score+' out of 100'}>{row.score}<small className="font-normal text-[var(--foreground-muted)]">/100</small></span>}
            </td>
            <td className="px-4 text-[var(--foreground-secondary)]" title={reason.fullReason}>{reason.shortReason}</td>
            <td className="px-4"><Verified value={row.verified_at}/></td>
            <td className="text-center"><button className="p-2 text-[var(--foreground-muted)] rounded-lg hover:bg-[var(--muted)] hover:text-[var(--primary)]" aria-label={'Copy '+name} title="Copy address" onClick={()=>copy(name)}>{copied===name?<Check size={17}/>:<Copy size={17}/>}</button></td>
          </tr>
          {expanded && <Details jobId={jobId} row={row} reason={reason} byDomain={byDomain}/>}
        </Fragment>
      })}</tbody>
    </table>
  </div>
}
