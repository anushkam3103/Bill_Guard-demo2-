# Collections demo script

Covers the Collections part of the brief's demo: a 60-day overdue account
escalated, a customer promise-to-pay changing the plan, and a dispute going back
through the pre-bill check. Nothing is ever sent: every message stays a draft
waiting for the owner.

The accounts below come from the generated dataset (business date 2026-05-10).
If the data is regenerated with different settings, re-pick the accounts from
`data_improved/evaluation/ground_truth_ageing.csv` and `customer_replies.csv`.

## Before you start

- A working model connection: `LLM_ENDPOINT`, `LLM_API_KEY` and `LLM_MODEL` set
  (Azure AI Foundry details come from the model owner). Never type keys on
  screen or commit them.
- `APPROVAL_OWNER_EMAIL` set to the named owner, and `COLLECTIONS_TEST_INBOX`
  set to the team test inbox.
- Fresh data: `python scripts/generate_collections_data.py`
- A clean memory so earlier test runs do not change the result. Point
  `DATABASE_PATH` at a new, empty file for the demo session.

## Run the sweep

    python -m scripts.run_collections_sweep --as-of-date 2026-05-10 --output reports\collections_sweep.json

Always pass `--as-of-date`; without it the script uses today's real date and the
ageing no longer matches the dataset. Open `reports\collections_sweep.json` and
find the customers below.

## Scenario 1: a 60-day overdue account is escalated

Account: **CUST-0006**, invoice **INV-0119**, 71 days overdue (bucket 61-90).

Show:
1. `customer_outcomes` for CUST-0006: days overdue, bucket, total outstanding and
   DSO, with the model's `calculation_working`.
2. `check_status` is `verified`: the independent checker recomputed the same
   figures.
3. `next_action` is `escalation`. Policy requires escalation at 60 days or more.
4. Past reminder and firm reminder are already in memory, so neither is repeated.
5. The account appears in `ranked_customer_ids` and a pending draft exists in
   `draft_outcomes`. Status is `pending_approval`, addressed to the test inbox.

Message to the audience: the model did the maths, code checked it, policy decided
the escalation, and a person still has to approve anything that goes out.

## Scenario 2: a customer promise changes the plan

Part A, a promise that is still open: **CUST-0004**, invoice **INV-0244**
(56 days overdue). The customer wrote on 2026-04-29 promising payment by
2026-05-16. In `reply_outcomes` the reply is classified `promise_to_pay` with
the promised date, and the route is `wait_for_promise`. The account is not
chased again while that promise is open.

Part B, a promise that was missed: **CUST-0011**, invoice **INV-0276**
(89 days overdue). The customer promised payment by 2026-05-06, which has
passed and the invoice is still unpaid. Look at `promise_outcomes`: the promise
is marked missed and the account is reassessed and moved to the next step
instead of waiting.

## Scenario 3: a dispute goes back through pre-bill

Account: **CUST-0003**, invoice **INV-0173**. The customer replied on
2026-04-29 that freight was charged although the contract includes it.

Show:
1. The reply is classified `dispute`.
2. The route is `prebill_recheck`: the invoice is sent back through the Stage 1
   pre-bill check.
3. The dispute is stored in memory, so reminders and call tasks for this
   customer are paused while it is open.

Note: the re-check result comes from the Stage 1 logic on the invoice's real
data. The point of the demo is the route and the pause, not a particular
re-check result.

## Approval step (when the review screen exists)

Open the pending drafts, approve one as the named owner, and show that approval
is recorded with the owner's name. Sending happens in a separate trusted step
that is not part of this module.

## Questions to be ready for

- Who does the arithmetic? The model, then independent code checks it.
- Can it send an email? No. Drafts only, and only to the test inbox.
- What happens if the model is wrong or unsure? The case goes to a person with
  the reason.
- How is repetition avoided? Completed steps are remembered and given to the
  model, and policy blocks any repeat.