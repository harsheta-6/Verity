import asyncio
import json
import logging
from contextlib import AsyncExitStack
from functools import partial
from uuid import UUID

from app.agents.analyst import Analyst
from app.config import Settings, get_settings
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
    analyze.add_argument(
        "--claims", action="store_true", help="Extract and save mechanical verdicts"
    )
    analyze.add_argument("--verify", action="store_true", help="Run claim checks and tier routing")
    analyze.add_argument(
        "--retry", action="store_true", help="Verify and retry unresolved analysis up to twice"
    )
    analyze.add_argument("--max-retries", type=int, choices=(0, 1, 2))
    show = commands.add_parser("show-run", help="Load a saved analysis")
    show.add_argument("run_id", type=UUID)
    review = commands.add_parser("show-review", help="Load a saved review with every tier trace")
    review.add_argument("run_id", type=UUID)
    session = commands.add_parser(
        "show-session", help="Load every attempt and its exact retry feedback"
    )
    session.add_argument("session_id", type=UUID)
    schema = commands.add_parser("schema", help="Inspect prompt-safe dataset metadata")
    schema.add_argument("--dataset", choices=sorted(DATASETS), required=True)
    commands.add_parser("init-state", help="Create run/query tables as the state writer")
    serve = commands.add_parser("serve", help="Run the local API and browser workspace")
    serve.add_argument("--port", type=int)
    from app.actions.cli import add_commands as add_action_commands
    from app.reports.cli import add_commands as add_report_commands

    add_action_commands(commands)
    add_report_commands(commands)


async def _analyze(args, settings, ledger, inspector, executor):
    from app.agents.extractor import ClaimExtractor
    from app.agents.judge import JudgeConfigurationError, LLMJudge
    from app.agents.rederive import Rederiver
    from app.claims.service import ClaimReviewer
    from app.verify.router import StatisticsRunner, TierRouter
    from app.verify.tier1 import Tier1Verifier

    if args.max_retries is not None and not args.retry:
        raise ValueError("--max-retries requires --retry")
    if args.retry:
        args.verify = True
    if args.verify:
        args.claims = True
    judge_factory = None
    fixtures = None

    if args.fixture_case:
        from bench.analyst_cases import CASE_BY_ID, fixture_provider

        if args.retry:
            from bench.retry_cases import RetryFixtures
            from bench.verification_cases import judge_provider

            if args.question is not None:
                raise ValueError("Fixture retries cannot override the question")
            fixtures = RetryFixtures(settings, args.fixture_case)
            case = fixtures.case
            provider_factory = partial(fixtures.provider, "analyst")
            judge_factory = partial(judge_provider, settings)
        elif (
            args.fixture_case in ("claim_ledger_demo", "tiered_ledger_demo")
            and args.claims
            and args.question is None
        ):
            from bench.claim_cases import demo_case
            from bench.claim_cases import fixture_provider as claim_provider

            if args.fixture_case == "tiered_ledger_demo":
                if not args.verify:
                    raise ValueError("The tiered fixture requires --verify")
                from bench.verification_cases import demo_case, judge_provider

                judge_factory = partial(judge_provider, settings)
            elif args.verify:
                raise ValueError("Use tiered_ledger_demo for routed fixture verification")
            case, extraction = demo_case()
            provider_factory = partial(claim_provider, settings, case=case, extraction=extraction)
        elif args.fixture_case in CASE_BY_ID and not args.claims and args.question is None:
            case = CASE_BY_ID[args.fixture_case]
            provider_factory = partial(fixture_provider, settings, case)
        else:
            raise ValueError("Choose a known --fixture-case without --question")
        if args.dataset is not None and args.dataset != case.dataset:
            raise ValueError("Fixture dataset does not match --dataset")
        question, dataset_id, mode = case.question, case.dataset, "fixture"
    else:
        if not args.question:
            raise ValueError("Live analysis requires --question")
        provider_factory = partial(ChatCompletionProvider, settings, purpose="analyst")
        if args.verify:
            if settings.judge_model_name is None:
                raise JudgeConfigurationError()
            judge_settings = Settings(
                **(settings.model_dump() | {"model_name": settings.judge_model_name})
            )
            judge_factory = partial(ChatCompletionProvider, judge_settings, purpose="judge")
        question, dataset_id, mode = args.question, args.dataset or "synthetic_ecommerce", "live"
    async with AsyncExitStack() as stack:
        provider = await stack.enter_async_context(provider_factory())
        router = None
        verification_executor = executor
        if args.retry:
            from app.retry.evidence import RecordingExecutor

            verification_executor = RecordingExecutor(executor, ledger)
        if args.verify:
            judge_provider = await stack.enter_async_context(judge_factory())
            router = TierRouter(
                LLMJudge(judge_provider, analyst_model=provider.model_name),
                StatisticsRunner(verification_executor),
            )
        analyst = Analyst(provider, inspector, executor, ledger, provider_mode=mode)
        if args.retry:
            from app.retry.ledger import RetryLedger
            from app.retry.service import RetryWorkflow

            extractor_provider = await stack.enter_async_context(
                fixtures.provider("extractor")
                if fixtures
                else ChatCompletionProvider(settings, purpose="extractor")
            )
            rederive_provider = await stack.enter_async_context(
                fixtures.provider("rederiver")
                if fixtures
                else ChatCompletionProvider(settings, purpose="rederiver")
            )
            reviewer = ClaimReviewer(
                ClaimExtractor(extractor_provider),
                Tier1Verifier(Rederiver(rederive_provider, verification_executor)),
                inspector,
                ledger,
                mode=mode,
                router=router,
            )
            return await RetryWorkflow(analyst, reviewer, RetryLedger(ledger)).run(
                question,
                dataset_id,
                max_retries=args.max_retries if args.max_retries is not None else 2,
            )
        result = await analyst.analyze(question, dataset_id)
        if args.claims and result.run.status == "completed":
            extractor_provider = provider
            if mode == "live":
                extractor_provider = await stack.enter_async_context(
                    ChatCompletionProvider(settings, purpose="extractor")
                )
            review_provider = await stack.enter_async_context(
                provider_factory()
                if mode == "fixture"
                else ChatCompletionProvider(settings, purpose="rederiver")
            )
            result = await ClaimReviewer(
                ClaimExtractor(extractor_provider),
                Tier1Verifier(Rederiver(review_provider, executor)),
                inspector,
                ledger,
                mode=mode,
                router=router,
            ).review(result.run.id)
        return result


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
                    settings.operator_password,
                )
                if value is not None
            ],
        )
        with run_context():
            if args.command == "schema":
                if settings.analytics_database_url is None:
                    raise ValueError("Configure VERITY_ANALYTICS_DATABASE_URL")
                result = SchemaInspector(settings.analytics_database_url, cache=True).inspect(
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
            if args.command == "serve":
                from app.runtime import serve

                if args.port is not None:
                    settings = Settings(**(settings.model_dump() | {"port": args.port}))
                serve(settings)
                return 0
            from app.reports.cli import COMMANDS as REPORT_COMMANDS
            from app.reports.cli import run_command as run_report_command

            if args.command in REPORT_COMMANDS:
                return run_report_command(args, ledger)
            from app.actions.cli import COMMANDS
            from app.actions.cli import run_command as run_action_command

            if args.command in COMMANDS:
                return run_action_command(args, settings, ledger)
            if args.command == "show-session":
                from app.retry.ledger import RetryLedger

                result = RetryLedger(ledger).get(args.session_id)
                if result is None:
                    print(json.dumps({"error": "session_not_found"}))
                    return 1
            elif args.command in ("show-run", "show-review"):
                result = (
                    ledger.get(args.run_id)
                    if args.command == "show-run"
                    else ledger.get_review(args.run_id)
                )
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
                        SchemaInspector(
                            settings.analytics_database_url, cache=not args.fixture_case
                        ),
                        SandboxedExecutor(settings.analytics_database_url),
                    )
                )
            print(result.model_dump_json(indent=2))
            if args.command in ("show-review", "show-session"):
                return 0
            if args.command == "analyze" and args.retry:
                return 0 if result.session.status == "succeeded" else 1
            return (
                0
                if result.run.status == "completed"
                and result.verification_status != "claim_checks_failed"
                else 1
            )
    except (ValueError, LedgerError, SchemaError, ProviderError) as exc:
        logger.error("command.failed", extra={"error_type": type(exc).__name__})
        message = (
            str(exc) if not isinstance(exc, ValueError) else "Invalid command or configuration"
        )
        print(json.dumps({"error": type(exc).__name__, "message": message}))
        return 1
