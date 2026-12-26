const explanations = {
  0: 'An invalid address format, missing domain, missing mail servers or a disposable provider sets the score to zero.',
  10: 'The recipient server rejected the mailbox.',
  55: 'The server reported a full mailbox. Delivery may fail until space is available.',
  70: 'The server accepts test addresses too. An individual mailbox could not be confirmed.',
  75: 'This provider can give unreliable confirmations. Its mailbox score is capped at 75.',
  100: 'The server confirmed the recipient without a catch-all or provider penalty.',
}

export default function ScoreExplanation({row}) {
  const evidence = {
    0: row.disposable || row.syntax_valid===false || row.domain_exists===false || row.mx_found===false,
    10: row.smtp_outcome==='invalid' || row.sub_status==='smtp_rejected',
    55: row.sub_status==='smtp_mailbox_full',
    70: row.catch_all,
    75: row.sub_status==='mailbox_confirmed_high_risk_provider',
    100: row.smtp_valid && !row.catch_all && !row.disposable,
  }
  const reason = row.score == null
    ? 'There is too little evidence for a numeric score. Treat this result as unresolved.'
    : evidence[row.score] ? explanations[row.score] : 'The stored checks cannot explain this score under current rules. Review the reason or run a fresh check.'
  return <details className="text-sm rounded-lg border p-3">
    <summary className="font-medium cursor-pointer">How was this scored?</summary>
    <p className="mt-2">{reason}</p>
    <p className="mt-1 text-[var(--foreground-muted)]">The current rules select a score from the mailbox evidence. SPF, DMARC and username patterns do not add points. Scores are not delivery probabilities.</p>
  </details>
}
