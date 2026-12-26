import { AtSign, Globe, Mail, Server, Hourglass, Users, Inbox, Shield, BadgeCheck } from 'lucide-react'
import { getStatusBucket } from '@/utils/statusBucket'
import { SUB_STATUS_LABELS, recipientLimit } from '@/utils/verificationReason'

export const CHECK_DEFS = [
  {key:'syntax',title:'Email format',icon:AtSign,field:'syntax_valid',yes:'Valid',no:'Invalid'},
  {key:'domain',title:'Domain',icon:Globe,field:'domain_exists',yes:'Found',no:'Not found'},
  {key:'mx',title:'Mail servers',icon:Server,field:'mx_found',yes:'Found',no:'None found'},
  {key:'smtp',title:'Mailbox',icon:Mail,field:'smtp_valid',yes:'Accepted',no:'Rejected'},
  {key:'disposable',title:'Temporary address',icon:Hourglass,field:'disposable',yes:'Detected',no:'Not detected',inverted:true},
  {key:'role_based',title:'Shared inbox',icon:Users,field:'role_based',yes:'Likely',no:'Not detected',inverted:true},
  {key:'catch_all',title:'Catch-all',icon:Inbox,field:'catch_all',yes:'Detected',no:'Not detected',inverted:true},
  {key:'spf',title:'SPF record',icon:Shield,field:'spf_valid',yes:'Present',no:'Missing'},
  {key:'dmarc',title:'DMARC record',icon:BadgeCheck,field:'dmarc_valid',yes:'Present',no:'Missing'},
]

const uncertain = new Set([
  'greylisted_unconfirmed','dns_timeout_assumed','smtp_timeout','smtp_blocked',
  'smtp_gateway_accepted','smtp_mailbox_disabled','smtp_recipient_limit','smtp_rate_limited','smtp_temp_failure','smtp_inconclusive','unknown_error','smtp_ambiguous_trusted',
  'mailbox_accepted_unverified','mailbox_confirmed_high_risk_provider','catch_all_masked',
])
const unknown = {status:'couldnt_verify', label:'Unconfirmed'}
const skipped = {status:'not_applicable', label:'Skipped'}

export function resolveCheckStatus(key, row){
  const def = CHECK_DEFS.find(d=>d.key===key)
  if(!def || !row) return null
  if(row.verification_error || ['error','processing'].includes(row.status)) return unknown
  const mailbox = key==='smtp' || key==='catch_all'
  const dns = ['domain','mx','spf','dmarc'].includes(key)
  if(key!=='syntax' && row.syntax_valid===false) return skipped
  if((dns || mailbox) && row.sub_status==='dns_timeout_assumed') return unknown
  if((dns && key!=='domain' || mailbox) && row.domain_exists===false) return skipped
  if(mailbox){
    if(row.mx_found===false || row.disposable || row.smtp_check_applicable===false ||
       row.sub_status==='smtp_skipped_trusted') return skipped
    if(key==='catch_all' && row.sub_status==='smtp_gateway_accepted') return skipped
    if(key==='catch_all' && row.catch_all) return {status:'issue',label:'Detected'}
    if(key==='smtp' && row.sub_status==='smtp_mailbox_full') return {status:'issue',label:'Mailbox full'}
    if(uncertain.has(row.sub_status) || row.catch_all || row.smtp_outcome==='evasion_suspected' ||
       (key==='catch_all' && !row.smtp_valid)) return unknown
  }
  const value = row[def.field]
  if(value==null) return unknown
  const ok = def.inverted ? !value : value
  return {status:ok?'verified':'issue', label:value?def.yes:def.no}
}

const policyLabels = {
  spamhaus:'Server IP blocked by Spamhaus', ip_reputation:'Sending IP blocked',
  sender_auth:'Sender authentication issue', server_identity:'Mail server identity issue',
  policy:'Mail policy blocked this check',
}
const failureLabels = {
  rate_cooldown:'Waiting for provider cooldown', rate_limited:'Provider rate limit',
  checks_paused:'Mailbox checks paused', provider_paused:'Provider checks paused',
  non_public_mx:'Mail server address unavailable',
  local_capacity:'Provider check deferred', timeout:'Mail server timed out', disconnected:'Connection closed',
  connection_refused:'Connection refused', mx_resolution_failed:'Mail server lookup failed',
  network_unreachable:'Mail server unreachable', network_error:'Network error',
  protocol_error:'Unexpected SMTP response', internal_error:'Verification service error',
}

export function guidance(row){
  if(row.assessment?.reasons?.includes('suppressed')) return 'Hold sending. This address or its domain is suppressed in your workspace.'
  const bucket = getStatusBucket(row)
  if(!row.syntax_valid && row.syntax_valid!=null) return 'Correct the email format and check again.'
  if(row.disposable) return 'Ask for a permanent email address before sending.'
  if(row.reason_code==='DNS_UNAVAILABLE') return 'The DNS servers did not return a conclusive answer. Retry later.'
  if(row.sub_status==='dns_timeout_assumed') return 'The domain lookup timed out. Try a fresh check later.'
  if(row.domain_exists===false || row.mx_found===false) return 'Check the domain spelling or ask for another address.'
  if(row.sub_status==='smtp_rejected') return 'Ask the recipient for a corrected address before sending.'
  if(row.delivery_history?.latest==='hard_bounce') return 'A recent delivery failed permanently. Pause sending until the recipient confirms the address.'
  if(row.delivery_history?.latest==='soft_bounce') return 'A recent delivery failed temporarily. Check again before resending.'
  if(row.catch_all && row.delivery_history?.latest==='delivered') return 'Previously delivered. The current accept-all response leaves this mailbox unconfirmed.'
  if(row.catch_all) return 'The server accepted the recipient and both test addresses. This does not confirm the individual mailbox.'
  if(recipientLimit(row)){
    const accepted = row.smtp_diagnostics?.replies?.some(r=>r.stage==='target' && r.code===250)
    return accepted
      ? 'The server accepted this recipient but temporarily limited the catch-all check (452 4.5.3). Mailbox existence is still unconfirmed.'
      : 'The server temporarily limited recipient checks (452 4.5.3). Try again later.'
  }
  if(bucket==='unknown'){
    if(row.sub_status==='smtp_gateway_accepted' || row.sub_status==='smtp_mailbox_disabled')
      return SUB_STATUS_LABELS[row.sub_status].summary
    const trace = row.smtp_diagnostics
    if(trace?.reason==='rate_cooldown') return 'Provider checks were on cooldown. This attempt was queued without contacting the mail server. The mailbox remains unconfirmed.'
    if(trace?.reason==='local_capacity') return 'The verification service was at capacity. Try again later. The mailbox remains unconfirmed.'
    if(trace?.reason==='rate_limited') return 'The provider limited checks. This response does not confirm whether the mailbox exists.'
    if(trace?.reason==='checks_paused') return 'The operator paused SMTP checks. This mailbox has not been checked.'
    if(trace?.reason==='provider_paused') return 'Checks for this provider paused after a policy block. Review SMTP health before retrying.'
    if(trace?.reason==='non_public_mx') return 'No public mail server address was available for this check.'
    if(policyLabels[trace?.policy_detail]) return 'The receiving server blocked verification. Mailbox existence remains unknown.'
    if(failureLabels[trace?.reason]){
      const accepted = trace.replies?.some(r=>r.stage==='target' && r.code===250)
      return (accepted ? 'Recipient accepted. The catch-all check was interrupted.' : 'The mailbox could not be checked.') + ' Try again later.'
    }
    if(trace?.reason==='inconclusive_target' && trace.replies?.some(r=>r.stage==='target' && r.enhanced==='5.5.0'))
      return 'SMTP 5.5.0 did not identify a missing mailbox. Confirm the address with the recipient.'
    const control = row.smtp_diagnostics?.replies?.find(r=>r.stage?.startsWith('control_') && ['blocked','rate_limited','temp_failure','greylisted'].includes(r.signal))
    if(control) return control.signal==='blocked'
      ? 'The recipient was accepted, but a mail policy blocked the catch-all check. The mailbox remains unconfirmed.'
      : 'The recipient was accepted, but the server deferred the catch-all check. Try again later.'
    if(row.smtp_diagnostics?.replies?.some(r=>r.stage==='target' && r.code===250))
      return 'The server accepted this recipient, but the catch-all check was inconclusive. Try again later.'
    if(row.smtp_diagnostics?.reason==='forwarding') return 'The server offered to forward mail. The destination mailbox is unconfirmed.'
    if(row.smtp_diagnostics?.reason==='cannot_verify') return 'The server cannot verify this recipient.'
    if(row.sub_status==='unknown_error') return 'The previous check could not confirm this mailbox. Try a fresh check.'
    return SUB_STATUS_LABELS[row.sub_status]?.summary || 'Mailbox verification was inconclusive. Try again later.'
  }
  if(row.role_based && bucket==='safe') return 'The server accepted this address. It may be a shared inbox.'
  if(['smtp_timeout','smtp_blocked','greylisted_unconfirmed','smtp_recipient_limit','smtp_rate_limited','smtp_temp_failure','smtp_mailbox_full'].includes(row.sub_status))
    return 'Try a fresh check later. The mail server could not confirm delivery.'
  if(bucket==='unsafe') return 'Hold off sending until the recipient confirms the address.'
  if(bucket==='risky' || uncertain.has(row.sub_status) || row.sub_status==='smtp_skipped_trusted')
    return 'Confirm the address with the recipient before sending.'
  return 'No major delivery risks were detected. Delivery is still subject to the receiving server.'
}

export function reasonLabel(row){
  if(row.reason_code==='DNS_UNAVAILABLE') return 'DNS lookup unavailable'
  if(recipientLimit(row)) return SUB_STATUS_LABELS.smtp_recipient_limit.label
  if(row.disposable) return 'Temporary email address'
  if(row.catch_all) return 'Accept-all response observed'
  if(getStatusBucket(row)==='unknown' && policyLabels[row.smtp_diagnostics?.policy_detail])
    return policyLabels[row.smtp_diagnostics.policy_detail]
  if(getStatusBucket(row)==='unknown' && failureLabels[row.smtp_diagnostics?.reason])
    return failureLabels[row.smtp_diagnostics.reason]
  if(getStatusBucket(row)==='unknown' && row.sub_status==='unknown_error') return 'Verification inconclusive'
  return SUB_STATUS_LABELS[row.sub_status]?.label || {safe:'Low delivery risk',risky:'Review before sending',unsafe:'High delivery risk'}[getStatusBucket(row)]
}
