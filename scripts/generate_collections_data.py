"""Generate synthetic collections data on top of the Stage 1 dataset.

Creates payment history, customer contacts, a simulated customer mailbox,
past collection actions, and answer keys (ageing and DSO) for evaluation.
Run from the project root:  python scripts/generate_collections_data.py
"""

import csv
import os
import random
from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

SEED = 42  # fixed seed so every run produces identical data
AS_OF = date(2026, 5, 10)  # the "today" of our fake world
SLOW_REGION = "North"  # customers here pay late

ROOT = Path(__file__).resolve().parents[1]  # project root (scripts/ is one level down)
DATA = ROOT / "data_improved"
EVAL = DATA / "evaluation"  # answer keys live here; the agent never reads them


class DataError(Exception):
    """Raised when an input file is missing, unreadable or in the wrong format."""


def read_csv(path, required_columns=()):
    """Read a CSV file into a list of dict rows, failing with a clear message."""
    try:
        with open(path, newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
    except FileNotFoundError as exc:
        raise DataError(f"Missing input file: {path.name}") from exc
    except (OSError, UnicodeDecodeError, csv.Error) as exc:
        raise DataError(f"Could not read {path.name}: {exc}") from exc

    if not rows:
        raise DataError(f"{path.name} has no data rows")
    # Catch renamed columns early instead of crashing later with a KeyError.
    missing = [col for col in required_columns if col not in rows[0]]
    if missing:
        raise DataError(f"{path.name} is missing columns: {', '.join(missing)}")
    return rows


def write_csv(path, rows, columns):
    """Write rows to a CSV file. Fails clearly if the file is locked (e.g. open in Excel)."""
    try:
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=columns)
            writer.writeheader()
            writer.writerows(rows)
    except OSError as exc:
        raise DataError(f"Could not write {path.name}: {exc}") from exc


def invoice_check(released):
    """Stop early with a clear message if there is nothing to work with."""
    if not released:
        raise DataError("No released invoices found, so there is nothing to collect")


def load_inputs():
    """Load the Stage 1 files and keep only invoices that passed pre-bill."""
    customers = read_csv(DATA / "customers.csv", ["customer_id", "region"])
    invoices = read_csv(
        DATA / "invoices.csv",
        ["invoice_id", "customer_id", "invoice_number", "invoice_date", "due_date", "total_amount"],
    )
    labels = read_csv(EVAL / "ground_truth_labels.csv", ["invoice_id"])
    # Defective invoices were held at pre-bill, so they were never sent to customers.
    defective_ids = {row["invoice_id"] for row in labels}
    released = [inv for inv in invoices if inv["invoice_id"] not in defective_ids]
    invoice_check(released)

    # An invoice pointing to an unknown customer would crash us later, so check now.
    known = {c["customer_id"] for c in customers}
    unknown = sorted({inv["customer_id"] for inv in released} - known)
    if unknown:
        raise DataError(f"Invoices refer to unknown customers: {', '.join(unknown[:5])}")
    return customers, released


def money(value):
    """Convert a value to an exact amount rounded to the cent."""
    return Decimal(value).quantize(Decimal("0.01"))


def build_payments(customers, released, rng):
    """Simulate payment history: North pays late, everyone else roughly on time."""
    region_of = {c["customer_id"]: c["region"] for c in customers}
    payments = []
    for inv in released:
        due = date.fromisoformat(inv["due_date"])
        total = money(inv["total_amount"])
        slow = region_of[inv["customer_id"]] == SLOW_REGION
        recent = due >= AS_OF - timedelta(days=100)

        # Recent invoices are far more likely to still be unpaid than old ones.
        if recent:
            unpaid_chance = 0.55 if slow else 0.12
        else:
            unpaid_chance = 0.04 if slow else 0.0
        if rng.random() < unpaid_chance:
            continue  # no payment created, so the invoice stays open

        delay = rng.randint(10, 50) if slow else rng.randint(-5, 5)
        paid_on = due + timedelta(days=delay)
        if paid_on > AS_OF:
            continue  # this payment would happen in the future, so it is still open

        # Only recent invoices get part-payments; old part-payments would look unrealistic.
        amount = total
        if recent and rng.random() < 0.12:
            amount = money(total * Decimal(str(rng.choice([0.5, 0.6, 0.8]))))

        payments.append({
            "payment_id": f"PAY-{len(payments) + 1:05d}",
            "invoice_id": inv["invoice_id"],
            "customer_id": inv["customer_id"],
            "payment_date": paid_on.isoformat(),
            "amount_paid": str(amount),
        })
    return payments


def build_open_items(released, payments):
    """Return invoices that still have money owed, with the outstanding amount."""
    paid_by_invoice = defaultdict(Decimal)
    for p in payments:
        paid_by_invoice[p["invoice_id"]] += Decimal(p["amount_paid"])

    open_items = []
    for inv in released:
        outstanding = money(inv["total_amount"]) - paid_by_invoice[inv["invoice_id"]]
        if outstanding > 0:
            open_items.append({**inv, "outstanding": outstanding})
    return open_items


def ageing_bucket(days):
    """Group days overdue into the standard ageing buckets."""
    if days <= 0:
        return "current"
    if days <= 30:
        return "1-30"
    if days <= 60:
        return "31-60"
    if days <= 90:
        return "61-90"
    return "90+"


def build_ground_truth(customers, released, open_items):
    """Build the answer keys: ageing per invoice and DSO per customer."""
    ageing_rows = []
    outstanding_by_customer = defaultdict(Decimal)
    for item in open_items:
        days = (AS_OF - date.fromisoformat(item["due_date"])).days
        outstanding_by_customer[item["customer_id"]] += item["outstanding"]
        ageing_rows.append({
            "invoice_id": item["invoice_id"],
            "customer_id": item["customer_id"],
            "amount_outstanding": str(item["outstanding"]),
            "days_overdue": days,
            "ageing_bucket": ageing_bucket(days),
        })

    # DSO = outstanding / credit sales over the last 365 days * 365
    window_start = AS_OF - timedelta(days=365)
    sales_by_customer = defaultdict(Decimal)
    # Held invoices never reached the customer, so they are not sales yet.
    for inv in released:
        d = date.fromisoformat(inv["invoice_date"])
        if window_start < d <= AS_OF:
            sales_by_customer[inv["customer_id"]] += money(inv["total_amount"])

    dso_rows = []
    for c in customers:
        cid = c["customer_id"]
        sales = sales_by_customer[cid]
        owed = outstanding_by_customer[cid]
        # Guard against dividing by zero for a customer with no sales in the window.
        dso = (owed / sales * 365).quantize(Decimal("0.01")) if sales else Decimal("0.00")
        dso_rows.append({
            "customer_id": cid,
            "total_outstanding": str(owed),
            "credit_sales_365d": str(sales),
            "dso_days": str(dso),
        })
    return ageing_rows, dso_rows


def split_customers(customers):
    """Keep 20% of customers aside as a test set we never look at while building."""
    ids = sorted(c["customer_id"] for c in customers)
    # A separate random generator, so the rest of the data stays exactly the same.
    held_out = set(random.Random(SEED + 1).sample(ids, max(1, round(len(ids) * 0.2))))
    return {cid: "test" if cid in held_out else "dev" for cid in ids}


def build_group_dso(customers, dso_rows, customer_splits):
    """Build regional DSO separately for dev and held-out customer groups."""
    region_of = {c["customer_id"]: c["region"] for c in customers}
    owed = defaultdict(Decimal)
    sales = defaultdict(Decimal)
    for row in dso_rows:
        region = region_of[row["customer_id"]]
        split = customer_splits[row["customer_id"]]
        key = (region, split)
        owed[key] += Decimal(row["total_outstanding"])
        sales[key] += Decimal(row["credit_sales_365d"])

    rows = []
    for region, split in sorted(owed):
        # Total first, then divide. Averaging each customer's DSO would be wrong.
        dso = (
            money(owed[(region, split)] / sales[(region, split)] * 365)
            if sales[(region, split)]
            else money(0)
        )
        rows.append({
            "region": region,
            "split": split,
            "total_outstanding": str(owed[(region, split)]),
            "credit_sales_365d": str(sales[(region, split)]),
            "dso_days": str(dso),
        })
    return rows


def build_contacts(customers):
    """One fake contact per customer. Test inboxes only, as the brief requires."""
    # Set COLLECTIONS_TEST_INBOX to your team's test inbox before real email testing.
    # The example.com default is only a placeholder and delivers nowhere.
    inbox = os.environ.get("COLLECTIONS_TEST_INBOX", "billguard.test@example.com").strip()
    name, at, domain = inbox.partition("@")
    if not (name and at and "." in domain):
        raise DataError("COLLECTIONS_TEST_INBOX is not a valid email address")

    rows = []
    for c in customers:
        cid = c["customer_id"]
        rows.append({
            "customer_id": cid,
            "contact_name": "Accounts Payable Team",
            "email": f"{name}+{cid.lower()}@{domain}",
        })
    return rows


def build_history(ageing_rows, rng):
    """Seed past reminders so the agent has memory it must respect."""
    # Find each customer's most overdue invoice.
    worst_days = {}
    worst_invoice = {}
    for row in ageing_rows:
        cid = row["customer_id"]
        if row["days_overdue"] > worst_days.get(cid, -999):
            worst_days[cid] = row["days_overdue"]
            worst_invoice[cid] = row["invoice_id"]

    history = []
    for cid, days in worst_days.items():
        if days > 30:
            history.append({
                "customer_id": cid,
                "invoice_id": worst_invoice[cid],
                "action_type": "reminder",
                "action_date": (AS_OF - timedelta(days=rng.randint(20, 25))).isoformat(),
                "note": "First reminder sent",
            })
        if days > 60:
            history.append({
                "customer_id": cid,
                "invoice_id": worst_invoice[cid],
                "action_type": "firm_reminder",
                "action_date": (AS_OF - timedelta(days=rng.randint(8, 12))).isoformat(),
                "note": "Firm reminder sent",
            })
    for i, row in enumerate(history, start=1):
        row["history_id"] = f"HIS-{i:04d}"
    return history


# Email wording per reply type. The generator knows each template's category,
# so the label is always correct and can be used as ground truth.
REPLY_TEMPLATES = {
    "dispute": [
        "We cannot pay invoice {inv}. The price does not match our purchase order.",
        "Invoice {inv} is wrong. We were charged freight, but our contract includes it.",
        "We dispute invoice {inv}. The quantity billed is more than we received.",
    ],
    "promise_to_pay": [
        "We will pay invoice {inv} by {date}.",
        "Payment for invoice {inv} is approved and will reach you on {date}.",
        "Sorry for the delay on {inv}. Our finance team will release payment on {date}.",
    ],
    "already_paid": [
        "We already paid invoice {inv}. Please check your bank records.",
        "Invoice {inv} was settled last week by bank transfer.",
        "Payment for {inv} has been made. Please update your records.",
    ],
    "query": [
        "Can you please resend a copy of invoice {inv}?",
        "Please share the bank details to use for invoice {inv}.",
        "Who is the right contact for questions about invoice {inv}?",
    ],
}
REPLY_COUNTS = {"dispute": 6, "promise_to_pay": 8, "already_paid": 5, "query": 6}


def build_replies(open_items, rng, customer_splits):
    """Create the simulated customer mailbox, with hidden true labels."""
    # Customers only reply about invoices that are already overdue.
    candidates = [
        i for i in open_items
        if date.fromisoformat(i["due_date"]) < AS_OF - timedelta(days=3)
    ]
    rng.shuffle(candidates)

    replies = []
    for category, count in REPLY_COUNTS.items():
        for _ in range(count):
            if not candidates:
                break  # ran out of overdue invoices; each gets at most one reply
            inv = candidates.pop()
            due = date.fromisoformat(inv["due_date"])

            reply_date = AS_OF - timedelta(days=rng.randint(2, 30))
            if reply_date <= due:
                reply_date = due + timedelta(days=1)  # a reply can't predate the due date

            # Some promised dates end up in the past, which gives us missed promises.
            promised = None
            if category == "promise_to_pay":
                promised = reply_date + timedelta(days=rng.randint(5, 20))

            text = rng.choice(REPLY_TEMPLATES[category]).format(
                inv=inv["invoice_number"],
                date=f"{promised.day} {promised:%B %Y}" if promised else "",
            )
            replies.append({
                "customer_id": inv["customer_id"],
                "invoice_id": inv["invoice_id"],
                "received_date": reply_date.isoformat(),
                "subject": f"Re: Invoice {inv['invoice_number']}",
                "body": text,
                "true_category": category,
                "true_promised_date": promised.isoformat() if promised else "",
            })

    rng.shuffle(replies)  # mix categories so the mailbox isn't sorted by type
    for i, row in enumerate(replies, start=1):
        row["reply_id"] = f"REPLY-{i:03d}"
        row["split"] = customer_splits[row["customer_id"]]
    return replies


def main():
    """Build every file in order. Nothing is written until all data is ready."""
    rng = random.Random(SEED)
    customers, released = load_inputs()
    customer_splits = split_customers(customers)
    payments = build_payments(customers, released, rng)
    open_items = build_open_items(released, payments)
    ageing_rows, dso_rows = build_ground_truth(customers, released, open_items)
    group_rows = build_group_dso(customers, dso_rows, customer_splits)
    contacts = build_contacts(customers)
    history = build_history(ageing_rows, rng)
    replies = build_replies(open_items, rng, customer_splits)

    # Tag the answer keys so evaluation can score dev and test separately.
    for row in ageing_rows + dso_rows:
        row["split"] = customer_splits[row["customer_id"]]

    try:
        EVAL.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise DataError(f"Could not create the evaluation folder: {exc}") from exc

    # This is the "what was really sent out" list. The agent reads it, so it never
    # needs the answer keys and never chases an invoice that was held.
    write_csv(DATA / "released_invoices.csv",
              [{"invoice_id": inv["invoice_id"]} for inv in released], ["invoice_id"])
    write_csv(DATA / "payments.csv", payments,
              ["payment_id", "invoice_id", "customer_id", "payment_date", "amount_paid"])
    write_csv(DATA / "customer_contacts.csv", contacts,
              ["customer_id", "contact_name", "email"])
    write_csv(DATA / "collection_history.csv", history,
              ["history_id", "customer_id", "invoice_id", "action_type", "action_date", "note"])
    write_csv(DATA / "customer_replies.csv", replies,
              ["reply_id", "customer_id", "invoice_id", "received_date", "subject",
               "body", "true_category", "true_promised_date", "split"])
    write_csv(EVAL / "ground_truth_ageing.csv", ageing_rows,
              ["invoice_id", "customer_id", "amount_outstanding", "days_overdue",
               "ageing_bucket", "split"])
    write_csv(EVAL / "ground_truth_dso.csv", dso_rows,
              ["customer_id", "total_outstanding", "credit_sales_365d", "dso_days", "split"])
    write_csv(EVAL / "ground_truth_dso_group.csv", group_rows,
              ["region", "split", "total_outstanding", "credit_sales_365d", "dso_days"])
    write_csv(
        EVAL / "customer_splits.csv",
        [
            {"customer_id": customer_id, "split": split}
            for customer_id, split in sorted(customer_splits.items())
        ],
        ["customer_id", "split"],
    )

    print("As-of date:", AS_OF)
    print("Payments:", len(payments), "| Open invoices:", len(open_items))
    print("Replies:", len(replies), "| History actions:", len(history))
    print("Done. Files written to data_improved/")


if __name__ == "__main__":
    try:
        main()
    except DataError as exc:
        # Missing, locked or badly shaped files: say what is wrong, no long traceback.
        print(f"Data error: {exc}")
        raise SystemExit(1)
    except (ValueError, KeyError, ArithmeticError) as exc:
        # A bad date, number or missing field inside an input file.
        print(f"Data error: unexpected value in input files ({type(exc).__name__}: {exc})")
        raise SystemExit(1)
