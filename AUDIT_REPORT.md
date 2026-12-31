# Email Verifier implementation and verification report

**31 December 2026 · development · base `cc63d4c`**

The changes are ready for review and staging. Production approval is still outstanding. All edits are local and uncommitted. No changes were pushed, merged or deployed. There were no tracked edits at the initial status check. Production credentials, environment files, customer uploads, the base Compose and Nginx configurations, historical migrations and Git metadata were outside the change set.

## How to read the checklist

The checklist groups the audit findings by behavior and includes problems found during implementation. Each line identifies the fix or explains why the original item stays. The validation section distinguishes a test result from a deployment assumption. The final appendix lists changed files and the exact paths of generated files removed.

## A · Correctness, billing and security

| Priority | Finding | Disposition and evidence |
|---|---|---|
| HIGH | Whitespace-only single checks could spend credits before returning 400 | Fixed both API dependency paths before charging. Six parameterized HTTP cases check status and absence of a charge. Developer API usage logging remains separate from billing. |
| HIGH | File persistence, plan locking and job creation had separate failure points | Both APIs now stage a unique source before locking the plan. The job, debit and audit event commit together. A rejected debit or failed flush removes only this new file. A lost commit acknowledgment preserves the source for investigation. Real MySQL concurrency with one credit produced one accepted job, debit and source. |
| HIGH | Manual suppressions could be skipped when there was no recent feedback | Bulk enrichment now tests both recent events and exact address or domain suppression. Tests cover empty history, a different tenant, overlapping blocks, deleted addresses, safe lists and current exclusions. Original snapshots retain their historical verdicts. |
| HIGH | In-flight DNS work could repopulate invalidated entries | A lookup can update or remove only its own pending future. Waiting callers still receive their answer. The regression test invalidates a shared lookup before completion. Resolver IPs and positive, bounded timeouts now come from validated settings. |
| HIGH | Unsafe spreadsheet content and mismatched CSV download names | Shared escaping covers spreadsheet formula prefixes including leading spaces and full-width operators. Bulk source headers and fields, domain, comparison, workspace and developer exports use it. Numeric cells stay numeric. CSV names use a safe fallback and encoded Unicode where needed. Tests cover re-uploads, business fields, sparse rows, IDNs, multiline data, filters and missing originals. |
| HIGH | Raw exceptions and request data could leak in API responses and client logs | Bulk responses and saved failure messages use safe text. The browser no longer stores Axios request objects or response bodies on enriched errors. Auth validation errors redact rejected input, including a whole parent object. A failing password-reset regression was reproduced before the fix. Operational logs remain available. |
| HIGH | Expansion and concurrent spreadsheet parsing could exhaust memory | Added dimension, cell, expanded archive and entry limits, guarded XML parsing, safe parser errors and two concurrent admission slots. Tests cover sparse oversized XLSX coordinates, compressed expansion, bad CSV, oversize input, saturation, recovery and a 100,000-row CSV. See the limits in the README. |
| MEDIUM | Inconsistent status priorities and incomplete cross-origin download metadata | API rules and embedded defaults now put processing and errors first, consistent with the SQL and UI classifiers. The CORS allowlist exposes original availability, result and job totals, filenames and retry timing. Existing allowed origins are unchanged. |
| MEDIUM | A usable snapshot with an unset historical total fell back to live results | The quality report accepts a nonempty checkpoint set in that case and derives its original count. The MySQL regression suite exercises historical and current scopes. |
| MEDIUM | Job reads and exports logged quota rejections but missed eligible outcomes | The quota dependency logs the final status after the read session. Existing quotas, revocation, last-use semantics and the verification/upload chart remain separate. Tests check 404, 429 and 401 paths. |
| MEDIUM | Sensitive operational endpoints and writable host mounts in deployment defaults | Added an optional restricted overlay. The original deployment files are preserved. See deployment checks and limitations below. |
| CRITICAL / HIGH / MEDIUM | Dependency advisories and incomplete dependency declarations | Upgraded, locked and rescanned the runtime and development environments. See the package evidence below. |

## B · Cleanup and compatibility

| Priority | Location and previous behavior | Resolution |
|---|---|---|
| SAFE TO REMOVE | `backend/schemas/schemas.py` shadowed definitions of `FlaggedOverview` and `DomainSummary` | Removed the unreachable earlier definitions and shared the range, progress and trust validators. The public schemas and route registrations remain. |
| SAFE TO REMOVE | Unused imports, constants, local values and a processing write helper | Removed unused date and HTTP imports, the unused local-part pattern, unused SMTP command text, redundant verification state, the unreferenced synchronous processing helper and its session import. The asynchronous processing helper remains tested. |
| SAFE TO REMOVE | Repeated upload, error, verification and report logic | Shared source parsing, admission, billing, result serialization helpers and job status formatting. Consolidated failed-job handling and retry backoff. Kept the tested DataFrame adapters, historical member lookup, dashboard import surface and S3 recovery. |
| SAFE TO REMOVE | Unreferenced styles and repeated event listeners | Removed unused typography, wrapper, badge, progress, trend and retired domain grid rules and seven unused CSS property names. Shared Escape handling and portaled menu listeners. Retained runtime-selected theme variables. JSX checks, CSS compilation and browser comparisons passed. |
| SAFE TO REMOVE | Local build and cache artifacts | Removed 141 bytecode files with matching tracked sources, six verified pytest cache entries and 40 ignored build files byte-identical to a clean build of the base revision. No tracked file was deleted. Added ignore rules for QA scratch directories. |
| LOW | Stale operator guidance and build prerequisites | Corrected migration head, SMTP retry default, polling and cancellation notes, development installation and test commands. Clarified the historical account seed. The frontend image now builds with Node 22 and `npm ci` without legacy peer resolution. |
| RETAINED | Apparently unreferenced entry points and public files | Preserved CLI scripts including `backend/scripts/benchmark.py`, package markers, registered routes and hooks, test-discovered helpers, public widgets and guides, migration history and seed tooling. No duplicate API route or safely removable application module was confirmed. |
| RETAINED | Roles, destructive permissions and historical schema | Existing workspace authorization and billing contracts remain. Legacy counters are preserved in storage. No schema, data backfill, role or ownership migration was introduced. |

## C · Performance and data access

| Priority | Finding | Resolution |
|---|---|---|
| HIGH | Large CSVs were materialized as DataFrames, then reread by the worker | Stream the decoder and CSV records, retain insertion-ordered canonical keys and duplicate counts, and pass these directly to new jobs. Restart and retry parse the durable source. Empty checkpoints avoid an unnecessary set conversion and list copy. |
| MEDIUM | Repeated reads and allocations in exports | Stream checkpoint results in batches of 1,000. Legacy reconstruction retains missing keys instead of a list of all sheet rows. Re-uploaded score/status pairs are checked in one pass. Shared query exports fetch 500 rows at a time and spill to disk above 1 MiB. The original-sheet route still holds source bytes and an address index. |
| MEDIUM | Report membership depended on slow file reads after re-verification | Prefer complete indexed links, then complete archived membership with the existing verification-time rule. Retain file fallback for legacy records. Release the database session before slow source reads and download streaming. |
| MEDIUM | Per-row exclusion queries dominated list quality | Replaced correlated checks with tenant-scoped sets of suppressed targets and feedback IDs. Compared results against the original implementation on the same 100,000 rows and checked cross-tenant isolation. |
| MEDIUM | CRM lookups scaled with contacts | Resolve multi-contact pages with a shared verdict and hold query plus a suppression lookup for missing contacts. Fresh checks revalidate eligibility before billing. Contacts share canonical results, and writes remain individually rate paced. Mock tests cover provider payloads and the bounded read count. |
| MEDIUM | Legacy domain totals rose on rechecks | Stopped incrementing a deprecated field on result writes. Reports use live email aggregates. MX writes remain transactional and keep prior MX data on cache hits. |
| MEDIUM | Repeated frontend status calls, nested membership scans, retained notification IDs | Poll active and retry jobs in pages of 40 with overlap and abort guards. Use maps and sets for history and page selection. Bound recent notification IDs to 200. The initial bulk prefetch now requests 50 rows, matching the page. |
| MEDIUM | Anonymous pages loaded the signed-in shell | Deferred the shell and authenticated API code, retaining warmup for a returning session. The development error fallback renders the error type without raw exception details. |

## D · Lifecycle, isolation and maintainability

| Priority | Finding | Resolution |
|---|---|---|
| HIGH | Worker, watchdog, cancellation and restart races | Single-flight coordination is scoped by workspace and job. Start, cancellation and finalization recheck locked state. The watchdog uses conditional writes, checks the affected count and honors pending cancellation. Checkpoint, counters and completion share one transaction. A changed source count fails recovery. |
| HIGH | A retry could write after losing its lease or commit a verdict separately from queue completion | Conditional queue updates recheck the lease. Finalization locks and revalidates the current result and pending row, then commits both together. Tests exercise stale leases, supersession, pauses, timeout recovery and overlapping checks. |
| HIGH | Interrupted deletion or restore could leave SQL and the source inconsistent | Workspace operations serialize restoration and deletion. An original stays readable until SQL commit. Only an unchanged regular file is unlinked afterward. A cleanup failure is reported. An interrupted staged write is awaited and discarded before billing. A crash between commit and unlink can still leave an orphan for operator review. |
| MEDIUM | Shared responsibilities and circular imports | Moved the synchronous engine, checkpoint transaction, CSV service, upload operations, polling and menu hooks to dedicated modules. Removed report-to-bulk and verification-to-worker dependencies. Kept compatibility imports that tests or existing callers use. |
| MEDIUM | Background loops, threads and pools could outlive shutdown | Bulk and retry checks share one bounded event loop per worker. Register loops before the first database query. Stop scheduling, drain ongoing checks, startup recovery and deletion work, then close executors and database pools. Startup cleanup also runs after partial initialization. The process model remains single-worker. |
| MEDIUM | Public docs, broad port exposure and immutable caching for stable asset names | The opt-in overlay removes the backend port, limits frontend publication to loopback, drops backend capabilities, uses a numeric unprivileged user and a read-only image, and disables docs and debug switches. The separate Nginx configuration revalidates stable files and reserves immutable caching for hashed assets. |

## E · Measurement and final verification

### Benchmarks

Times are local measurements with synthetic inputs. The paired tests isolate code changes more closely than whole-environment runs. Traced allocations exclude the already-built input, native library memory and unrelated process RSS.

| Measurement | Before | After | Interpretation |
|---|---:|---:|---|
| 10,000 CSV records | 35.00 ms / 3,864,103 B | 23.43 ms / 899,278 B | Same-environment median of three timed runs and a separate traced run |
| 50,000 CSV records | 214.73 ms / 20,868,278 B | 95.33 ms / 5,610,471 B | Same ordered results and duplicate counts |
| 100,000 CSV records | 407.34 ms / 41,760,624 B | 161.39 ms / 11,202,892 B | 60.4% less time and 73.2% lower traced peak for one pass |
| Quality report on 100,000 rows | 1.1227 s | 0.5673 s | 49.5% less time. Alternated old and new code against one database, excluded each first run and compared the next three medians. All returned fields matched. |
| 41 active uploads, one Chromium polling cycle | 41 calls | 2 calls | 41 distinct IDs in both responses. Initial list cap fell from 500 to 50. |
| Initial JS file | 328.47 kB / 106.52 kB gzip | 235.79 kB / 78.07 kB gzip | 26.7% less compressed JS at entry. Signed-in users also load the shell and API code. |
| Production stylesheet | 59.49 kB / 11.75 kB gzip | 58.19 kB / 11.47 kB gzip | Matched browser screenshots for eight cases |

`python -m scripts.upload_benchmark` compares the preserved DataFrame adapter against the new admission path using the same decoder and installed dependencies. It asserts identical ordered keys, collects garbage between samples and measures memory separately. The initial audit of the original checkout recorded 52 ms and 231 ms for 10,000 and 50,000 records with peaks of 4,212,511 and 21,532,169 bytes. The new worker also avoids a second parse on initial acceptance. These are parsing measurements, not end-to-end SMTP timings.

`python -m scripts.load_benchmark` ran against memory-backed MySQL 8.4 on loopback. It validated and inserted 100,000 addresses, checked dashboard and provider totals, confirmed 20,000 limited results, a quality score of 80 and exactly 80,000 safe CSV data rows. Each column is a single run.

| Seconds | Original | Interim run | Final run |
|---|---:|---:|---:|
| Validation and seed | 102.599 | 114.683 | 46.994 |
| Dashboard | 0.141 | 0.186 | 0.083 |
| List quality | 2.645 | 2.554 | 0.805 |
| Provider benchmark | 1.300 | 1.257 | 0.800 |
| Safe CSV | 1.142 | 1.210 | 1.010 |

The database was recreated between sessions. Machine load and cache warmth varied, and the intermediate run was slower in three categories. Do not use the single-run differences to promise throughput. The isolated quality comparison above is the stronger evidence for that query.

### Regression and build record

| Check | Result |
|---|---|
| Original checkout | 342 backend tests passed and 4 database tests skipped in the non-MySQL baseline. 11 frontend tests passed. |
| Incremental checks | Targeted runs covered billing, uploads, exports, DNS, reports, isolation, retries, deletion and shutdown. A missing compatibility import, a historical zero-total case and an incomplete retry test fixture were corrected and retested. The new auth test failed on echoed input before the redaction fix. |
| Final backend | **372 passed, 0 failed, 0 skipped** in 26.34 s with Python 3.12.13, `TEST_TENANTS=1`, synthetic organizations and MySQL 8.4. The dedicated audit regression file passed 26 cases. Live SMTP was paused. |
| Frontend | **13 passed, 0 failed, 0 skipped** using Node's test runner. Production Vite build succeeded. Tests include SSR, references, generated styles, workspace cache transitions and failed or aborted poll pages. |
| Database | All 26 historical revisions applied from empty schemas through `14a082e738c5`. Clean databases and the container entrypoint reached head. No historical revision was edited. No customer data or rollback rehearsal was used. |
| Contract | Compared OpenAPI method/path pairs from the original checkout and final application. All 79 matched, comprising 77 API operations plus health and readiness. 73 paths and 79 unique operation IDs. This is a routing comparison, not a guarantee for every downstream client. |
| Visual | Playwright Chromium compared original and final production builds for login, signup, bulk and verify at 1440 × 950 and 390 × 844. Eight full-page PNG pairs were byte-identical. API responses were local fixtures. A separate populated bulk fixture verified request counts. |
| Static checks | Ruff F and E9 passed on active backend code and tests. Parsed Python sources including migrations. No repeated top-level definition or exact duplicate multi-statement function body of at least seven lines was found in the application scan. Babel checked 89 frontend modules for parse errors and unused top-level bindings. The repository has no separate frontend lint command. Git whitespace check passed. |
| Containers | Both source-only Docker images built. Dependencies passed `pip check` in the Linux image and `uv pip check` in the Windows QA environment. Compose structure and Nginx syntax passed. A private Docker network exercised an empty database, read-only non-root API, temporary upload directory and Nginx. Verified health, readiness, 401 for unsigned job access, 404 for disabled docs, immutable hashed JS, revalidated widget, SPA fallback and clean shutdown. |
| Dependency security | Clean-cache `pip-audit` of all 64 packages in the new environment and `npm audit` on the final lock returned **zero known findings**. No ignore lists or severity exclusions were used. An earlier scanner process encountered an inaccessible cache and was replaced with a fresh-cache run. |

### Package changes and scan evidence

The original Python environment reported 57 matches across nine packages, including repeated IDs. The table lists the 31 distinct scanner identifiers. The existing developer virtual environment was preserved. Use a new environment installed from `backend/requirements-dev.txt` for development and `backend/requirements.txt` for runtime. The previous environment still contains the older versions.

| Python package | Before | New environment | Baseline IDs |
|---|---|---|---|
| aiomysql | 0.2.0 | 0.3.2 | PYSEC-2026-1110 |
| cryptography | 42.0.7 | 50.0.2 | GHSA-537c-gmf6-5ccf, GHSA-h4gh-qq45-vh27, PYSEC-2026-1284, PYSEC-2026-2141, PYSEC-2026-35, PYSEC-2026-3553, PYSEC-2026-3554 |
| dnspython | 2.6.1 | 2.9.2 | CVE-2026-114605, CVE-2026-128089 |
| orjson | 3.13.0 | Absent | PYSEC-2026-4403, PYSEC-2026-4404, PYSEC-2026-4405, PYSEC-2026-4406 |
| pymysql | 1.1.0 | 1.2.4 | PYSEC-2026-502 |
| pytest | 8.2.0 | 9.2.0 | PYSEC-2026-1845 |
| python-dotenv | 1.0.1 | 1.2.5 | PYSEC-2026-2270 |
| python-multipart | 0.0.9 | 0.0.37 | PYSEC-2026-1851, PYSEC-2026-1852, PYSEC-2026-3036, PYSEC-2026-3037, PYSEC-2026-3038, PYSEC-2026-3039, PYSEC-2026-3040 |
| starlette | 0.37.2 | 1.11.2 | PYSEC-2026-161, PYSEC-2026-1941, PYSEC-2026-1943, PYSEC-2026-2280, PYSEC-2026-2281, PYSEC-2026-248, PYSEC-2026-249 |

FastAPI moved from 0.111.0 to 0.170.8 and SQLAlchemy from 2.0.30 to 2.0.59. The direct requirements are separated from pinned transitive packages. Test tools are excluded from runtime. The XML parser dependency is explicit. The older optional JSON acceleration package is absent from the new dependency graph. No direct application dependency was discarded solely because a static import was absent.

The initial frontend scan reported 26 affected package entries, including 1 critical, 11 high and 14 moderate. A later recheck of the archived original lock with the same Git blob ID returned **13** entries, including 1 critical, 7 high and 5 moderate. The reason for the differing counts was not established. The reproducible recheck is listed below. The final lock returned zero in both final scans.

| npm package | Severity | Original root version | Final root version |
|---|---|---:|---:|
| axios | HIGH | 1.18.1 | 1.23.0 |
| baseline-browser-mapping | MODERATE | 2.10.40 | 2.11.46 |
| browserslist | HIGH | 4.28.4 | 4.30.0 |
| esbuild | MODERATE | 0.21.5 | 0.28.2 |
| follow-redirects | HIGH | 1.16.0 | 1.16.3 |
| nanoid | HIGH | 3.3.15 | 3.3.20 |
| postcss | HIGH | 8.5.16 | 8.5.35 |
| postcss-selector-parser | MODERATE | 6.1.4 | 6.1.6 |
| react-router | HIGH | 6.30.4 | 7.18.8 |
| react-router-dom | MODERATE | 6.30.4 | 7.18.8 |
| semver | MODERATE | 6.3.1 | 6.3.2 |
| source-map-js | HIGH | 1.2.1 | 1.3.0 |
| vite | CRITICAL | 5.4.21 | 7.3.8 |

The React plugin moved to the Vite 7 compatible 5.x line. React Router 7 uses the current StaticRouter export in SSR tests. Babel parser and traversal tools are explicit development dependencies. The new runtime and build matrix was tested with Python 3.12 and Node 22 in the images. Older Node versions are outside the validated setup.

## Release assessment and residual risks

**Ready for staging review. Production readiness is unverified.** The release decision should account for the following limits.

- The base production configuration remains unchanged. Exposure and filesystem restrictions apply only when the optional overlay is selected. Validate the real TLS proxy, specific CORS origins, environment settings, upload directory ownership, disk capacity, database permissions and backup recovery before deployment.
- The worker design assumes one application process. Protect that constraint unless coordination is redesigned for multiple processes. A process can still fail between file and SQL operations. If commit acknowledgment is lost or cleanup is pending, reconcile the job identifier and its source against the database before manual cleanup. Existing uploads were never inspected or deleted for QA.
- CSV processing still retains the uploaded bytes and unique keys. Excel loading still uses a DataFrame after structural checks. Archive expansion, column, row and concurrency limits may reject some previously accepted workbooks or return a retryable 503. Test representative customer sheets in staging.
- External mail providers, public DNS behavior, real SES/SQS, CRM writes, S3, webhooks and production account recovery were not exercised against live services. Provider behavior was covered with fixtures where available. No external contacts were messaged.
- No long-duration soak, full cross-browser matrix, production-volume migration rehearsal or exhaustive security assessment was performed. Package scans cover the dependency graphs tested, not operating-system CVEs or future advisories.
- The pre-existing inaccessible `backend/.qa-temp-…` folder was deliberately retained. Its contents were unverified. No dependency directory, historical uploaded file, environment file, secret or production configuration was selected for cleanup.

## File inventory

### Modified tracked files (61)

~~~text
.github/workflows/verification-quality.yml
.gitignore
README.md
backend/.dockerignore
backend/accounts.py
backend/api/external/v1/dependencies.py
backend/api/external/v1/endpoints/bulk.py
backend/api/external/v1/endpoints/verify.py
backend/api/v1/endpoints/bulk.py
backend/api/v1/endpoints/config.py
backend/api/v1/endpoints/dashboard.py
backend/api/v1/endpoints/email_reports.py
backend/api/v1/endpoints/insights.py
backend/api/v1/endpoints/verify.py
backend/main.py
backend/models/database.py
backend/models/tenant.py
backend/requirements.txt
backend/schemas/schemas.py
backend/scripts/load_benchmark.py
backend/services/bulk_dns.py
backend/services/contact_import.py
backend/services/crm_sync.py
backend/services/deletion.py
backend/services/domain_report.py
backend/services/domain_service.py
backend/services/email_service.py
backend/services/job_activity.py
backend/services/list_quality.py
backend/tasks/bulk_processor.py
backend/tasks/job_watchdog.py
backend/tasks/retry_scheduler.py
backend/tasks/ses_feedback.py
backend/tests/test_external_quotas.py
backend/tests/test_workspace.py
backend/utils/config.py
backend/utils/executor.py
backend/utils/file_utils.py
backend/validators/dns_validator.py
backend/validators/smtp_validator.py
backend/validators/syntax_validator.py
frontend/Dockerfile
frontend/package-lock.json
frontend/package.json
frontend/src/Workspace.jsx
frontend/src/components/bulk/JobActionsMenu.jsx
frontend/src/components/bulk/JobDownloadMenu.jsx
frontend/src/components/notifications/NotificationBell.jsx
frontend/src/hooks/useNotifications.js
frontend/src/index.css
frontend/src/layouts/Layout.jsx
frontend/src/main.jsx
frontend/src/pages/BulkUploadPage.jsx
frontend/src/pages/DomainsPage.jsx
frontend/src/pages/EmailListPage.jsx
frontend/src/services/api.js
frontend/src/utils/errorReporter.js
frontend/src/utils/statusBucket.js
frontend/tests/dashboard.test.cjs
frontend/tests/domains.test.cjs
frontend/tests/plans-and-integrations.test.cjs
~~~

### New files including this report (18)

~~~text
AUDIT_REPORT.md
backend/models/sync_pool.py
backend/pytest.ini
backend/requirements-dev.in
backend/requirements-dev.txt
backend/requirements.in
backend/scripts/upload_benchmark.py
backend/services/csv_export.py
backend/services/job_checkpoint.py
backend/services/uploads.py
backend/tests/test_audit_regressions.py
compose.hardened.yml
frontend/nginx.hardened.conf
frontend/src/hooks/useEscapeToClose.js
frontend/src/hooks/useJobPolling.js
frontend/src/hooks/useMenuPosition.js
frontend/src/utils/jobPolling.js
frontend/tests/job-polling.test.cjs
~~~

### Deleted ignored artifacts (187)

No tracked file was deleted. The following paths are relative to the repository root.

<details>
<summary>Expand the verified removal manifest</summary>

~~~text
backend/.pytest_cache/.gitignore
backend/.pytest_cache/CACHEDIR.TAG
backend/.pytest_cache/README.md
backend/.pytest_cache/v/cache/lastfailed
backend/.pytest_cache/v/cache/nodeids
backend/.pytest_cache/v/cache/stepwise
backend/__pycache__/accounts.cpython-312.pyc
backend/__pycache__/main.cpython-312.pyc
backend/api/__pycache__/__init__.cpython-312.pyc
backend/api/external/__pycache__/__init__.cpython-312.pyc
backend/api/external/v1/__pycache__/__init__.cpython-312.pyc
backend/api/external/v1/__pycache__/dependencies.cpython-312.pyc
backend/api/external/v1/__pycache__/router.cpython-312.pyc
backend/api/external/v1/endpoints/__pycache__/__init__.cpython-312.pyc
backend/api/external/v1/endpoints/__pycache__/bulk.cpython-312.pyc
backend/api/external/v1/endpoints/__pycache__/verify.cpython-312.pyc
backend/api/v1/__pycache__/__init__.cpython-312.pyc
backend/api/v1/__pycache__/router.cpython-312.pyc
backend/api/v1/endpoints/__pycache__/__init__.cpython-312.pyc
backend/api/v1/endpoints/__pycache__/admin.cpython-312.pyc
backend/api/v1/endpoints/__pycache__/auth.cpython-312.pyc
backend/api/v1/endpoints/__pycache__/bulk.cpython-312.pyc
backend/api/v1/endpoints/__pycache__/config.cpython-312.pyc
backend/api/v1/endpoints/__pycache__/dashboard.cpython-312.pyc
backend/api/v1/endpoints/__pycache__/dashboard_common.cpython-312.pyc
backend/api/v1/endpoints/__pycache__/delivery.cpython-312.pyc
backend/api/v1/endpoints/__pycache__/domain_reports.cpython-312.pyc
backend/api/v1/endpoints/__pycache__/email_reports.cpython-312.pyc
backend/api/v1/endpoints/__pycache__/insights.cpython-312.pyc
backend/api/v1/endpoints/__pycache__/management.cpython-312.pyc
backend/api/v1/endpoints/__pycache__/notifications.cpython-312.pyc
backend/api/v1/endpoints/__pycache__/record_deletion.cpython-312.pyc
backend/api/v1/endpoints/__pycache__/verify.cpython-312.pyc
backend/migrations/__pycache__/__init__.cpython-312.pyc
backend/migrations/__pycache__/env.cpython-312.pyc
backend/migrations/versions/__pycache__/0001_initial.cpython-312.pyc
backend/migrations/versions/__pycache__/14a082e738c5_sessions.cpython-312.pyc
backend/migrations/versions/__pycache__/755992d1fcc0_add_columns_for_bulk_upload_redesign.cpython-312.pyc
backend/migrations/versions/__pycache__/a1e5f9c3b7d2_add_api_keys.cpython-312.pyc
backend/migrations/versions/__pycache__/a3f8c2e91b4d_add_smtp_outcome_columns.cpython-312.pyc
backend/migrations/versions/__pycache__/a6f2e8b41101_workspace_ownership.cpython-312.pyc
backend/migrations/versions/__pycache__/a9c4d7e2f5b1_add_verification_error_column.cpython-312.pyc
backend/migrations/versions/__pycache__/add_smtp_retry_queue.cpython-312.pyc
backend/migrations/versions/__pycache__/add_spf_dmarc_columns.cpython-312.pyc
backend/migrations/versions/__pycache__/add_sub_status_confidence_reason_code.cpython-312.pyc
backend/migrations/versions/__pycache__/b74ac981fe23_smtp_evidence.cpython-312.pyc
backend/migrations/versions/__pycache__/b7c3e91f4a2d_add_missing_indexes.cpython-312.pyc
backend/migrations/versions/__pycache__/c048ead7fe10_delivery_feedback.cpython-312.pyc
backend/migrations/versions/__pycache__/c2f8a4d91e3b_add_api_key_usage_logs.cpython-312.pyc
backend/migrations/versions/__pycache__/c381e4b26a70_email_filters.cpython-312.pyc
backend/migrations/versions/__pycache__/d0739350dd1a_add_columns_for_job_stages_and_email_status.cpython-312.pyc
backend/migrations/versions/__pycache__/d49bd1285fa0_domain_summary.cpython-312.pyc
backend/migrations/versions/__pycache__/d85e901fa731_job_results.cpython-312.pyc
backend/migrations/versions/__pycache__/e7b2a4c9f1d3_add_ttl_reuse_tracking_columns.cpython-312.pyc
backend/migrations/versions/__pycache__/e90c4a12bf07_domain_checks.cpython-312.pyc
backend/migrations/versions/__pycache__/ef275ae8d921_read_indexes.cpython-312.pyc
backend/migrations/versions/__pycache__/ef936abb1230_domains.cpython-312.pyc
backend/migrations/versions/__pycache__/f21a87cd31b0_email_verdict.cpython-312.pyc
backend/migrations/versions/__pycache__/f3a9c1d7e5b2_add_notifications_and_job_cancellation.cpython-312.pyc
backend/migrations/versions/__pycache__/fb0e8ed1bc40_add_force_fresh_column_to_jobs_table.cpython-312.pyc
backend/migrations/versions/__pycache__/fb271be54981_workspace_controls.cpython-312.pyc
backend/models/__pycache__/database.cpython-312.pyc
backend/models/__pycache__/identity.cpython-312.pyc
backend/models/__pycache__/models.cpython-312.pyc
backend/models/__pycache__/operations.cpython-312.pyc
backend/models/__pycache__/tenant.cpython-312.pyc
backend/schemas/__pycache__/__init__.cpython-312.pyc
backend/schemas/__pycache__/schemas.cpython-312.pyc
backend/scripts/__pycache__/manage_api_keys.cpython-312.pyc
backend/services/__pycache__/__init__.cpython-312.pyc
backend/services/__pycache__/assessment.cpython-312.pyc
backend/services/__pycache__/benchmark.cpython-312.pyc
backend/services/__pycache__/bulk_dns.cpython-312.pyc
backend/services/__pycache__/contact_import.cpython-312.pyc
backend/services/__pycache__/controls.cpython-312.pyc
backend/services/__pycache__/crm_sync.cpython-312.pyc
backend/services/__pycache__/dashboard_cache.cpython-312.pyc
backend/services/__pycache__/deletion.cpython-312.pyc
backend/services/__pycache__/delivery_history.cpython-312.pyc
backend/services/__pycache__/domain_age.cpython-312.pyc
backend/services/__pycache__/domain_report.cpython-312.pyc
backend/services/__pycache__/domain_service.cpython-312.pyc
backend/services/__pycache__/email_service.cpython-312.pyc
backend/services/__pycache__/job_activity.cpython-312.pyc
backend/services/__pycache__/job_counts.cpython-312.pyc
backend/services/__pycache__/list_quality.cpython-312.pyc
backend/services/__pycache__/monitoring.cpython-312.pyc
backend/services/__pycache__/notification_service.cpython-312.pyc
backend/services/__pycache__/reset_mail.cpython-312.pyc
backend/services/__pycache__/retry_progress.cpython-312.pyc
backend/services/__pycache__/s3_service.cpython-312.pyc
backend/services/__pycache__/smtp_health.cpython-312.pyc
backend/tasks/__pycache__/__init__.cpython-312.pyc
backend/tasks/__pycache__/bulk_processor.cpython-312.pyc
backend/tasks/__pycache__/job_watchdog.cpython-312.pyc
backend/tasks/__pycache__/retry_scheduler.cpython-312.pyc
backend/tasks/__pycache__/ses_feedback.cpython-312.pyc
backend/tasks/__pycache__/workspace_automation.cpython-312.pyc
backend/tests/__pycache__/test_bulk_export.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_controls.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_dashboard.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_deletion.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_delivery_quality.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_disposable_admin.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_domain_age.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_domain_report.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_email_list.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_external_quotas.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_job_activity.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_job_metrics.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_manual_clear.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_outages.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_password_reset.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_phase11.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_phase11b.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_production_performance.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_release_checks.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_results.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_session_changes.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_smtp_policy.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_smtp_validator.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_status_buckets.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_throttling.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_verification_regressions.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_workspace.cpython-312-pytest-8.2.0.pyc
backend/tests/__pycache__/test_workspace_cache.cpython-312-pytest-8.2.0.pyc
backend/utils/__pycache__/__init__.cpython-312.pyc
backend/utils/__pycache__/api_key.cpython-312.pyc
backend/utils/__pycache__/config.cpython-312.pyc
backend/utils/__pycache__/email_utils.cpython-312.pyc
backend/utils/__pycache__/executor.cpython-312.pyc
backend/utils/__pycache__/file_utils.cpython-312.pyc
backend/utils/__pycache__/job_metrics.cpython-312.pyc
backend/utils/__pycache__/logging.cpython-312.pyc
backend/utils/__pycache__/rate_limiter.cpython-312.pyc
backend/utils/__pycache__/status_buckets.cpython-312.pyc
backend/utils/__pycache__/timezone.cpython-312.pyc
backend/utils/__pycache__/usage_logger.cpython-312.pyc
backend/utils/__pycache__/verification_lock.cpython-312.pyc
backend/validators/__pycache__/__init__.cpython-312.pyc
backend/validators/__pycache__/disposable_checker.cpython-312.pyc
backend/validators/__pycache__/dns_validator.cpython-312.pyc
backend/validators/__pycache__/score_calculator.cpython-312.pyc
backend/validators/__pycache__/smtp_policy.cpython-312.pyc
backend/validators/__pycache__/smtp_providers.cpython-312.pyc
backend/validators/__pycache__/smtp_validator.cpython-312.pyc
backend/validators/__pycache__/syntax_validator.cpython-312.pyc
frontend/dist/api-guide.html
frontend/dist/assets/ApiKeysPage-i8TeFxaO.js
frontend/dist/assets/arrow-up-right-BwSzw2WE.js
frontend/dist/assets/BulkUploadPage-xY55nzwL.js
frontend/dist/assets/Button-B9c_baBr.js
frontend/dist/assets/chevron-right-C1n2EWwl.js
frontend/dist/assets/circle-help-D6xkzC45.js
frontend/dist/assets/copy-BaOL0KZj.js
frontend/dist/assets/DashboardPage-Bt_ES6LM.js
frontend/dist/assets/DeliveryHistory-DsUQk3Xs.js
frontend/dist/assets/DomainAge-BYyUf-ov.js
frontend/dist/assets/DomainPagination-CAPQ4PPF.js
frontend/dist/assets/DomainsPage-Bf5-elBo.js
frontend/dist/assets/DomainSuggestion-jLDvxEkq.js
frontend/dist/assets/EmailInsights-B48NHZiC.js
frontend/dist/assets/EmailListPage-D80o36Sv.js
frontend/dist/assets/EmailResults-Cy5hYACN.js
frontend/dist/assets/file-spreadsheet-Csy3VDQ_.js
frontend/dist/assets/HelpGuide-BtaW-meD.js
frontend/dist/assets/index-C9sR9Zo0.js
frontend/dist/assets/index-nNwQ4KPX.js
frontend/dist/assets/index-oT119nL3.css
frontend/dist/assets/loader-circle-DEyLk0HB.js
frontend/dist/assets/NotFoundPage-Dgv2QCkG.js
frontend/dist/assets/refresh-cw-BRsQs5b5.js
frontend/dist/assets/search-DqoBNRUV.js
frontend/dist/assets/SettingsPage-DBoLKasU.js
frontend/dist/assets/shield-alert-nzXJaqYm.js
frontend/dist/assets/shield-x-DTysodr4.js
frontend/dist/assets/SortHeader-DwH9OB-u.js
frontend/dist/assets/ToolsPage-ByHIJFXA.js
frontend/dist/assets/UploadFilter-lJs5oLYp.js
frontend/dist/assets/useIsTabVisible-BPgbspvu.js
frontend/dist/assets/usernameFlags-Dmi-bPSm.js
frontend/dist/assets/verificationReason-GjTItrYw.js
frontend/dist/assets/VerifyEmailPage-D64cDKWw.js
frontend/dist/favicon.svg
frontend/dist/index.html
frontend/dist/sheets.gs
frontend/dist/signup-widget.js
~~~

</details>
