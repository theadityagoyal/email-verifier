import { getConfig } from '@/utils/statusBucket'

export default function DomainAnalytics() {
  const { lowSampleThreshold, riskHealthyMax, riskWatchMax } = getConfig().domainVerdictThresholds
  return <details className="text-sm text-[var(--foreground-muted)]">
    <summary className="cursor-pointer font-medium text-[var(--primary)]">How is risk calculated?</summary>
    <div className="mt-2 max-w-3xl space-y-1 leading-relaxed">
      <p>Priority sorts by unsafe count, then favors domains with enough results, higher unsafe share and larger samples.</p>
      <p>Risk is the share of classified addresses marked risky or unsafe. Pending checks and errors are excluded.</p>
      <p>Below {riskHealthyMax}% is low risk. From {riskHealthyMax}% to under {riskWatchMax}% needs review. At {riskWatchMax}% or more, risk is high.
        With fewer than {lowSampleThreshold} classified addresses, review the individual results before judging the domain.</p>
      <p>Checks over 90 days old counts domains with older saved results. The smaller number counts the affected email addresses. Public providers use a known provider list. Custom domains can be personal or business.</p>
      <p>MX records identify mail servers. Missing records are a reason to check DNS. Unknown means we have no saved result.</p>
    </div>
  </details>
}
