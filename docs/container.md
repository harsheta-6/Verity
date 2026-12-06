# Container quick start

The image runs one Python 3.13 worker as an unprivileged user. Its build context
includes only the application, benchmark package, project metadata, and README;
local credentials, datasets, Git history, and test files are excluded. The
container runs in production mode, binds to `0.0.0.0:8001`, and checks `/healthz`
without credentials. It requires a dedicated PostgreSQL database configured with
the state and analytics runtime URLs; it is not a database-free container demo.

## Build and run locally

From the repository root in PowerShell:

```powershell
docker build -t verity:local .
Copy-Item deploy/container.env.example deploy/container.env
# Edit deploy/container.env and set a unique operator password of at least 20 characters.
docker run --env-file deploy/container.env -p 127.0.0.1:8001:8001 verity:local
```

Open [http://localhost:8001](http://localhost:8001). The sample origin is for a local-only run. If the
container is exposed beyond loopback, set `VERITY_PUBLIC_ORIGIN` to its canonical
HTTPS origin and keep password authentication enabled. Do not publish the sample
password field empty; set a unique password with at least 20 characters. An
operator label and the request/CSRF token do not authenticate remote users.

The password-protected container MVP serves the synthetic fixture workflow.
Live model mode remains a local workflow, even if provider credentials are
available. Run the versioned fixture seed once against the same database
configuration before starting the service:

```powershell
docker run --rm --env-file deploy/container.env verity:local python -m bench.seed_demo
```

Use a PostgreSQL database dedicated to Verity. Runtime connections should use
the `verity_owner` state role and `verity_analytics` read-only role. Provision
roles and schemas separately with `python -m bench.database --synthetic-only`
in a setup environment that has the database admin credential; never give that
credential to the running application. Do not point setup at an unrelated
database: its permissions are intended for a database dedicated to Verity.

The checked-in example contains placeholders, not usable credentials. Set both
database URLs to the same dedicated database. The hosted fixture workflow does
not require a model key.

## Deployment status

These instructions describe a container build and local run. They do not claim
that an image has been built, a hosted service has been deployed, or a public URL
has been checked. No hosting platform configuration or credentials are included.
