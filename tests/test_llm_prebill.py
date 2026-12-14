from agents.collections.llm_client import FakeLLMClient
from app.agents.llm_prebill_agent import LLMPrebillAgent
 
RECORD = {"invoice_id": "INV-1", "labels": [], "po": {"lines": []}}
 
 
def answer(**changes):
    base = {
        "invoice_id": "INV-1", "decision": "passed", "severity": "none",
        "explanation": "ok", "variances": [], "draft_fix": "None",
        "calculated_total": "100.00", "calculation_working": "1 x 100 = 100",
        "confidence": 0.9, "independently_verified": False,
    }
    return {**base, **changes}
 
 
def run(*responses):
    return LLMPrebillAgent(FakeLLMClient(responses)).run(RECORD)
 
 
def test_two_matching_answers_pass():
    result = run(answer(), answer())
    assert result.decision == "passed"
    assert result.independently_verified
 
 
def test_disagreement_is_held():
    assert run(answer(), answer(calculated_total="90.00")).decision == "needs_review"
 
 
def test_invalid_answer_is_held():
    assert run({"hello": "world"}).decision == "needs_review"
 
 
def test_model_failure_is_held():
    assert run().decision == "needs_review"
 
 
def test_passed_with_variances_is_held():
    bad = answer(variances=[{"code": "price_mismatch", "description": "x", "severity": "high"}])
    assert run(bad, bad).decision == "needs_review"
