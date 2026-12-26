import { useQuery } from '@tanstack/react-query'
import { getDomainAge } from '@/services/api'

function ageLabel(days) {
  if (days < 365) return days === 1 ? '1 day' : days + ' days'
  const years = Number((days / 365.2425).toFixed(1))
  return years === 1 ? '1 year' : years + ' years'
}

export default function DomainAge({ domain }) {
  const { data, isPending } = useQuery({
    queryKey: ['domain-age', domain],
    queryFn: ({ signal }) => getDomainAge(domain, signal),
    staleTime: result => result.state.data?.registered_on ? 3600000 : 60000,
    retry: false,
  })
  const date = data?.registered_on && new Date(data.registered_on).toLocaleDateString('en-GB', {
    day: 'numeric', month: 'short', year: 'numeric', timeZone: 'UTC',
  })
  return <div className="text-sm break-words" aria-live="polite">
    <span className="font-semibold">Domain age</span> &middot; {isPending ? 'Checking…' :
      data?.domain_age_days == null ? 'Unavailable' : <>
        {ageLabel(data.domain_age_days)}
        <div className="text-xs text-[var(--foreground-muted)]">{data.registered_domain} registered on {date}</div>
      </>}
  </div>
}
