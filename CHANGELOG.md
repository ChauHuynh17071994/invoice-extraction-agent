# Changelog

## Unreleased

Bank reconciliation against camt.053 statements (roadmap v0.10).

### Added
- `invoice_agent.sepa.read_pain001`: the transfers a pain.001.001.03 file requested; every transfer has an `EndToEndId` (`Transfer.end_to_end`), now also recorded in the payment ledger.
- `invoice_agent.camt`: camt.053.001.02 reader (booked and pending entries, debit/credit, batch bookings split per transaction, EndToEndId, counterparty, creditor reference, SEPA return reason codes) and a writer for tests.
- `invoice_agent.reconcile`: cleared, returned, amount differs, booked twice, not booked, unknown debit; a debit without an EndToEndId is matched on account, amount and reference.
- `PaymentLedger.release`: a returned transfer is released with an append-only `released` row, so the next run pays the invoice again.
- `invoice-agent reconcile` (CSV and summary, `--payment-ledger`, `--fail-on-open`) and `invoice-agent simulate-bank` (a pretend bank with hazards per transfer number and extra debits).
- `invoice-agent eval-reconcile`: measured 90 of 90 transfer outcomes right on the eval set (530 of 530 on 200 held-out invoices), 0 false clears, ledger right for every document in the next run; CI gate and a Docker smoke test.

### Changed
- Payment ledger rows written by `pay` with a bank file have an `end_to_end` field; older ledgers still load.

## 0.8.0 — 2026-12-31

Payment proposal with SEPA credit transfers (roadmap v0.9).

### Added
- `Invoice.cash_discount` (percent, days): the regex baseline reads `2 % 10 days, net 30`, `2 % 8 pv, 14 pv netto` and `2/10 net 30`, and the Claude prompt asks for it; a discount period that ends after the due date is a warning.
- `generate --payment-terms`: three fictional suppliers offer a discount on 14- and 30-day invoices.
- `invoice_agent.payments`: payment proposal (discount date, due date, overdue, defer, hold), credit notes netted per supplier, IBAN and supplier register checks, and a `PaymentLedger` against paying an invoice twice.
- `invoice_agent.sepa`: pain.001.001.03 bank file with structured creditor references.
- `invoice-agent pay`: proposal CSV, and with `--debtor-iban` the bank file; the ledger is written only after the bank file.
- `invoice-agent eval-pay`: proposal from PDFs against the proposal from ground truth, with payment hazards. Measured: 68 of 91 runs match the truth on the eval set (402 of 586 on 200 held-out invoices), 0 wrong payments, the rest in review; CI gate and a Docker smoke test.

## 0.7.0 — 2026-12-27

Three-way match with goods receipts (roadmap v0.8).

### Added
- `invoice_agent.goods_receipts`: load received quantities from CSV (`po_number;description;quantity;received_on`, one row per delivery, returns as negative rows).
- `extract --goods-receipts` and `INVOICE_AGENT_GOODS_RECEIPTS` (re-read per API request, checked at start-up): more units billed than received, counting earlier invoices in the billed-quantity ledger, is an error and routes the invoice to review.
- Optional `goods_receipt` column (`yes` / `no`) in the purchase order file, so service lines are not held for a receipt.
- `generate --goods-receipts`: receipts for everything the synthetic invoices bill.
- `eval-po --goods-receipts` with receipt deviations (nothing received, one unit missing: flag; two deliveries, extra units sent back, partial delivery billed as received: pass). Measured: 242 of 242 deviations flagged on the eval set (1408 of 1408 on 200 held-out invoices), 0 of 175 acceptable invoices flagged (0 of 988); CI gate and a Docker smoke test.

### Changed
- The purchase order CSV written by `generate --purchase-orders` has a new last column, `goods_receipt`.

## 0.6.0 — 2026-12-23

Purchase orders billed across invoices (roadmap v0.7).

### Added
- `BilledLedger`: a JSONL file of units billed per purchase order line; credit notes give units back.
- `export-csv --po-ledger` records the exported invoices; `extract --po-ledger` and `INVOICE_AGENT_PO_LEDGER` (re-read per API request) count them in the quantity check, so the same order billed again under a new invoice number goes to review.
- `eval-po` deviations "order billed again in full" (flag) and "rest of a partial delivery" (pass). Measured: 198 of 198 deviations flagged on the eval set (1152 of 1152 on 200 held-out invoices), 0 of 109 acceptable invoices flagged (0 of 614).

## 0.5.0 — 2026-12-22

Purchase order matching (roadmap v0.6).

### Added
- `Invoice.po_number`; the regex baseline reads `PO number`, `Purchase order`, `Your order no`, `Tilausnumero` and similar labels, and the Claude prompt asks for it.
- `invoice_agent.purchase_orders`: load open order lines from CSV (`po_number;supplier_vat_id;currency;description;quantity;unit_price`) and match an invoice against its order. A unit price more than 0.5 % above the order, more units than ordered, another supplier's order or another currency is an error; a missing or unknown PO number and a line that is not on the order are warnings.
- `extract --purchase-orders` and `INVOICE_AGENT_PURCHASE_ORDERS` for the API: mismatches lower the confidence and route the invoice to review.
- `generate --purchase-orders`: prints a PO number on each synthetic invoice and writes the matching orders.
- `invoice-agent eval-po`: seeded billing deviations rendered to PDF and run through the offline pipeline. Measured: 176 of 176 deviations flagged on the eval set (1024 of 1024 on 200 held-out invoices), no false alarms on matching invoices, partial deliveries, lower prices or prices within the tolerance; CI gate.

### Changed
- `supplier_invoices.csv` has a new last column, `po_number` (empty when the invoice cites no order).
- `po_number` is scored for confidence like the other header fields.

### Known gaps
- Units billed on earlier invoices against the same order are not tracked, so a second invoice for the full quantity passes the match (fixed in 0.6.0).

## 0.4.0 — 2026-12-21

Supplier master data (roadmap v0.5).

### Added
- `invoice_agent.suppliers`: load a supplier register CSV (`supplier_id;name;vat_id;ibans`) and compare invoices with it.
- `extract --suppliers` and `INVOICE_AGENT_SUPPLIERS` for the API: an IBAN that is not on file for the supplier is an error (review, not exported until approved); an unknown supplier, a different name for a known VAT id or a supplier without any account on file is a warning.
- `export-csv --suppliers`: the ERP supplier id from the register replaces the VAT id; suppliers that are not in the register are skipped.
- `generate --supplier-register`: a register matching the synthetic invoices.
- Fault `IBAN: replaced by another valid account` (invoice redirection) and `eval-review --suppliers`. Measured on the eval set: 383 of 461 injected errors flagged without a register, 436 of 461 with one (held out: 2519 and 2880 of 3041), no false alarms; CI gates at 0.83 and 0.94.
- `extract --out` writes `_summary.json` with ok / review / failed counts and the fields that most often sent invoices to review.

### Changed
- The review-queue CI gate without a register drops from 0.88 to 0.83 because the new fault cannot be caught without one; the detection of the 18 earlier kinds is unchanged.
- `export-csv` ignores JSON files whose name starts with `_` in the records folder.

## 0.3.0 — 2026-12-20

Safe unattended runs (roadmap v0.4).

### Added
- `invoice-agent eval-review`: injects 18 kinds of known extraction errors and measures how many reach the review queue (383 of 431 on the eval set, 2519 of 2841 on 200 held-out invoices, no false alarms); CI gate.
- `invoice-agent review list | approve | reject` with field corrections, re-validation and a decision log.
- Credit notes: `document_type`, sign rules, synthetic generator (`generate --credit-notes`), baseline support and a `document_type` column in the ERP export.
- Duplicate detection in `export-csv`, across runs with `--ledger`.

### Fixed
- One corrupt, scanned or password-protected PDF no longer aborts a folder run.
- Grounding matches whole tokens, so `99.00` is no longer found inside `199.00`.
- A lost currency, invented buyer, lost due date, swapped quantity/price and a payment reference used as invoice number now lower the confidence.
- Supplier text cannot start a spreadsheet formula in the CSV files.
- Invoice text cannot close its own data section in the Claude prompt.
- A Claude answer cut off at the output limit is an error instead of an invoice with missing lines; limit raised from 4096 to 16000 tokens.

### Changed
- `vat_total` may be negative in the schema; the sign is checked against `document_type` in validation.
- `supplier_invoices.csv` has a new `document_type` column after `supplier_name`; update import templates.

## 0.2.0 — 2026-12-06

Finnish invoice support, ERP export and Docker (roadmap v0.3).

### Added
- `invoice_agent.finnish`: Y-tunnus / FI VAT id, viitenumero, RF creditor reference and IBAN check digits.
- Validation errors for IBAN, Finnish VAT id and payment reference checksums (fed back to Claude in the retry).
- Regex baseline reads Finnish labels (`Laskun nro`, `Laskun pvm`, `Maksettava viimeistään`, `Viite`, `Veroton yhteensä`, `ALV yhteensä`, `Maksettava`).
- `invoice_agent.export` and `invoice-agent export-csv`: IFS-style supplier invoice header + item CSV, tax-code mapping, review-flagged invoices skipped by default.
- Dockerfile (non-root, healthcheck) and a CI job that builds it and smoke tests the CLI, CSV export and API.
- README: problem statement, metric definitions, evaluation quickstart, Finnish, export and Docker sections.

### Changed
- Offline eval baseline: hard set 0.0% -> 46.7%, overall field accuracy 50.0% -> 73.3%; CI floor raised from 0.5 to 0.7.
- Synthetic generator uses the shared identifier module (eval set unchanged).

## 0.1.0 — 2026-12-05

Extraction pipeline (v0.1) plus the first part of the evaluation work (v0.2).

### Added
- Claude extractor: forced `record_invoice` tool whose input schema is the `Invoice` model.
- Validation layer: line amounts, subtotal, per-line VAT, total and date sanity; reports every issue.
- Self-correction loop: validation and schema errors sent back as `is_error` tool results, max 2 retries.
- Per-field confidence (grounding in the PDF text + checks) and a JSONL human-review queue.
- CLI: `invoice-agent extract` (file or folder), `generate` (incl. `--eval-set`) and `eval` with gates.
- FastAPI `POST /extract` for PDF uploads and `GET /health`.
- Hard synthetic variants and a fixed 30-invoice eval set (15 clean, 15 hard).
- Metrics: field exact match, money tolerance, line-item precision/recall/F1.
- CI: offline eval job with a baseline gate and the eval table in the job summary.
- `.env.example`.

## 0.0.1

- Invoice schema, synthetic invoice generator, PDF text extraction and the regex baseline.
