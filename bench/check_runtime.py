import argparse
import asyncio
import json
import secrets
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
from app.config import Settings, get_settings
from app.logging import configure_logging


@contextmanager
def protected_server(settings, password):
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(128)
        origin = f"http://127.0.0.1:{listener.getsockname()[1]}"
        protected = Settings(
            **(
                settings.model_dump()
                | {
                    "access_mode": "password",
                    "bind_host": "0.0.0.0",
                    "public_origin": origin,
                    "operator_username": "runtime-fixture-operator",
                    "operator_password": password,
                }
            )
        )
        server = uvicorn.Server(
            uvicorn.Config(
                create_app(protected),
                host="127.0.0.1",
                port=listener.getsockname()[1],
                log_config=None,
                access_log=False,
                server_header=False,
                proxy_headers=False,
                timeout_graceful_shutdown=20,
            )
        )
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            deadline = time.monotonic() + 20
            while not server.started:
                if not worker.is_alive() or time.monotonic() > deadline:
                    raise RuntimeError("Protected acceptance server could not start")
                time.sleep(0.05)
            yield origin
        finally:
            server.should_exit = True
            worker.join(timeout=30)
            if worker.is_alive():
                raise RuntimeError("Protected acceptance server did not stop cleanly")


def check(settings, *, channel="msedge", artifacts=Path(".local/runtime")):
    from playwright.sync_api import expect, sync_playwright

    from bench.seed_demo import ensure_demo

    first = asyncio.run(ensure_demo(settings))
    again = asyncio.run(ensure_demo(settings))
    if first.id != again.id or first.status != "completed":
        raise AssertionError("The saved demo was not completed and idempotent")
    password = secrets.token_urlsafe(32)
    errors = []
    artifacts.mkdir(parents=True, exist_ok=True)
    with protected_server(settings, password) as origin, sync_playwright() as playwright:
        with httpx.Client(base_url=origin, trust_env=False, timeout=15) as client:
            for path in ("/", "/api/config", "/assets/app.js", f"/api/runs/{first.id}"):
                if client.get(path).status_code != 401:
                    raise AssertionError("Operator authentication did not protect the workspace")
            if client.get("/healthz").status_code != 200:
                raise AssertionError("Container health probe is unavailable")
            client.auth = httpx.BasicAuth("runtime-fixture-operator", password)
            config = client.get("/api/config").json()
            if config.get("demo_job_id") != str(first.id) or config["live_available"]:
                raise AssertionError("Seed metadata or fixture-only access mode is incorrect")
            client.headers["X-Verity-Token"] = config["csrf_token"]
            saved = client.get(f"/api/runs/{first.id}").json()
            if saved["history"]["session"]["status"] != "succeeded":
                raise AssertionError("Seeded retry session is not supported")
            states = {record["outbox"]["state"] for record in saved["actions"]}
            if not {"blocked", "ready", "awaiting_approval"} <= states:
                raise AssertionError("Seed is missing blocked, corrected or pending actions")
            if any(record["action"]["approval_state"] == "approved" for record in saved["actions"]):
                raise AssertionError("Seeding approved an action automatically")
            live = client.post("/api/runs", json={"mode": "live", "question": "Count orders"})
            if live.status_code not in (403, 503):
                raise AssertionError("Protected fixture deployment accepted a live model request")
            browser = playwright.chromium.launch(channel=channel, headless=True)
            try:
                context = browser.new_context(
                    viewport={"width": 1440, "height": 1000},
                    http_credentials={"username": "runtime-fixture-operator", "password": password},
                )
                page = context.new_page()
                page.on("pageerror", lambda exc: errors.append(str(exc)))
                page.goto(origin, wait_until="networkidle")
                if page.locator("#open-demo").count():
                    expect(page.locator("#open-demo")).to_be_enabled()
                    page.locator("#open-demo").click()
                expect(page.locator("#attempt option")).to_have_count(2, timeout=20000)
                initial = saved["history"]["attempts"][0]["analysis"]
                page.locator("#attempt").select_option(initial["run"]["id"])
                for status in ("supported", "contradicted", "unverifiable"):
                    expect(page.locator(f'.claim-card[data-status="{status}"]')).to_have_count(1)
                page.screenshot(path=str(artifacts / "seeded-analysis.png"), full_page=True)
                page.locator('.claim-card[data-status="contradicted"] button').click()
                expect(page.locator("#evidence-content")).to_contain_text("1800000")
                page.locator("#close-evidence").click()
                page.locator('[data-view="actions"]').click()
                expect(page.locator('[data-outbox-state="awaiting_approval"]')).to_have_count(1)
                page.screenshot(path=str(artifacts / "pending-seed.png"), full_page=True)
                page.locator('[data-view="report"]').click()
                with page.expect_popup() as opened:
                    page.get_by_role("link", name="Open evidence-linked report").click()
                report = opened.value
                report.wait_for_load_state()
                expect(report.locator("del")).to_have_count(1)
                report.close()
                page.locator('[data-view="analysis"]').click()
                page.locator("#start-run").click()
                page.wait_for_function(
                    "seed => { const id = new URL(location.href).searchParams.get('run'); "
                    "return id && id !== seed; }",
                    arg=str(first.id),
                    timeout=15000,
                )
                new_job_id = parse_qs(urlsplit(page.url).query)["run"][0]
                deadline = time.monotonic() + 45
                while time.monotonic() < deadline:
                    fresh = client.get(f"/api/runs/{new_job_id}").json()
                    if fresh["job"]["status"] in ("completed", "failed", "cancelled"):
                        break
                    time.sleep(0.1)
                if (
                    fresh["job"]["status"] != "completed"
                    or fresh["history"]["session"]["status"] != "succeeded"
                ):
                    raise AssertionError("The fresh browser workflow did not finish successfully")
                expect(page.locator("#stream-status")).to_have_text(
                    "Saved progress complete", timeout=45000
                )
                expect(page.locator("#job-status")).to_contain_text("succeeded")
                expect(page.locator('.claim-card[data-status="supported"]')).to_have_count(2)
                page.set_viewport_size({"width": 390, "height": 844})
                if page.evaluate("document.documentElement.scrollWidth > window.innerWidth"):
                    raise AssertionError("Mobile workspace overflows horizontally")
                page.screenshot(path=str(artifacts / "mobile.png"), full_page=True)
                if errors:
                    raise AssertionError("Browser JavaScript errors were observed")
            finally:
                browser.close()
    return {
        "passed": True,
        "checked_at": datetime.now(UTC).isoformat(),
        "model_mode": "scripted_http_fixture",
        "database": "real_postgresql",
        "live_model_validation": "deferred_by_user",
        "browser": channel,
        "seed_job_id": str(first.id),
        "fresh_job_id": new_job_id,
        "seed_reused": True,
        "seed_automatically_approved_actions": 0,
        "operator_authentication_checked": True,
        "protected_mode_fixture_only": True,
        "clean_browser_seed_and_new_run": True,
        "javascript_errors": len(errors),
        "external_side_effects": 0,
        "screenshots_directory": artifacts.as_posix(),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check the protected runtime and saved demo")
    parser.add_argument("--channel", default="msedge", choices=("msedge", "chrome", "chromium"))
    parser.add_argument("--output", type=Path, default=Path(".local/validation/runtime.json"))
    args = parser.parse_args(argv)
    configure_logging("WARNING")
    report = check(get_settings(), channel=args.channel)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
