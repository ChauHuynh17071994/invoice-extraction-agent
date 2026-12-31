# invoice-extraction-agent

Turn invoice PDFs into structured, schema-validated JSON with an LLM, check the numbers add up, retry with the validation errors when they don't, and measure field-level accuracy against ground truth.

## Problem

Accounts-payable teams still key supplier invoices into the ERP by hand. Every supplier lays its PDF out differently, so template rules break on the first new layout, and a plain LLM call is not safe either: it can return totals that do not add up or invent a due date that is not on the page. This project treats extraction as a pipeline with checks: a structured schema, arithmetic and date validation, a retry that hands the model its own errors, a per-field confidence score that routes doubtful invoices to a person, and an eval set that measures field-level accuracy so a prompt or model change can be compared with numbers instead of impressions.

## Status

v0.1 (extraction pipeline), v0.3 (Finnish identifiers, ERP CSV export, Docker) and v0.4 (safe unattended runs: credit notes, duplicate detection, review workflow) v0.5 (supplier register), v0.6 (purchase order matching), v0.7 (orders billed across invoices), v0.8 (three-way match with goods receipts) v0.9 (payment proposal with SEPA credit transfers) and v0.10 (bank reconciliation against camt.053 statements) are complete. v0.2 (evaluation) is done except the measured Claude run, which needs an `ANTHROPIC_API_KEY` that CI does not have. See [ROADMAP.md](ROADMAP.md).

## Features

- **Schema**: `Invoice` (pydantic) with exact `Decimal` money, normalised VAT ids and IBANs, ISO currency codes.
- **Extractors**
  - `regex-baseline`: offline rule-based extractor, no API key, used in CI and as the floor to beat.
  - `claude`: Anthropic Messages API with one forced tool, `record_invoice`, whose input schema is the `Invoice` JSON schema.
- **Validation**: line `qty x unit_price = amount`, `sum(lines) = subtotal`, per-line VAT = `vat_total`, `subtotal + VAT = total`, due date after issue date, no future dates, and IBAN / Finnish VAT id / payment reference check digits. Every problem is reported, not just the first.
- **Self-correction**: schema or validation errors go back to Claude as an `is_error` tool result in the same conversation; at most 2 retries, then the best attempt is returned with its remaining issues.
- **Confidence and review queue**: each field scores 1.0 when its value is found in the PDF text and passes the checks, 0.5 when it cannot be found (possible hallucination) or is missing although the page suggests it is there, 0.2 when a check fails on it. Invoices with any field below 0.7 are appended to a JSONL review queue.
- **Supplier register**: with `--suppliers suppliers.csv` an invoice from an unknown supplier, a renamed supplier, or one asking to be paid to a bank account that is not on file goes to review, and the ERP export uses the supplier's ERP id.
- **Purchase order match**: with `--purchase-orders orders.csv` an invoice is matched against its order (two-way match): a price above the agreed one, more units than ordered, a line nobody ordered, another supplier's or an unknown order goes to review. With `--po-ledger` the units billed on exported invoices count too, so the same order billed twice is caught, and with `--goods-receipts` billing for goods that have not arrived is held (three-way match). Measured end to end from PDF: 242 of 242 seeded deviations flagged, no false alarms.
- **Payment run**: `invoice-agent pay` turns approved records into a payment proposal (pay on the last discount day while an early-payment discount is open, otherwise on the due date; defer what falls due after the run; hold what is unsafe) and a SEPA `pain.001.001.03` bank file. Credit notes are netted against the same supplier, and a payment ledger keeps an invoice from being paid twice. Measured end to end from PDF: 0 wrong payments in 198 payment runs and hazard cases on the eval set (1263 on 200 held-out invoices).
- **Bank reconciliation**: `invoice-agent reconcile` reads the pain.001 file that was sent and the bank's camt.053 statement and gives every transfer a status: cleared, returned (with the SEPA reason code), booked for another amount, booked twice or not booked yet; debits nobody sent are listed. Returned transfers are released from the payment ledger, so the next run pays those invoices again. Measured end to end from PDF through the bank simulator: 530 of 530 transfer outcomes right on 200 held-out invoices, 0 false clears.
- **Review workflow**: `invoice-agent review` lists the queue, approves an invoice (with corrections, re-checked before it is accepted) or rejects it, and logs every changed field.
- **Credit notes**: recognised in English, Finnish and Swedish wording, stored and exported with negative amounts; a document type that disagrees with the wording goes to review.
- **Untrusted input**: invoice text is passed to Claude as delimited data, CSV cells cannot start a spreadsheet formula, and an unreadable PDF fails alone instead of stopping the folder.
- **CLI** and **FastAPI** (`POST /extract`) on top of the same service function.
- **ERP export**: `invoice-agent export-csv` turns verified records into an IFS-style supplier invoice header CSV and an item CSV; failed, review-flagged and duplicate invoices are left out.
- **Docker**: non-root image that serves the API and carries the CLI; CI builds it and runs an extraction, the CSV export and `POST /extract` inside it.
- **Synthetic data**: seeded fictional Finnish/Nordic invoices rendered to PDF with ground-truth JSON (valid IBAN, Y-tunnus and reference check digits).

## Finnish invoices

Finnish supplier invoices carry identifiers with check digits, so a misread digit can be caught before the invoice reaches the ERP. `invoice_agent.finnish` implements them and the validation layer uses them:

| identifier | printed as | check |
|---|---|---|
| Y-tunnus / VAT id | `0737546-2` / `FI07375462` | mod-11 check digit (weights 7, 9, 10, 5, 8, 4, 2) |
| viitenumero | `12344` (often in groups of five) | 7-3-1 weighted check digit |
| RF creditor reference | `RF18 5390 0754 7034` | ISO 11649, mod-97 |
| IBAN | `FI21 1234 5600 0007 85` | ISO 13616 mod-97 plus the country length (FI = 18) |

A failed checksum is a validation **error** on that field, so the Claude extractor gets it back in the self-correction retry and the field's confidence drops to 0.2 (review queue). Free-text references on foreign invoices and non-Finnish VAT ids are not checked. The regex baseline also reads the Finnish labels `Laskun nro`, `Laskun pvm`, `Maksettava viimeistään`, `Viite`, `Veroton yhteensä`, `ALV yhteensä` and `Maksettava`.

```python
from invoice_agent.finnish import is_valid_iban, is_valid_y_tunnus, make_rf_reference

is_valid_y_tunnus("0737546-2")  # True
is_valid_iban("FI21 1234 5600 0007 85")  # True
make_rf_reference("12344")  # 'RF0812344'
```

## Architecture

```mermaid
flowchart LR
    PDF[Invoice PDF] --> T[pdf_to_text<br/>layout mode, plain fallback]
    T --> E{Extractor}
    E -->|offline| R[regex baseline]
    E -->|API key| C[Claude<br/>forced record_invoice tool]
    R --> V[validate_invoice]
    C --> V
    V -->|errors, retries left| C
    V --> M[supplier register<br/>optional]
    M --> P[purchase order match<br/>optional]
    P --> G[goods receipts<br/>optional, three-way]
    G --> S[confidence per field]
    S -->|all fields >= 0.7| OUT[JSON record]
    S -->|any field < 0.7| Q[(review queue JSONL)]
    Q -->|review approve, checks re-run| OUT
    OUT --> D{duplicate?}
    D -->|new| CSV[ERP CSV + ledger]
    D -->|seen before| X[skipped]
    OUT --> PAY[payment proposal<br/>discount / due / defer / hold]
    PAY --> XML[SEPA pain.001 + payment ledger]
    XML --> BANK[(bank)]
    BANK --> CAMT[camt.053 statement]
    CAMT --> REC[reconcile<br/>cleared / returned / differs / twice / not booked]
    XML --> REC
    REC -->|returned| XML
```

## Quickstart

```bash
pip install -e ".[dev,api]"
pytest -q

# make a few fictional invoices and extract them offline
python -c "from invoice_agent.synth import generate; generate('samples', 5)"
invoice-agent extract samples/ --out out/ --review-queue review.jsonl

# with Claude: set the variables listed in .env.example (at least ANTHROPIC_API_KEY)
pip install -e ".[anthropic]"
invoice-agent extract samples/inv-001.pdf --extractor claude

# HTTP API
uvicorn invoice_agent.api:app
curl -F file=@samples/inv-001.pdf http://127.0.0.1:8000/extract
```

## Review and export to the ERP

```bash
invoice-agent extract samples/ --out out/ --review-queue review.jsonl

# what needs a person, and why
invoice-agent review list review.jsonl
invoice-agent review approve review.jsonl inv-007.pdf --out out/ --set total=124.00
invoice-agent review reject review.jsonl inv-009.pdf --reason "not our invoice"

invoice-agent export-csv out/ --csv-out erp/ --ledger exported.jsonl --company 10 --tax-code 25.5=FI-STD --tax-code 14=FI-RED
```

Two files, UTF-8 with BOM and `;` as delimiter so Excel opens them directly, joined on `company` + `supplier_id` + `invoice_no`:

| file | one row per | columns |
|---|---|---|
| `supplier_invoices.csv` | invoice | company, supplier_id (VAT id), supplier_name, document_type, invoice_no, invoice_date, due_date, currency, net_amount, vat_amount, gross_amount, payment_reference, iban, line_count |
| `supplier_invoice_items.csv` | invoice line | company, supplier_id, invoice_no, line_no, description, quantity, unit_price, tax_code, vat_rate, net_amount, vat_amount |

The layout mirrors how an IFS Cloud supplier invoice is split into a header and items. The column names are this project's own, to be mapped once in an IFS external-file or data-migration template; they are not an official IFS file definition. Only records that passed validation and need no review are exported by default (`--include-review` to override), so the CSV is what could be posted without a person looking at it.

An approval is refused while any check still fails. Decisions are appended to `review.decisions.jsonl` with the old and new value of each corrected field. A duplicate is the same supplier and invoice number, ignoring case and punctuation; `--ledger` remembers exported invoices between runs.

## Supplier register

The most expensive invoice error is not a misread digit but a correct reading of a doctored invoice: the supplier's name, numbers and layout are right, only the IBAN is new. The new account has valid check digits and every sum adds up, so nothing in the PDF can give it away. The ERP's supplier master can, because it lists the accounts each supplier has been paid to before.

```bash
# supplier_id;name;vat_id;ibans   (several accounts separated by |)
invoice-agent generate samples/ --count 20 --supplier-register suppliers.csv   # fictional example
invoice-agent extract samples/ --out out/ --review-queue review.jsonl --suppliers suppliers.csv
invoice-agent export-csv out/ --csv-out erp/ --suppliers suppliers.csv
```

| finding | severity | effect |
|---|---|---|
| IBAN not among the supplier's accounts on file | error | `iban` confidence 0.2, review queue, not exported until a person approves it |
| supplier (VAT id, or name when there is no VAT id) not in the register | warning | review queue; `export-csv` skips it, the ERP could not post it anyway |
| VAT id on file under another name | warning | review queue |
| supplier on file without any bank account | warning | review queue |

Approving a bank-account finding in `invoice-agent review` means someone confirmed the account with the supplier through a known contact, not by replying to the email the invoice came in. Register findings are not sent back to Claude in the self-correction loop: re-reading the PDF cannot fix them. The API reads the register from `INVOICE_AGENT_SUPPLIERS` at start-up.

## Purchase order matching

Accounts payable pays an invoice when it matches what was ordered. The usual supplier mistakes pass every arithmetic check: the agreed price was 45.50 and the invoice says 47.00, ten were ordered and twelve are billed, a delivery fee appears that nobody agreed to. The sums on such an invoice are correct; only the order shows the difference.

```bash
# po_number;supplier_vat_id;currency;description;quantity;unit_price   (one row per order line)
invoice-agent generate samples/ --count 20 --purchase-orders orders.csv   # fictional example
invoice-agent extract samples/ --out out/ --review-queue review.jsonl \
    --purchase-orders orders.csv --po-ledger billed.jsonl
invoice-agent export-csv out/ --csv-out erp/ --po-ledger billed.jsonl   # records what was billed
```

The PO number is read from the invoice (`PO number`, `Purchase order`, `Your order no`, `Tilausnumero`; Claude reads it as `po_number`) and exported as the last column of the ERP header file.

| finding | severity | effect |
|---|---|---|
| unit price more than 0.5 % above the ordered price | error | line confidence 0.2, review, not exported until approved |
| more units billed than ordered (this invoice's lines plus earlier ones in the ledger) | error | same |
| order placed with another supplier (VAT id) | error | same |
| invoice in another currency than the order | error | same |
| no PO number on the invoice, or one that is not in the file | warning | review |
| line that is not on the order | warning | review |

A lower price and a partial delivery are fine, and the 0.5 % tolerance absorbs rounding in the supplier's system. Credit notes are matched on order, supplier and currency only. The API reads the orders from `INVOICE_AGENT_PURCHASE_ORDERS` at start-up and the ledger from `INVOICE_AGENT_PO_LEDGER` on every request.

**Billed across invoices.** `export-csv --po-ledger billed.jsonl` appends the units of every exported invoice per order line (a credit note gives them back), and `extract --po-ledger billed.jsonl` adds them to the quantity check. Without the ledger a second invoice for the full quantity of an order passes whenever it carries a new invoice number. Only exported invoices count, so two invoices for the same order in one folder are not compared with each other until the first one is exported.

**Three-way match.** The order says what was agreed; the goods receipt says what the warehouse booked in. With `--goods-receipts receipts.csv` an invoice may bill at most the received quantity of each order line, counting the units on earlier invoices in the ledger:

```bash
# po_number;description;quantity;received_on   (one row per delivery; a return is a negative row)
invoice-agent generate samples/ --count 20 --purchase-orders orders.csv --goods-receipts receipts.csv
invoice-agent extract samples/ --out out/ --purchase-orders orders.csv \
    --po-ledger billed.jsonl --goods-receipts receipts.csv
```

| finding | severity | effect |
|---|---|---|
| more units billed (this invoice plus earlier ones) than received; the message says when nothing at all was received on the order | error | line confidence 0.2, review, not exported until approved |

Billing more than was *ordered* is reported once, as the order error above, not again against the receipt. The API re-reads `INVOICE_AGENT_GOODS_RECEIPTS` on every request, because deliveries are booked in during the day, and checks it once at start-up so a broken file stops the service.

Service lines that never get a goods receipt (consulting hours, a subscription) are marked in the order file with an optional last column, `goods_receipt` = `no` (default `yes`); they are still checked against the ordered quantity and price, but not against receipts.

**Not covered:** the receipt says how many units arrived, not whether they were accepted; quality inspection and blocked stock are outside this check.

`extract --out` also writes `_summary.json`: files ok, needing review and failed, and the fields that most often sent invoices to review.

## Payment run

Approved invoices still have to be paid: on time, once, to the account on file, net of credit notes, and on the discount date when the supplier offers an early-payment discount (`2 % 10 days, net 30`, Finnish `2 % 8 pv, 14 pv netto`). The extractors read the discount into `cash_discount` (percent, days); a discount period that ends after the due date is a warning.

```bash
invoice-agent generate samples/ --count 20 --payment-terms     # some suppliers offer a discount
invoice-agent extract samples/ --out out/
# dry run: payments/payment_proposal.csv only
invoice-agent pay out/ --run-date 2026-12-28
# bank file and ledger: payments/pain001.xml, paid.jsonl
invoice-agent pay out/ --run-date 2026-12-28 --horizon-days 7 \
    --debtor-name "Kide Logistics Ltd" --debtor-iban FI2112345600000785 \
    --suppliers suppliers.csv --payment-ledger paid.jsonl
```

Only records that passed validation and are not waiting for review are paid (`--include-review` overrides). Each document gets one decision:

| situation | decision | payment date |
|---|---|---|
| early-payment discount still open, last day within the horizon | pay, discount taken off the total | last discount day |
| discount missed or none, due within the horizon | pay | due date |
| overdue | pay | run date |
| discount or due date after the horizon | defer to a later run | |
| no due date, not EUR, no or invalid IBAN, IBAN not on file in `--suppliers`, same invoice twice in the batch, already in `--payment-ledger` | hold, with the reason | |
| credit note | paid together with the same supplier's invoices on the earliest date; held with them when the credit is larger than what is owed | |

The discount is computed on the total including VAT and rounded half up to the cent. The bank file has one `PmtInf` per execution date and one transfer per supplier account and date; a single invoice carries its viitenumero or RF reference as a structured creditor reference (`SCOR`), several netted documents list their numbers as text. Texts are reduced to the SEPA Latin character set. The XML follows the pain.001.001.03 element order but is not validated against the XSD here, so run your bank's file check before the first real batch. The ledger is written only after the bank file, so a dry run never marks anything as paid.

## Bank reconciliation

A bank file sent is not a payment made. The bank can return a transfer (closed account, wrong account number), book it for another amount, not book it yet, or book it twice, and the statement can show debits the run never asked for. `invoice-agent reconcile` matches the pain.001 file with the bank's camt.053.001.02 statements on the `EndToEndId`, which the payment ledger now records for every paid document.

```bash
# after invoice-agent pay ... --payment-ledger paid.jsonl and the bank's statement for the day:
invoice-agent reconcile payments/pain001.xml camt053.xml --out reconciliation/ \
    --payment-ledger paid.jsonl            # returned transfers are released for the next run
# no bank at hand: a pretend one books the file, transfer 1 returned, transfer 2 booked short
invoice-agent simulate-bank payments/pain001.xml --account FI2112345600000785 \
    --out camt053.xml --hazard 1=return --hazard 2=short --extra-debit 49.90:"Unknown payee"
```

| what the statement shows | status | what to do |
|---|---|---|
| one booked debit, same amount and currency | cleared | nothing |
| a booked credit with a return reason (`AC04` closed account, `AC01` wrong account, ...) for the transfer | returned | the ledger entry is released (`--payment-ledger`); fix the account in the supplier register before the next run pays it again |
| booked for another amount or currency | amount differs | ask the bank; the difference is in the reason column |
| two booked debits | booked twice | ask the bank for one back |
| no booked debit, or only a pending (`PDNG`) one | not booked | check again with the next statement; do **not** pay again yet |
| a booked debit that matches no transfer | unknown debit | explain it |

A debit without an `EndToEndId` (some banks drop it on batch items) is matched on account, amount and creditor reference instead, and the reason column says so. Incoming payments that are not returns are counted, not listed. `--fail-on-open` exits 1 while anything is not cleared, for a scheduled job. The ledger stays append-only: a release adds a `released` row, so the history shows the payment and its return.

**Not covered:** the camt reader handles the parts of camt.053.001.02 above; other versions (camt.053.001.08) and camt.054 debit notifications are not read yet, and a statement in another bank's dialect may need a small mapping. The simulator is part of this repository, so run one real statement through `reconcile` before relying on it.

## Docker

```bash
docker build -t invoice-agent .
docker run --rm -p 8000:8000 invoice-agent                     # API on :8000, regex extractor
curl -F file=@samples/inv-001.pdf http://127.0.0.1:8000/extract

# CLI in the same image, files in a mounted folder
docker run --rm -v "$PWD/samples:/data" invoice-agent invoice-agent extract /data --out /data/out

# Claude extractor: key and model from your .env (never baked into the image)
docker run --rm -p 8000:8000 --env-file .env -e INVOICE_AGENT_EXTRACTOR=claude invoice-agent
```

The image runs as uid 10001, has a `/health` healthcheck and keeps the review queue in the `/app/review` volume.

## Evaluation quickstart

```bash
# write the fixed eval set (30 PDFs + ground-truth JSON) to look at it
invoice-agent generate eval-set/ --eval-set

# score the offline baseline; JSON + markdown reports land in reports/
invoice-agent eval --out reports

# same, as a CI gate (exit code 1 when a floor is missed)
invoice-agent eval --min-clean-exact 1.0 --min-field-accuracy 0.5

# score Claude (needs ANTHROPIC_API_KEY)
invoice-agent eval --extractor claude --model claude-sonnet-4-5
```

## Metrics

| metric | definition |
|---|---|
| extraction rate | share of invoices for which the extractor returned a schema-valid `Invoice` |
| exact match | share of invoices where all 12 header fields are right and line-item F1 is 1.0 |
| field accuracy | share of the 12 header fields that are correct, averaged over invoices; text fields (supplier name and VAT id, buyer name, invoice number, dates, currency, reference, IBAN) match after whitespace/case normalisation, money fields (subtotal, VAT, total) within 0.01. A field missing from the ground truth must also be missing from the prediction, so an invented due date counts as wrong |
| line-item F1 | lines matched one-to-one on description + net amount, then precision/recall/F1 |

A failed extraction scores every field as wrong, so the numbers punish an extractor that gives up as much as one that guesses.

## Results

Eval set: 30 seeded fictional invoices (`invoice-agent generate out/ --eval-set`), 15 **clean** (standard labels and layout) and 15 **hard** (other English/Finnish label wording, missing buyer / due date / reference, SEK/NOK/USD, totals block on the left, `1.234,50` numbers). Metrics: field exact match (money within 0.01) over 12 header fields, line-item F1 matched on description + amount, and exact-match rate for whole invoices.

Measured with `invoice-agent eval` (offline, 2026-12-06, after the regex baseline learned the Finnish labels):

| extractor | set | extraction rate | exact match | field accuracy | line-item F1 |
|---|---|---|---|---|---|
| regex baseline | clean (15) | 100.0% | 100.0% | 100.0% | 100.0% |
| regex baseline | hard (15) | 46.7% | 46.7% | 46.7% | 46.7% |
| regex baseline | all (30) | 73.3% | 73.3% | 73.3% | 73.3% |
| Claude | all (30) | not run yet: needs `ANTHROPIC_API_KEY` | | | |

Before the Finnish labels were added (2026-12-05) the baseline scored 0.0% on the hard set and 50.0% overall. The 7 hard invoices it now recovers are exactly the ones printed with Finnish labels (`Laskun nro`, `Viite`, `Maksettava`, ...); the other 8 use alternative English wording (`Bill no.`, `Amount due`, `Grand total`) that the rules deliberately do not chase. The rule baseline is all-or-nothing: when a pattern misses the invoice number, a date or a total, the schema check fails and nothing is returned. That gap is what the Claude extractor is for; its numbers will be added here only after a real run (`invoice-agent eval --extractor claude`).

### What the review queue catches

Field accuracy says how often an extractor is right; `invoice-agent eval-review` measures what happens when it is wrong. It takes correct invoices, injects one known error at a time (`invoice_agent.faults`) and counts how many are flagged by the same validation and confidence scoring that production uses. Measured 2026-12-20, offline, with the first 18 kinds of error:

| injected error | eval set (30 invoices) | held out (200 invoices) |
|---|---|---|
| misread digit in total, VAT total, IBAN, payment reference, VAT id or invoice number | 175 / 175 | 1155 / 1155 |
| payment reference recorded as invoice number | 25 / 25 | 155 / 155 |
| issue date with day and month swapped | 10 / 10 | 63 / 64 |
| issue and due date swapped | 27 / 27 | 165 / 165 |
| due date invented or lost | 30 / 30 | 200 / 200 |
| currency lost (EUR assumed) | 8 / 8 | 60 / 60 |
| buyer invented | 23 / 23 | 161 / 161 |
| line item lost, repeated, or with quantity and price swapped | 85 / 85 | 560 / 560 |
| **supplier and buyer names swapped** | **0 / 23** | **0 / 161** |
| **descriptions of two lines swapped** | **0 / 25** | **0 / 160** |
| all | 383 / 431 (88.9%) | 2519 / 2841 (88.7%) |
| false alarms on correct invoices | 0 / 30 | 0 / 200 |

How to read it:

- The first run caught 270 of 383 errors (16 kinds). Five kinds were never caught: currency fallback, invented buyer, lost due date, reference used as invoice number, and swapped quantity and price. The checks for them were written after seeing that result, so the high numbers show that those holes are closed, not how the queue does on errors nobody thought of.
- The two bold rows are known blind spots: both values are printed on the page and the sums still add up, so neither grounding nor arithmetic can notice.
- The invoices are synthetic and share one generator. Held-out invoices have other data but the same layouts; real supplier PDFs will produce more false alarms than zero.

```bash
invoice-agent eval-review                    # eval set
invoice-agent eval-review --held-out 200     # invoices outside the eval set
invoice-agent eval-review --suppliers        # plus a supplier register that knows every supplier
```

#### With a supplier register

A nineteenth fault, **IBAN replaced by another valid account**, models invoice redirection: the PDF itself carries the new account, so the text is changed too and grounding cannot notice. Measured 2026-12-21, offline, all 19 kinds:

| | eval set (30), no register | eval set (30), register | held out (200), no register | held out (200), register |
|---|---|---|---|---|
| IBAN replaced by another valid account | 0 / 30 | 30 / 30 | 0 / 200 | 200 / 200 |
| supplier and buyer names swapped | 0 / 23 | 23 / 23 | 0 / 161 | 161 / 161 |
| line descriptions swapped | 0 / 25 | 0 / 25 | 0 / 160 | 0 / 160 |
| all | 383 / 461 (83.1%) | 436 / 461 (94.6%) | 2519 / 3041 (82.8%) | 2880 / 3041 (94.7%) |
| false alarms on correct invoices | 0 / 30 | 0 / 30 | 0 / 200 | 0 / 200 |

The register in this measurement knows every supplier and account, so it shows what the checks can catch, not how often a real register is incomplete. A real one will raise warnings for new suppliers and new accounts that are legitimate; those are the cases a person should look at anyway.

#### Purchase order match

`invoice-agent eval-po` gives each invoice a PO number and an order that matches it, applies one billing deviation at a time, renders the changed invoice as its own PDF and runs it through the offline pipeline (regex baseline, validation, PO match, confidence). Measured 2026-12-22:

| deviation | expected | eval set (30) | held out (200) |
|---|---|---|---|
| unit price 5 % above the order | flag | 22 / 22 | 128 / 128 |
| unit price 1 % above the order | flag | 22 / 22 | 128 / 128 |
| more units than ordered | flag | 22 / 22 | 128 / 128 |
| line not on the order | flag | 22 / 22 | 128 / 128 |
| order of another supplier | flag | 22 / 22 | 128 / 128 |
| no PO number | flag | 22 / 22 | 128 / 128 |
| unknown PO number | flag | 22 / 22 | 128 / 128 |
| other currency than the order | flag | 22 / 22 | 128 / 128 |
| order billed again in full (new invoice number, ledger) | flag | 22 / 22 | 128 / 128 |
| partial delivery (fewer units) | pass | 0 / 22 flagged | 0 / 123 flagged |
| lower price than the order | pass | 0 / 22 flagged | 0 / 128 flagged |
| price within the 0.5 % tolerance | pass | 0 / 21 flagged | 0 / 112 flagged |
| rest of a partial delivery (ledger) | pass | 0 / 22 flagged | 0 / 123 flagged |
| matching invoice, unchanged | pass | 0 / 22 flagged | 0 / 128 flagged |

With `eval-po --goods-receipts` every order is also fully received, every deviation above runs again with the receipts in place (same counts, all still flagged or passed as expected), and these deviations change what was received instead of the invoice. Measured 2026-12-23:

| receipt deviation | expected | eval set (30) | held out (200) |
|---|---|---|---|
| goods not received yet (no receipt for the order) | flag | 22 / 22 | 128 / 128 |
| one unit of a line not received | flag | 22 / 22 | 128 / 128 |
| received in two deliveries | pass | 0 / 22 flagged | 0 / 123 flagged |
| extra units received and sent back (negative row) | pass | 0 / 22 flagged | 0 / 128 flagged |
| partial delivery billed as received | pass | 0 / 22 flagged | 0 / 123 flagged |

In total 242 of 242 deviations flagged on the eval set (1408 of 1408 held out) and 0 of 175 acceptable invoices flagged (0 of 988). The two-way run has no receipt check, so the first two rows would pass there by design.

The checks are deterministic, so 100 % here says the rules do what they claim on these deviations, not that every real mismatch is caught (see "not covered" above). 8 of the 30 eval invoices and 72 of the 200 held-out ones use label wording the regex baseline cannot read; they fail extraction and are left out of the rates.

#### Payment proposal

`invoice-agent eval-pay` gives each supplier its payment terms, reads every invoice back from its PDF with the offline pipeline and builds the proposal from what was read and from the ground truth for four payment runs per invoice (two days after issue, the last discount day, three days before due, five days overdue). A run is *same* when decision, date, amount and account all match, *review* when the invoice went to the review queue instead (not paid, nothing wrong), *wrong* otherwise. Measured 2026-12-27:

| payment run | eval set (30): same / review / wrong | held out (200): same / review / wrong |
|---|---|---|
| after issue | 22 / 8 / 0 | 128 / 72 / 0 |
| last discount day | 6 / 1 / 0 | 40 / 16 / 0 |
| before due | 20 / 7 / 0 | 117 / 48 / 0 |
| overdue | 20 / 7 / 0 | 117 / 48 / 0 |

| hazard | expected | eval set (30): same / review / wrong | held out (200) |
|---|---|---|---|
| same invoice twice in one run | hold | 20 / 7 / 0 | 117 / 48 / 0 |
| already in the payment ledger | hold | 20 / 7 / 0 | 117 / 48 / 0 |
| account not in the supplier register | hold | 20 / 7 / 0 | 117 / 48 / 0 |
| credit note as large as the invoice | hold | 15 / 0 / 0 | 100 / 0 / 0 |
| partial credit note netted | pay | 11 / 0 / 0 | 82 / 0 / 0 |

68 of 91 runs match the truth on the eval set (402 of 586 held out) and none pays a wrong amount, date or account; the rest wait in the review queue, mostly invoices whose labels the regex baseline cannot read. The discount was taken in 6 of the 7 last-day runs (38 of 56 held out; the others are in review or not in EUR). As with the PO match, the rules are deterministic: zero wrong payments says the proposal does what it claims on these cases, and how many invoices reach it depends on the extractor.

#### Bank reconciliation

`invoice-agent eval-reconcile` reads the invoices back from PDF, pays the approved ones in runs of ten (pain.001 written and read back, payment ledger with `EndToEndId`s), books each run five times with the bank simulator, each time with seeded hazards on about half of the transfers plus one debit nobody sent, reconciles, and then checks the ledger: after releasing the returns, the next run must pay exactly the returned invoices again and hold every other one. A *false clear* is an unpaid transfer reported as cleared, the error that leaves a supplier unpaid while the books say paid. Measured 2026-12-31:

| hazard | expected status | eval set (30): transfers / correct | held out (200) |
|---|---|---|---|
| none | cleared | 37 / 37 | 247 / 247 |
| returned | returned | 6 / 6 | 50 / 50 |
| booked short | amount differs | 10 / 10 | 56 / 56 |
| missing | not booked | 5 / 5 | 42 / 42 |
| pending | not booked | 14 / 14 | 46 / 46 |
| booked twice | booked twice | 12 / 12 | 46 / 46 |
| booked without EndToEndId | cleared | 6 / 6 | 43 / 43 |

90 of 90 transfer outcomes right on the eval set (530 of 530 held out), 0 false clears, 15 of 15 unknown debits listed (65 of 65), and the ledger right for 90 of 90 documents in the next run (530 of 530). 22 of 30 invoices (128 of 200) are approved from PDF and 18 (106) are paid; the others wait in review or are held (not EUR). The simulator and the matcher are both in this repository and deterministic, so 100 % says the matching and the ledger release do what they claim on these hazards, not that every bank's statement reads cleanly.

CI runs the offline eval on every push and fails if the clean-set exact match drops below 100% or the overall field accuracy below 70% (just under the measured baseline). It also fails if the review queue flags less than 83% of the injected errors without a supplier register (94% with one), or flags any correct invoice, and if the purchase order match, two-way or three-way, misses a deviation or flags an acceptable invoice, and if the payment proposal pays anything differently from the truth or matches it in less than 74% of the runs, and if reconciliation reports any unpaid transfer as cleared, gets any transfer status wrong or leaves the ledger wrong for the next run.

## License

MIT
