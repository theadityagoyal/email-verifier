import { Assessment } from '@/components/pages/DeliveryHistory'
import { useState, useRef } from 'react'
import RetryTiming from '@/components/verify/RetryTiming'
import ScoreExplanation from '@/components/verify/ScoreExplanation'
import DomainSuggestion from '@/components/verify/DomainSuggestion'
import DomainAge from '@/components/verify/DomainAge'
import { Link } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Mail, X, Loader2, ArrowUpRight, ShieldCheck, ShieldAlert, ShieldX, AlertTriangle, History, ArrowRight } from 'lucide-react'
import { verifyEmail, getEmailRows, readVerificationStatus } from '@/services/api'
import { reportError } from '@/utils/errorReporter'
import { useIsTabVisible } from '@/hooks/useIsTabVisible'
import { CHECK_DEFS, resolveCheckStatus, guidance, reasonLabel } from '@/components/verify/statusConfig'
import { getFlagInfo } from '@/components/verify/usernameFlags'
import QuickActions from '@/components/verify/QuickActions'
import RecentVerificationsList from '@/components/verify/RecentVerificationsList'
import StatusBadge from '@/components/ui/StatusBadge'
import { formatDateTimeShortIST } from '@/utils/dateUtils'

const muted = 'text-[var(--foreground-muted)]'
const link = 'inline-flex items-center gap-1 text-sm font-semibold text-[var(--primary)] hover:underline'

const outcomes = [
  [ShieldCheck,'Safe','Low delivery risk. You can use this address if the recipient opted in.','text-emerald-700 dark:text-emerald-400'],
  [ShieldAlert,'Risky','Confirm the mailbox before sending. Catch-all addresses may need review.','text-amber-700 dark:text-amber-400'],
  [AlertTriangle,'Unknown','The server did not provide enough evidence. Try again later.','text-slate-500'],
  [ShieldX,'Unsafe','Check the spelling or ask for a different address before sending.','text-red-700 dark:text-red-400'],
]

function ResultGuide(){
  return <section className="card">
    <h2 className="font-semibold text-lg">How to read your result</h2>
    <div className="divide-y mt-2">
      {outcomes.map(([Icon,title,text,color])=><div key={title} className="py-4 flex gap-3 items-start">
        <Icon className={'shrink-0 mt-0.5 '+color} size={21} aria-hidden="true"/>
        <div><h3 className={'font-semibold '+color}>{title}</h3><p className={'text-sm leading-6 mt-1 '+muted}>{text}</p></div>
      </div>)}
    </div>
    <p className={'rounded-lg bg-[var(--background)] p-3 text-sm leading-6 '+muted}>The score is out of 100. It reflects verification signals. A score of 90 does not mean a 90% chance of delivery.</p>
  </section>
}

export function VerificationReport({row,saved,onReset,live}){
  if(row.planError) return <p role="alert" className="card text-error">{row.planError} Ask your workspace admin to review Plan & Usage.</p>
  if(row.status==='processing') return <p role="status" className="card">Verification is still in progress. Check the Email List for updates.</p>
  if(row.status==='error' || row.verification_error || !row.status) return <div role="alert" className="card flex gap-3">
    <AlertTriangle className="text-warning shrink-0" size={20}/>
    <div><h2 className="font-semibold">Verification incomplete</h2>
      <p className="text-sm mt-1 break-all">{row.email}</p>
      <p className={'text-sm mt-2 '+muted}>{row.pending_check?'This check may still be running. Review recent results before trying again.':row.request_failed?'The request failed. Check your connection and try again.':'No reliable result is available. Try a fresh check.'}</p>
    </div>
  </div>
  return <section id="verify-report" className="card !p-0 overflow-hidden">
    <div className="p-5 space-y-4">
      <div className="flex items-center justify-between flex-wrap gap-2">
        <div className="flex items-center gap-2">
          <StatusBadge email={row} className="!text-sm"/>
          <span className={'text-xs '+muted}>{saved?'Saved result':'Verification result'}</span>
        </div>
        {row.verified_at && <span className={'text-xs '+muted}>{formatDateTimeShortIST(row.verified_at)} IST</span>}
      </div>
      <div className="flex items-start justify-between gap-4">
        <div className="min-w-0">
          <h2 className="text-lg font-semibold break-all">{row.email}</h2>
          <h3 className="mt-3 text-sm font-semibold">{live?.pending?'Mailbox check pending':reasonLabel(row)}</h3>
          <p className={'mt-1 text-sm leading-6 '+muted}>{live?.pending?'The mailbox is still unconfirmed. This result updates automatically. You can leave this page and check Recent verifications later.':guidance(row)}</p>
          <RetryTiming key={row.verified_at} row={row} showLink live={live}/>
        </div>
        <div className="rounded-xl bg-[var(--background)] py-3 px-4 text-center shrink-0">
          <span className={'block text-xs mb-1 '+muted}>Score</span>
          {row.score==null?'Unscored':<><strong className="text-2xl tabular-nums">{row.score}</strong><span className={'text-xs '+muted}>/100</span></>}
        </div>
      </div>
      <ScoreExplanation row={row}/>
      <Assessment row={row}/>
      {row.smtp_diagnostics && <div className="rounded-lg border px-3 py-2 text-sm">
        <div className="flex flex-wrap items-center gap-x-5 gap-y-1">
          <span>{row.smtp_diagnostics.gateway?'Mail gateway':'Mail provider'} <strong>{row.smtp_diagnostics.provider}</strong></span>
          {row.smtp_diagnostics.replies?.filter(r=>r.stage==='target').map(r=>
            <span key={r.stage}>Recipient response <strong>{r.code}{r.code===250?' Accepted':''}</strong></span>)}
        </div>
        <details className={'mt-2 text-xs '+muted}>
          <summary className="cursor-pointer">SMTP response codes</summary>
          <dl className="mt-2 space-y-1">
            {row.smtp_diagnostics.replies?.map(({stage,code,enhanced},i)=>
              <div key={i} className="flex justify-between gap-2">
                <dt>{{connect:'Connection',helo:'Greeting',reset:'Reset transaction',mail:'Sender',target:'Recipient',control_a:'Catch-all check A',control_b:'Catch-all check B'}[stage] || stage}</dt>
                <dd className="font-mono">{code} {enhanced}</dd>
              </div>)}
          </dl>
          {row.smtp_diagnostics.attempts?.map((a,i)=>
            <p className="mt-1" key={i}>
              MX {a.mx_index+1} · Attempt {a.attempt} · {a.stage || 'SMTP'} · {(a.reason || a.outcome)?.replaceAll('_',' ')}
              {a.elapsed_ms!=null && ` (${a.elapsed_ms} ms)`}
            </p>)}
        </details>
      </div>}
      {(row.dns_reused || row.smtp_reused) && <p className={'flex items-center gap-2 text-xs '+muted}>
        <History size={15}/> Reused saved {row.dns_reused && row.smtp_reused?'DNS and mailbox':row.dns_reused?'DNS':'mailbox'} checks
      </p>}
      {row.username_flags?.length>0 && <p className="text-sm">Username patterns (informational only) &middot; {row.username_flags.map(flag=>getFlagInfo(flag).title).join(', ')}</p>}
    </div>
    <div className="border-t p-5">
      <div className="flex flex-wrap justify-between items-center gap-2 mb-4">
        <h3 className="font-semibold">Verification checks</h3>
        {row.domain && <Link className={link+' no-print'} to={'/domains?search='+encodeURIComponent(row.domain)}>Domain report <ArrowUpRight size={15}/></Link>}
      </div>
      <dl className="grid grid-cols-2 sm:grid-cols-3 gap-2">
        {CHECK_DEFS.map(({key,title,icon:Icon})=>{
          const check=resolveCheckStatus(key,row)
          const color=check.status==='verified'?outcomes[0][3]:check.status==='issue'?outcomes[1][3]:muted
          return <div key={key} className="rounded-lg border p-3">
            <dt className={'flex items-center gap-2 text-xs '+muted}><Icon size={15} className="shrink-0" aria-hidden="true"/>{title}</dt>
            <dd className={'mt-2 font-semibold text-sm '+color}>{check.label}</dd>
          </div>
        })}
      </dl>
      {row.domain && row.syntax_valid && <div className="mt-3"><DomainAge domain={row.domain}/></div>}
      <p className={'text-xs leading-5 mt-3 '+muted}>SPF and DMARC describe the domain's sending policies. They do not confirm that a mailbox exists.</p>
    </div>
    <div className="no-print border-t p-4"><QuickActions email={row.email} result={row} onVerifyAnother={onReset}/></div>
  </section>
}

export default function VerifyEmailPage(){
  const [email,setEmail]=useState('')
  const [fresh,setFresh]=useState(false)
  const [saved,setSaved]=useState(null)
  const input=useRef(null)
  const visible=useIsTabVisible()
  const client=useQueryClient()
  const verification=useMutation({
    mutationFn:({address,force})=>verifyEmail(address,force),
    retry:false,
    onSuccess:()=>{
      client.invalidateQueries({queryKey:['tools','management']})
      for(const key of ['recent-verifications','dashboard-stats','emails','domains','domain-details','job-activity'])
        client.invalidateQueries({queryKey:[key]})
    },
    onError:error=>reportError('VerifyEmailPage.verify',error),
  })
  const recent=useQuery({
    queryKey:['recent-verifications'],
    queryFn:({signal})=>getEmailRows({page:1,size:5,sort_by:'verified_at',sort_order:'desc'},signal),
    staleTime:30000,
    refetchInterval:visible?60000:false,
  })
  const busy=verification.isPending
  const original=saved || (verification.isError ? {email:verification.variables.address,status:'error',request_failed:true,
    planError:verification.error?.status===402 ? verification.error.message : null,
    pending_check:verification.error?.status===504} : verification.data)
  const watch=original?.result==='unknown' && !!original?.smtp_diagnostics
  const status=useQuery({
    queryKey:['verification-status',original?.email,original?.verified_at,verification.submittedAt],
    queryFn:({signal})=>readVerificationStatus(original.email,signal),
    enabled:!!watch && visible && !busy,
    retry:false,
    gcTime:0,
    refetchInterval:q=>q.state.data?.pending===false || q.state.error?.status===404 ? false : 15000,
  })
  const live=watch && status.data ? {...status.data,receivedAt:status.dataUpdatedAt} : null
  const result=live?.row || original
  const queued=!!live?.pending
  function edit(value,row=null){
    if(busy) return
    verification.reset()
    setSaved(row)
    setEmail(value)
  }
  function reset(){
    edit('')
    input.current?.focus()
  }
  function submit(event){
    event.preventDefault()
    if(!email.trim() || busy || queued) return
    setSaved(null)
    verification.mutate({address:email.trim().toLowerCase(),force:fresh})
  }
  return <div className="space-y-5">
    <header className="flex items-center flex-wrap justify-between gap-3 no-print">
      <div><h1 className="text-3xl font-bold">Verify email</h1>
        <p className={'mt-1 text-sm '+muted}>Check one address for delivery risks before you send.</p></div>
      <Link to="/bulk" className={link}>Verify a list <ArrowRight size={16}/></Link>
    </header>
    <div className="grid gap-5 items-start lg:grid-cols-[minmax(0,1.9fr)_minmax(17rem,1fr)]">
      <div className="min-w-0 space-y-4">
        <form className="card no-print" onSubmit={submit}>
          <label htmlFor="verify-email-input" className="text-sm font-semibold">Email address</label>
          <div className="mt-2 flex flex-col sm:flex-row gap-3">
            <div className="relative flex-1 min-w-0">
              <Mail size={18} className={'absolute left-3.5 top-3.5 '+muted}/>
              <input id="verify-email-input" className="w-full h-12 pl-11 pr-10 border rounded-xl bg-[var(--background)] focus:ring-2 focus:ring-[var(--primary)]"
                ref={input} type="email" autoComplete="email" spellCheck={false} placeholder="name@company.com" required
                disabled={busy} value={email} onChange={e=>edit(e.target.value)}/>
              {!!email && !busy && <button type="button" aria-label="Clear address" className="absolute right-1 top-1 p-2.5" onClick={reset}><X size={18}/></button>}
            </div>
            <button type="submit" disabled={busy || queued || !email.trim()} className="h-12 px-5 inline-flex justify-center items-center gap-2 rounded-xl text-sm font-semibold bg-violet-700 hover:bg-violet-800 text-white disabled:opacity-60">
              {busy?<Loader2 className="animate-spin" size={18}/>:<ShieldCheck size={18}/>}{busy?'Checking...':queued?'Queued':result?'Check again':'Verify email'}
            </button>
          </div>
          {!busy && <DomainSuggestion email={email} onUse={value=>{edit(value); input.current?.focus()}}/>}
          <label className="mt-4 flex gap-2.5 items-start cursor-pointer">
            <input type="checkbox" disabled={busy} checked={fresh} onChange={e=>setFresh(e.target.checked)} className="mt-1 size-4 accent-violet-700"/>
            <span className="text-sm font-medium">Run a fresh check<span className={'block text-xs mt-1 font-normal '+muted}>Skip saved DNS and mailbox results. This may take longer.</span></span>
          </label>
        </form>
        <div aria-live="polite" aria-busy={busy}>
          {busy?<div className="card flex items-center gap-3"><Loader2 size={20} className="animate-spin shrink-0 text-[var(--primary)]"/><div className="min-w-0"><p className="font-semibold break-all">Checking {verification.variables.address}</p><p className={'text-sm mt-1 '+muted}>Waiting for verification results. You can leave this tab open.</p></div></div>:
            result?<VerificationReport row={result} saved={!!saved} live={live} onReset={reset}/>:<ResultGuide/>}
          {watch && status.isError && <p className="text-sm text-warning">Could not refresh this result. Check the email list for updates.</p>}
        </div>
      </div>
      <RecentVerificationsList query={recent} busy={busy} selected={saved?.email} onSelect={row=>{edit(row.email,row); input.current?.scrollIntoView({block:"center"})}}/>
    </div>
  </div>
}
