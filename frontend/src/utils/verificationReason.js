/** Shared result reasons for the email list and the single-address report. */

// ── Sub-status label/color mapping (moved from statusConfig.js) ────────────
// Maps backend sub_status strings to display labels and colors.
export const SUB_STATUS_LABELS = Object.freeze({
  mailbox_confirmed: { label: 'Mailbox Confirmed', color: 'success', summary: 'The mail server confirmed this address exists.' },
  smtp_skipped_trusted: { label: 'Trusted Domain (Legacy — Not Re-verified)', color: 'success', summary: 'Historical record from before SMTP verification was required for trusted domains.' },
  smtp_ambiguous_trusted: { label: 'Trusted Domain — Inconclusive', color: 'warning', summary: 'Trusted provider; SMTP timed out or deferred — cannot confirm but not rejected.' },
  catch_all_masked: { label: 'Catch-All Domain', color: 'warning', summary: 'The server also accepted test addresses. The mailbox remains unconfirmed.' },
  greylisted_unconfirmed: { label: 'Greylisted', color: 'warning', summary: 'Mail server temporarily deferred — try again later.' },
  dns_timeout_assumed: { label: 'DNS Timeout', color: 'warning', summary: 'DNS lookup timed out — result assumed valid for scoring.' },
  syntax_invalid: { label: 'Invalid Syntax', color: 'error', summary: 'Email format is invalid.' },
  domain_not_found: { label: 'Domain Not Found', color: 'error', summary: 'Domain does not exist in DNS.' },
  no_mx_records: { label: 'No MX Records', color: 'error', summary: 'Domain has no mail servers configured.' },
  disposable_domain: { label: 'Disposable Domain', color: 'error', summary: 'Known temporary/throwaway email provider.' },
  role_based_address: { label: 'Role-Based Address', color: 'warning', summary: 'Generic inbox (admin@, support@, etc.) — not a personal mailbox.' },
  smtp_rejected: { label: 'SMTP Rejected', color: 'error', summary: 'Mail server rejected the address (mailbox not found).' },
  smtp_mailbox_full: { label: 'Mailbox Full', color: 'warning', summary: "The recipient's mailbox is full or over quota — mail may bounce until they clear space." },
  smtp_blocked: { label: 'Check blocked', color: 'warning', summary: 'The server blocked the check. Mailbox availability is unknown.' },
  smtp_recipient_limit: { label: 'Recipient limit reached', color: 'warning', summary: 'The mail server temporarily limited recipient checks. Mailbox verification is incomplete.' },
  smtp_rate_limited: { label: 'Rate Limited', color: 'warning', summary: 'A temporary limit delayed the mailbox check. Review the retry timing before checking again.' },
  smtp_temp_failure: { label: 'Temporary Failure', color: 'warning', summary: 'Server returned a temporary error — may succeed if retried.' },
  smtp_gateway_accepted: { label: 'Gateway accepted recipient', color: 'warning', summary: 'The receiving gateway accepted the address. It cannot confirm the destination mailbox.' },
  smtp_mailbox_disabled: { label: 'Mailbox inactive or disabled', color: 'warning', summary: 'The server reports an inactive mailbox. Confirm an active address with the recipient before sending.' },
  smtp_inconclusive: { label: 'Verification inconclusive', color: 'warning', summary: 'The server did not provide enough evidence to confirm or reject the mailbox.' },
  unknown_error: { label: 'Unknown Error', color: 'error', summary: 'An unexpected error occurred during verification.' },
  // Task 1: EVASION_SUSPECTED — server accepts realistic fakes but rejects obvious ones
  mailbox_accepted_unverified: { label: 'Mailbox unconfirmed', color: 'warning', summary: 'The server response did not establish whether this mailbox exists.' },
  // Task 2: High-risk provider with VALID SMTP outcome (score capped at 75)
  mailbox_confirmed_high_risk_provider: { label: 'Mailbox Confirmed (High-Risk Provider)', color: 'warning', summary: 'This provider is known to sometimes give unreliable SMTP confirmation — treat this result with some caution.' },
});

// ── Fallback reason chain (used only when sub_status is missing — e.g. old
// rows written before sub_status existed, or rows served from a cached
// reuse path that didn't recompute it). Order = priority: first match wins,
// same order the backend's own determine_sub_status() checks in. ──────────
const FALLBACK_CHAIN = [
  { test: (e) => !e.syntax_valid, reason: 'Invalid email syntax.' },
  { test: (e) => e.domain_exists === false, reason: 'Domain does not exist.' },
  { test: (e) => e.mx_found === false, reason: 'No MX records found.' },
  { test: (e) => e.disposable, reason: 'Disposable email provider detected.' },
  { test: (e) => e.role_based, reason: 'Role-based mailbox.' },
  { test: (e) => e.catch_all, reason: 'Accept-all response observed.' },
  { test: (e) => e.domain_exists == null || e.mx_found == null || e.smtp_valid == null, reason: 'Incomplete verification data.' },
  { test: (e) => !e.smtp_valid, reason: 'SMTP verification failed.' },
  { test: () => true, reason: 'All verification checks passed.' },
];

/**
 * Returns { shortReason, fullReason, priority } for a given email record.
 *
 * @param {object} email - an email object shaped like EmailVerifyResponse
 *   (must have syntax_valid, domain_exists, mx_found, smtp_valid,
 *   disposable, role_based, catch_all; sub_status is optional).
 */
export function recipientLimit(row) {
  return row.sub_status === 'smtp_recipient_limit' ||
    (row.status === 'uncertain' && row.smtp_diagnostics?.replies?.some(
      r => r.code === 452 && r.enhanced === '4.5.3' && ['target','control_a','control_b'].includes(r.stage)
    ))
}

export function getVerificationReason(email) {
  if (!email) {
    return { shortReason: 'Unknown', fullReason: 'No verification data available.', priority: 99 };
  }

  if (email.status === 'error') return { shortReason: 'Check failed', fullReason: 'Verification did not finish. Retry before relying on this result.', priority: 1 }
  if (email.status === 'processing') return { shortReason: 'Checking address', fullReason: 'Verification is still running.', priority: 3 }

  // Preferred path: backend already computed sub_status — use it directly,
  // it's the single most authoritative signal (same one Verify page uses).
  const reason = recipientLimit(email) ? 'smtp_recipient_limit' : email.sub_status
  if (reason && SUB_STATUS_LABELS[reason]) {
    const info = SUB_STATUS_LABELS[reason];
    return {
      shortReason: info.label,
      fullReason: info.summary ? `${info.label}: ${info.summary}` : info.label,
      priority: info.color === 'error' ? 1 : info.color === 'warning' ? 2 : 3,
    };
  }

  // Fallback: sub_status missing — derive from raw booleans, same priority
  // order as the backend's own check chain. First match wins.
  const idx = FALLBACK_CHAIN.findIndex((rule) => rule.test(email));
  const matched = FALLBACK_CHAIN[Math.max(idx, 0)];
  const isAllPassed = matched.reason === 'All verification checks passed.';

  return {
    shortReason: matched.reason,
    fullReason: matched.reason,
    priority: isAllPassed ? 3 : idx + 1,
  };
}
