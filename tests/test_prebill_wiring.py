from app.agents.llm_prebill_agent import LLMPrebillAgent
from app.config import PROJECT_ROOT
from app.services.orchestrator import PrebillOrchestrator
from app.services.repository import Repository


def make_repository(tmp_path):
    repository = Repository(tmp_path / "test.db")
    repository.seed_from_files(PROJECT_ROOT / "data_improved")
    return repository


def test_record_has_other_invoices_on_the_same_po(tmp_path):
    record = make_repository(tmp_path).get_invoice("INV-0001")
    ids = {item["invoice_id"] for item in record["related_invoices"]}
    assert "INV-0002" in ids
    assert "INV-0001" not in ids


def test_released_invoice_stays_released_after_recheck(tmp_path):
    repository = make_repository(tmp_path)
    orchestrator = PrebillOrchestrator(repository)
    orchestrator.check_invoice("INV-0001")
    repository.approve_invoice("INV-0001", "owner@example.test", None)
    orchestrator.check_invoice("INV-0001")
    statuses = {row["invoice_id"]: row["status"] for row in repository.list_invoices(limit=500)}
    assert statuses["INV-0001"] == "released"


def test_env_variable_selects_llm_agent(tmp_path, monkeypatch):
    monkeypatch.setenv("PREBILL_AGENT", "llm")
    orchestrator = PrebillOrchestrator(Repository(tmp_path / "test.db"))
    assert isinstance(orchestrator.agent, LLMPrebillAgent)
