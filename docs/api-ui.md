# Local API and browser workspace

The local operator workspace connects the analysis, verification, retry, action
and report services. The protected runtime and reusable demo are described in
[the runtime guide](runtime.md).

FastAPI connects the analysis, verification, retry, action and report services. The frontend uses packaged HTML, CSS and
JavaScript; no Node build or frontend server is needed to run it.

## Run locally

From the repository root, update the Python environment and start the existing
local database if it is stopped:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m bench.local_postgres start
.\.venv\Scripts\python.exe -m app serve --port 8001
```

Open [the workspace](http://127.0.0.1:8001). The server binds to `127.0.0.1` only.
It requires the state-writer and analytics database URLs in the existing local
`.env`. Preserve that file and do not paste credentials into the browser.
Press Ctrl+C in a foreground server to stop it. The `serve-reports`
command remains available separately on port 8000; this workspace also serves
the same saved report paths on its own origin.

## Review the worked example

1. Keep **Scripted demo** selected and run the analysis. The question and synthetic
   dataset are fixed in this mode. The providers return scripted responses;
   SQL, verification, retries and persistence use actual PostgreSQL.
2. Watch the verification trail. After completion, select **Attempt 1** in Analysis.
   It retains a supported May amount, a contradicted June amount of 1,900,000 cents
   and an unverifiable pricing explanation. Open the wrong claim's evidence to
   inspect the saved 1,800,000-cent result and independent query.
3. Select **Attempt 2**. The numeric error is corrected, the unsupported causal
   statement is removed, and both remaining claims are supported. The first
   attempt and the exact retry feedback remain saved.
4. Open **Actions**. The original alert is blocked; a new corrected alert is ready
   and links to the blocked proposal. Only supported evidence enters its body.
5. Draft the high-risk finance review. It runs the adversarial fixture check and
   waits for approval. Approve or reject it with an operator label and reason.
   Approval makes it ready; **Simulate delivery** is a separate explicit operation.
   Rejection is terminal. All effects remain local outbox records.
6. Open **Report** for either selected attempt, then follow its stable evidence
   links. The original report preserves all three verdict styles; the corrected
   report contains the supported final findings.
7. Open **Benchmark**. Model-free catches and fixture-assisted catches are labeled
   separately, with clean controls, unchanged-result controls and tier contributions.

The UI follows the newest attempt until an attempt is selected explicitly. A
refresh or `/?run=JOB_UUID` reopens a saved analysis, its progress and all proposals.
Recent analyses include test/demo jobs; failed and cancelled fixture jobs remain
visible as history. Opening one does not restart it.

## API routes

| Method | Path | Result |
| --- | --- | --- |
| GET | `/api/config` | Dataset descriptions, live capability, fixture question and local request token. |
| POST | `/api/runs` | Queue an analysis; return a durable job ID with HTTP 202. |
| GET | `/api/runs` | Up to 100 recent job summaries. |
| GET | `/api/runs/{job_id}` | Job, retry session, attempts, actions and report paths. |
| GET | `/api/runs/{job_id}/events` | Server-sent progress events, including replay/resume. |
| GET | `/api/analyses/{run_id}` | A saved underlying analysis attempt. |
| GET | `/api/analyses/{run_id}/claims/{claim_id}` | Claim, final verdict, review traces and query evidence. |
| POST | `/api/analyses/{run_id}/actions` | Draft and gate an action using the action contract. |
| GET | `/api/actions/{action_id}` | Current outbox state, gate, adversarial result and audit events. |
| POST | `/api/actions/{action_id}/approve` | Explicit versioned approval. |
| POST | `/api/actions/{action_id}/reject` | Explicit versioned rejection. |
| POST | `/api/actions/{action_id}/simulate` | Record simulated delivery; never dispatch externally. |
| POST | `/api/analyses/{run_id}/reports` | Create or return the run's immutable report snapshot. |
| GET | `/api/reports/{report_id}` | Saved report JSON. |
| GET | `/reports/{report_id}` | Rendered HTML report. |
| GET | `/reports/{report_id}/claims/{claim_id}` | Rendered claim evidence page. |
| GET | `/api/benchmarks` | Bundled measured benchmark summary and source hash. |

The API job ID also identifies its retry session. Each attempt has a different
underlying `run_id`; actions, claims and reports use that attempt's ID. A job
status of `completed` means its workflow finished. Check the session status and
claim verdicts to distinguish success from exhausted verification.

The default start body is `{}`. Optional fields are `mode`, `dataset`, `question`,
`max_retries` (0–2) and `draft_alert`. Fixture requests reject a custom question or
another dataset. Live mode requires a nonblank question and configured provider
key plus a judge model distinct from the analyst. Live mode remains disabled in
the UI while that configuration is absent. Live model accuracy has not been measured; workspace checks use scripted provider
responses.

Action decisions require `expected_version`, `actor` and `reason`. The backend
recomputes gates and enforces the state machine; the browser cannot override risk,
verdicts, approval requirements or claim ownership. Stale decisions return 409.
Failed input validation returns generic 422 errors without echoing input. Missing
resources return 404, capacity returns 429, and unavailable storage returns 503.

## Background jobs and status events

Events record actual pipeline boundaries: analyst SQL returned, sandbox query
finished, claims extracted, verdicts saved, report ready and action gate result.
They carry ordered IDs and a timestamp, not an artificial progress percentage.
SQL/results stay in the evidence ledger rather than progress messages.

The SSE endpoint emits `progress` events with JSON data and a final `end` event.
It accepts `Last-Event-ID` or `?after=N`; the browser reconnects and resumes from
the saved sequence. A late subscriber can replay the complete trail. Disconnecting
the browser does not cancel the analysis. There are at most two active jobs per
server and at most 1,000 events per job.

Jobs and events persist in private `verity.api_jobs` and `verity.api_events`
tables. Graceful shutdown cancels background work and preserves settled evidence
through the existing retry workflow. Startup marks interrupted jobs failed and
closes their still-running retry sessions; it does not silently rerun them. A
database advisory lock allows one API worker for the state database, preventing
another worker from treating active jobs as abandoned. This is a local single-worker
runner, not a distributed job queue.

## Local operator boundary

The app is for a trusted local operator. Every mutation requires the fresh
`X-Verity-Token` returned by `/api/config`, JSON content and, when supplied, a
matching Origin. Host validation rejects unrelated hostnames; no cross-origin
access is enabled. Request bodies are limited to 16 KiB, including actual streamed
bytes. Ledger strings enter the frontend through text nodes rather than HTML.
Pages use a restrictive content security policy, no remote assets and no caching.

The request token prevents accidental or cross-origin browser mutations; it is
not user authentication. An operator label is an audit label, not a verified
identity. Do not expose this local server publicly. Remote identity/access control,
production hosting and the remaining deployment work belong to future work.
All action adapters are still simulations: no alerts, tickets, financial changes
or scheduled SQL executions are sent to external services.

## Benchmark snapshot

`bench/benchmark-summary.json` contains selected fields from the measured
`bench/benchmark-summary.json`, including its source SHA-256. It ships with
the Python package so the API does not depend on a repository-relative docs path.
The UI reports 79.41% model-free fault catches and 6.67% alerts on all correct
outcomes, including unchanged-result controls. The 100% figure uses known-correct
SQL fixtures and does not establish live re-derivation accuracy. Clean-control
alerts, statistical flags and scripted semantic outcomes remain distinct.

After regenerating the full benchmark, refresh the bundled display snapshot:

```powershell
.\.venv\Scripts\python.exe -m bench.benchmark_view
```

## Browser acceptance

Install the optional browser-test dependency, then use an existing Microsoft Edge:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev,ui]"
.\.venv\Scripts\python.exe -m bench.check_workspace
```

Stop the workspace API first: acceptance starts its own temporary server and
requires the same single-worker database lock. It uses headless Edge, real
PostgreSQL and scripted providers, then stops the temporary server. Alternatives
are `--channel chrome` for an installed Chrome or `--channel chromium` after
installing Playwright's Chromium separately.

The workspace checks exercise the saved job and reports,
24 progress events, all five views, real browser approval/simulation/rejection
interactions, report evidence navigation, zero JavaScript errors and a 390px
mobile layout without horizontal overflow. Fixture approvals are automated test
decisions, not claims that a human approved those proposals. Screenshots are
local, ignored artifacts under `.local/workspace`. The fixture job remains
available through the workspace after the temporary server stops.

API/unit integration checks run with:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_api.py tests/test_api_postgres.py --postgres -q
```

Implementation references: [FastAPI responses](https://fastapi.tiangolo.com/advanced/custom-response/)
and [Starlette request body limits](https://www.starlette.io/middleware/).
