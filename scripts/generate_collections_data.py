import csv   
import random 
from collections import defaultdict # special dict that returns a default value if the key is not found (default=0)
from datetime import date, timedelta  #timdelta : ex 5 days length of time 
from decimal import Decimal
from pathlib import Path # to work with file locations without typing slashes by hand 
 
SEED = 42    # same seed gives same random numbers, so we can reproduce the same results.
AS_OF = date(2026, 5, 10) # our today 
SLOW_REGION = "North" # region where customer pay late 
 
ROOT = Path(__file__).resolve().parents[1] #loc of projects main folder. This is the root of the project.
DATA = ROOT / "data_improved" #data_imporved folder
EVAL = DATA / "evaluation" # inside data/evaluation/ and holds the answer keys 
 
#takes the file location
def read_csv(path):
  with open(path, newline="", encoding="utf-8") as f:                  #with automatically closes the file after done
        return list(csv.DictReader(f))                                 #read file as list of rows and each row is a dict ex : row['customer_id']
 
#to save rows to a file 
def write_csv(path, rows, columns):
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=columns) #that knows the column order.
        writer.writeheader() #write 1st row(colm name)
        writer.writerows(rows) #all data underneath
 
 #loads the 3 stage 1 files we need 
def load_inputs():
    # loads the 15 customers 
    customers = read_csv(DATA / "customers.csv")
    invoices = read_csv(DATA / "invoices.csv")
    labels = read_csv(EVAL / "ground_truth_labels.csv") # includes the defect answer key 
    defective_ids = {row["invoice_id"] for row in labels} #collects the id of 60 defective invoices into a set
    released = [inv for inv in invoices if inv["invoice_id"] not in defective_ids] # keeps the invoices which are not in defective list 
    return customers, invoices, released
    
 
def money(value):
    return Decimal(value).quantize(Decimal("0.01")) # returns text rounded upto 2 decimal places.

#creates the payment history  : pretends customers have paid just north pays late and others on time
def build_payments(customers, released, rng): #rng:the random number maker 
    region_of = {c["customer_id"]: c["region"] for c in customers} #to find region of every customer quickly
    payments = []
    for inv in released:
        due = date.fromisoformat(inv["due_date"]) #turns the due date text into real date 
        total = money(inv["total_amount"]) # read how much the invoice costs 
        slow = region_of[inv["customer_id"]] == SLOW_REGION #is it yes or no for pay late
        recent = due >= AS_OF - timedelta(days=100) #invoice due in last 100 day?
        #to check the chance for a new invoice to be unpaid  all for north cutsomers 
        if recent:
            unpaid_chance = 0.55 if slow else 0.12 # north 55/100 else 12/100
        else:#old invoices
            unpaid_chance = 0.04 if slow else 0.0 #chance tiny 4/100 else 0
        if rng.random() < unpaid_chance:
            continue #skip this invoice
 
        delay = rng.randint(10, 50) if slow else rng.randint(-5, 5) #how many days after the due date the customer pays 
        paid_on = due + timedelta(days=delay)#payment date = due date+ delay  #north pays 10-15 days late 
        if paid_on > AS_OF:
            continue #skip this invoice 
 
        amount = total #noramlly they pay total 
        if recent and rng.random() < 0.12: # only 12/100 they pay partly
            amount = money(total * Decimal(str(rng.choice([0.5, 0.6, 0.8])))) #pick half,60% or 80% of the invoice and us that as payment 

        #put one payment into thr box
        payments.append({
            "payment_id": f"PAY-{len(payments) + 1:05d}", # makes ID's like PAY-00001,PAY-00002
            "invoice_id": inv["invoice_id"],
            "customer_id": inv["customer_id"],
            "payment_date": paid_on.isoformat(),
            "amount_paid": str(amount),
        })
    return payments
 
#who still owes money : find invoices where moeny still owed 
def build_open_items(released, payments):
    paid_by_invoice = defaultdict(Decimal) # creates a storage to track how much as been paid for each invoice.
    for p in payments: # goes through ach payment 
        paid_by_invoice[p["invoice_id"]] += Decimal(p["amount_paid"]) # add it to the invoices total 
    open_items = []#unpaid invoices
    for inv in released:
        outstanding = money(inv["total_amount"]) - paid_by_invoice[inv["invoice_id"]] # what the customer still owes (invoice amount - money paid)
        if outstanding > 0:
            open_items.append({**inv, "outstanding": outstanding}) # save the invoice with one extra note of how much is still owned 
    return open_items  #return unpaid invoices

def ageing_bucket(days):
    if days <= 0:
        return "current"
    if days <= 30:
        return "1-30"
    if days <= 60:
        return "31-60"
    if days <= 90:
        return "61-90"
    return "90+"
 
 
def build_ground_truth(customers, invoices, open_items):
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
 
    window_start = AS_OF - timedelta(days=365)
    sales_by_customer = defaultdict(Decimal)
    for inv in invoices:
        d = date.fromisoformat(inv["invoice_date"])
        if window_start < d <= AS_OF:
            sales_by_customer[inv["customer_id"]] += money(inv["total_amount"])
 
    dso_rows = []
    for c in customers:
        cid = c["customer_id"]
        sales = sales_by_customer[cid]
        owed = outstanding_by_customer[cid]
        dso = (owed / sales * 365).quantize(Decimal("0.01")) if sales else Decimal("0.00")
        dso_rows.append({
            "customer_id": cid,
            "total_outstanding": str(owed),
            "credit_sales_365d": str(sales),
            "dso_days": str(dso),
        })
    return ageing_rows, dso_rows

def build_contacts(customers):
    rows = []
    for c in customers:
        cid = c["customer_id"]
        rows.append({
            "customer_id": cid,
            "contact_name": "Accounts Payable Team",
            "email": f"billguard.test+{cid.lower()}@example.com",
        })
    return rows
 
 
def build_history(ageing_rows, rng):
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
 
 
def build_replies(open_items, rng):
    candidates = [
        i for i in open_items
        if date.fromisoformat(i["due_date"]) < AS_OF - timedelta(days=3)
    ]
    rng.shuffle(candidates)
    replies = []
    for category, count in REPLY_COUNTS.items():
        for _ in range(count):
            if not candidates:
                break
            inv = candidates.pop()
            due = date.fromisoformat(inv["due_date"])
            reply_date = AS_OF - timedelta(days=rng.randint(2, 30))
            if reply_date <= due:
                reply_date = due + timedelta(days=1)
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
    rng.shuffle(replies)
    for i, row in enumerate(replies, start=1):
        row["reply_id"] = f"REPLY-{i:03d}"
        row["split"] = "test" if i % 5 == 0 else "dev"
    return replies
 
 
if __name__ == "__main__":
    rng = random.Random(SEED)
    customers, invoices, released = load_inputs()
    payments = build_payments(customers, released, rng)
    open_items = build_open_items(released, payments)
    ageing_rows, dso_rows = build_ground_truth(customers, invoices, open_items)
    contacts = build_contacts(customers)
    history = build_history(ageing_rows, rng)
    replies = build_replies(open_items, rng)
 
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
              ["invoice_id", "customer_id", "amount_outstanding", "days_overdue", "ageing_bucket"])
    write_csv(EVAL / "ground_truth_dso.csv", dso_rows,
              ["customer_id", "total_outstanding", "credit_sales_365d", "dso_days"])
 
    print("As-of date:", AS_OF)
    print("Payments:", len(payments), "| Open invoices:", len(open_items))
    print("Replies:", len(replies), "| History actions:", len(history))
    print("Done. Files written to data_improved/")
 