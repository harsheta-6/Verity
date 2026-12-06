import asyncio
import logging
from hashlib import sha256

from app.agents.extractor import ClaimExtractor, ExtractionError
from app.async_tasks import complete_on_cancel
from app.claims.contracts import ClaimReview
from app.datasets import get_dataset
from app.ledger import Ledger, LedgerError
from app.logging import run_context
from app.models import Claim, EvidenceReference, TextSpan, Verdict
from app.providers import ProviderError
from app.verify.numeric import match_claim

logger = logging.getLogger(__name__)


class ClaimReviewer:
    def __init__(
        self,
        extractor: ClaimExtractor,
        verifier,
        inspector,
        ledger: Ledger,
        *,
        mode: str,
        router=None,
    ) -> None:
        self.extractor = extractor
        self.verifier = verifier
        self.inspector = inspector
        self.ledger = ledger
        self.mode = mode
        self.router = router

    async def review(self, run_id):
        analysis = await asyncio.to_thread(self.ledger.get, run_id)
        if analysis is None or analysis.run.status != "completed" or analysis.narrative is None:
            raise LedgerError("Claim checks require a completed analysis with a narrative")
        if analysis.verification_status != "not_run":
            return analysis
        if analysis.provider_mode != self.mode:
            raise LedgerError("Fixture and live review modes cannot be mixed")
        primary = next((query for query in analysis.queries if query.role == "primary"), None)
        if primary is None:
            raise LedgerError("No primary query is available")
        dataset = get_dataset(analysis.run.dataset)
        narrative = analysis.narrative.text
        with run_context(run_id):
            logger.info("claims.review.started")
            schema = await asyncio.to_thread(self.inspector.inspect, dataset)
            checked = await self.verifier.verify(analysis.run.question, dataset, schema, primary)
            error = None
            try:
                claims = await self.extractor.extract(narrative, primary)
            except (ProviderError, ExtractionError) as exc:
                logger.warning("claims.extraction_failed", extra={"error_type": type(exc).__name__})
                error = "claim_extraction_failed: narrative retained as an unverifiable fallback"
                claims = [
                    Claim(
                        run_id=run_id,
                        text=narrative,
                        type="other",
                        linked_query=primary.id,
                        source_span=TextSpan(start=0, end=len(narrative)),
                    )
                ]
            verdicts, routes, statistical_queries = [], [], []
            for claim in claims:
                if error:
                    verdict = Verdict(
                        claim_id=claim.id,
                        tier=1,
                        status="unverifiable",
                        confidence=0.0,
                        reason=error,
                    )
                elif self.router is not None:
                    routed = await self.router.verify(claim, primary, dataset, checked.assessment)
                    routes.append(routed.route)
                    statistical_queries.extend(routed.queries)
                    verdict = routed.route.final
                else:
                    verdict = match_claim(claim, primary, dataset.id, checked.assessment)
                if verdict.status == "supported" and checked.rederived is not None:
                    verdict.evidence_refs.append(EvidenceReference(query_id=checked.rederived.id))
                verdicts.append(verdict)
            review = ClaimReview(
                run_id=run_id,
                primary_query_id=primary.id,
                narrative_sha256=sha256(narrative.encode()).hexdigest(),
                extraction_mode=self.mode,
                status="failed" if error else "complete",
                claims=claims,
                verdicts=verdicts,
                assessment=checked.assessment,
                rederived=checked.rederived,
                routes=routes,
                statistical_queries=statistical_queries,
                error=error,
            )
            await complete_on_cancel(asyncio.to_thread(self.ledger.save_review, review))
            logger.info("claims.review.completed")
            return await asyncio.to_thread(self.ledger.get, run_id)
