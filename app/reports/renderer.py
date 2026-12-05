import base64
import json
from collections import Counter
from hashlib import sha256
from html import escape
from uuid import UUID

from app.reports.models import ReportRecord

STYLE = """
:root{color-scheme:light;font:16px/1.6 system-ui,sans-serif;color:#192b3c;background:#f3f6f8}
*{box-sizing:border-box}body{margin:0}header{background:#132c40;color:white;padding:2rem}
header>div,main,footer{max-width:1060px;margin:auto}main{padding:1.5rem}footer{padding:1.5rem}
h1{font-size:1.8rem;line-height:1.25;margin:.5rem 0}h2{font-size:1.25rem}h3{font-size:1.05rem}
a{color:#18558b;text-underline-offset:3px}header a{color:#d5edff}a:focus-visible{outline:3px solid}
.meta{font-size:.9rem;overflow-wrap:anywhere}.summary{display:flex;gap:1rem;flex-wrap:wrap}
.badge{display:inline-block;font-weight:650;padding:.15rem .65rem;border-radius:.3rem}
.supported .badge,.summary .supported{color:#135439;background:#dcf3e7}
.contradicted .badge,.summary .contradicted{color:#8b2028;background:#fbe2e4}
.unverifiable .badge,.summary .unverifiable{color:#714a08;background:#fff0cd}
.claim,section.evidence{background:white;border:1px solid #cbd5de;border-radius:.4rem;
padding:1.25rem;margin:1rem 0}.claim.supported{border-left:5px solid #29835c}
.claim.contradicted{border-left:5px solid #b6424c}.claim.unverifiable{border-left:5px solid #b7801f}
.claim-text{font-size:1.1rem;white-space:pre-wrap}.caveat,.notice{padding:.7rem;background:#fff0cd}
.correction{padding:.7rem;background:#fceef0}pre{white-space:pre-wrap;overflow-wrap:anywhere;
background:#edf2f6;padding:1rem;font: .85rem/1.6 ui-monospace,monospace}
.table-scroll{overflow:auto;max-height:32rem}table{border-collapse:collapse;width:100%;font-size:.9rem}
td,th{border:1px solid #ccd5de;text-align:left;vertical-align:top;padding:.4rem;
white-space:pre-wrap;overflow-wrap:anywhere;max-width:36rem}thead{background:#edf2f6}
td.cited{background:#e4f1fd}td:target,section:target{outline:3px solid #18558b;outline-offset:1px}
li{overflow-wrap:anywhere}details{margin:.8rem 0}summary{cursor:pointer}code{overflow-wrap:anywhere}
@media(max-width:600px){header{padding:1.25rem}main{padding:.75rem}.claim{padding:1rem}}
@media print{header{background:white;color:#192b3c}details{display:block}
.table-scroll{max-height:none}}
"""
STYLE_HASH = base64.b64encode(sha256(STYLE.encode()).digest()).decode()
CSP = (
    "default-src 'none'; style-src 'sha256-" + STYLE_HASH + "'; "
    "base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)


def text(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    return escape(str(value), quote=True)


def _page(title, heading, body, report):
    analysis = report.snapshot.analysis
    mode = (
        "Scripted model fixture · live model validation deferred"
        if analysis.provider_mode == "fixture"
        else "Live model run · verdicts reflect recorded checks"
    )
    scope = (
        "Mechanical claim checks only; semantic verification was not run."
        if analysis.verification_status == "mechanical_claims_checked"
        else "Extraction failed; the saved narrative remains unverifiable."
        if analysis.verification_status == "claim_checks_failed"
        else "Tiered claim checks; open evidence to see each claim's verification scope."
    )
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        '<meta name="robots" content="noindex,nofollow">'
        f"<title>{text(title)} · Verity</title><style>{STYLE}</style></head><body>"
        f'<header><div><a href="{report.path}">Verity · evidence report</a>'
        f"<h1>{text(heading)}</h1><p>{text(analysis.run.question)}</p>"
        f'<p class="meta">Dataset: {text(analysis.run.dataset)} · {text(mode)}</p>'
        f'<p class="meta">Run: {analysis.run.id}<br>Report: {report.id}<br>'
        f"Snapshot created: {text(report.created_at.isoformat())}</p></div></header>"
        f'<main><p class="notice">{text(scope)}</p>{body}</main>'
        '<footer class="meta">This report preserves a reviewed ledger snapshot. '
        "Evidence reflects saved query results, not refreshed data. "
        "Verdicts are verification findings, not proof of causality.</footer></body></html>"
    )


def _badge(verdict):
    return f'<span class="badge">{text(verdict.status.value.capitalize())}</span>'


def _cell_id(query_id, cell):
    return f"cell-{query_id}-{cell.row_index}-{cell.column_index}"


def _citation(ref):
    anchor = f"query-{ref.query_id}" if ref.cell is None else _cell_id(ref.query_id, ref.cell)
    label = f"Query {ref.query_id}"
    if ref.cell is not None:
        label += f" · row {ref.cell.row_index + 1}, column {ref.cell.column_index + 1}"
    return f'<a href="#{anchor}">{text(label)}</a>'


def _observations(report, claim):
    query = next(q for q in report.snapshot.analysis.queries if q.id == claim.linked_query)
    items = []
    for cell in claim.referenced_cells:
        column = query.result_columns[cell.column_index]
        value = query.result_rows[cell.row_index][cell.column_index]
        items.append(
            f"<li>{text(column)} = <strong>{text(value)}</strong> "
            f"(saved row {cell.row_index + 1}, column {cell.column_index + 1})</li>"
        )
    return "<ul>" + "".join(items) + "</ul>" if items else ""


def _claim(report, claim, verdict, *, evidence_page=False):
    content = text(claim.text)
    if verdict.status == "contradicted":
        content = f"<del>{content}</del>"
        note = (
            '<div class="correction"><strong>Correction / verifier finding:</strong> '
            f"{text(verdict.reason)}"
            + _observations(report, claim)
            + "<p>These are cited values as recorded. Query disagreements and independent "
            "results are shown in the evidence.</p></div>"
        )
    elif verdict.status == "unverifiable":
        note = f'<p class="caveat"><strong>Cannot verify:</strong> {text(verdict.reason)}</p>'
    else:
        note = f'<p class="meta">{text(verdict.reason)}</p>'
    link = (
        ""
        if evidence_page
        else (f'<p><a href="{report.evidence_path(claim.id)}">Open claim evidence →</a></p>')
    )
    return (
        f'<article id="claim-{claim.id}" class="claim {verdict.status.value}">'
        f'{_badge(verdict)}<p class="claim-text">{content}</p>{note}'
        f'<p class="meta">Tier {verdict.tier.value} · '
        f"Recorded confidence: {verdict.confidence:.0%} · {text(claim.type.value)}</p>"
        f"{link}</article>"
    )


def render_report(report: ReportRecord) -> str:
    report = ReportRecord.model_validate(report.model_dump())
    review = report.snapshot.review
    counts = Counter(verdict.status.value for verdict in review.verdicts)
    summary = (
        '<div class="summary" aria-label="Verdict counts">'
        + "".join(
            f'<span class="badge {status}">{counts[status]} {status}</span>'
            for status in ("supported", "contradicted", "unverifiable")
        )
        + "</div>"
    )
    body = summary + "<h2>Reviewed findings</h2>"
    body += "".join(
        _claim(report, claim, verdict)
        for claim, verdict in zip(review.claims, review.verdicts, strict=True)
    )
    return _page("Analysis report", "Analysis report", body, report)


def _query(query, cited):
    heading = f"{query.role.value.capitalize()} query"
    warnings = ""
    if query.error:
        warnings += f'<p class="caveat">Query failed: {text(query.error)}</p>'
    if query.truncated:
        warnings += '<p class="caveat">Truncated result: rows below are only the saved preview.</p>'
    if not query.error and not query.result_rows:
        warnings += '<p class="notice">The query returned no rows.</p>'
    table = ""
    if query.result_columns:
        columns = '<th scope="col">Row</th>' + "".join(
            f'<th scope="col">{text(column)}</th>' for column in query.result_columns
        )
        rows = []
        for row_index, row in enumerate(query.result_rows):
            cells = []
            for column_index, value in enumerate(row):
                cell_class = ' class="cited"' if (row_index, column_index) in cited else ""
                cells.append(
                    f'<td id="cell-{query.id}-{row_index}-{column_index}"'
                    f'{cell_class} tabindex="-1">{text(value)}</td>'
                )
            rows.append(f'<tr><th scope="row">{row_index + 1}</th>' + "".join(cells) + "</tr>")
        table = (
            '<div class="table-scroll"><table>'
            f"<caption>Saved {text(query.role.value)} result rows</caption>"
            f"<thead><tr>{columns}</tr></thead><tbody>{''.join(rows)}</tbody></table></div>"
        )
    executed = (
        f"<h3>Executed SQL (sandbox limits applied)</h3><pre>{text(query.executed_sql)}</pre>"
        if query.executed_sql is not None
        else ""
    )
    return (
        f'<section class="evidence" id="query-{query.id}"><h2>{text(heading)}</h2>'
        f'<p class="meta">Query: {query.id} · Observed rows: {query.row_count} · '
        f"Stored rows: {len(query.result_rows)} · Runtime: {query.runtime_ms:.2f} ms</p>"
        f"{warnings}<h3>Submitted SQL</h3><pre>{text(query.sql)}</pre>{executed}{table}</section>"
    )


def render_evidence(report: ReportRecord, claim_id: UUID) -> str:
    report = ReportRecord.model_validate(report.model_dump())
    review = report.snapshot.review
    pair = next(
        (
            (claim, verdict)
            for claim, verdict in zip(review.claims, review.verdicts, strict=True)
            if claim.id == claim_id
        ),
        None,
    )
    if pair is None:
        raise KeyError("Claim does not belong to this report")
    claim, verdict = pair
    body = f'<p><a href="{report.path}#claim-{claim.id}">← Back to report</a></p>'
    body += _claim(report, claim, verdict, evidence_page=True)
    refs = list(verdict.evidence_refs)
    route = next((route for route in review.routes if route.claim_id == claim_id), None)
    notes = [f"Final verdict (Tier {verdict.tier.value}): {verdict.reason}"]
    if review.assessment is not None:
        assessment = review.assessment
        notes.append(f"Query checks: {assessment.decision}. {assessment.comparison.reason}")
        notes.extend(
            f"{item.code} ({item.severity}): {item.reason}" for item in assessment.findings
        )
    if review.error:
        notes.append(f"Review failure: {review.error}")
    if route is not None:
        notes += [
            f"Tier 1: {route.mechanical.status}. {route.mechanical.reason}",
            f"Statistical routing: {route.statistical_state}. Routing reason: {route.reason}",
        ]
        refs.extend(route.mechanical.evidence_refs)
        for item in route.statistics:
            notes.append(f"Tier 2 {item.check}: {item.decision}; complete={item.complete}")
            for finding in item.findings:
                notes.append(f"{finding.code} ({finding.severity}): {finding.reason}")
                refs.extend(finding.evidence_refs)
        if route.judge is not None:
            notes.append(
                f"Tier 3 ({route.judge_model}): {route.judge.status}. {route.judge.reason}"
            )
            refs.extend(route.judge.evidence_refs)
        else:
            notes.append("Tier 3 judge was not called.")
    body += "<h2>Verifier notes</h2><ul>" + "".join(f"<li>{text(n)}</li>" for n in notes) + "</ul>"
    unique_refs = list({ref.model_dump_json(): ref for ref in refs}.values())
    body += "<h2>Verdict citations</h2>"
    body += (
        "<ul>" + "".join(f"<li>{_citation(ref)}</li>" for ref in unique_refs) + "</ul>"
        if unique_refs
        else "<p>No direct verdict citations were recorded. Saved query context follows.</p>"
    )
    query_ids = {claim.linked_query, *(ref.query_id for ref in refs)}
    if review.rederived is not None:
        query_ids.add(review.rederived.id)
    if route is not None:
        query_ids.update(query_id for item in route.statistics for query_id in item.query_ids)
    for query in report.snapshot.analysis.queries:
        if query.id in query_ids:
            cited = {
                (ref.cell.row_index, ref.cell.column_index)
                for ref in refs
                if ref.query_id == query.id and ref.cell is not None
            }
            if query.id == claim.linked_query:
                cited.update((cell.row_index, cell.column_index) for cell in claim.referenced_cells)
            body += _query(query, cited)
    bindings = claim.model_dump(mode="json", include={"source_span", "assertions", "labels"})
    body += (
        "<details><summary>Recorded text and cell bindings (zero-based indices)</summary>"
        f"<pre>{text(json.dumps(bindings, indent=2))}</pre></details>"
        f'<p class="meta">Narrative SHA-256: {text(review.narrative_sha256)}</p>'
    )
    return _page("Claim evidence", "Claim evidence", body, report)
