# Email verifier operations

## Release and recovery

- Use one backend worker. Before a release check that no uploads are processing, inspect SMTP health for active provider cooldowns and let any current pause finish. On graceful shutdown the worker saves named provider pauses in `uploads_data/.provider-pauses.json` and restores the remaining time at startup. A crash can lose changes since the last save.
- Back up the application's MySQL database and uploaded originals in a restricted location outside the checkout. Verify the archives and keep a recoverable copy away from the instance. Container replacement signs out active users.
- Revision `ef275ae8d921` adds six secondary indexes. Allow temporary disk space on the database host. MySQL commits DDL separately. If interrupted, resolve the error and rerun the migration. It checks the definitions of existing indexes.
- If a rollback is required after the revision advances, use the new image's Alembic files to downgrade to `d85e901fa731` before starting the old image. This removes only the new indexes. Preserve new verification results.
- Check public `/health` for JSON status `ok` and `/ready` for JSON status `ready`. Readiness requires a database round trip. Check Docker health and the proxy status during deployment. The single check endpoint can return HTTP 504 after 50 seconds while the original task finishes. Check recent results before submitting again.

## Domains and deletion

Revision `ef936abb1230` adds the domain report index. For a rollback to the previous release, downgrade to `ef275ae8d921` using the new image before restarting the previous image. The domain snapshot refreshes changed domains after writes and reconciles rolling time thresholds every five minutes.

The older checks card counts domains with at least one result older than 90 days. Its smaller count is the number of affected addresses. Clicking it filters the report without sending SMTP requests.

- Deleting an upload removes its file, saved results, notifications and retries. Addresses also in another upload are retained. Cancel active uploads and wait for in-flight checks to finish first. Missing originals needed to check ownership will block deletion.
- Large legacy uploads can take a while to check. The UI sends one delete request and polls the workspace-scoped status endpoint on HTTP 202. Wait for outstanding deletions before redeployment. If the connection drops, refresh upload history before trying again.
- A file cleanup warning means the database commit succeeded but a staged original remains. Use the logged job ID and staged filename to locate it. Check that the job is absent before removing any staged file. If a process stopped before commit, check the original path and job record before restoring the file.
- Deleting addresses or domains removes current results, delivery feedback and related retry records. Original files and saved upload snapshots remain available. Deleting live records does not purge backups or historical logs.

## Reputation and retries

- Review SMTP health and provider responses after a block. Check the actual outbound IP in the [Spamhaus checker](https://check.spamhaus.org/). Follow the specific listing's remediation instructions. A removal notice alone cannot confirm mailbox delivery.
- Keep bulk traffic on hold when reputation blocks recur. Inspect outgoing activity, sender identity, reverse DNS and authorized use before resuming. Do not reset a cooldown to force a check.
- Track pending, due, cooling, finished and exhausted counts separately from upload completion. A healthy lane gets at most two claims per workspace per active 10-second cycle. During rate-limit recovery the provider gets one claim globally per 30 seconds. A pause blocks new claims. An idle cycle can take 30 seconds. Leases expire after 15 minutes.
- Compare progress over 15-minute windows. If the due count stays high with no completions, inspect provider pauses, scheduler errors, database readiness and outstanding leases. Preserve unresolved records. Do not mark them verified to clear the queue.

## Shared host capacity

On 26 December 2026 the host had 6.2 GiB free on a 28 GiB root disk, about 504 MiB of available RAM out of 1,911 MiB and 322 MiB of swap in use. Docker estimated 1.7 GB of reclaimable build cache. Estimates can change and overlap.

1. Review `df -h /`, `docker system df -v`, `journalctl --disk-usage` and log rotation weekly and before builds. Investigate at 80% disk use. Prioritize unused build cache older than seven days after checking other projects' builds and rollback needs.
2. Keep database backups, upload originals, persistent volumes, active images and rollback images. Verify backup retention before retiring old archives. Avoid host-wide pruning on this shared machine.
3. Sample `free -m`, `vmstat 5 12` and `docker stats --no-stream` during peak uploads. Investigate sustained swap I/O, OOM events or less than 300 MiB available for 15 minutes. Consider a 4 GiB instance or a dedicated worker host if pressure persists. Review cost before resizing.
