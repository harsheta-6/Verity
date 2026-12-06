# Native Python hosting on Render

This Blueprint describes a native Python web service. It installs the project
with `pip install .`, seeds the synthetic demo on startup, and starts one
application process using Render's assigned port. It declares no database or
paid resources. The service expects an external PostgreSQL database configured
with separate `verity_owner` state and `verity_analytics` read-only runtime URLs.

## Before creating the Render service

1. Create a dedicated PostgreSQL database reachable from Render. Provision its
   schemas and restricted runtime roles separately using the database admin
   credential; do not provide that credential to the web service. The setup
   command is `python -m bench.database --synthetic-only`. The local PostgreSQL
   helper bound to `127.0.0.1` is not reachable by a hosted service.
2. Commit and push the reviewed repository changes yourself so the repository
   Render reads contains `render.yaml` and the application code.
3. In Render, create a Blueprint from that repository. The Blueprint prompts for
   both database URLs and generates an operator password. Supply URLs for the
   same dedicated database, using the `verity_owner` and `verity_analytics`
   logins respectively. Keep admin and model credentials out of the service.

Render's native FastAPI instructions use a Python web service and a command that
binds to `0.0.0.0` on the assigned port. Render exposes that port as `PORT`; the
Blueprint passes it to Verity's `VERITY_PORT` setting and sets the canonical
public origin from `RENDER_EXTERNAL_URL`. The Blueprint also sets the health
check path and disables automatic deploys, so later repository updates require
an explicit deploy action. See Render's [FastAPI deployment guide](https://render.com/docs/deploy-fastapi),
[Blueprint specification](https://render.com/docs/blueprint-spec),
[environment variable reference](https://render.com/docs/environment-variables),
and [Python version guidance](https://render.com/docs/python-version).

The state database allows one API worker at a time. Stop the old worker before
replacing it; overlapping rolling instances cannot both acquire its advisory lock.
The initial service creation and the replacement procedure still need validation
against an authorized hosting account. PostgreSQL setup also requires permission
to create and administer Verity's restricted roles; provider-specific permissions
must be checked before provisioning.

The hosted service is the password-protected synthetic fixture MVP. Live model
mode remains a local workflow. The Blueprint does not provision PostgreSQL or
an admin setup environment. No service has been created and no hosted URL has
been tested by this guide.
