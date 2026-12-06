import argparse
import json
import socket
import time
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import httpx
import uvicorn

from app.api.application import create_app
from app.config import get_settings
from app.logging import configure_logging


@contextmanager
def local_server(settings):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        port = listener.getsockname()[1]
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(settings),
                host="127.0.0.1",
                port=port,
                log_config=None,
                access_log=False,
                server_header=False,
                timeout_graceful_shutdown=20,
            )
        )
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 20
            while not server.started:
                if not worker.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("The acceptance API could not start")
                time.sleep(0.05)
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            worker.join(timeout=30)
            if worker.is_alive():
                raise RuntimeError("The acceptance API did not stop cleanly")


def check(settings, *, channel="msedge", artifacts=Path(".local/workspace")):
    from playwright.sync_api import expect, sync_playwright

    artifacts.mkdir(parents=True, exist_ok=True)
    errors, responses = [], []
    with local_server(settings) as base, sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel=channel, headless=True)
        try:
            context = browser.new_context(viewport={"width": 1440, "height": 1000})
            page = context.new_page()
            page.on("pageerror", lambda exc: errors.append(str(exc)))
            page.on("response", lambda response: responses.append((response.status, response.url)))
            page.goto(base, wait_until="networkidle")
            expect(page.locator("#start-run")).to_be_enabled()
            page.locator("#start-run").click()
            expect(page.locator("#draft-high")).to_be_enabled(timeout=45000)
            expect(page.locator("#stream-status")).to_have_text(
                "Saved progress complete", timeout=10000
            )
            job_id = parse_qs(urlsplit(page.url).query)["run"][0]
            with httpx.Client(base_url=base, trust_env=False, timeout=20) as client:
                token = client.get("/api/config").json()["csrf_token"]
                client.headers["X-Verity-Token"] = token
                result = client.get(f"/api/runs/{job_id}").json()
                if result["history"]["session"]["status"] != "succeeded":
                    raise AssertionError("The browser demo did not correct the seeded error")
                first, final = result["history"]["attempts"]
                page.locator("#attempt").select_option(first["analysis"]["run"]["id"])
                for status in ("supported", "contradicted", "unverifiable"):
                    expect(page.locator(f'.claim-card[data-status="{status}"]')).to_have_count(1)
                page.locator("#main").scroll_into_view_if_needed()
                page.screenshot(path=str(artifacts / "analysis.png"), full_page=True)
                page.locator('.claim-card[data-status="contradicted"] button').click()
                expect(page.locator("#evidence-dialog")).to_be_visible()
                expect(page.locator("#evidence-content")).to_contain_text("1800000")
                page.screenshot(path=str(artifacts / "evidence.png"))
                page.locator("#close-evidence").click()

                page.locator('[data-view="actions"]').click()
                expect(page.locator('[data-outbox-state="blocked"]')).to_have_count(1)
                expect(page.locator('[data-outbox-state="ready"]')).to_have_count(1)
                page.locator("#draft-high").click()
                pending = page.locator('[data-outbox-state="awaiting_approval"]')
                expect(pending).to_have_count(1, timeout=20000)
                high_id = pending.get_attribute("data-action-id")
                page.screenshot(path=str(artifacts / "approval.png"), full_page=True)
                pending.get_by_role("button", name="Approve", exact=True).click()
                page.locator("#actor").fill("workspace-fixture-operator")
                page.locator("#reason").fill(
                    "Automated fixture: saved evidence and adversarial clearance checked"
                )
                page.locator("#confirm-decision").click()
                high = page.locator(f'[data-action-id="{high_id}"]')
                expect(high).to_have_attribute("data-outbox-state", "ready")
                high.get_by_role("button", name="Simulate delivery").click()
                page.locator("#reason").fill("Automated fixture: local outbox simulation only")
                page.locator("#confirm-decision").click()
                expect(high).to_have_attribute("data-outbox-state", "simulated")
                high_record = client.get(f"/api/actions/{high_id}").json()
                if [event["event"] for event in high_record["events"]] != [
                    "proposed",
                    "approve",
                    "simulate",
                ]:
                    raise AssertionError("Browser approval audit history is incomplete")

                run_id = final["analysis"]["run"]["id"]
                rejected = client.post(
                    f"/api/analyses/{run_id}/actions",
                    json={
                        "kind": "alert",
                        "target": "external_review",
                        "evidence_claim_ids": [
                            claim["id"] for claim in final["analysis"]["claims"]
                        ],
                    },
                ).json()
                page.reload(wait_until="networkidle")
                page.locator('[data-view="actions"]').click()
                reject_card = page.locator(f'[data-action-id="{rejected["action"]["id"]}"]')
                reject_card.get_by_role("button", name="Reject", exact=True).click()
                page.locator("#reason").fill("Automated fixture: reject simulated external release")
                page.locator("#confirm-decision").click()
                expect(reject_card).to_have_attribute("data-outbox-state", "rejected")

                page.locator('[data-view="analysis"]').click()
                page.locator("#attempt").select_option(first["analysis"]["run"]["id"])
                page.locator('[data-view="report"]').click()
                with page.expect_popup() as opened:
                    page.get_by_role("link", name="Open evidence-linked report").click()
                report_page = opened.value
                report_page.wait_for_load_state()
                expect(report_page.locator("del")).to_have_count(1)
                expect(report_page.locator(".caveat")).to_contain_text("Cannot verify")
                report_page.screenshot(path=str(artifacts / "report.png"), full_page=True)
                report_page.get_by_role("link", name="Open claim evidence").nth(1).click()
                expect(
                    report_page.get_by_role("heading", name="Submitted SQL").first
                ).to_be_visible()
                report_page.close()

                page.locator('[data-view="benchmark"]').click()
                expect(page.locator("#benchmark-content")).to_contain_text("79.41%")
                expect(page.locator("#benchmark-content")).to_contain_text("6.67%")
                page.screenshot(path=str(artifacts / "benchmark.png"), full_page=True)
                page.set_viewport_size({"width": 390, "height": 844})
                page.locator('[data-view="analysis"]').click()
                if page.evaluate("document.documentElement.scrollWidth > window.innerWidth"):
                    raise AssertionError("Mobile page overflows horizontally")
                page.screenshot(path=str(artifacts / "mobile.png"), full_page=True)
                progress = client.get(f"/api/runs/{job_id}/events").text
                positions = [
                    int(line[4:]) for line in progress.splitlines() if line.startswith("id: ")
                ]
                if positions != list(range(1, len(positions) + 1)) or "event: end" not in progress:
                    raise AssertionError("HTTP progress history is incomplete")
                if errors or any(status >= 500 for status, _ in responses):
                    raise AssertionError(f"Browser encountered errors: {errors}")
                return {
                    "passed": True,
                    "checked_at": datetime.now(UTC).isoformat(),
                    "model_mode": "scripted_http_fixture",
                    "database": "real_postgresql",
                    "live_model_validation": "deferred_by_user",
                    "browser": channel,
                    "headless": True,
                    "job_id": job_id,
                    "attempts": 2,
                    "first_verdicts": {
                        status: sum(v["status"] == status for v in first["analysis"]["verdicts"])
                        for status in ("supported", "contradicted", "unverifiable")
                    },
                    "final_verdicts": [v["status"] for v in final["analysis"]["verdicts"]],
                    "progress_events": len(positions),
                    "report_paths": result["reports"],
                    "approval_waited": True,
                    "approval_and_simulation_via_browser": True,
                    "rejection_via_browser": True,
                    "fixture_approvals_only": True,
                    "screens_checked": ["run", "evidence_drawer", "actions", "report", "benchmark"],
                    "mobile_width": 390,
                    "horizontal_overflow": False,
                    "javascript_errors": len(errors),
                    "external_side_effects": 0,
                    "screenshots_directory": artifacts.as_posix(),
                }
        finally:
            browser.close()


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Run the browser worked example against local PostgreSQL"
    )
    parser.add_argument("--channel", default="msedge", choices=("msedge", "chrome", "chromium"))
    parser.add_argument("--output", type=Path, default=Path(".local/validation/workspace.json"))
    args = parser.parse_args(argv)
    configure_logging("WARNING")
    report = check(get_settings(), channel=args.channel)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
