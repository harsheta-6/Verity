"""CLI analysis commands; model fixtures require an explicit flag."""

import asyncio
import json
import logging
from uuid import UUID

from app.agents.analyst import Analyst
from app.config import get_settings
from app.datasets import DATASETS, get_dataset
from app.ledger import Ledger, LedgerError
from app.logging import configure_logging, run_context
from app.providers import ChatCompletionProvider, ProviderError
from app.sandbox.executor import SandboxedExecutor
from app.schema import SchemaError, SchemaInspector

logger = logging.getLogger(__name__)


def add_commands(parser) -> None:
    commands = parser.add_subparsers(dest="command")
    analyze = commands.add_parser("analyze", help="Save SQL, results and an unverified draft")
    analyze.add_argument("--question")
    analyze.add_argument("--dataset", choices=sorted(DATASETS))
    analyze.add_argument("--fixture-case", help="Run a named scripted fixture without a model API")
    show = commands.add_parser("show-run", help="Load a saved analysis")
    show.add_argument("run_id", type=UUID)
    schema = commands.add_parser("schema", help="Inspect prompt-safe dataset metadata")
    schema.add_argument("--dataset", choices=sorted(DATASETS), required=True)
    commands.add_parser("init-state", help="Create run/query tables as the state writer")


async def _analyze(args, settings, ledger, inspector, executor):
    if args.fixture_case:
        from bench.phase2_cases import CASE_BY_ID, fixture_provider

        if args.fixture_case not in CASE_BY_ID or args.question is not None:
            raise ValueError("Choose a known --fixture-case without --question")
        case = CASE_BY_ID[args.fixture_case]
        if args.dataset is not None and args.dataset != case.dataset:
            raise ValueError("Fixture dataset does not match --dataset")
        provider = fixture_provider(settings, case)
        question, dataset_id, mode = case.question, case.dataset, "fixture"
    else:
        if not args.question:
            raise ValueError("Live analysis requires --question")
        provider = ChatCompletionProvider(settings)
        question, dataset_id, mode = args.question, args.dataset or "synthetic_ecommerce", "live"
    async with provider:
        analyst = Analyst(provider, inspector, executor, ledger, provider_mode=mode)
        return await analyst.analyze(question, dataset_id)


def run_command(args) -> int:
    try:
        settings = get_settings()
        configure_logging(
            settings.log_level,
            secrets=[
                value.get_secret_value()
                for value in (
                    settings.database_url,
                    settings.analytics_database_url,
                    settings.admin_database_url,
                    settings.model_api_key,
                )
                if value is not None
            ],
        )
        with run_context():
            if args.command == "schema":
                if settings.analytics_database_url is None:
                    raise ValueError("Configure VERITY_ANALYTICS_DATABASE_URL")
                result = SchemaInspector(settings.analytics_database_url).inspect(
                    get_dataset(args.dataset)
                )
                print(result.prompt_text())
                return 0
            if settings.database_url is None:
                raise ValueError("Configure VERITY_DATABASE_URL")
            ledger = Ledger(settings.database_url)
            ledger.initialize()
            if args.command == "init-state":
                print(json.dumps({"state_initialized": True}))
                return 0
            if args.command == "show-run":
                result = ledger.get(args.run_id)
                if result is None:
                    print(json.dumps({"error": "run_not_found"}))
                    return 1
            else:
                if settings.analytics_database_url is None:
                    raise ValueError("Configure VERITY_ANALYTICS_DATABASE_URL")
                result = asyncio.run(
                    _analyze(
                        args,
                        settings,
                        ledger,
                        SchemaInspector(settings.analytics_database_url),
                        SandboxedExecutor(settings.analytics_database_url),
                    )
                )
            print(result.model_dump_json(indent=2))
            return 0 if result.run.status == "completed" else 1
    except (ValueError, LedgerError, SchemaError, ProviderError) as exc:
        logger.error("command.failed", extra={"error_type": type(exc).__name__})
        message = (
            str(exc) if not isinstance(exc, ValueError) else "Invalid command or configuration"
        )
        print(json.dumps({"error": type(exc).__name__, "message": message}))
        return 1
