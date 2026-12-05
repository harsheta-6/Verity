import argparse
import asyncio
import json
from collections import Counter
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from threading import Thread
from urllib.parse import urljoin, urlsplit

import httpx

from app.config import get_settings
from app.ledger import Ledger
from app.logging import configure_logging
from app.reports.models import record_digest
from app.reports.renderer import render_report
from app.reports.server import make_server
from app.reports.store import ReportStore
from bench.check_phase5 import full_review


class PageLinks(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.links, self.ids, self.elements = [], set(), []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        self.elements.append((tag, fields))
        if "href" in fields:
            self.links.append(fields["href"])
        if "id" in fields:
            self.ids.add(fields["id"])


def check_links(client, base, path):
    pages = {}
    pending = [path]
    links_checked = 0
    while pending:
        current = pending.pop()
        if current in pages:
            continue
        response = client.get(base + current)
        if response.status_code != 200:
            raise AssertionError(f"Report page failed: {current}")
        page = PageLinks(response.text)
        pages[current] = page
        for href in page.links:
            target = urlsplit(urljoin(current, href))
            if target.scheme or target.netloc:
                raise AssertionError("Report unexpectedly links outside its local evidence")
            if target.path not in pages:
                pending.append(target.path)
    for current, page in pages.items():
        for href in page.links:
            target = urlsplit(urljoin(current, href))
            if target.fragment and target.fragment not in pages[target.path].ids:
                raise AssertionError(f"Missing evidence anchor: {href}")
            links_checked += 1
    return {"pages": len(pages), "links_checked": links_checked}


async def check(settings):
    analysis, _ = await full_review(settings)
    store = ReportStore(Ledger(settings.database_url))
    report = await asyncio.to_thread(store.create, analysis.run.id)
    if (
        store.create(analysis.run.id) != report
        or ReportStore(store.ledger).get(report.id) != report
    ):
        raise AssertionError("Report identity or snapshot changed on reload")
    counts = Counter(verdict.status.value for verdict in report.snapshot.review.verdicts)
    if set(counts) != {"supported", "contradicted", "unverifiable"}:
        raise AssertionError("Acceptance requires all three verdict styles")
    page = render_report(report)
    if "<del>" not in page or "Cannot verify:" not in page or "1800000" not in page:
        raise AssertionError("Report is missing a verdict style or recorded correction")
    server = make_server(store, port=0)
    worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    worker.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with httpx.Client(trust_env=False, timeout=10) as client:
            checked = check_links(client, base, report.path)
            response = client.get(base + report.path)
            if "default-src 'none'" not in response.headers["content-security-policy"]:
                raise AssertionError("Report content restrictions are missing")
            head = client.head(base + report.path)
            if head.content or head.headers["content-length"] != response.headers["content-length"]:
                raise AssertionError("HEAD did not preserve page metadata")
            if client.post(base + report.path).status_code != 405:
                raise AssertionError("Report viewer accepted a write method")
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)
    return {
        "phase": 8,
        "passed": True,
        "checked_at": datetime.now(UTC).isoformat(),
        "model_mode": "scripted_http_fixture",
        "database": "real_postgresql",
        "live_model_validation": "deferred_by_user",
        "report_id": str(report.id),
        "run_id": str(analysis.run.id),
        "path": report.path,
        "record_sha256": record_digest(report),
        "verdict_counts": dict(counts),
        "evidence_paths": [report.evidence_path(claim.id) for claim in analysis.claims],
        "http_checks": {**checked, "head": True, "write_rejected": True},
        "stable_on_reload": True,
        "scope": "Saved ledger rendering and local HTTP links; no public deployment",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Validate ledger reports on PostgreSQL")
    parser.add_argument("--output", type=Path, default=Path("docs/phase8-validation.json"))
    args = parser.parse_args(argv)
    configure_logging("WARNING")
    report = asyncio.run(check(get_settings()))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
