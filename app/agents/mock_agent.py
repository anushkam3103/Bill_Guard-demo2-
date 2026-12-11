import re
from datetime import date
from uuid import uuid4

from app.domain.models import CollectionDraft, CustomerReply, PrebillResult, ReplyKind, ReplyResult
from app.domain.validators import evaluate_prebill_record


class MockAgent:
    """Offline deterministic agent used for tests and the synthetic demo."""

    def prebill(self, record: dict) -> PrebillResult:
        return evaluate_prebill_record(record)

    def collection_drafts(self, records: list[dict]) -> list[CollectionDraft]:
        drafts = []
        for row in records:
            overdue = row["days_overdue"]
            if overdue <= 0:
                continue
            if row.get("last_draft_status") == "pending_approval":
                continue
            if row.get("last_draft_at") and row["last_draft_at"][:10] == date.today().isoformat():
                continue
            promise_date = row["state"].get("promise_date")
            if promise_date and date.fromisoformat(promise_date) >= date.today():
                continue
            if row["state"].get("last_reply_kind") in {"already_paid", "dispute", "query"}:
                continue
            promise_missed = bool(promise_date and date.fromisoformat(promise_date) < date.today())
            delays = row["payment_history"]
            avg_delay = sum(delays) / max(1, len(delays))
            risk = min(
                0.99,
                max(0.1, 0.35 + min(overdue / 120, 0.4) + min(avg_delay / 200, 0.24)),
            )
            if row.get("last_action") == "escalation":
                action, tone = "call_task", "internal"
            elif row.get("last_action") == "firmer_reminder" and (overdue >= 30 or promise_missed):
                action, tone = "escalation", "firm"
            elif row.get("last_action") == "reminder" and (overdue >= 30 or promise_missed):
                action, tone = "firmer_reminder", "direct"
            elif overdue >= 60:
                action, tone = "escalation", "firm"
            elif overdue >= 30:
                action, tone = "firmer_reminder", "direct"
            else:
                action, tone = "reminder", "courteous"
            bucket = (
                "1-30"
                if overdue <= 30
                else "31-60"
                if overdue <= 60
                else "61-90"
                if overdue <= 90
                else "90+"
            )
            dso = round(avg_delay)
            if tone == "internal":
                message = (
                    f"Call task: Contact {row['customer_name']} about invoice {row['invoice_id']} "
                    f"({overdue} days overdue) and record the outcome."
                )
            elif tone == "firm":
                message = (
                    f"Hello {row['customer_name']}, invoice {row['invoice_id']} is {overdue} days "
                    "overdue. Please confirm payment immediately or share any dispute details."
                )
            elif tone == "direct":
                message = (
                    f"Hello {row['customer_name']}, invoice {row['invoice_id']} is {overdue} days "
                    "overdue. Please confirm the expected payment date."
                )
            else:
                message = (
                    f"Hello {row['customer_name']}, our records show invoice {row['invoice_id']} "
                    f"is {overdue} days overdue. Please confirm the expected payment date or let "
                    "us know if you need supporting documents."
                )
            drafts.append(
                CollectionDraft(
                    draft_id=str(uuid4()),
                    customer_id=row["customer_id"],
                    invoice_id=row["invoice_id"],
                    action=action,
                    risk_score=round(risk, 2),
                    days_overdue=overdue,
                    ageing_bucket=bucket,
                    dso_days=dso,
                    message=message,
                    risk_rationale=(
                        f"Payment-history average {avg_delay:.1f} days; "
                        f"{overdue} days overdue; risk score {risk:.2f}."
                    ),
                    calculation_working=(
                        f"Days overdue: today - {row['due_date']} = {overdue}; "
                        f"DSO proxy: average payment delay {avg_delay:.1f}, rounded to {dso}; "
                        f"ageing bucket: {bucket}."
                    ),
                )
            )
        return drafts

    def classify_reply(self, reply: CustomerReply) -> ReplyResult:
        text = reply.text.lower()
        if any(word in text for word in ("dispute", "incorrect", "not agree", "wrong quantity")):
            kind, next_action = ReplyKind.DISPUTE, "rerun_prebill_check"
        elif any(word in text for word in ("already paid", "was paid", "payment sent")):
            kind, next_action = ReplyKind.ALREADY_PAID, "request_remittance_confirmation"
        elif any(word in text for word in ("pay on", "pay by", "promise", "expect to pay")):
            kind, next_action = ReplyKind.PROMISE_TO_PAY, "monitor_promise_to_pay"
        elif any(word in text for word in ("question", "send", "could you", "please confirm")):
            kind, next_action = ReplyKind.QUERY, "prepare_customer_response"
        else:
            kind, next_action = ReplyKind.UNKNOWN, "escalate_for_review"
        date_match = re.search(r"\b(20\d{2}-\d{2}-\d{2})\b", reply.text)
        promise_date = (
            date.fromisoformat(date_match.group(1))
            if date_match and kind == ReplyKind.PROMISE_TO_PAY
            else None
        )
        return ReplyResult(
            reply_id=reply.reply_id,
            classification=kind,
            promise_date=promise_date,
            explanation=f"Reply classified as {kind.value} based on its content.",
            next_action=next_action,
            confidence=0.92 if kind != ReplyKind.UNKNOWN else 0.4,
        )
