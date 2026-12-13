# Collections synthetic data: how it was generated

All collections data is fictional. No real customer, invoice, payment or email
address is used. Customer emails are test inboxes only (`example.com`).

## What it adds to the Stage 1 dataset

Stage 1 already provides customers, POs, invoices, shipments, contracts and
seeded invoice defects. `scripts/generate_collections_data.py` reads those files
and adds what collections needs: payment history, test-inbox contacts, a
simulated customer mailbox, past collection actions and answer keys.

Regenerate everything with:

    python scripts/generate_collections_data.py

The run is repeatable. It uses a fixed random seed (`SEED = 42`) and a fixed
business date (`AS_OF = 2026-05-10`), so the same input always produces the
same output. A fixed date is used because Stage 1 invoices end around May 2026;
with the real "today" every unpaid invoice would be hundreds of days overdue and
the ageing buckets would not be varied.

## Which invoices are collectible

Invoices carrying a seeded Stage 1 defect were held at pre-bill and never sent
to customers, so they are excluded from collections. The remaining invoices are
written to `released_invoices.csv`.

## Files created (in `data_improved/`)

| File | Contents |
|---|---|
| `payments.csv` | Simulated payments, including some part-payments |
| `customer_contacts.csv` | One test-inbox contact per customer |
| `customer_replies.csv` | Simulated customer mailbox with hidden true labels |
| `collection_history.csv` | Past reminders, so the agent starts with memory |
| `released_invoices.csv` | Invoices that passed pre-bill |

Answer keys (in `data_improved/evaluation/`, never given to the agents):

| File | Contents |
|---|---|
| `ground_truth_ageing.csv` | Days overdue, bucket and amount per open invoice |
| `ground_truth_dso.csv` | Outstanding, credit sales and DSO per customer |
| `ground_truth_dso_group.csv` | DSO per region, for dev and test groups |
| `customer_splits.csv` | Which customers are `dev` and which are held-out `test` |

## How the values are produced

**Payments.** Customers in the `North` region are the slow payers: they pay
10 to 50 days after the due date. Other regions pay within 5 days either side
of the due date. Recent invoices (due within 100 days before the business date)
are much more likely to be unpaid, with North higher than the rest. About 12%
of recent payments are part-payments (50%, 60% or 80%). A payment that would
fall after the business date is not created, so that invoice stays open.

**Open items.** Outstanding = invoice total minus payments received.

**Ageing.** Days overdue = business date minus due date. Buckets are
`current` (not yet due), `1-30`, `31-60`, `61-90` and `90+`.

**DSO.** Outstanding balance divided by credit sales over the trailing 365 days
(released invoices only), multiplied by 365, rounded to the cent. A group DSO is
calculated the same way per region.

**History.** Customers whose worst invoice is over 30 days overdue get a past
first reminder. Over 60 days they also get a past firm reminder.

**Mailbox.** Replies are written from hand-written templates in four categories:
dispute, promise to pay, already paid and query (6, 8, 5 and 6 requested). Each
reply is attached to a different overdue invoice, so fewer may be created if
there are not enough overdue invoices. The generator knows each template's
category, so the true label (and the true promised date for promises) is always
correct. Some promised dates fall before the business date, which creates missed
promises for testing.

## Held-out test set

20% of customers (3 of 15, chosen with `SEED + 1`) are held out as `test`. Their
invoices, replies and answer keys are marked `test` in the `split` columns. The
runner receives customer IDs only, never labels or the split column, and the
held-out customers are not used while tuning prompts.

## Limitations

- Reply wording comes from templates, so it is cleaner and less varied than real
  email. Accuracy on real customer language may be lower.
- One fixed business date and one slow region keep the data simple; real
  receivables have more varied behaviour.
- Amounts and dates are synthetic and tuned to produce useful test cases.