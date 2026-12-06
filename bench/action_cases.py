import json

import httpx

from app.config import Settings
from app.providers import ChatCompletionProvider


def action_provider(settings, role, *, outcome="clear", requests=None, mutate=None):
    def respond(request):
        body = json.loads(request.content)
        context = json.loads(body["messages"][-1]["content"])
        if requests is not None:
            requests.append({"role": role, "body": body, "context": context})
        if role == "drafter":
            if set(context) != {"kind", "target", "claims", "dataset", "source_sql"}:
                raise AssertionError("Action draft received unexpected context")
            template = {
                "internal_note": "record",
                "alert": "request_review",
                "ticket": "investigate",
                "scheduled_query": "follow_up",
            }[context["kind"]]
            content = {
                "template": template,
                "evidence_claim_ids": [claim["id"] for claim in context["claims"]],
            }
            if context["kind"] == "scheduled_query":
                content["followup_sql"] = context["source_sql"]
        else:
            if set(context) != {"action", "claims", "question", "queries"}:
                raise AssertionError("Adversary received prior verifier or approval context")
            content = {
                "outcome": outcome,
                "confidence": 0.95,
                "reason": "Scripted adversarial contract fixture; live reasoning is unmeasured.",
                "issues": ["Fixture concern requires review"] if outcome == "concerns" else [],
                "checked_claim_ids": [claim["id"] for claim in context["claims"]],
                "evidence_refs": [{"query_id": context["queries"][0]["id"]}],
            }
        if mutate:
            content = mutate(content)
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(content)}}]
            },
        )

    config = Settings(
        **(
            settings.model_dump()
            | {
                "model_api_key": "action-fixture-not-a-key",
                "model_base_url": "https://action-fixture.invalid/v1",
                "model_name": f"scripted-action-{role}",
                "model_max_attempts": 1,
            }
        )
    )
    return ChatCompletionProvider(config, transport=httpx.MockTransport(respond))
