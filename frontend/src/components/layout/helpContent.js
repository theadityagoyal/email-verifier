import { getConfig } from '@/utils/statusBucket'
import { SUB_STATUS_LABELS } from '@/utils/verificationReason'
import { FLAG_DEFINITIONS } from '@/components/verify/usernameFlags'
import { reasons } from '@/components/pages/EmailInsights'

const reasonExamples = {
  smtp_rejected: ['The receiving server rejected the mailbox. Pause sending and ask for the correct address.',
    'The server says “user unknown” for an employee who has left. Ask for a current contact.'],
  catch_all: ['The server accepted test addresses too. Confirm the individual mailbox before sending.',
    'Both maya@example.com and an invented name are accepted. Maya’s inbox is still unconfirmed.'],
  disposable: ['The domain provides temporary inboxes. Request a permanent address.',
    'A sign-up address expires after ten minutes, so a follow-up tomorrow may bounce.'],
  role_based: ['The name suggests a shared or role-based inbox. Check whether a team should receive the message.',
    'support@example.com may reach several agents even when the address is Safe.'],
  domain_not_found: ['The domain after @ could not be found in DNS. Check its spelling with the contact.',
    'The source file says example.cmo. Confirm the intended ending before editing the row.'],
  invalid_syntax: ['The address has a format error. Correct the source data and verify again.',
    'maya@@example.com contains two @ signs. Check whether two addresses were pasted into one cell.'],
  mx_missing: ['The domain exists but the check found no mail server records (MX). Confirm the email domain or ask its administrator to check the records.',
    'A company website opens normally, but the company uses a different domain for email.'],
  mailbox_full: ['The server reported that the inbox has reached its storage limit. Wait for space to become available and recheck.',
    'A contact clears their inbox after a quota warning. Run a fresh check before sending again.'],
  temp_failure: ['A timeout, temporary refusal, recipient limit or policy block prevented the check. Review the detailed reason and any scheduled retry.',
    'A DNS timeout leaves the domain unconfirmed. Try again later.'],
  rate_limited: ['A provider limit or local capacity constraint delayed verification. Expand the address for the recorded pause. The time shown estimates when another attempt may be possible. It does not promise an automatic retry.',
    'For Google cooldowns, select SMTP rate limit and filter by gmail.com. Review Latest results after the pause before starting fresh checks.'],
  unconfirmed: ['The response could not establish an active mailbox. This includes gateway acceptance and disabled mailboxes. Confirm an active address with the contact.',
    'A company gateway accepts all incoming requests before checking its internal directory. The employee may no longer have an account.'],
  provider_risk: ['The provider accepted the mailbox but its confirmations can be unreliable. Verify the address with the recipient.',
    'A server reports success even for inactive accounts. Review the warning before relying on that response.'],
  unknown: ['The check returned an inconclusive SMTP reply or an unexpected error. Inspect the row and try a fresh check later.',
    'The server gave no clear answer. To include timeouts and other Unknown results too, select All reasons and set Result to Unknown.'],
}

// Each entry contains a searchable heading, an explanation and an optional worked example.
export function buildGuides(admin) {
  const { lowSampleThreshold, riskHealthyMax, riskWatchMax } = getConfig().domainVerdictThresholds
  const health = ['SMTP health', 'Admins can see whether fresh mailbox checks are enabled. During a pause, DNS checks can still run. Review provider cooldowns and policy blocks before retrying. HELO identifies the checking server, reverse DNS links its IP to a name and Sender SPF shows a sending policy record.',
    'If many checks for one provider become Unknown together, look for a provider pause. SES delivery feedback shows the status of the feedback service.']
  return [
    { title: 'Getting started', entries: [
      ['Check one email', 'Open Verify Email, enter an address and start the check. Read the result and reason together. Open Results & flags here for the next step.',
        'If support@example.com is Safe but marked Shared inbox, check that a team address is appropriate for your message.'],
      ['Clean a spreadsheet', 'In Bulk Upload, download the CSV template, fill the email column and start verification. After the first pass, review pending retries. Open Latest results, choose Safe and use Export matches.',
        'For 35 Safe contacts including 2 suppressed addresses, the Safe export contains 33 contacts. Confirm consent separately.'],
      ['Investigate a problem', 'Start with a Dashboard result card, narrow the Email List by Common issues and open a row. Use Domain report to see whether other addresses share the problem.',
        'Several “No mail servers” results at the same domain may point to a spelling mistake in your source file.'],
    ]},
    { title: 'Results & flags', entries: [
      ['Safe', 'The checks suggest low delivery risk. Use the address only if the recipient opted in and there are no delivery warnings. Delivery can still fail.',
        'The server confirms the mailbox and there are no major warning signs. Include it in your Safe review list.'],
      ['Risky', 'There is a warning or limited evidence about the mailbox. Confirm the address with the recipient before sending.',
        'A catch-all server accepts both maya@example.com and invented recipients. Acceptance alone cannot establish that Maya has an inbox.'],
      ['Unsafe', 'Hold sending. Check the format and domain, or request a permanent, working address. Disposable addresses fall into this group.',
        'maya@@example.com has an extra @. Confirm the spelling, correct the address and verify again.'],
      ['Unknown', 'The check could not confirm or reject the mailbox. Read the reason, allow temporary limits to clear and review the latest result before starting a fresh check.',
        'The mail server timed out. Wait for the retry instead of deleting the contact.'],
      ['Processing', 'The check is still running. Follow it in Email List or Track live before submitting the same address again.'],
      ['Errors · Verification Error', 'Verification failed to finish reliably. Check your connection, review recent results and retry if needed. An error leaves mailbox validity unresolved.',
        'If several checks fail together, share the upload ID with your administrator.'],
      ['Disposable · Temporary address', 'The provider offers short-lived inboxes. Ask for a lasting contact address even if the temporary inbox works today.'],
      ['Role accounts · Shared inbox', 'A role-based address may reach multiple people. This flag alone can appear on a Safe result.', 'sales@example.com may reach a sales team. Confirm who should receive the message.'],
      ['Catch-all · Accept-all response observed', 'The domain accepts test addresses too. A result that would otherwise be Safe moves to Risky. Check recent delivery history and confirm the individual address.'],
    ]},
    { title: 'Dashboard', path: '/', entries: [
      ['Recommended actions', 'Select a suggested action to review the matching addresses. Check provider health for a broader pattern before retrying a large group.',
        'If many addresses are Unknown, check the provider cooldown counts before rechecking the file.'],
      ['All addresses and result cards', 'The dashboard shows current saved addresses across the workspace. Select Safe, Risky, Unsafe or Unknown to see matching emails. Processing and verification errors have separate links when present.',
        'If two uploads contain the same email, the workspace can show one saved address while both uploads count it.'],
      ['Verification coverage and Safe share', 'Classified means Safe + Risky + Unsafe. Coverage divides classified by all addresses. The percentages on the three result cards divide each count by classified. Unknown, processing and errors stay outside that group.',
        '60 Safe + 12 Risky + 8 Unsafe + 20 Unknown gives 80 classified out of 100. Coverage is 80%. Safe share is 60 ÷ 80 = 75%.'],
      ['Track live', 'The active upload card shows first-pass progress. Select it for the current checks, their stages and elapsed times.', '80 of 100 processed leaves 20 to finish, even if some completed checks are Unknown.'],
      ['Addresses added', 'Choose 7, 30, 90 or 365 days. Select a bar to see current results for addresses added in that period. Volume compares address counts. Result mix compares status percentages within each bar. Coverage and flags always use all saved addresses.',
        'An address added Monday and rechecked Friday still belongs to Monday’s group.'],
      ['Review flags', 'Each bar shows the share of all addresses with that flag. Select Disposable, Role accounts or Catch-all to investigate. View flagged addresses combines them and counts each address once.', 'One shared inbox on a catch-all domain appears under two flags.'],
    ]},
    { title: 'Verify Email', path: '/verify', entries: [
      ['Possible domain typo', 'Check suggestions against the source. Use suggestion fills in the address for review. Verify it separately. The original result and uploaded file stay unchanged.',
        'For maya@gamil.com you may see maya@gmail.com. These can be different inboxes. Confirm the intended domain first.'],
      ['Run a fresh check', 'Enter one email address. Standard checks can reuse saved evidence. Select Run a fresh check to skip saved DNS and mailbox results. This can take longer.',
        'After a domain fixes its mail servers, run a fresh check to see the change.'],
      ['Score and reason', 'Start with the result badge, reason and suggested action. The score summarizes verification signals out of 100. A missing score means there is no score to use.',
        'A score of 90 is not a 90% delivery guarantee. Check warnings even with a high score.'],
      ['Verification checks · Email format, Domain and Mail servers', 'Format checks the address structure. DNS looks up the domain after @. MX records identify its mail servers. Skipped means a check did not run. Unconfirmed means the evidence was insufficient.',
        'A missing domain can cause the mailbox check to be skipped. Check the domain spelling first.'],
      ['Mailbox and Recipient response', 'SMTP is the conversation with the receiving mail server. Read Accepted or Rejected alongside the catch-all check and SMTP response codes. Temporary address and Shared inbox flag the type of address.',
        'A 250 acceptance followed by 452 4.5.3 during a test means the server limited further checks. Wait for the estimated retry before relying on the result.'],
      ['SPF record, DMARC record and Domain report', 'SPF describes authorized senders. DMARC describes how a domain handles messages that fail authentication. Record presence alone cannot confirm a recipient. Open Domain report for other addresses at this domain.'],
      ['Recent checks and quick actions', 'Select a recent address to reopen its saved result and check the IST timestamp. Copy email copies the address. Copy JSON copies structured details. Print or save PDF opens print options. Verify another clears the form.',
        'To share a report with an authorized teammate, choose Print or save PDF and select Save as PDF in the print dialog.'],
    ]},
    { title: 'Bulk Upload', path: '/bulk', entries: [
      ['Review possible typos', 'The local preview checks single addresses in supported UTF-8 CSV files up to 2 MB for common provider misspellings. Review the flagged domains in your source file before upload.',
        'If 12 addresses use gmial.com, check those entries and choose the corrected file. No addresses are changed automatically.'],
      ['Choose file and Start verification', 'Download CSV template or prepare a CSV, XLSX or XLS within the displayed size limit. Use an email column with one address per row. Drop the file, check the preview and choose Start verification.',
        'A CSV with an extra name column can look like this\nemail,name\nmaya@example.com,Maya\nlee@example.org,Lee'],
      ['Split preview and multiple addresses', 'Send file for split preview only sends the file for inspection. Review flagged rows. Enable Split complete lists to repeat other columns for each address in the stored CSV and export. Your local file stays unchanged.',
        'If the preview finds two addresses in one row for Acme, splitting produces two rows with Acme on both. Fix rows marked for manual review first.'],
      ['Run fresh checks and Cache hit rate', 'Use standard checks to reuse saved results. Fresh checks skip saved DNS and mailbox results. Fully reused counts complete results. DNS checks saved and SMTP checks saved count individual steps avoided.',
        '40 fully reused results out of 100 tracked checks gives a 40% cache hit rate. N/A means tracking data is unavailable.'],
      ['Upload history · Processed, Safe share and Pending retries', 'Search the history and filter by status or upload date in IST. Sort by activity, name, size or date. The top cards summarize matching uploads. Processed counts checks handled, Safe share uses classified results and Pending retries counts outstanding follow-ups.',
        '10 Unknown results with 3 pending retries means only 3 follow-ups are currently pending.'],
      ['Upload details · Duplicates skipped', 'Expand the filename. Input addresses includes duplicates. Classified adds Safe, Risky and Unsafe. Unclassified here counts processed results left after classified and Unknown. Not processed counts remaining unique addresses.',
        '110 inputs minus 10 duplicates leaves 100. With 90 processed, 80 classified and 8 Unknown, there are 2 unclassified and 10 still to process.'],
      ['Pending, Processing and Track live', 'Pending waits to start. Processing runs the checks. Track live shows the longest-running checks first, time in the current stage and total time. Last known activity means the display may be stale. Refresh before starting another upload.'],
      ['Completed, Failed and Cancelled', 'Completed means the first pass ended. Follow-ups may continue. For Failed, read the error and use Retry. Cancel asks the service to stop new work. In-flight checks may finish before Cancelled appears.',
        'If you picked the wrong file, cancel it and review how many addresses were processed.'],
      ['Retry progress and provider cooldown', 'Expand Retry details. Pending includes waiting work. Due means the scheduled time has arrived. Eligible checks can proceed. Cooling down means a provider limit is delaying work. Next eligible estimates when it can resume.',
        'If 12 checks are due but 8 are cooling down, only 4 may be ready. The estimate can change. Finished retries can still be Unknown.'],
      ['Paused, exhausted and superseded', 'Paused retries are on hold. Exhausted checks have used their available attempts. Superseded work has been replaced by a newer check. Review Latest results before rechecking manually.'],
      ['Original results vs Latest results CSV', 'Original results show first-pass evidence. Search within those results or download the original CSV by result group. Latest results opens the Email List for this file. Use Latest results CSV for updated checks.',
        'An address originally Unknown becomes Safe after a retry. It remains in Original unknown only. Use Latest results → Safe → Export matches for the updated list.'],
      ['Original file missing · Attach original', 'Only remaining linked results may be available and scores can differ. Attach the same original file to restore its columns without rechecking the addresses.'],
      ['Copy Job ID and Delete Upload', 'Use More actions to copy the job ID for support. Delete Upload permanently removes the file, saved upload results, retries, related notifications and addresses unique to that upload.',
        'If May and June both contain Maya, deleting May keeps her shared address. Export anything you need first.'],
    ]},

    { title: 'Email List', path: '/emails', entries: [
      ['Find a saved address', 'Search by email or domain. Select an upload for the latest saved results for that file. Sort by date added, verification date, address, score or result. Use the page controls to see more.',
        'Sort by Recently verified to find a contact rechecked today even if you added it last month.'],
      ['Result cards and Common issues', 'Choose Safe, Risky, Unsafe, Unknown, Processing or Errors to narrow the list. All addresses clears the result choice. Percentages use classified addresses. Common issues shows up to three frequent reasons. Select one to filter.',
        'Choose Risky and then Catch-all to focus on addresses where a server accepted test recipients.'],
      ['Filters · Primary reason, Address flags and Score', 'Open the Primary reason guide for examples of every dropdown option. Combine a reason with a flag, domain, score range and verification dates in IST. Remove one filter with its × or use Clear all filters.',
        'To find shared addresses verified this week, choose Role account and set Verified from to Monday.'],
      ['Read a row', 'Expand the address for the reason, guidance, individual checks and delivery history. Copy takes the address. Filter to this domain finds exact domain matches. Domain report opens the wider analysis.',
        'An exact filter for example.com excludes mail.example.com.'],
      ['Export Safe emails · Export matches', 'Choose Safe under Result. Check the active upload and filters, then select Export matches. Export CSV without filters downloads the full list. Checkboxes control deletion.',
        'With 120 Safe matches and 2 blocked contacts, a Safe export covers 118 addresses across all pages. To limit it to one upload, choose that file first.'],
      ['Delete selected', 'Select this page checks the visible rows. Confirming deletion removes selected live results and retries across the workspace. Original files and saved upload history remain available.',
        'Deleting a contact while viewing one file also removes its live result from other views.'],
    ]},
    { title: 'Primary reason', entries: [
      ['All reasons', 'In Email List → Filters, Primary reason narrows results by the main explanation saved for each check. All reasons removes only this restriction. Use Address flags to find a flag even when another reason takes priority.',
        'With Risky and Catch-all selected, choose All reasons to see Risky addresses with any reason. Other filters still apply.'],
      ...Object.entries(reasons).map(([key, label]) => [label, ...reasonExamples[key]]),
    ]},
    { title: 'Domains', path: '/domains', entries: [
      ['Domain age', 'Select a domain to see the registration date reported by its public registry. Age is rounded to the nearest tenth of a year after 365 days. Unavailable means the date could not be confirmed.',
        'For mail.example.co.in, the age refers to example.co.in. It does not affect the email score.'],
      ['All domains and High risk', 'A domain is the part after @. Select a card to filter the table. Large numbers count domains. The smaller counts show related addresses. High risk highlights domains with a high combined Risky and Unsafe share.',
        'Three addresses ending in @example.com contribute one domain and three addresses.'],
      ['No MX, Disposable and Catch-all', 'No MX means no mail servers were found. Unknown MX means there is no conclusive saved answer. Disposable highlights temporary providers. Catch-all finds domains with accept-all responses.',
        'If No MX affects several contacts, check their domain spelling together.'],
      ['Checks over 90 days old', 'This card counts domains containing older results. The smaller figure counts emails to recheck. A domain may also have recent results.',
        'One old address and five fresh ones at the same domain contribute one domain and one email to recheck.'],
      ['Risk level · Low, Review, High and Limited data',
        `Risk = (Risky + Unsafe) ÷ classified. Low (Healthy) is below ${riskHealthyMax}%. Review (Watch) starts at ${riskHealthyMax}%. High starts at ${riskWatchMax}%. Fewer than ${lowSampleThreshold} classified results means Limited data (Low Sample). Inspect individual addresses first.`,
        '14 Safe, 4 Risky, 2 Unsafe and 5 Unknown gives 20 classified. Risk is 6 ÷ 20 = 30%. Risky alone is 20% and Unsafe alone is 10%.'],
      ['Priority, Filters, Columns and Saved views', 'Priority puts larger unsafe counts first. Filter by upload, email quality, mail servers, domain type, flags, volume or check age. Public providers come from a known list. Custom can include personal or business domains. Choose Columns and Save view to revisit filters on this browser.',
        'Save a view of high-risk custom domains, then reopen it from Saved views to see updated counts.'],
      ['Email quality and Saved DNS checks', 'Select a domain to inspect the result mix, flags, SPF, DMARC and Common reasons for review. Risk by verification date groups each address by its latest saved check. Select a result count to open matching emails.',
        'Two date groups may contain different contacts. A lower risk this week does not prove last week’s addresses improved.'],
      ['Export all, Export matches and Delete selected', 'Export the table for domain summaries. Open one domain and choose Export emails for individual contacts. Deleting domains removes all their live email results and retries across uploads. Original files and saved upload history remain.',
        'To remove one bad inbox at a large provider, use Email List. Deleting the domain would affect every saved address there.'],
    ]},
    { title: 'Delivery history', entries: [
      ['Delivered, Hard bounce and Soft bounce', 'Expand an address in Email List to review actual delivery feedback from the last 30 days. Delivered means a reported success. A hard bounce indicates permanent failure. A soft bounce indicates a temporary issue.',
        'An inbox that filled up may accept mail later. Check again before resending.'],
      ['Delivery score and guidance', 'Delivery guidance considers recent feedback alongside verification. Hold sending means stop. Confirm before sending means ask the contact. Retry later means wait and recheck. No additional warning means no extra concern was identified.',
        'A Safe address with a recent hard bounce needs review. Domain hard bounces of 3/10 means three permanent failures among ten reported outcomes.'],
      ['Complaint and Reported spam trap', 'A complaint means someone reported unwanted mail. A trap report flags a possible address used to detect unsolicited mail. Hold sending and review how the contact entered the list.'],
      ...(admin ? [['Report actual delivery for this check', 'Expand a verified address and select the observed outcome. The choice saves immediately. Use Remove this report to correct a mistaken entry for the current check.',
        'Record a permanent rejection as Hard bounce only if it happened during an actual delivery attempt.']] : []),
    ]},
    { title: 'Workspace tools', path: '/tools', entries: [
      ['Provider health', 'Compare saved results across providers. Cooldown means the service deferred the check. Local capacity means workers were busy. Neither confirms an invalid mailbox.',
        'If Google has many cooldowns, check the recorded retry time before submitting again.'],
      ['Delivery by provider · Agreement', 'In Provider Health, expand Delivery by provider to compare workspace reports from the last 30 days. Agreement counts Safe delivered and Unsafe hard bounces among comparable reports. Risky, Unknown and temporary failures are excluded. N/A means no comparable data.',
        'If 9 of 10 comparable reports agree, the table shows 90%. Review Safe bounced, Unsafe delivered, complaints and trap reports separately.'],
      ...(admin ? [health] : []),
      ['Suppression list and email presets', 'Admins can block an address or exact domain. Complaints, trap reports and hard bounces also block Safe exports. In Email List select a preset to filter the counts, table and CSV. Choosing an incompatible result clears the preset. Public versus custom domains are estimates, not proof of business ownership.',
        'An unsubscribed contact can still be Safe. The contact is excluded from Safe exports, but remains in full analysis CSVs.'],
      ['Quality report and Compare lists', 'Choose completed uploads. Older files without snapshots use available current results. Download the quality report as PDF or CSV. The score is the percentage of reported addresses that were Safe and have no current block. Comparison CSVs show changes by address.',
        'Changed means a contact appears in both files with a different result. Common includes changed and unchanged contacts.'],
      ...(admin ? [
        ['Scheduled Checks and Activity Logs', 'Set a recheck age and review the next scan time. Each scheduled request uses one credit. If a server destination is configured, admins can enable webhook notifications in Integrations.',
          'Choose 90 days to recheck eligible older contacts. Safe to Unsafe transitions create notifications.'],
        ['Integrations and credits', 'Connect Google Sheets with a private script, import CRM pages for review or use the signup helper. Check your 30-day usage and remaining credits under Plan & Usage.',
          'One upload with 120 rows and 20 duplicates uses 100 credits. Automatic SMTP retries use no additional credits.'],
      ] : []),
    ]},
    { title: 'Settings & account', path: '/settings', entries: [
      ['Sign in and password recovery', 'Use your Organization ID, work email and password. Forgot password? starts recovery. If a reset link expires, request a new one. Creating an organization makes you its first administrator.',
        'If your team already has a workspace, ask its admin for access and the Organization ID.'],
      ['Account, Appearance and Sign out', 'Open your profile and select Settings to check your role or copy the Organization ID. Switch Light or Dark here or in the header. Sign out from the profile menu when finished.'],
      ['Notifications', 'Open the bell for workspace updates. Use Newer and Older to browse. Mark all read clears the unread count. Clear all removes notifications for the workspace.',
        'To keep the upload notices but clear the badge, choose Mark all read.'],
      ...(admin ? [
        ['Team members and Developer access', 'In Team Members, use Add member to set up a teammate with their work email and password. Share sign-in details privately. Members can manage shared verification data. Admins manage team access and API keys.',
          'Give a teammate who reviews uploads a member login. For a software integration, open API Keys.'],
      ] : []),
    ]},
    ...(admin ? [{ title: 'API Keys', path: '/admin/api-keys', entries: [
      ['Create API Key', 'Enter the client, set the request limit per minute and bulk upload limit per hour, then create the key. Copy it immediately and store it securely. The full key appears only once. Open API documentation from Integrations for request examples.',
        'Use separate client keys for two integrations so you can revoke one independently.'],
      ['Active keys, Revoked keys and Unused active keys', 'Active keys allow access. Revoked keys have access disabled. Unused active keys have no last use recorded. Match the visible prefix and client before changing access.'],
      ['Logged calls and Usage', 'Logged calls counts verify and bulk calls including errors. Select a key to view its last 30 days of activity. Check Last Used and Rate Limits when investigating a client.',
        'One bulk upload containing 500 addresses is one upload against the hourly upload limit.'],
      ['Revoke, Activate and Delete', 'Revoke blocks access. Activate restores it. Delete permanently removes the key and usage history. Apps still using it will lose access.',
        'When replacing a key, update the client and confirm the new key works before retiring the old one.'],
    ]}] : []),
    { title: 'Verification reasons', entries: [
      ['How to use a reason', 'A result groups addresses by risk. The reason explains the evidence. Search for the label or the code from a JSON report.',
        'For Greylisted, wait and recheck. For Invalid Syntax, fix the address first.'],
      ['DNS lookup unavailable or SMTP timeout', 'A lookup or mail server did not provide a reliable answer. Allow time for recovery and run a fresh check.'],
      ...Object.entries(SUB_STATUS_LABELS).map(([code, info]) => [info.label, info.summary, null, code]),
    ]},
    { title: 'Username patterns', entries: [
      ['What does a pattern mean?', 'These informational hints describe the part before @. Read the mailbox checks and overall result before deciding what to do.',
        '12345@example.com may be flagged All Numbers even when 12345 is a real account ID.'],
      ...Object.entries(FLAG_DEFINITIONS).map(([code, info]) => [info.title, info.description, null, code]),
    ]},
  ]
}

const normalize = value => value.toLowerCase().replace(/[-_]+/g, ' ')

export function searchGuides(guides, query) {
  const phrase = normalize(query).trim()
  const words = phrase.split(/\s+/)
  const matches = text => words.every(word => word === 'safe' ? /\bsafe\b/.test(text) : text.includes(word))
  return guides.map(guide => {
    const rank = ([heading, , , code]) => {
      const title = normalize(heading)
      if (title === phrase || (code && normalize(code) === phrase)) return 0
      return matches(title) || normalize(guide.title) === phrase ? 1 : 2
    }
    const entries = guide.entries.filter(entry => matches(normalize(guide.title + ' ' + entry.join(' '))))
    entries.sort((a, b) => rank(a) - rank(b))
    return { ...guide, entries, rank: entries.length ? rank(entries[0]) : Infinity }
  }).filter(guide => guide.entries.length).sort((a, b) => a.rank - b.rank)
}
