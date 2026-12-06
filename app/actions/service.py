import asyncio

from app.actions.models import ActionRequest, DraftAttempt
from app.actions.policy import evidence_digest, gate_reasons, proposal_key, render_payload, risk_for
from app.actions.store import ActionConflict, ActionError
from app.async_tasks import complete_on_cancel


class ActionService:
    def __init__(self, store, drafter, *, mode, adversary=None):
        if mode not in ("fixture", "live"):
            raise ValueError("Unknown action provider mode")
        self.store, self.drafter, self.adversary, self.mode = store, drafter, adversary, mode

    async def propose(self, run_id, request):
        request = ActionRequest.model_validate(request.model_dump())
        source = await asyncio.to_thread(self.store.load_source, run_id)
        if source.analysis.provider_mode != self.mode:
            raise ActionError("Fixture and live action modes cannot be mixed")
        source_sha = evidence_digest(source)
        existing = await asyncio.to_thread(
            self.store.by_key, proposal_key(run_id, request, source_sha)
        )
        if existing:
            if existing.request.supersedes_action_id != request.supersedes_action_id:
                raise ActionConflict("Existing action has different correction provenance")
            return existing
        preliminary = gate_reasons(request, source, require_adversarial=False)
        adversarial = None
        if preliminary:
            attempt = DraftAttempt(state="skipped")
        elif self.drafter is None:
            attempt = DraftAttempt(state="failed", error="drafter_unavailable")
        else:
            attempt = await self.drafter.draft(request, source)
        payload, errors = render_payload(request, source, attempt)
        if (
            not preliminary
            and not errors
            and attempt.state == "drafted"
            and risk_for(request) == "high"
            and self.adversary is not None
        ):
            adversarial = await self.adversary.verify(request, payload, source)
        return await complete_on_cancel(
            asyncio.to_thread(
                self.store.create, run_id, request, attempt, adversarial, source_sha, mode=self.mode
            )
        )
