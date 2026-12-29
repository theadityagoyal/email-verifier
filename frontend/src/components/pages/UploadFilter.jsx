import { useEffect, useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import { FileSpreadsheet, X } from 'lucide-react'
import { Link } from 'react-router-dom'
import { listJobs, getJobStatus } from '@/services/api'
import { formatDateTimeShortIST } from '@/utils/dateUtils'

export default function UploadFilter({id, onChange, target, completedOnly=false}){
  const [open,setOpen] = useState(false)
  const [input,setInput] = useState('')
  const [search,setSearch] = useState('')
  useEffect(()=>{
    const timer=setTimeout(()=>setSearch(input.trim()),250)
    return ()=>clearTimeout(timer)
  },[input])
  const {data:job,error} = useQuery({
    queryKey:['jobs','selected',id],queryFn:()=>getJobStatus(id),enabled:!!id,retry:false,staleTime:30000,
  })
  const matches = useQuery({
    queryKey:['jobs','filename',search],queryFn:({signal})=>listJobs({search,size:21},signal),
    enabled:open,staleTime:15000,retry:1,
  })
  function select(value){
    setOpen(false)
    setInput('')
    onChange(value)
  }
  return <div className="flex flex-wrap items-center gap-3 text-sm">
    <div className="relative w-full sm:w-96" onBlur={e=>{if(!e.currentTarget.contains(e.relatedTarget)) setOpen(false)}}
      onKeyDown={e=>{if(e.key==='Escape') setOpen(false)}}>
      <FileSpreadsheet size={17} className="absolute left-3 top-3 text-[var(--foreground-muted)]"/>
      <input aria-label="Filter by bulk upload filename" type="search" value={input} placeholder="Search bulk uploads by filename"
        className="w-full h-10 rounded-lg border bg-[var(--card)] pl-10 pr-3"
        onFocus={()=>setOpen(true)} onClick={()=>setOpen(true)} onChange={e=>{setInput(e.target.value);setOpen(true)}}/>
      {open && <div className="absolute top-full mt-1 z-30 w-full rounded-xl bg-[var(--card)] border shadow-lg overflow-y-auto max-h-72 p-1">
        {search!==input.trim() || matches.isLoading ? <p className="p-3">Finding uploads...</p> :
          matches.error ? <button className="p-3" onClick={()=>matches.refetch()}>Could not load uploads. Retry</button> :
          !matches.data?.length ? <p className="p-3">No matching uploads</p> : <>
            {matches.data.slice(0,20).map(item=><button key={item.job_id} type="button"
              disabled={completedOnly && item.status!=='completed'}
              className="disabled:opacity-50 disabled:cursor-not-allowed block w-full text-left rounded-lg p-2 hover:bg-[var(--card-hover)] focus:bg-[var(--card-hover)]"
              onClick={()=>select(item.job_id)}>
              <span className="block font-medium break-all">{item.file_name || item.job_id}</span>
              <span className="text-xs text-[var(--foreground-muted)]">{formatDateTimeShortIST(item.created_at)} IST &middot; {item.total.toLocaleString()} emails &middot; {item.status} &middot; {item.job_id.slice(0,8)}</span>
            </button>)}
            {matches.data.length>20 && <p className="p-2 text-xs">Type more of the filename to narrow the list.</p>}
          </>}
      </div>}
    </div>
    {id && <>
      <button className="inline-flex items-center gap-2 rounded-lg border py-2 px-3 text-[var(--primary)] max-w-full" aria-label="Clear upload filter" onClick={()=>select('')}>
        <span className="truncate">{job?.file_name || (error?'Upload unavailable':id)} &middot; {id.slice(0,8)}</span><X className="shrink-0" size={15}/>
      </button>
      {target && <><Link className="underline font-medium" to={'/'+target+'?job_id='+encodeURIComponent(id)}>{target==='emails'?'View emails':'View domains'}</Link>
      <p className="w-full text-xs text-[var(--foreground-muted)]">Latest saved results for this file. If the original file is missing, only addresses still linked to this upload appear.</p></>}
    </>}
  </div>
}
