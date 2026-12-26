import { useState } from 'react'
import DomainPanel, { rate } from './DomainPanel'
import { formatDateIST } from '@/utils/dateUtils'
import { Link } from 'react-router-dom'
import { ChevronRight, ArrowUpRight } from 'lucide-react'
import SortHeader from './SortHeader'

const base = 'px-3 py-3 tabular-nums'
const muted = 'text-[var(--foreground-muted)]'
const colors = {
  Healthy: 'text-emerald-700 dark:text-emerald-400',
  Watch: 'text-amber-700 dark:text-amber-400',
  'High Risk': 'text-red-600 dark:text-red-400',
  'Low Sample': muted,
}
const labels = {Healthy:'Low',Watch:'Review','High Risk':'High','Low Sample':'Limited data'}
export const columns = [['domain','Domain'],['total_emails','Emails'],['safe','Safe'],['risky','Risky'],['unsafe','Unsafe'],['risk_percent','Risk'],['mx_status','Mail servers'],['unsafe_rate','Unsafe %'],['risky_rate','Risky %'],['last_verified','Verified']]
const mx = {Valid:'MX found','No MX':'No MX',Unknown:'Unknown'}

function Row({ jobId, row, checked, toggle, open, visible }) {
  const url = '/emails?domain=' + encodeURIComponent(row.domain) + '&domain_exact=1'+(jobId?'&job_id='+encodeURIComponent(jobId):'')
  const classified = row.safe_count + row.risky_count + row.unsafe_count
  const errors = row.error_count || 0
  const flags = [['disposable','Disposable'],['role_based','Role accounts'],['catch_all','Catch-all']]
  const reasons = flags.filter(([key])=>row[key+'_count'] > 0)
  const details = [...reasons.map(([,label])=>label)]
  if (row.processing_count) details.push(row.processing_count + ' pending')
  if (row.stale) details.push(row.stale+' checked over 90 days ago')

  return <tr className="domain-row border-t hover:bg-[var(--card-hover)]">
      <td className="pl-4">{!jobId && <input type="checkbox" aria-label={'Select '+row.domain} checked={checked} onChange={toggle}/>}</td>
      <td className={base}>
        <button className="flex items-center gap-1.5 text-left font-semibold hover:text-[var(--primary)]" aria-haspopup="dialog" onClick={()=>open(row.domain)}>
          <ChevronRight size={15} />
          <span className="max-w-[min(15rem,50vw)] break-all">{row.domain}</span>
        </button>
        {(row.unknown_count>0 || errors>0) && <div className={'pl-5 mt-1 text-xs flex gap-3 '+muted}>
          {row.unknown_count>0 && <Link className="underline" to={url+'&status=unknown'}>{row.unknown_count.toLocaleString()} unknown</Link>}
          {errors>0 && <Link className="underline" to={url+'&status=error'}>{errors} {errors===1?'error':'errors'}</Link>}
        </div>}
        {details.length>0 && <div className={'pl-5 mt-1 text-xs '+muted}>{details.join(' / ')}</div>}
      </td>
      <td data-label="Emails" className={base+' text-right font-medium'}>{row.total_emails.toLocaleString()}</td>
      {['safe','risky','unsafe'].map((key,i)=>{
        if (!visible.includes(key)) return null
        const count = row[key+'_count']
        return <td data-label={key} key={key} className={base+' text-right'}>
          {count ? <Link className={'font-semibold hover:underline '+[colors.Healthy,colors.Watch,colors['High Risk']][i]}
            aria-label={'View '+count+' '+key+' emails at '+row.domain} to={url+'&status='+key}>{count.toLocaleString()}</Link> : <span className={muted}>0</span>}
        </td>
      })}
      {visible.includes("risk_percent") && <td data-label="Risk" className={base}>
        <div className={'font-medium '+colors[row.verdict]}>{labels[row.verdict]}{!row.low_sample && ' '+rate(row.risk_percent)}</div>
        {row.low_sample && <div className={'text-xs '+muted}>{classified} classified</div>}
        {!row.low_sample && <div className="mt-1 h-1 rounded-full bg-[var(--muted)]"><div className={'h-full rounded-full bg-current '+colors[row.verdict]} style={{width:row.risk_percent+'%'}}/></div>}
      </td>}
      {visible.includes('mx_status') && <td data-label="Mail servers" className={base+' '+(row.mx_status==='No MX' ? colors.Watch : muted)}>{mx[row.mx_status]}</td>}
      {['unsafe_rate','risky_rate'].map(key=>visible.includes(key) && <td key={key} data-label={key.replace('_',' ')} className={base}>{rate(row[key])}</td>)}
      {visible.includes('last_verified') && <td data-label="Verified" className={base}>{formatDateIST(row.last_verified)}</td>}
      <td className={base}><Link to={url} className="inline-flex items-center gap-1 whitespace-nowrap text-[var(--primary)] font-medium hover:underline">View emails <ArrowUpRight size={15}/></Link></td>
    </tr>

}

export default function DomainTable({ jobId, rows, selected, setSelected, sortBy, sortOrder, onSort, visible }) {
  const [domain,open] = useState(null)
  const current = rows.find(r=>r.domain===domain)
  const all = rows.every(row=>selected.includes(row.domain))
  return <div className="overflow-auto max-h-[70vh] max-[850px]:max-h-none">
    {current && <DomainPanel jobId={jobId} row={current} close={()=>open(null)}/>}
    <table className="domains-table w-full min-w-[780px] text-sm text-left">
      <thead className="sticky top-0 z-10 bg-[var(--background)]">
        <tr>
          <th className="pl-4">{!jobId && <input type="checkbox" checked={all} aria-label="Select this page"
            onChange={()=>setSelected(all ? [] : rows.map(r=>r.domain))}/>}</th>
          {columns.filter(([key])=>visible.includes(key)).map(([field,label])=><SortHeader key={field} field={field} label={label} sortBy={sortBy} sortOrder={sortOrder}
            align={['total_emails','safe','risky','unsafe'].includes(field) ? 'right':'left'} className={'!px-3 whitespace-nowrap '+(['total_emails','safe','risky','unsafe'].includes(field)?'text-right':'text-left')} onSort={onSort}/>)}
          <th className="px-3 text-xs font-medium">Action</th>
        </tr>
      </thead>
      <tbody>{rows.map(row=><Row jobId={jobId} key={row.domain} row={row} visible={visible} open={open} checked={selected.includes(row.domain)}
        toggle={()=>setSelected(old=>old.includes(row.domain)?old.filter(d=>d!==row.domain):[...old,row.domain])}/>)}</tbody>
    </table>
  </div>
}
