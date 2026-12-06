import json

import uvicorn
from pydantic import ValidationError

from app.api.application import create_app
from app.config import Settings, get_settings
from app.logging import configure_logging


def serve(settings: Settings) -> None:
    application = create_app(settings)
    print(
        json.dumps(
            {
                "workspace": str(settings.public_origin or f"http://127.0.0.1:{settings.port}"),
                "local_only": settings.access_mode == "local",
                "simulation_only": True,
            }
        ),
        flush=True,
    )
    uvicorn.run(
        application,
        host=settings.bind_host,
        port=settings.port,
        workers=1,
        log_config=None,
        access_log=False,
        server_header=False,
        proxy_headers=False,
    )


def main() -> int:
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
        serve(settings)
    except ValidationError as exc:
        for error in exc.errors(include_input=False, include_context=False, include_url=False):
            field = ".".join(map(str, error["loc"])) or "access configuration"
            print(f"Invalid {field}: {error['msg']}")
        return 1
    except ValueError as exc:
        print(str(exc))
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
