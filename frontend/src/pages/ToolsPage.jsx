import { useState, lazy } from 'react'
import { Navigate, Link, useSearchParams } from 'react-router-dom'
import { useWorkspace } from '@/Workspace'
import { useActionDialog } from '@/components/ui/ActionDialog'
import { Providers, Suppressions, Reports, Metrics, State, field, primary, useTool, useChange } from '@/components/pages/QualityTools'
import { formatDateTimeShortIST } from '@/utils/dateUtils'
import SmtpHealth from '@/components/SmtpHealth'
import ContactImport from '@/components/pages/ContactImport'
import { CreditCard } from 'lucide-react'

import TeamMembers from '@/components/TeamMembers'


const HelpGuide = lazy(()=>import('@/components/layout/HelpGuide'))
const sections = {help:'Help & Documentation',providers:'Provider health',suppressions:'Suppression list',quality:'Quality report',compare:'Compare lists'}
const adminSections = {team:'Team Members',automation:'Scheduled Checks',activity:'Activity log',integrations:'Integrations',plan:'Plan & credits'}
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

function PlanForm({org,plan}) {
  const [ask,dialog]=useActionDialog()
  const change=useChange()
  function submit(e){
    e.preventDefault()
    const form=e.currentTarget
    const values=Object.fromEntries(new FormData(form))
    const data={...values,active:!!values.active,unlimited:!!values.unlimited,
      add_credits:Number(values.add_credits),expires_at:values.expires_at?new Date(values.expires_at+'T23:59:59+05:30').toISOString():null}
    ask({title:'Apply plan changes?',subject:data.organization,icon:CreditCard,destructive:false,
      message:data.name+' · '+(data.active?'Active':'Paused')+' · '+(data.unlimited?'Unlimited replaces the current balance':'Add '+data.add_credits+' credits')+' · '+(data.expires_at?'Expires '+stamp(data.expires_at):'No expiry'),
      actionLabel:'Apply plan',onConfirm:()=>change.mutate({path:'plan',data},{onSuccess:()=>form.reset()})})
  }
  return <section className="card space-y-4">
    {dialog}
    <h2 className="font-semibold">Platform administrator · Manual plan assignment</h2>
    <p>Enter the target workspace and all terms. Switching from unlimited starts a zero balance before the top-up. Blank expiry removes the previous expiry.</p>
    <form className="grid sm:grid-cols-2 gap-4" onSubmit={submit}>
      <label className="grid gap-1">Organization ID<input className={field} defaultValue={org} name="organization" required/></label>
      <label className="grid gap-1">Plan name<input className={field} name="name" required maxLength={64} defaultValue={plan.name}/></label>
      <label className="grid gap-1">Add credits<input className={field} type="number" min="0" max="1000000000" name="add_credits" defaultValue="0" required/></label>
      <label className="grid gap-1">Valid through (IST)<input className={field} type="date" name="expires_at"/></label>
      <label><input type="checkbox" name="active" defaultChecked={plan.active}/> Active</label>
      <label><input type="checkbox" name="unlimited" defaultChecked={plan.credits==null}/> Unlimited</label>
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
  const usage=Object.values(p.usage).reduce((sum,n)=>sum+Number(n),0)
  if(tab==='plan') return <>
    <section className="card space-y-4">
      <h2 className="text-lg font-semibold">{p.name} · {p.active?(p.expires_at && Date.parse(p.expires_at+'Z')<=Date.now()?'Expired':'Active'):'Paused'}</h2>
      <Metrics values={{'Credits left':p.credits??'Unlimited','Used · 30 days':usage,'Upload addresses':p.usage['upload.accepted']||0,'Scheduled checks':p.usage['recheck.requested']||0}}/>
      <p>One credit per accepted single check, unique address in a new upload or scheduled recheck, including cached and inconclusive outcomes. Automatic SMTP retries are included.</p>
      <p>Expiry · {p.expires_at?stamp(p.expires_at):'No expiry'}. Manual billing only.</p>
    </section>
    {p.platform && <Operations/>}
    {p.platform && <PlanForm org={org} plan={p}/>}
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
  const query=useTool('operations')
  const data=query.data
  return <section className="card space-y-3">
    <h2 className="font-semibold">Service activity since restart</h2>
    <State query={query}/>
    {data && <Metrics values={{'Active requests':data.active,'Database connections':data.db_checked_out+'/'+data.db_capacity,
      'Running reports':data.running_reports+'/'+data.report_limit,'Waiting reports':data.waiting_reports,
      'Server errors':data.counters.http_5xx||0,'Over 5 seconds':data.counters.slow_requests||0,
      'Report queue timeouts':data.counters.report_rejections||0,'Uptime (minutes)':Math.floor(data.uptime_seconds/60)}}/>}
    <button className="underline" onClick={()=>query.refetch()}>Refresh service metrics</button>
  </section>
}

function Integrations(){
  return <>
    <section className="card space-y-4">
      <h2 className="text-lg font-semibold">Google Sheets</h2>
      <p>Use a private standalone Apps Script project. The script reads the Email column and fills verification fields for up to 20 unchecked rows per run. Each request uses your API allowance.</p>
      <ol className="list-decimal ml-5 space-y-2">
        <li>Create a dedicated key in <Link className="underline" to="/admin/api-keys">API Keys</Link>. Keep it out of sheet cells.</li>
        <li>Copy the <a className="underline" download href="/sheets.gs">Google Sheets script</a> into your private Apps Script project.</li>
        <li>In Project Settings, add script properties EV_URL (your HTTPS app origin), EV_KEY, SHEET_ID and TAB_NAME.</li>
        <li>Run syncVerification and authorize the project. Optionally add a time-driven trigger. Clear a row’s EV Result to recheck it.</li>
      </ol>
      <h2 className="font-semibold border-t pt-4">CRM and website integrations</h2>
      <ContactImport/>
      <p>For HubSpot, Zoho CRM, Salesforce or Mailchimp, export contacts with an email column. Use Bulk Upload and download Latest results CSV to retain original contact IDs. Map Score and Status to custom fields on import.</p>
      <p>Use the <a className="underline" href="/api-guide.html">server API</a> to verify an address during signup. Keep the API key on your server.</p>
      <a className="underline" download href="/signup-widget.js">Download signup form helper</a>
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
