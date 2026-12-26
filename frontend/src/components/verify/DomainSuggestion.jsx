import { domainSuggestion } from '@/utils/domainSuggestion'

export default function DomainSuggestion({email, onUse}) {
  const suggestion = domainSuggestion(email)
  if (!suggestion) return null
  return <div role="status" className="mt-3 rounded-xl border border-amber-500/50 bg-amber-500/5 p-3 text-sm">
    <p className="font-semibold">Possible domain typo</p>
    <p className="mt-1 break-all">Did you mean <strong>{suggestion.email}</strong>?</p>
    <p className="text-[var(--foreground-muted)]">Confirm the intended address before changing it.</p>
    {onUse && <button type="button" className="mt-2 font-semibold text-[var(--primary)] underline"
      onClick={()=>onUse(suggestion.email)}>Use suggestion</button>}
  </div>
}
