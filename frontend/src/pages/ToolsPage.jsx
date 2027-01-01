import { useState, lazy } from 'react'
import { Navigate, Link, useSearchParams } from 'react-router-dom'
import { useWorkspace } from '@/Workspace'
import { useActionDialog } from '@/components/ui/ActionDialog'
import { Providers, Suppressions, Reports, Metrics, State, field, primary, useTool, useChange } from '@/components/pages/QualityTools'
import { formatDateTimeShortIST, parseUTC } from '@/utils/dateUtils'
import SmtpHealth from '@/components/SmtpHealth'
import ContactImport from '@/components/pages/ContactImport'
import { PlanUsage } from '@/components/pages/PlanUsage'
import { CreditCard, FileSpreadsheet, Users, Code2, Download } from 'lucide-react'

import TeamMembers from '@/components/TeamMembers'


const HelpGuide = lazy(()=>import('@/components/layout/HelpGuide'))
const sections = {help:'Help & Documentation',providers:'Provider health',suppressions:'Suppression list',quality:'Quality report',compare:'Compare lists'}
const adminSections = {team:'Team Members',automation:'Scheduled Checks',activity:'Activity log',integrations:'Integrations',plan:'Plan & Usage'}
const stamp = time => time ? formatDateTimeShortIST(time)+' IST' : '—'

function Activity(){
  const [page,setPage]=useState(1)
  const query=useTool('activity?page='+page)
  return <section className="card space-y-4">
    <h2 className="font-semibold text-lg">Workspace activity</h2>
    <State query={query}/>
    {query.data?.items.length===0 && <p>No activity recorded yet.</p>}
    {query.data?.items.map(item=><div key={item.id} className="flex flex-wrap gap-3 items-center border-t pt-3">
      <div className="mr-auto min-w-0 break-words"><strong>{item.action.replaceAll('.',' ')}</strong>
        <p>{item.detail}</p><p className="text-xs text-[var(--foreground-muted)]">{item.actor}</p></div>
      {!!item.units && <span>{item.units.toLocaleString()} credits used</span>}
      <time>{stamp(item.created_at)}</time>
    </div>)}
    <div className="flex gap-4"><button disabled={page===1} className="disabled:opacity-40" onClick={()=>setPage(page-1)}>Previous</button>
      {page}<button disabled={!query.data?.more} className="disabled:opacity-40" onClick={()=>setPage(page+1)}>Next</button></div>
  </section>
}

export function PlanForm({org,plan}) {
  const [draft,setDraft]=useState(org)
  const [target,setTarget]=useState(org)
  const selected=draft.trim().toLowerCase()
  const external=target!==org
  const query=useTool('plan?organization='+encodeURIComponent(target),external && target===selected)
  const terms=external ? query.data : plan
  return <div className="space-y-3 pt-4">
    <form className="flex flex-wrap items-end gap-2" onSubmit={e=>{e.preventDefault();setTarget(selected)}}>
      <label className="grid gap-1">Organization ID<input className={field} value={draft} onChange={e=>setDraft(e.target.value)} maxLength={48} required/></label>
      <button className={primary} disabled={!selected || selected===target}>Load plan</button>
    </form>
    {selected===target && (external && !query.data && (query.isFetching || query.isError)
      ? <State query={query}/>
      : terms && <PlanEditor key={[target,terms.name,terms.active,terms.expires_at,terms.credits==null].join('|')} org={target} plan={terms}/>)}
  </div>
}

function PlanEditor({org,plan}) {
  const [unlimited,setUnlimited]=useState(plan.credits==null)
  const expiry=plan.expires_at ? parseUTC(plan.expires_at).toLocaleDateString('sv-SE',{timeZone:'Asia/Kolkata'}) : ''
  const [ask,dialog]=useActionDialog()
  const change=useChange()
  function submit(e){
    e.preventDefault()
    const form=e.currentTarget
    const values=Object.fromEntries(new FormData(form))
    const data={...values,active:!!values.active,unlimited:!!values.unlimited,
      add_credits:unlimited?0:Number(values.add_credits),
      expires_at:values.organization===org && values.expires_at===expiry && expiry
        ? parseUTC(plan.expires_at).toISOString() : values.expires_at?new Date(values.expires_at+'T23:59:59+05:30').toISOString():null}
    ask({title:'Apply plan changes?',subject:data.organization,icon:CreditCard,destructive:false,
      message:data.name+' · '+(data.active?'Active':'Paused')+' · '+(data.unlimited?'Unlimited replaces the current balance':'Add '+data.add_credits+' credits')+' · '+(data.expires_at?'Expires '+stamp(data.expires_at):'No expiry'),
      actionLabel:'Apply plan',onConfirm:()=>change.mutate({path:'plan',data},{onSuccess:()=>{form.reset();setUnlimited(plan.credits==null)}})})
  }
  return <section className="card space-y-4">
    {dialog}
    <h2 className="font-semibold">Platform administrator · Manual plan assignment</h2>
    <p>Current balance for <strong>{org}</strong> is {plan.credits?.toLocaleString() ?? "unlimited"}. Switching from unlimited starts a zero balance before the top-up. Blank expiry removes the previous expiry.</p>
    <form className="grid sm:grid-cols-2 gap-4" onSubmit={submit}>
      <input type="hidden" value={org} name="organization"/>
      <label className="grid gap-1">Plan name<input className={field} name="name" required maxLength={64} defaultValue={plan.name}/></label>
      <label className="grid gap-1">Add credits<input className={field} type="number" min="0" max="1000000000" name="add_credits" disabled={unlimited} defaultValue="0" required/></label>
      <label className="grid gap-1">Valid through (IST)<input className={field} type="date" name="expires_at" defaultValue={expiry}/></label>
      <label><input type="checkbox" name="active" defaultChecked={plan.active}/> Active</label>
      <label><input type="checkbox" name="unlimited" checked={unlimited} onChange={e=>setUnlimited(e.target.checked)}/> Unlimited</label>
      <button disabled={change.isPending} className={primary}>Review changes</button>
    </form>
  </section>
}

function Management({tab,org}){
  const query=useTool('management')
  const change=useChange()
  const p=query.data
  if(!p) return <State query={query}/>
  if(tab==='webhooks' && !p.configured && !p.webhook) return null
  if(tab==='plan') return <>
    {query.isError && <State query={query}/>}
    <PlanUsage plan={p} refreshing={query.isFetching} refresh={()=>query.refetch()}/>
    {p.platform && <>
      <details className="card">
        <summary className="font-medium cursor-pointer">Manage workspace plans</summary>
        <PlanForm org={org} plan={p}/>
      </details>
      <Operations/>
    </>}
  </>
  return <section className="card space-y-4">
    <h2 className="text-lg font-semibold">{tab==='webhooks'?'Webhook notifications':'Automatic reverification'}</h2>
    {tab==='automation' && <p>Recheck older Safe, Risky and Unknown addresses. Suppressions and pending retries are skipped. Up to 10 checks per batch, with a five-minute interval. Each requested check uses one credit. Weekly reports and changes from Safe to Unsafe appear in notifications.</p>}
    <form key={String(p.days)+p.webhook} className="grid gap-4" onSubmit={e=>{
      e.preventDefault()
      const values=new FormData(e.currentTarget)
      change.mutate({path:'automation',data:tab==='automation'?{days:Number(values.get('days'))||null}:{webhook:values.has('webhook')}})
    }}>
      {tab==='automation' ? <><label>Recheck addresses older than <select className={field} name="days" defaultValue={p.days||''}>
        <option value="">Off</option>{[30,60,90].map(n=><option key={n} value={n}>{n} days</option>)}
      </select></label>
      <p>Next scan · {stamp(p.next_run)}</p></> : <>
      <label className="border-t pt-4"><input type="checkbox" name="webhook" disabled={!p.configured && !p.webhook} defaultChecked={p.webhook}/> Send workspace updates to the connected app</label>
      <p>{p.configured?'Only event IDs, times, actions and unit counts are shared.':'An operator must configure the HTTPS destination and secret on the server first.'}</p></>}
      <button className={primary+' justify-self-start'} disabled={change.isPending}>{tab==='webhooks'?'Save webhook':'Save schedule'}</button>
    </form>
  </section>
}

function Operations(){
  const [open,setOpen]=useState(false)
  const query=useTool('operations',open)
  const data=query.data
  return <details className="card space-y-3" onToggle={event=>setOpen(event.currentTarget.open)}>
    <summary className="font-medium cursor-pointer">Service activity since restart</summary>
    <State query={query}/>
    {data && <Metrics values={{'Active requests':data.active,'Database connections':data.db_checked_out+'/'+data.db_capacity,
      'Running reports':data.running_reports+'/'+data.report_limit,'Waiting reports':data.waiting_reports,
      'Server errors':data.counters.http_5xx||0,'Over 5 seconds':data.counters.slow_requests||0,
      'Report queue timeouts':data.counters.report_rejections||0,'Uptime (minutes)':Math.floor(data.uptime_seconds/60)}}/>}
    <button className="underline" onClick={()=>query.refetch()}>Refresh service metrics</button>
  </details>
}

export function Integrations(){
  const action='inline-flex items-center gap-2 text-[var(--primary)] font-semibold hover:underline'
  return <>
    <div className="grid gap-5 xl:grid-cols-2">
      <section className="card space-y-4 min-w-0">
        <h2 className="flex gap-2 items-center font-semibold text-lg"><FileSpreadsheet size={20} className="text-emerald-600"/>Google Sheets</h2>
        <p>Verify up to 20 unchecked rows per run. Use one column named <strong>Email</strong>.</p>
        <a className={action} download href="/sheets.gs"><Download size={16}/>Download Apps Script</a>
        <details className="border-t pt-3">
          <summary className="cursor-pointer font-medium">Setup instructions</summary>
          <ol className="list-decimal pl-5 mt-3 space-y-2 break-words">
            <li>Create a dedicated key in <Link className={action} to="/admin/api-keys">API Keys</Link>. Keep it out of sheet cells.</li>
            <li>Paste the script into a private standalone Apps Script project.</li>
            <li>In Project Settings, set EV_URL to <code>{globalThis.location?.origin}</code>. Add EV_KEY, SHEET_ID and TAB_NAME as script properties.</li>
            <li>Run <code>syncVerification</code> and authorize access. Clear EV Result to recheck a row. Each request uses your API allowance.</li>
          </ol>
        </details>
      </section>
      <section className="card space-y-4 min-w-0">
        <h2 className="flex gap-2 items-center font-semibold text-lg"><Code2 size={20} className="text-[var(--primary)]"/>Website &amp; API</h2>
        <p>Check an email when a visitor leaves the signup field. Keep the API key on your server.</p>
        <div className="flex gap-4 flex-wrap">
          <a className={action} href="/api-guide.html" target="_blank" rel="noreferrer">API guide</a>
          <a className={action} download href="/signup-widget.js"><Download size={16}/>Signup helper</a>
        </div>
        <details className="border-t pt-3">
          <summary className="cursor-pointer font-medium">Connect a signup form</summary>
          <p className="mt-3">Create a rate-limited route on your site that accepts an email, calls the verification API and returns only the result. Set <code>data-verify-url</code> on your email input to that route and load the helper with <code>defer</code>.</p>
        </details>
      </section>
    </div>
    <section className="card space-y-4">
      <h2 className="flex gap-2 items-center font-semibold text-lg"><Users size={20} className="text-sky-600"/>CRM contacts</h2>
      <ContactImport/>
      <p className="border-t pt-4">Have a CSV? <Link className={action} to="/bulk">Open Bulk Upload</Link> and select your contact file. Download Latest results to map scores and statuses back to your CRM.</p>
    </section>
    <Management tab="webhooks"/>
  </>
}

export default function ToolsPage(){
  const {user}=useWorkspace()
  const admin=user.role==='admin'
  const tabs=admin?{...sections,...adminSections}:sections
  const [params]=useSearchParams()
  if(params.get('tab')==='delivery') return <Navigate replace to="/tools?tab=providers"/>
  if(admin && params.get('tab')==='webhooks') return <Navigate replace to="/tools?tab=integrations"/>
  const tab=Object.hasOwn(tabs,params.get('tab'))?params.get('tab'):'providers'
  return <div className="space-y-5 text-sm">
    <header className="space-y-4 no-print">
      <h1 className="text-2xl font-bold">{tabs[tab]}</h1>
    </header>
    {tab==='team' && <TeamMembers/>}
    {tab==='help' && <section className="card flex flex-col h-[75vh]"><HelpGuide admin={admin}/></section>}
    {tab==='providers' && <><Providers admin={admin}/>{admin && <SmtpHealth/>}</>}
    {tab==='suppressions' && <Suppressions admin={admin}/>}
    {tab==='quality' && <Reports key={params.get('job_id')||'quality'} initial={params.get('job_id')||''}/>}
    {tab==='compare' && <Reports key="compare" compare/>}
    {tab==='activity' && <Activity/>}
    {tab==='integrations' && <Integrations/>}
    {['automation','plan'].includes(tab) && <Management key={tab} tab={tab} org={user.organization}/>}
  </div>
}
