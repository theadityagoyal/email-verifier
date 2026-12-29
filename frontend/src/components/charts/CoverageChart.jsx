import { Link } from 'react-router-dom'
import { ArrowUpRight } from 'lucide-react'

const segments = [
  ['classified','Classified','#7c3aed'],
  ['unknown','Unknown','#94a3b8'],
  ['processing','Processing','#3b82f6'],
  ['error','Errors','#e11d48'],
]

export default function CoverageChart({total,buckets,classified}) {
  if (!total) return <section className="card">
    <h2 className="font-semibold text-lg">Verification coverage</h2>
    <p className="text-sm mt-3">Verify an address or upload a list to see coverage.</p>
  </section>
  const counts={...buckets,classified}
  const percent=(100*classified/total).toFixed(1)
  let offset=0
  const stops=segments.map(([key,,color])=>{
    const start=offset
    offset+=100*(counts[key] || 0)/total
    return color+' '+start+'% '+offset+'%'
  })
  return <section className="card min-w-0">
    <h2 className="font-semibold text-lg">Verification coverage</h2>
    <p className="mt-1 text-sm text-[var(--foreground-muted)]">All saved addresses</p>
    <div className="mx-auto my-5 grid size-36 place-items-center rounded-full"
      style={{background:'conic-gradient('+stops.join(',')+')'}}
      role="img" aria-label={percent+'% classified, '+classified.toLocaleString()+' of '+total.toLocaleString()}>
      <div className="size-28 rounded-full bg-[var(--card)] flex flex-col items-center justify-center">
        <strong className="text-2xl tabular-nums">{percent}%</strong>
        <span className="text-xs text-[var(--foreground-muted)]">Classified</span>
      </div>
    </div>
    <dl className="text-sm space-y-2">
      {segments.map(([key,label,color])=>{
        const count=counts[key] || 0
        const linked=key!=='classified' && count>0
        return <div key={key} className="flex items-center justify-between gap-2">
          <dt className="flex gap-2 items-center">
            <span className="size-2 rounded-full" style={{backgroundColor:color}}/>
            {linked ? <Link className="inline-flex items-center gap-1 hover:underline" to={'/emails?status='+key}>{label}<ArrowUpRight size={13}/></Link> : label}
          </dt>
          <dd className="font-semibold tabular-nums">{count.toLocaleString()}</dd>
        </div>
      })}
    </dl>
    <p className="text-xs mt-4 text-[var(--foreground-muted)]">Classified includes Safe, Risky and Unsafe.</p>
    <Link className="inline-flex items-center gap-1 mt-3 text-sm font-medium text-[var(--primary)]" to="/bulk">View upload retries <ArrowUpRight size={15}/></Link>
  </section>
}
