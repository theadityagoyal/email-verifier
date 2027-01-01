import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { formatDateTimeShortIST, parseUTC } from '@/utils/dateUtils'

export default function RetryTiming({row, showLink = false, live}) {
  const trace = row.smtp_diagnostics
  const seconds = trace?.remaining_seconds
  const epoch = trace?.retry_after_epoch
  const until = live ? live.receivedAt + live.cooldown_seconds * 1000 :
    Number.isFinite(epoch) && epoch > 0 ? epoch * 1000 :
    seconds > 0 ? parseUTC(row.verified_at)?.getTime() + seconds * 1000 : NaN
  const [now, setNow] = useState(Date.now)
  const timed = Number.isFinite(new Date(until).getTime())
  const waiting = timed && until > now && (!live || live.cooldown_seconds > 0)
  useEffect(() => {
    if (!waiting) return
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [waiting, until])
  const link = showLink && row.reason_code === 'SMTP_RATE_LIMITED'
  if(live?.pending===false) return null
  if(live?.paused) return <p className="text-sm mt-2">Automatic checks are paused.</p>
  if(live?.pending && !waiting) return <p className="text-sm mt-2">Queued for the next available provider slot. No need to submit again.</p>
  if (!timed && !link) return null
  const left = Math.ceil((until - now) / 1000)
  return <div className="text-sm mt-2 space-y-1">
    {timed && <p className="font-medium tabular-nums">
      {waiting ? `${live?'Provider cooldown ends in':'Estimated retry in'} ${Math.floor(left/60)}:${String(left%60).padStart(2,'0')} (around ${formatDateTimeShortIST(new Date(until).toISOString())} IST). Timing may change.`
        : 'The recorded pause has elapsed. Review the latest result before running a fresh check.'}
    </p>}
    {link && <Link className="no-print text-[var(--primary)] underline" to="/emails?reason=rate_limited">View all rate-limited addresses</Link>}
  </div>
}
