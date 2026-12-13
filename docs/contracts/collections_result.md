# Collections runner contract

`CollectionsRunner.run_daily_sweep(as_of_date)` reads only business source CSVs
from `data_improved/` (or the configured `data_dir`): `customers.csv`,
`invoices.csv`, `released_invoices.csv`, `payments.csv`,
`collection_history.csv`, `customer_replies.csv`, and `customer_contacts.csv`.
It does not read `evaluation/` or pass evaluation labels and split columns to
any agent. `released_invoices.csv` is required so invoices held by pre-bill are
never treated as collectible.
An optional `customer_ids` argument limits an evaluation run to selected
customers; only those customer IDs and their source facts are sent to agents.

The runner validates source IDs and relationships before assessment. It
calculates each invoice's outstanding balance as invoice total less payments
received on or before `as_of_date`, and credit sales as released invoice totals
dated within the trailing 365-day window. An invalid/missing source file,
unknown relationship, negative balance, or non-test contact address raises
`CollectionsRunnerError`; the run does not continue with partial source facts.

## Result shape

The method returns a `DailySweepResult`:

| Field | Type | Meaning |
|---|---|---|
| `as_of_date` | `date` | Business date used for all calculations. |
| `customer_outcomes` | `dict[str, SweepOutcome]` | Per-customer validated assessment or an `Escalation`. Customers with no open balance are omitted. |
| `group_outcomes` | `dict[str, GroupSweepOutcome]` | Per-region DSO assessment or an explicit escalation reason. |
| `reply_outcomes` | `tuple[ReplyRunOutcome, ...]` | Classification and non-sending follow-up route for each reply received on or before the business date. |
| `promise_outcomes` | `tuple[PromiseFollowupOutcome, ...]` | Previously tracked promises that are now paid, missed, or need review. |
| `draft_outcomes` | `tuple[DraftRunOutcome, ...]` | Persisted pending reminder/query draft IDs or clear drafting escalation reasons. |
| `call_tasks` | `tuple[CallTask, ...]` | Internal call tasks for owner review; no call is placed. |
| `ranked_customer_ids` | `tuple[str, ...]` | Non-escalated verified accounts ordered by risk score, then balance. |
| `customer_contacts` | `dict[str, CustomerContact]` | Validated test-inbox contact details keyed by customer ID. |

An accepted customer assessment contains:

| Field | Type | Meaning |
|---|---|---|
| `customer_id`, `region` | `str` | Source customer identity and group. |
| `as_of_date` | `date` | Date used to calculate invoice ageing. |
| `invoices` | `list[InvoiceAgeing]` | Each open invoice ID, whole days overdue, bucket, and outstanding amount. |
| `total_outstanding`, `dso_days` | `Decimal` | Account balance and DSO, independently checked against source facts. |
| `risk_score` | `int` | Model-reported score from 0 to 100. |
| `next_action` | `ActionType` | `no_action`, `reminder`, `firm_reminder`, `escalation`, `call_task`, or `human_review`. |
| `reason`, `calculation_working` | `str` | Model explanation and calculation notes. |
| `confidence` | `float` | Model confidence in the range 0–1. |
| `check_status` | `CheckStatus` | Set by the application, never trusted from model output. |

An accepted group assessment contains `region`, `as_of_date`,
`total_outstanding`, `credit_sales_365d`, `dso_days`, `calculation_working`,
`confidence`, and application-computed `check_status`. The model is not asked
to supply `check_status`.
The ranked list includes non-escalated, checked assessments and orders them by
descending risk score, descending balance, then customer ID.

Each reply result contains `reply_id`, an optional `ReplyClassification`, a
`ReplyHandlingAction`, a reason, and an optional draft ID. Supported routes
include `prebill_recheck`, `wait_for_promise`, `payment_verified`,
`verify_payment`, `draft_query_response`, `reassess_account`, `no_action`, and
`human_review`. A dispute runs the pre-bill recheck; “already paid” is only
accepted when read-only payment records confirm full payment. Promises earlier
than the reply date or more than 60 days after it are escalated for review.
Replies that complete handling are persisted by ID and are not classified again.

## Safety and integration boundary

The runner seeds historical completed actions idempotently in `PaymentTracker`,
records validated disputes/promises through `CustomerReplyHandler`, and applies
`CollectionsPolicy` after the independent check. Verified invoices at least 60
days overdue require escalation; open disputes pause collection messages and
call tasks; repeated invoice/action steps are blocked; tracker failures fail
closed to human review. Expired promises trigger reassessment only when the
invoice remains unpaid.

The runner may create and persist test-inbox drafts, but they remain pending
owner approval. It never sends messages, releases invoices, or marks an
invoice paid without a matching payment record. `record_message_delivery()`
must only be called by a trusted external sender after successful delivery; it
then marks the draft sent and records its completed collection action.
Pending and approved collection drafts are reused rather than duplicated;
query-response drafts are keyed to the inbound reply ID.

The draft store still accepts the owner email as a method argument; callers
must pass an authenticated identity. No authenticated review API is provided
by this package. The existing Stage 1 API accepts an owner email in the request
body, so it is not a secure authentication boundary.

`scripts/run_collections_sweep.py` runs one sweep and can be invoked daily by
Windows Task Scheduler. `scripts/evaluate_collections.py` evaluates held-out
customers without passing their labels to agents. Reminder cadence beyond the
60-day escalation threshold remains subject to business-owner approval.
