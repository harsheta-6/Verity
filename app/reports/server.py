import logging
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import UUID

from app.ledger import LedgerError
from app.reports.renderer import CSP, render_evidence, render_report

logger = logging.getLogger(__name__)
ROUTE = re.compile(r"/reports/([0-9a-f-]{36})(?:/claims/([0-9a-f-]{36}))?")


def make_server(store, *, host="127.0.0.1", port=8000):
    if host != "127.0.0.1" or not 0 <= port <= 65535:
        raise ValueError("The report viewer requires a loopback address and valid port")

    class Handler(BaseHTTPRequestHandler):
        server_version = "VerityReports/1"
        sys_version = ""
        timeout = 10

        def log_message(self, format, *args):
            pass

        def _send(self, status, body, *, html=False):
            data = body.encode("utf-8")
            self.send_response(status)
            self.send_header(
                "Content-Type", "text/html; charset=utf-8" if html else "text/plain; charset=utf-8"
            )
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Security-Policy", CSP)
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cache-Control", "no-store")
            if status == 405:
                self.send_header("Allow", "GET, HEAD")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def do_GET(self):
            match = ROUTE.fullmatch(self.path)
            if match is None:
                self._send(404, "Report or claim not found")
                return
            try:
                report_id = UUID(match[1])
                claim_id = UUID(match[2]) if match[2] else None
            except ValueError:
                self._send(404, "Report or claim not found")
                return
            try:
                report = store.get(report_id)
                if report is None:
                    self._send(404, "Report or claim not found")
                    return
                page = (
                    render_report(report) if claim_id is None else render_evidence(report, claim_id)
                )
            except KeyError:
                self._send(404, "Report or claim not found")
                return
            except (LedgerError, ValueError):
                logger.error("report.read_failed")
                self._send(503, "Report temporarily unavailable")
                return
            self._send(200, page, html=True)

        do_HEAD = do_GET

        def do_POST(self):
            self._send(405, "The report viewer is read-only")

        do_PUT = do_POST
        do_PATCH = do_POST
        do_DELETE = do_POST
        do_OPTIONS = do_POST

    return ThreadingHTTPServer((host, port), Handler)
