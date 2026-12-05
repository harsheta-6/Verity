import json
from collections import Counter
from uuid import UUID

from app.reports.models import record_digest
from app.reports.server import make_server
from app.reports.store import ReportError, ReportStore

COMMANDS = {"create-report", "show-report", "serve-reports"}


def add_commands(commands):
    create = commands.add_parser("create-report", help="Save a report from a reviewed ledger")
    create.add_argument("run_id", type=UUID)
    show = commands.add_parser("show-report", help="Load a report's stable path and counts")
    show.add_argument("report_id", type=UUID)
    serve = commands.add_parser(
        "serve-reports", help="Serve saved reports in a local read-only viewer"
    )
    serve.add_argument("--port", type=int, default=8000)


def run_command(args, ledger):
    store = ReportStore(ledger)
    if args.command == "serve-reports":
        try:
            server = make_server(store, port=args.port)
        except OSError:
            raise ReportError("Report viewer could not bind its local port") from None
        with server:
            print(
                json.dumps({"viewer": f"http://127.0.0.1:{server.server_port}", "read_only": True}),
                flush=True,
            )
            try:
                server.serve_forever(poll_interval=0.2)
            except KeyboardInterrupt:
                pass
        return 0
    report = (
        store.create(args.run_id) if args.command == "create-report" else store.get(args.report_id)
    )
    if report is None:
        raise ReportError("Report not found")
    counts = Counter(verdict.status.value for verdict in report.snapshot.review.verdicts)
    print(
        json.dumps(
            {
                "report_id": str(report.id),
                "run_id": str(report.snapshot.analysis.run.id),
                "path": report.path,
                "created_at": report.created_at.isoformat(),
                "provider_mode": report.snapshot.analysis.provider_mode,
                "record_sha256": record_digest(report),
                "verdict_counts": {
                    status: counts[status]
                    for status in ("supported", "contradicted", "unverifiable")
                },
                "evidence_paths": {
                    str(claim.id): report.evidence_path(claim.id)
                    for claim in report.snapshot.review.claims
                },
            },
            indent=2,
        )
    )
    return 0
