import { useState } from 'react'
import { useMutation } from '@tanstack/react-query'
import { toolRequest } from '@/services/api'
import { field, primary, State, useTool } from './QualityTools'

const providers={hubspot:'HubSpot',zoho:'Zoho CRM',salesforce:'Salesforce',mailchimp:'Mailchimp'}

export function contactCSV(rows) {
  function quote(text) {
    const safe = /^[\s]*[=+@-]/.test(text) ? "'"+text : text
    return '"' + safe.replaceAll('"','""') + '"'
  }
  return ['Contact ID,Email', ...rows.map(row=>quote(row.id)+','+quote(row.email))].join('\r\n')
}

export default function ContactImport(){
  const sync = useTool('sync-status')
  const [provider,setProvider]=useState('')
  const load=useMutation({mutationFn:cursor=>toolRequest('contacts','post',{provider,cursor})})
  const page=load.data
  function save(){
    const url=URL.createObjectURL(new Blob([contactCSV(page.rows)],{type:'text/csv'}))
    const a=document.createElement('a')
    a.href=url
    a.download=provider+'-contacts.csv'
    a.click()
    setTimeout(()=>URL.revokeObjectURL(url),1000)
  }
  if (!sync.data) return <State query={sync}/>
  const available=Object.keys(sync.data).filter(key=>Object.hasOwn(providers,key))
  if (!available.length) return <details>
    <summary className="cursor-pointer font-medium">No CRM connected. How to connect</summary>
    <p>Ask your server administrator to configure CONTACT_IMPORTS for your numeric workspace ID with read access to HubSpot, Zoho CRM, Salesforce or Mailchimp. Keep credentials on the server. After the service reloads, refresh this page and preview the first page of contacts.</p>
    <p>You can also export a CSV from your CRM and use Bulk Upload.</p>
  </details>
  return <div className="space-y-3">
    <State query={sync}/>
    <div className="flex flex-wrap gap-2">
      <select className={field} aria-label="Contact provider" value={provider} disabled={load.isPending}
        onChange={e=>{load.reset();setProvider(e.target.value)}}>
        <option value="">Choose a CRM</option>
        {available.map(key=><option key={key} value={key}>{providers[key]}</option>)}
      </select>
      <button className={primary} disabled={!available.includes(provider) || load.isPending} onClick={()=>load.mutate('')}>Read first page</button>
    </div>
    <p>Each request reads one page. Save each CSV before moving on, then review it in Bulk Upload. Manual downloads never update the CRM.</p>
    {Object.entries(sync.data||{}).map(([key,item])=><div key={key} className="rounded-lg border p-3">
      <strong>{providers[key]} &middot; {item.refresh?'OAuth refresh':'Server token'}</strong>
      <p>Automatic sync &middot; {item.mode.replaceAll('_',' ')} &middot; Target field {item.field}</p>
    </div>)}
    {load.isPending && <p role="status">Reading contacts…</p>}
    {load.isError && <button className="underline" onClick={()=>load.mutate(load.variables)}>{load.error.message} Retry</button>}
    {page && <div className="flex gap-3 flex-wrap items-center">
      <strong>{page.rows.length} contacts with email</strong>
      {!!page.rows.length && <button className={field} onClick={save}>Download page CSV</button>}
      {page.cursor && <button className={field} onClick={()=>load.mutate(page.cursor)}>Next page</button>}
    </div>}
  </div>
}
