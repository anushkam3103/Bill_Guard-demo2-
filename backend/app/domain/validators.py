from app.domain.models import InvoiceEvidence, PrebillResult


def validate_prebill_output(
    result: PrebillResult, evidence: InvoiceEvidence
) -> PrebillResult:
    result.independently_verified = False
    if not evidence.acceptance_received:
        result.decision = "flagged"
        result.severity = "high"
    return result
