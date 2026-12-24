import { useQuery } from '@tanstack/react-query'
import { getSmtpHealth } from '@/services/api'

const reasons = {
  spamhaus:'Spamhaus reported by mail server', ip_reputation:'IP reputation',
  server_identity:'Server identity', sender_auth:'Sender authentication', policy:'Mail policy',
}

export default function SmtpHealth(){
  const query = useQuery({queryKey:['smtp-health'],queryFn:({signal})=>getSmtpHealth(signal),
    refetchInterval:30000, retry:1})
  const data = query.data
  return <section className="card space-y-3 text-sm">
    <h2 className="font-semibold">SMTP health</h2>
    {query.isError ? <button onClick={()=>query.refetch()}>Status unavailable. Retry</button> :
      !data ? <p>Checking SMTP status...</p> : <>
        <p className="font-medium">{data.paused
          ? 'Fresh mailbox checks are paused. DNS checks still run.'
          : 'Mailbox checks enabled. Individual providers may be paused.'}</p>
        {data.identity && <div className="rounded-lg border p-3">
          <dl className="grid grid-cols-2 gap-2">
            <dt>HELO address</dt><dd>{data.identity.forward}</dd>
            <dt>Reverse DNS</dt><dd>{data.identity.reverse}</dd>
            <dt>Sender SPF</dt><dd>{data.identity.sender_spf}</dd>
          </dl>
          <p className="mt-2 text-xs text-[var(--foreground-muted)]">DNS checks refresh every five minutes. SPF presence alone cannot confirm that this server is authorized.</p>
        </div>}
        <p className="text-[var(--foreground-muted)]">Policy signals from this server since startup. These are reports from mail servers, not a live blocklist lookup.</p>
        {!data.providers.length && <p>No policy blocks recorded since startup.</p>}
        {data.providers.map((p,i)=><div className="border-t pt-2 flex flex-wrap justify-between gap-2" key={i}>
          <div><strong>{p.provider}</strong><p>{reasons[p.reason] || 'Mail policy'}</p></div>
          <span>{p.remaining_seconds ? 'Paused for '+Math.ceil(p.remaining_seconds/60)+' min' : 'Previous block'}</span>
        </div>)}
      </>}
  </section>
}
