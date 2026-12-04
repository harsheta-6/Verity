"""Small local configuration check: python -m app."""

import json

from pydantic import ValidationError

from app.config import get_settings


def main() -> int:
    try:
        settings = get_settings()
    except ValidationError as exc:
        # ValidationError.errors() can include raw input; print field names only.
        fields = sorted({".".join(map(str, error["loc"])) for error in exc.errors()})
        print(f"Invalid configuration: {', '.join(fields)}. Check .env or VERITY_* variables.")
        return 1

    print(
        json.dumps(
            {
                "application": "Verity",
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


if __name__ == "__main__":
    raise SystemExit(main())
