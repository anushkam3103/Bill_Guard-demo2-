# Synthetic dataset data dictionary

All data is generated locally from fictional inputs using a fixed random seed.
Currency is INR. Quantities use the consistent unit `units`. Dates use
ISO-8601 (`YYYY-MM-DD`). Amounts are rounded to two decimal places.

## Relationships

```text
customers (1) ── (1) contracts
customers (1) ── (many) purchase_orders
contracts (1) ── (many) purchase_orders
purchase_orders (1) ── (many) purchase_order_lines
purchase_orders (1) ── (many) shipment_records
purchase_order_lines (1) ── (many) shipment_records
purchase_orders (1) ── (many) invoices
customers (1) ── (many) invoices
contracts (1) ── (many) invoices
invoices (1) ── (many) invoice_line_items
purchase_order_lines (1) ── (many) invoice_line_items
```

Acceptance certificates are PDF files under `acceptance_certificates/`, named
by their certificate ID. A purchase order carries the certificate ID and
relative PDF path when a certificate exists. Purchase orders intentionally
selected for the configured missing-certificate defects have neither a
certificate ID nor a PDF.

## Business datasets

### `customers.csv`

One row per fictional customer (15 total; five each in North, South, and West).
North is the deliberately slow-paying region and has higher
`historical_avg_days_to_pay` values.

| Column | Meaning |
|---|---|
| `customer_id` | Unique customer key (`CUST-####`). |
| `customer_name` | Fictional Indian manufacturing company name. |
| `region`, `city`, `country` | Synthetic business location; country is India. |
| `currency` | `INR`. |
| `historical_avg_days_to_pay` | Synthetic average payment delay in days. |

### `contracts.csv`

One contract per customer. `contract_id` is unique; `customer_id` references
`customers.customer_id`. Includes agreed payment terms, freight rules, and
pricing clauses. `freight_included_in_price` is the authoritative freight flag.

### `purchase_orders.csv`

One row per PO (300 total). `po_id` is unique. `customer_id` and `contract_id`
reference their respective tables. `acceptance_certificate_id` and
`acceptance_certificate_path` are blank only when the certificate is
intentionally missing. `subtotal`, `tax_amount`, and `total_amount` are
calculated from the PO lines.

### `purchase_order_lines.csv`

One row per ordered product line. `po_line_id` is unique; `po_id` references
`purchase_orders.po_id`. Holds product, ordered quantity, `uom`, agreed unit
price, GST rate, and calculated line subtotal/tax.

### `shipment_records.csv`

One row per shipment of a PO line. `shipment_id` is unique;
`po_id`, `po_line_id`, and `customer_id` reference their corresponding
business records. Some PO lines are split into partial shipments. Shipment
quantities for each PO line sum to its ordered quantity.

### `invoices.csv`

400 baseline invoice rows plus one row for each configured duplicate-invoice
defect, all with unique `invoice_id`. `customer_id`, `po_id`, and
`contract_id` reference the related customer, PO, and contract. The intentional
duplicate invoice rows repeat a source `invoice_number` but have distinct
`invoice_id` values.
`payment_terms_days` and `due_date` are invoice terms; normally they match the
contract, except the labelled wrong-payment-terms case. Header amounts are
recomputed from invoice lines and freight.

### `invoice_line_items.csv`

One row per invoiced product line. `invoice_line_id` is unique;
`invoice_id` references `invoices.invoice_id`, and `po_line_id` references the
source PO line. Contains quantity, price, GST, and calculated line amounts.

## Evaluation-only dataset

### `evaluation/ground_truth_labels.csv`

Contains one row per defect instance. An invoice may have multiple rows when it
has multiple defects. The default configuration generates ten instances of
each defect type; `--defect-distribution` can change each category count.

| Column | Meaning |
|---|---|
| `invoice_id` | Invoice with the deliberate defect. |
| `defect_label` | One of the six defect categories below. |
| `reference_invoice_id` | Source invoice for duplicate-invoice cases; otherwise blank. |
| `invoice_line_id`, `po_line_id` | Affected line references for line-level price/quantity defects. |
| `field_name` | Field containing the discrepancy. |
| `expected_correct_value` | Expected value according to the PO, contract, or uniqueness rule. |
| `actual_incorrect_value` | Value deliberately written to the business dataset; missing certificates use `<missing>`. |
| `defect_details` | Short explanation of the seeded discrepancy. |

The six supported defect types are:

- Price mismatch
- Quantity over-billed
- Freight charged when contract includes freight
- Missing acceptance certificate
- Wrong payment terms
- Duplicate invoice

This file must be kept separate from business records and must not be provided
to an agent as input. Monetary expected/actual values use two decimal places.
