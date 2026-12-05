"""Scripted claim extraction contracts plus real PostgreSQL ledger acceptance."""

import argparse
import asyncio
import json
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from app.agents.analyst import Analyst
from app.agents.extractor import ClaimExtractor
from app.agents.rederive import Rederiver
from app.claims.service import ClaimReviewer
from app.config import Settings, get_settings
from app.ledger import Ledger, LedgerError
from app.logging import configure_logging, run_context
from app.models import ExtractedClaims
from app.sandbox.executor import SandboxedExecutor
from app.schema import SchemaError, SchemaInspector
from app.verify.models import ComparisonResult, Tier1Assessment
from app.verify.numeric import match_claim
from app.verify.tier1 import Tier1Verifier
from bench.claim_cases import claim_cases, demo_case, fixture_provider


async def check_corpus(settings: Settings) -> list[dict]:
    records = []
    for case in claim_cases():
        query = case.query()
        with run_context(query.run_id):
            async with fixture_provider(settings, extraction=case.extraction) as provider:
                claims = await ClaimExtractor(provider).extract(case.paragraph, query)
        for claim, expected in zip(claims, case.extraction.claims, strict=True):
            if (
                claim.text != expected.text
                or claim.type != expected.type
                or claim.source_span != expected.source_span
                or claim.assertions != expected.assertions
                or claim.labels != expected.labels
            ):
                raise AssertionError(f"Extraction contract drift: {case.id}")
        assessment = Tier1Assessment(
            primary_query_id=query.id,
            decision="pass",
            comparison=ComparisonResult(
                status="agreed", reason="Assumed passing unit-test control"
            ),
        )
        verdicts = [match_claim(claim, query, case.dataset, assessment) for claim in claims]
        if tuple(verdict.status for verdict in verdicts) != case.expected:
            raise AssertionError(f"Numeric verdict drift: {case.id}")
        records.append(
            {
                "case": case.id,
                "paragraph": case.paragraph,
                "evidence_mode": "hand_authored_result_fixture",
                "query_checks": "assumed_pass_for_matcher_unit_test",
                "claims": [
                    {
                        "text": claim.text,
                        "type": claim.type,
                        "source_span": claim.source_span.model_dump(),
                        "assertions": [item.model_dump() for item in claim.assertions],
                        "expected_status": expected,
                        "status": verdict.status,
                        "reason": verdict.reason,
                    }
                    for claim, verdict, expected in zip(
                        claims, verdicts, case.expected, strict=True
                    )
                ],
                "expected_extraction_matched": True,
            }
        )
    return records


async def full_run(settings, *, omit_causal=False):
    ledger = Ledger(settings.database_url)
    await asyncio.to_thread(ledger.initialize)
    inspector = SchemaInspector(settings.analytics_database_url)
    executor = SandboxedExecutor(settings.analytics_database_url)
    case, extraction = demo_case()
    if omit_causal:
        extraction = ExtractedClaims(claims=extraction.claims[:2])
    async with (
        fixture_provider(settings, case=case, extraction=extraction) as provider,
        fixture_provider(settings, case=case, extraction=extraction) as rederive_provider,
    ):
        result = await Analyst(
            provider, inspector, executor, ledger, provider_mode="fixture"
        ).analyze(case.question, case.dataset)
        if result.run.status != "completed":
            raise AssertionError("Claim fixture analyst did not complete")
        reviewer = ClaimReviewer(
            ClaimExtractor(provider),
            Tier1Verifier(Rederiver(rederive_provider, executor)),
            inspector,
            ledger,
            mode="fixture",
        )
        reviewed = await reviewer.review(result.run.id)
        if await reviewer.review(result.run.id) != reviewed:
            raise AssertionError("Repeated claim review was not idempotent")
    if ledger.get(result.run.id) != reviewed:
        raise AssertionError("Claim ledger did not round-trip")
    snapshot = ledger.get_review(result.run.id)
    if snapshot.claims != reviewed.claims or snapshot.verdicts != reviewed.verdicts:
        raise AssertionError("Typed review snapshot did not round-trip")
    if len(reviewed.claims) != len(reviewed.verdicts):
        raise AssertionError("A claim has no verdict")
    expected = ["unverifiable"] if omit_causal else ["supported", "contradicted", "unverifiable"]
    if [v.status for v in reviewed.verdicts] != expected:
        raise AssertionError("Unexpected full-run claim verdicts")
    if reviewed.verification_status != (
        "claim_checks_failed" if omit_causal else "mechanical_claims_checked"
    ):
        raise AssertionError("Unexpected review completion state")
    return reviewed


async def check(settings):
    corpus = await check_corpus(settings)
    completed = await full_run(settings)
    fallback = await full_run(settings, omit_causal=True)
    return {
        "phase": 4,
        "passed": True,
        "checked_at": datetime.now(UTC).isoformat(),
        "model_mode": "scripted_http_fixture",
        "live_model_validation": "deferred_by_user",
        "extraction_accuracy_measured": False,
        "scope": "Extraction contracts and deterministic numeric checks; semantic judging pending",
        "paragraphs": len(corpus),
        "claims": sum(len(case["claims"]) for case in corpus),
        "verdict_totals": dict(
            Counter(claim["status"] for case in corpus for claim in case["claims"])
        ),
        "corpus": corpus,
        "postgres_full_run": {
            "database": "real_postgresql",
            "persisted_and_reloaded": True,
            "repeated_review_idempotent": True,
            "analysis": completed.model_dump(mode="json"),
        },
        "omission_failure": {
            "database": "real_postgresql",
            "persisted_and_reloaded": True,
            "whole_narrative_retained": True,
            "analysis": fallback.model_dump(mode="json"),
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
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
            )
            if value is not None
        ],
    )
    try:
        report = asyncio.run(check(settings))
    except (AssertionError, ValueError, LedgerError, SchemaError) as exc:
        print(f"Phase 4 fixture acceptance failed ({type(exc).__name__}); credentials omitted.")
        return 1
    rendered = json.dumps(report, indent=2) + "\n"
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(rendered, encoding="utf-8")
    print(rendered, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
