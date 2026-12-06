# Runtime configuration and deployment

The primary runtime is Python. Docker is optional; there is no Docker installation
or container-creation step required for local use or the native hosting path.
The code, fixture checks and local browser behavior are separate from live hosting.

## Start without Docker

With the existing local database and environment configured, stop the previous
workspace server before creating the saved demo:

```powershell
.\.venv\Scripts\python.exe -m bench.local_postgres start
.\.venv\Scripts\python.exe -m bench.seed_demo
.\.venv\Scripts\python.exe -m app.runtime
```

Open [the local workspace](http://127.0.0.1:8001). **Open saved demo** restores the
two-attempt example, its original contradicted amount and causal caveat, corrected
numeric findings, blocked and released alerts, stable reports and pending high-risk
ticket. A visitor can also start a new scripted analysis through the same pipeline.
No model API key is needed for this fixture workflow.

Seeding is explicit and versioned. Repeated calls reuse the saved job rather than
creating new demonstrations or resetting action decisions. No seed is approved
automatically. Operator decisions after seeding remain part of the immutable audit
history. To seed a new version, stop the API first so it does not compete with a
second background worker.

## Failure behavior

Safe provider categories survive into saved progress and the visible error panel:
rate limiting, model timeout, unavailable provider, authentication/request errors
and malformed output. A bounded Retry-After suggestion can be displayed for rate
limits. SQL timeouts and capped results carry actionable messages. Ambiguous and
unanswerable fixture questions remain unsupported; they do not become approved
actions.

`VERITY_WORKFLOW_TIMEOUT_SECONDS` bounds a background workflow (default 120,
maximum 600 seconds). Cancellation settles in-flight SQL and evidence persistence
before terminal status is recorded. The timeout is not a reason to discard an
attempt. Total elapsed time can exceed the deadline while already-started database
work settles. A workflow may finish its retry budget with `completed` job status and
an `exhausted` verification session; its visible diagnostic and verdicts explain
why this is not a supported answer.

All existing SELECT restrictions, result limits, verifier routing, causal
abstention, retry limits and action gates still run. Failed model responses do
not grant permission to bypass a check.

## Caching

The schema cache holds at most 32 serialized descriptions for 60 seconds. Its
identity includes the analytics connection scope and full dataset definition.
The live model cache holds at most 128 schema-valid response strings for 300
seconds. Each value is limited to 64 KiB. Expiration and least-recently-used
eviction bound storage; caches disappear when the process stops.

Model cache identity includes the provider endpoint, credential scope, model,
purpose, complete prompt/system instructions and structured output schema. Cache
hits return detached validated objects. Analyst, re-deriver, extractor and judge
contexts remain distinct. Provider failures and scripted retry dispatch are not
cached. Cached SQL drafts still execute through the sandbox against current data;
verification and action gating remain fresh. This is not query-result caching.
Structured judge responses can be reused only when their complete evidence and
instructions match the same role, model and credential scope.

The core provider/inspector expose opt-in caches; API live workflows and the live
analysis CLI select the proper purpose. The fixture demonstration does not measure
live response quality or cache hit rates of real models.

## Protected Python service

Local defaults bind to `127.0.0.1:8001`. To bind outside loopback, configure:

| Setting | Requirement |
| --- | --- |
| `VERITY_BIND_HOST` | `0.0.0.0` for a hosted Python service. |
| `VERITY_PORT` | The port assigned by the host. |
| `VERITY_ACCESS_MODE` | `password`. |
| `VERITY_PUBLIC_ORIGIN` | Canonical HTTPS origin; HTTP is allowed only for loopback development. |
| `VERITY_OPERATOR_USERNAME` | A simple operator name, default `operator`. |
| `VERITY_OPERATOR_PASSWORD` | A unique secret of at least 20 characters. |

Password mode requires HTTP Basic authentication for the workspace, assets, API
and report routes. Only a minimal `/healthz` response is public. Host validation,
canonical Origin checks and the existing request token still apply; forwarded
headers are not blindly trusted. Password mode is a fixture-only deployment
boundary. It does not enable live model work, even if a model key is inherited.

This runtime supports trusted operators sharing a demonstration, not anonymous users
with private per-user workspaces. The actor label on an approval remains an audit
label. Use HTTPS for hosted access, restricted state/analytics database credentials
and a direct or session-pooled state connection for the single-worker advisory
lock. Keep database administration credentials out of the service environment.

## Native hosting

[The native hosting guide](native-hosting.md) and `render.yaml` prepare a Python
service on Render without Docker. The service builds the Python package, restores
the idempotent fixture seed and starts the protected runtime. Deployments are
manual; configure the hosting service with its required secrets and database access.

Creating a hosted URL still requires an authenticated hosting account and a
reachable, provisioned PostgreSQL database. The local database at `127.0.0.1:55432`
cannot be used from a remote service. A hosted deployment requires a reachable
PostgreSQL service, hosting credentials and environment configuration. Native
Python hosting removes the Docker requirement.
See the [container guide](container.md) for container deployment instructions.

## Validation

Run the runtime validation command:

```powershell
.\.venv\Scripts\python.exe -m bench.check_runtime
```

Runtime validation uses scripted fixtures and the configured PostgreSQL database.
Live model quality and hosted deployment behavior are not measured by this check.
