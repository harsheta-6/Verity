# Ledger reports

Phase 8 renders saved claim reviews into HTML reports and per-claim evidence
pages. Rendering makes no model calls and executes no analytics SQL. It reads
the private state database and preserves the saved results, including warnings,
failed extraction and unresolved claims.

## Open the acceptance report

From the repository root, with the local PostgreSQL database running:

```powershell
.\.venv\Scripts\python.exe -m app serve-reports --port 8000
```

Open the `path` in [phase8-validation.json](phase8-validation.json) under
`http://127.0.0.1:8000`. The acceptance example has two supported claims, one
contradicted June revenue amount and one unverifiable causal explanation.
The server is already running on port 8000 at this review checkpoint; start it
again if that process has stopped. Press Ctrl+C in a foreground viewer to stop it.

To generate a fresh fixture report and verify its links:

```powershell
.\.venv\Scripts\python.exe -m bench.check_phase8
```

The acceptance command starts a temporary viewer, checks every report/evidence
link and fragment, and stops that temporary viewer. Its saved report remains in
PostgreSQL and can be opened through `serve-reports`.

## Create a report from a run

```powershell
.\.venv\Scripts\python.exe -m app analyze --fixture-case tiered_ledger_demo --verify
.\.venv\Scripts\python.exe -m app create-report REPLACE_WITH_RUN_UUID
.\.venv\Scripts\python.exe -m app show-report REPLACE_WITH_REPORT_UUID
```

`create-report` prints the stable path, report ID, source run ID, creation time,
provider mode, verdict counts, snapshot hash and evidence paths. Creating it again
for the same run returns the same report. `show-report` reloads this metadata
without requiring a model key or analytics connection.

Reports require a completed analysis with a saved claim review and one final
verdict for every claim. An unreviewed draft cannot become a report. A saved
extraction failure can become a report, with its fallback narrative visibly
unverifiable. A report may also preserve an unsuccessful retry attempt; create
a separate report from the corrected final run to show the improvement.

## Verdict presentation

Each finding copies the saved claim verbatim and links to its evidence page:

| Verdict | Presentation |
| --- | --- |
| Supported | Normal text, a green badge and the verifier's recorded scope/reason. |
| Contradicted | Struck-through claim, a red badge, the verifier finding and its cited saved values. |
| Unverifiable | An amber badge and a visible “Cannot verify” explanation. |

The header counts all three statuses. Text labels accompany color. Reports do
not rewrite the raw analyst narrative or generate new factual paragraphs.
For a numeric contradiction, the correction section shows the finding and
recorded cell values: the fixture's claimed 1,900,000 cents is shown beside the
saved `revenue_cents = 1800000`. These are source observations; if the queries
disagree, their results remain visible rather than being replaced by a guessed
corrected sentence. Semantic contradictions retain their recorded verifier
explanation without inventing replacement facts.

The page labels scripted fixtures and mechanical-only verification. A supported
mechanical verdict retains its semantic-verification limitation. Confidence is
the recorded verifier output, not a measured probability of correctness. Live
model validation remains deferred by user choice.

## Evidence pages

Stable paths are relative to the viewer's origin:

```text
/reports/{report_id}
/reports/{report_id}/claims/{claim_id}
```

Each claim page includes its final verdict, Tier 1 query findings and comparison,
available Tier 2 findings and Tier 3 judge notes/model identity, submitted and
executed SQL, stored result rows, runtime and row counts. Its citations jump to
the referenced query or highlighted cell. Independent re-derivation and relevant
statistical queries are included. Failed, empty and truncated results are
labeled explicitly. A claim without direct verdict citations still shows its
saved query context; this context is not presented as supporting evidence.

Visible table row/column positions start at one. The expandable original text
bindings retain zero-based indices, operation and unit. Exact decimal strings,
NULL and booleans remain distinguishable. Nothing refreshes the source data
when an evidence link is opened.

## Storage and local viewer

`verity.reports` stores a versioned report record with a complete analysis/review
snapshot and a canonical SHA-256 digest. Creation validates narrative coverage,
review identity, provider mode, query ownership, citations and result bounds.
A unique run constraint makes concurrent creation idempotent. Later reads use
the report snapshot, not the current analysis; invalid or altered records fail
closed. There is no report edit/delete command. This is application-level
immutability and integrity detection, not protection from a database owner who
can rewrite both the record and its hash. The analytics role has no access.

The path and evidence identities survive process restarts while the state
database is retained. The origin/port comes from the viewer or future deployment;
the current URL is local, not a public sharing service. Resetting/deleting the
database loses saved reports.

The viewer binds only to `127.0.0.1`, serves GET/HEAD on the two report routes,
rejects write methods, and never serves filesystem paths. It escapes all ledger
text, uses a restrictive content security policy with a hashed stylesheet, loads
no scripts or remote resources, disables framing and caching, and sanitizes
storage errors. It assumes a trusted local operator. Remote authentication,
the broader application API/UI, deployment and public sharing belong to later
phases; do not expose this development viewer as a public server.

## Validation

```powershell
.\.venv\Scripts\python.exe -m pytest tests/test_reports.py tests/test_reports_postgres.py --postgres -q
.\.venv\Scripts\python.exe -m bench.check_phase8
```

The fixture acceptance uses real PostgreSQL with scripted analyst, extraction,
re-derivation and judge outputs. It checks five HTTP pages and all 19 links,
including fragment targets, reload stability, HEAD metadata and rejected writes.
Unit/integration checks also cover all verdict styles, HTML injection, invalid
snapshots, concurrent creation, hash tampering, foreign/missing claims, failed
extraction, statistical/judge evidence, private-table ACLs and CLI reload.
These checks establish report behavior, not live model accuracy. Automated
browser visual review was unavailable at this checkpoint because the browser
tool failed before opening the page; inspect the local viewer during review.
