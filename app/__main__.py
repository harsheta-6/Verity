"""Local configuration and Phase 0 provider acceptance commands."""

import argparse
import asyncio
import json
import logging

from pydantic import ValidationError

from app.config import get_settings
from app.logging import configure_logging, get_run_id, run_context
from app.provider_demo import run_provider_demo
from app.providers import ProviderError

logger = logging.getLogger(__name__)


def _run(*, provider_demo: bool, provider_live: bool) -> int:
    try:
        settings = get_settings()
    except ValidationError as exc:
        # ValidationError.errors() can include raw input; print field names only.
        fields = sorted({".".join(map(str, error["loc"])) for error in exc.errors()})
        configure_logging()
        logger.error("configuration.invalid")
        print(f"Invalid configuration: {', '.join(fields)}. Check .env or VERITY_* variables.")
        return 1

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
    if provider_demo or provider_live:
        mode = "live" if provider_live else "offline-fixture"
        logger.info("provider.probe.started")
        try:
            result = asyncio.run(run_provider_demo(settings, live=provider_live))
        except ProviderError as exc:
            logger.error("provider.probe.failed", extra={"error_type": type(exc).__name__})
            print(
                json.dumps(
                    {
                        "mode": mode,
                        "run_id": get_run_id(),
                        "error": type(exc).__name__,
                        "message": str(exc),
                        "attempts": exc.attempts,
                    }
                )
            )
            return 1
        logger.info("provider.probe.completed")
        print(json.dumps({"mode": mode, "run_id": get_run_id()} | result, indent=2))
        return 0

    logger.info("configuration.valid")
    print(
        json.dumps(
            {
                "application": "Verity",
                "run_id": get_run_id(),
                "environment": settings.environment,
                "log_level": settings.log_level,
                "database_configured": settings.database_url is not None,
                "analytics_database_configured": settings.analytics_database_url is not None,
                "model_api_key_configured": settings.model_api_key is not None,
                "check": "Configuration syntax only; no network connections made.",
            },
            indent=2,
        )
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verity foundation checks")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument(
        "--provider-demo", action="store_true", help="Offline provider check using HTTP fixtures"
    )
    modes.add_argument(
        "--provider-live", action="store_true", help="Make two real model requests using .env"
    )
    from app.cli import add_commands

    add_commands(parser)
    args = parser.parse_args(argv)
    if args.command is not None:
        from app.cli import run_command

        if args.provider_demo or args.provider_live:
            parser.error("Provider probes cannot be combined with analysis commands")
        return run_command(args)
    with run_context():
        return _run(provider_demo=args.provider_demo, provider_live=args.provider_live)


if __name__ == "__main__":
    raise SystemExit(main())
