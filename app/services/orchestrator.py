import os
from typing import Any
 
from app.agents.llm_prebill_agent import LLMPrebillAgent
from app.agents.prebill_agent import PrebillAgent
from app.services.repository import Repository
 
 
class PrebillOrchestrator:
    """Runs Stage 1 checks and persists review decisions."""
 
    def __init__(self, repository: Repository, agent: Any | None = None):
        self.repository = repository
        if agent is None:
            # PREBILL_AGENT=llm switches to the model once Foundry is set up.
            use_llm = os.getenv("PREBILL_AGENT", "rules") == "llm"
            agent = LLMPrebillAgent() if use_llm else PrebillAgent()
        self.agent = agent
 
    def check_invoice(self, invoice_id: str) -> dict[str, Any]:
        record = self.repository.get_invoice(invoice_id)
        if record is None:
            raise KeyError(invoice_id)
        result = self.agent.run(record).model_dump(mode="json")
        self.repository.save_prebill(invoice_id, result)
        return result
 