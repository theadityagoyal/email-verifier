# Workspace tools

## Release

Deploy the backend and frontend together. The backend requires Alembic revision `fb271be54981`. The Docker entrypoint runs `alembic upgrade head`. For other deployments, run it from the backend directory before starting the new application. Back up the database before migration. The migration creates three workspace-scoped tables and copies existing hard bounces, complaints and reported traps into permanent suppressions. Downgrading drops the new tables, including balances and activity.

The service uses the existing single-worker configuration. Reverification, webhooks and contact imports are off until configured. All organizations start unlimited. No payment gateway is invoked.

## List management

- Open Provider Health under Overview, Suppression List under List Management and Quality Reports under Analytics. Provider counts reflect saved diagnostics. Admins see live SMTP limits separately. Google and Google Workspace share a cooldown. A queued check waits for the remaining cooldown and enters the existing paced retry queue. Actual remote failures retain the configured backoff.
- Suppressions match one normalized address or an exact domain. They survive upload and address deletion. Admins can release entries after reviewing consent and clearing any conflicting delivery reports. Correcting a report alone does not remove the suppression.
- Email List export presets narrow active filters. Safe exports and the original upload's Safe subset require a current Safe result and exclude suppressions, hard bounces, complaints and trap reports. The marketing review preset also excludes soft bounces, shared, disposable and catch-all inboxes. Verify consent separately.
- Full analysis files, unrestricted CSVs, comparisons and raw API exports can contain suppressed contacts. Do not send campaigns from those files. Public and custom groupings use the existing provider list and cannot establish business ownership.
- Quality reports and comparisons use completed uploads with first-pass snapshots. Safe share is Safe divided by total snapshot results. Coverage includes Safe, Risky and Unsafe. The list quality score is 100 times the number of first-pass Safe addresses without a current block divided by all first-pass results. Permanent email and exact domain blocks still count after an address is deleted. This score can change after a suppression update. It does not predict inbox placement. The CSV and PDF include counts and recommendations. Typo suggestions use known misspellings. Review them manually. Follow report links for current results after retries.

## Manual plans

Configure `PLATFORM_ADMINS` with the existing operator account format, for example `[["operator","owner@example.org"]]`. Only those accounts can assign plans by organization slug. Workspace admins see usage, activity and remaining credits. A plan name is a label. The active flag, expiry and available credits control access.

Each accepted single request, including API or cached results, costs one unit. A new upload costs one unit per unique input. Scheduled rechecks cost one each. Retry attempts are included. Charges are per request, including inconclusive results and failed checks after acceptance. No automatic top-ups or refunds. A new unlimited plan discards the finite balance. Switching back starts at the specified top-up. Verify the activity log before repeating an interrupted top-up.

## Automation

Choose 30, 60 or 90 days to start the first scan. Enable only when the selected address population and available credits are appropriate. The worker considers up to ten eligible older rows per scan and waits at least five minutes between batches. When no rows qualify, it waits a day. It skips suppressions and pending retries, respects SMTP pauses and sends an in-app weekly summary. A transition from Safe to Unsafe creates a notification. The activity log records request units, scheduled comparisons, suppression changes, plan changes, contact reads and selected deletions. It is not a complete security audit.

For optional webhooks, configure the following backend environment variable with a numeric workspace ID and an operator-controlled HTTPS endpoint. Keep values in deployment secrets. Use a distinct random secret of at least 32 characters per workspace.

```text
WORKSPACE_WEBHOOKS={"42":{"url":"https://hooks.example.org/verifier","secret":"REPLACE_WITH_A_RANDOM_SECRET_BEFORE_USE"}}
```

Enable delivery in Developer > Webhooks. Configure the recheck interval separately under List Management > Scheduled Checks. New events arrive as JSON arrays with id, action, units and created_at. Verify X-Event-Signature as hex HMAC-SHA256 of X-Event-Time, a literal dot and the raw request bytes using the configured secret. Reject stale timestamps, deduplicate IDs per workspace and return 2xx. Failed deliveries retry at the next polling cycle. Disabling and enabling starts a new cursor. No contact details are sent in the event payload.

## Integrations

Google Sheets is the primary connector. Download `sheets.gs` from Integrations and install it in a private standalone Apps Script project. Keep EV_KEY out of the spreadsheet. EV_URL is the public HTTPS application origin without an API path. SHEET_ID is the spreadsheet ID and TAB_NAME selects the worksheet. Use one Email header, leave EV output columns together and run syncVerification. Each run handles up to twenty unchecked or changed rows. The script never sends marketing email. Review stale outputs after deleting or editing addresses. A time-driven trigger is optional.

Configure CONTACT_IMPORTS as JSON by numeric workspace ID. Grant read access for manual downloads. HubSpot, Zoho and Salesforce accept access tokens or operator-provisioned OAuth refresh credentials. Mailchimp uses an API key. Replace expired credentials in the server configuration. Restart after changes.

```text
CONTACT_IMPORTS={"42":{"hubspot":{"token":"REPLACE"},"zoho":{"token":"REPLACE","region":"in"},"salesforce":{"token":"REPLACE","host":"example.my.salesforce.com"},"mailchimp":{"token":"REPLACE","region":"us1","audience":"REPLACE"}}}
```

Read and save one page at a time. Only subscribed Mailchimp members are requested. Review CSVs before uploading. Automatic write-back requires the explicit configuration below. To integrate the signup helper, provide a same-origin server endpoint that authenticates, limits requests, calls the external verification API and returns a minimal result. Keep API credentials on the server. See signup-widget.js for the markup.

Official references include [Google Apps Script properties](https://developers.google.com/apps-script/guides/properties), [installable triggers](https://developers.google.com/apps-script/guides/triggers/installable), [HubSpot contacts](https://developers.hubspot.com/docs/api-reference/legacy/crm/objects/contacts/guide), [Zoho records](https://www.zoho.com/crm/developer/docs/api/v8/get-records.html), [Salesforce queries](https://developer.salesforce.com/docs/atlas.en-us.api_rest.meta/api_rest/resources_query.htm) and [Mailchimp list members](https://mailchimp.com/developer/marketing/api/lists/members/list-members).

## CRM sync setup

Use a sandbox workspace and provider app first. Create a dedicated text field on contacts before previewing. Use HubSpot `ev_status`, Zoho `EV_Status`, Salesforce `EV_Status__c` or Mailchimp audience merge tag `EVSTATUS`. The CRM owns contact identity and email. The verifier owns only this status field. Values are safe, risky, unsafe, unknown and suppressed. Never use this field as marketing consent.

The initial OAuth consent and code exchange are handled by the operator outside the app. Store a refresh token, client ID and client secret in the server secret store. Use a reusable refresh grant. Rotating refresh credentials need an external secret manager. Keep the host, region and audience options in the earlier example. Mailchimp takes a server token. Only grant write permission when enabling updates.

Example server configuration with placeholder values

```text
CONTACT_IMPORTS={"42":{"hubspot":{"client_id":"REPLACE","client_secret":"REPLACE","refresh_token":"REPLACE","sync":"preview"}}}
```

- Omit `sync` to disable automatic access. Restart the backend after configuration changes.
- `preview` fetches a page and counts matches. It does not submit new verifications or update contacts. Inspect Activity Logs for read, match and update totals.
- `write` sends changed status values from existing results or workspace suppressions. Processing and error records are skipped. Existing results may be stale. Use Scheduled Checks for aging data.
- `verify_and_write` also verifies previously unseen eligible addresses and consumes one credit per new request. New checks wait when SMTP is globally paused. A page can contain up to 200 contacts. Do not activate this mode without reviewing credit and provider limits.
- The single worker scans one page per enabled connector and then waits 15 minutes. The next successful cycle advances the cursor. After the final page or a restart, scanning starts at the beginning. Partial updates may be retried. Review provider workflows before enabling writes. On repeated failure inspect `crm_sync_failed`, check field permissions and replace expired credentials. Remove the sync setting and restart to stop.

Provider references include [HubSpot OAuth](https://developers.hubspot.com/docs/api-reference/legacy/authentication/manage-oauth-tokens), [Zoho refresh](https://www.zoho.com/crm/developer/docs/api/v8/refresh.html), [Zoho record updates](https://www.zoho.com/crm/developer/docs/api/v8/update-records.html), [Salesforce refresh](https://developer.salesforce.com/docs/platform/mobile-sdk/guide/oauth-refresh-token-flow.html) and [Mailchimp updates](https://mailchimp.com/developer/marketing/api/lists/members/update-member/).
