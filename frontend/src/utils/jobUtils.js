const count = n=>Number.isSafeInteger(n) && n>=0 ? n : 0
export const isJobActive = job=>['pending','processing'].includes(job.status)
export const getStatusOrder = ()=>({processing:0,pending:0,failed:1,completed:1,cancelled:1})

export function hitRate(reused,processed){
  if(!processed || reused>processed || reused<0) return null
  return Math.floor((2000*reused+processed)/(2*processed))/10
}

export function calculateJobStats(job){
  const safe=count(job.safe ?? job.verified)
  const unknown=count(job.unknown)
  const risky=count(job.risky)
  const unsafe=count(job.unsafe ?? job.invalid)
  const processed=count(job.processed)
  const total=count(job.total)
  const classified=safe+risky+unsafe
  const reused=count(job.reused_results)
  const duplicates=count(job.duplicate_emails_removed)
  const tracked=processed>0 && reused<=classified && classified<=processed &&
    reused+count(job.newly_verified)>=classified && reused+count(job.newly_verified)<=processed &&
    (reused>0 || job.newly_verified>0)
  return {safe,risky,unsafe,unknown,total,processed,classified,reused,duplicates,tracked,
    unclassified:Math.max(0,processed-classified-unknown),remaining:Math.max(0,total-processed),
    progress:total?Math.min(100,Math.floor(processed*100/total)):0,
    rate:tracked?hitRate(reused,processed):null}
}

const byName = new Intl.Collator('en', {numeric:true, sensitivity:'base'})
export function compareUploadNames(a,b){
  const name = job => job.file_name || 'Upload '+job.job_id.slice(0,8)
  return byName.compare(name(a),name(b))
}

export function summarizeJobs(jobs){
  const summary={pending:0,unknown:0,processed:0,safe:0,classified:0,active:0,failed:0,reused:0,tracked:0}
  for(const job of jobs){
    const s=calculateJobStats(job)
    summary.pending+=count(job.retry_pending)
    summary.unknown+=s.unknown
    summary.processed+=s.processed
    summary.safe+=s.safe
    summary.classified+=s.classified
    if(isJobActive(job)) summary.active++
    if(job.status==='failed') summary.failed++
    if(s.tracked){summary.tracked+=s.processed;summary.reused+=s.reused}
  }
  return {...summary,rate:hitRate(summary.reused,summary.tracked)}
}

// API timestamps without offsets represent UTC. Compare whole calendar days in India.
export function matchesDateFilter(job,filter,now=Date.now()){
  if(filter==='all') return true
  if(!job.created_at) return false
  const raw=job.created_at
  const time=Date.parse(/[zZ]$|[+-]\d\d:\d\d$/.test(raw)?raw:raw+'Z')
  if(!Number.isFinite(time)) return false
  const india=330*60000
  const days=Math.floor((now+india)/86400000)-Math.floor((time+india)/86400000)
  if(filter==='today') return days===0
  if(filter==='yesterday') return days===1
  if(filter==='last7') return days>=0 && days<7
  return new Date(time+india).toISOString().slice(0,7)===new Date(now+india).toISOString().slice(0,7)
}
