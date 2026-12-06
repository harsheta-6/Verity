import json
import re
from dataclasses import replace

import httpx

from app.config import Settings
from app.models import ExtractedClaims
from app.providers import ChatCompletionProvider
from bench.analyst_cases import CASE_BY_ID
from bench.claim_cases import annotation, number

NAMES = (
    "retry_browser_demo",
    "retry_west_demo",
    "retry_prose_demo",
    "retry_exhausted_demo",
    "retry_last_attempt_demo",
    "retry_clean_demo",
    "retry_query_error_demo",
    "retry_causal_demo",
)


class RetryFixtures:
    def __init__(self, settings, name="retry_west_demo"):
        if name not in NAMES:
            raise ValueError("Unknown retry fixture")
        self.settings, self.name = settings, name
        self.case = replace(CASE_BY_ID["west_revenue"], id=name)
        if name == "retry_browser_demo":
            self.case = replace(
                self.case,
                question=self.case.question
                + " Why did it drop, and should we alert the regional lead?",
            )
        self.requests = []
        self.index = -1

    def _draft(self, role, output, context):
        if output == "SqlDraft" and role == "analyst":
            self.index += 1
            feedback = context.get("verifier_feedback")
            if (self.index == 0) != (feedback is None):
                raise AssertionError("Retry analyst feedback was not supplied at the right attempt")
            if feedback is not None and not any(
                feedback.get(key)
                for key in ("claims", "findings", "analysis_error", "extraction_error")
            ):
                raise AssertionError("Retry feedback omitted the verifier's diagnostics")
            if self.name in ("retry_west_demo", "retry_exhausted_demo") and (
                self.index == 0 or self.name == "retry_exhausted_demo"
            ):
                return {"sql": self.case.sql.replace("o.status='completed' AND ", "")}
            if self.name == "retry_query_error_demo" and self.index == 0:
                return {"sql": "DELETE FROM orders"}
            return {"sql": self.case.sql}
        if output == "SqlDraft" and role == "rederiver":
            if set(context) != {"question", "schema"}:
                raise AssertionError("Re-deriver received retry history")
            return {"sql": self.case.sql}
        if output == "NarrativeDraft" and role == "analyst":
            sentences = []
            drift = (
                self.name in ("retry_prose_demo", "retry_browser_demo") and self.index == 0
            ) or (self.name == "retry_last_attempt_demo" and self.index < 2)
            for month, amount in context["query"]["result_rows"]:
                label = {"2025-05": "May", "2025-06": "June"}[month]
                value = 1900000 if drift and month == "2025-06" else int(amount)
                sentences.append(f"West revenue was {value:,} cents in {label} 2025.")
            if self.name in ("retry_causal_demo", "retry_browser_demo") and self.index == 0:
                sentences.append("The drop was caused by pricing.")
            return {
                "text": " ".join(sentences),
                "caveats": ["Scripted retry fixture; live model reasoning is untested."],
            }
        if output == "ExtractedClaims" and role == "extractor":
            if set(context) != {"narrative", "query"}:
                raise AssertionError("Extractor received retry history")
            text, rows = context["narrative"], context["query"]["result_rows"]
            parts = []
            for match in re.finditer(r"[^.]+\.", text):
                sentence = match[0].strip()
                if "caused" in sentence:
                    parts.append((sentence, "causal", []))
                else:
                    month = "2025-05" if "May" in sentence else "2025-06"
                    row = next(index for index, value in enumerate(rows) if value[0] == month)
                    token = re.search(r"[\d,]+(?= cents)", sentence)[0]
                    parts.append((sentence, "numeric", [number(token, [(row, 1)], "usd_cents")]))
            return annotation(text, parts).model_dump(mode="json")
        raise AssertionError("Unexpected retry fixture provider request")

    def provider(self, role):
        def respond(request):
            body = json.loads(request.content)
            output = body["response_format"]["json_schema"]["name"]
            context = json.loads(body["messages"][-1]["content"])
            self.requests.append({"role": role, "output": output, "context": context})
            content = self._draft(role, output, context)
            if output == "ExtractedClaims":
                ExtractedClaims.model_validate(content)
            return httpx.Response(
                200,
                json={
                    "choices": [
                        {"finish_reason": "stop", "message": {"content": json.dumps(content)}}
                    ]
                },
            )

        config = Settings(
            **(
                self.settings.model_dump()
                | {
                    "model_api_key": "retry-fixture-not-a-key",
                    "model_base_url": "https://retry.invalid/v1",
                    "model_name": f"retry-{role}-fixture",
                }
            )
        )
        return ChatCompletionProvider(config, transport=httpx.MockTransport(respond))
