from app.retry.models import ClaimFeedback, FeedbackFinding, VerifierFeedback


def build_feedback(analysis, review):
    truncated = False

    def bound(value, limit=1000):
        nonlocal truncated
        if value is None:
            return None
        raw = value.encode("utf-8")
        if len(raw) > limit:
            truncated = True
            return raw[:limit].decode("utf-8", errors="ignore")
        return value

    primary = next((query for query in analysis.queries if query.role == "primary"), None)
    findings = list(review.assessment.findings) if review and review.assessment else []
    if review:
        findings += [
            finding
            for route in review.routes
            for item in route.statistics
            for finding in item.findings
        ]
    unresolved = [
        (claim, verdict)
        for claim, verdict in zip(analysis.claims, analysis.verdicts, strict=True)
        if verdict.status != "supported"
    ]
    feedback = VerifierFeedback(
        source_run_id=analysis.run.id,
        verification_status=analysis.verification_status,
        previous_sql=bound(primary.sql, 20000) if primary else None,
        analysis_error=bound(analysis.error),
        extraction_error=bound(analysis.claim_review_error),
        findings=[
            FeedbackFinding(code=bound(finding.code, 128), reason=bound(finding.reason))
            for finding in findings[:20]
        ],
        claims=[
            ClaimFeedback(
                claim_id=claim.id,
                text=bound(claim.text),
                status=verdict.status,
                reason=bound(verdict.reason),
            )
            for claim, verdict in unresolved[:20]
        ],
        omitted_findings=max(0, len(findings) - 20),
        omitted_claims=max(0, len(unresolved) - 20),
    )
    feedback.truncated = truncated or bool(feedback.omitted_findings or feedback.omitted_claims)
    return feedback
