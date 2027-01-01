import { useQuery } from '@tanstack/react-query'
import { getSmtpHealth } from '@/services/api'
import { useElapsed } from '@/hooks/useElapsed'

const reasons = {
  rate_limited:'Provider rate limit', spamhaus:'Spamhaus reported by mail server', ip_reputation:'IP reputation',
  server_identity:'Server identity', sender_auth:'Sender authentication', policy:'Mail policy',
}

export function useSmtpHealth(enabled=true){
  const query = useQuery({enabled,queryKey:['smtp-health'],queryFn:({signal})=>getSmtpHealth(signal),
    staleTime:15000, retry:1})
  const data = query.data
  const elapsed = useElapsed(query.dataUpdatedAt, !!data?.providers?.some(p=>p.remaining_seconds>0))
  if (!elapsed) return query
  return {...query, data:{...data,providers:data.providers.map(p=>({...p,
    remaining_seconds:Math.max(0,p.remaining_seconds-elapsed)}))}}
}

export default function SmtpHealth(){
  const query = useSmtpHealth()
  const data = query.data
  return <section className="card space-y-3 text-sm">
    <h2 className="font-semibold">SMTP health</h2>
    {query.isError && !query.data ? <button onClick={()=>query.refetch()}>Status unavailable. Retry</button> :
      !data ? <p>Checking SMTP status...</p> : <>
        <p className="font-medium">{data.paused
          ? 'Fresh mailbox checks are paused. DNS checks still run.'
          : 'Mailbox checks enabled. Individual providers may be paused.'}</p>
        {data.ses && <p>SES delivery feedback &middot; <strong>{data.ses.status.replaceAll('_',' ')}</strong>
          {data.ses.last_poll && <span> &middot; Last poll {new Date(data.ses.last_poll).toLocaleString()}</span>}
        </p>}
        {data.identity && <div className="rounded-lg border p-3">
          <dl className="grid grid-cols-2 gap-2">
            <dt>HELO address</dt><dd>{data.identity.forward}</dd>
            <dt>Reverse DNS</dt><dd>{data.identity.reverse}</dd>
            <dt>Sender SPF</dt><dd>{data.identity.sender_spf}</dd>
          </dl>
          <p className="mt-2 text-xs text-[var(--foreground-muted)]">DNS checks refresh every five minutes. SPF presence alone cannot confirm that this server is authorized.</p>
        </div>}
        {data.providers && <>
        <p className="text-[var(--foreground-muted)]">Policy signals include pauses carried over from the previous release. These are reports from mail servers, not a live blocklist lookup.</p>
        {!data.providers.length && <p>No recent policy blocks recorded.</p>}
        {data.providers.map((p,i)=><div className="border-t pt-2 flex flex-wrap justify-between gap-2" key={i}>
          <div><strong>{p.provider}</strong><p>{reasons[p.reason] || 'Mail policy'}</p></div>
          {p.rate_limits>0 && <span>{p.rate_limits} rate limits {p.slowdown>1 && ' / reduced check rate'}</span>}
          <span>{p.remaining_seconds ? 'Paused for '+Math.ceil(p.remaining_seconds/60)+' min' : 'Cooldown ended'}</span>
        </div>)}
        </>}
      </>}
  </section>
}
