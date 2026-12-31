# Roadmap

Each item is one small, reviewable commit. Stack: Python 3.11+, pydantic, pypdf, Anthropic API, FastAPI, pytest.

## v0.1 — extraction pipeline
- [x] Repository setup, license, roadmap
- [x] pyproject, package layout, ruff + pytest config
- [x] Invoice schema (pydantic): supplier, VAT id, invoice number, dates, currency, line items, totals
- [x] Synthetic invoice generator (fictional companies) producing PDFs + ground-truth JSON
- [x] PDF text extraction with layout-preserving fallback
- [x] Extractor interface + offline rule-based baseline extractor
- [x] Claude extractor using tool use / structured output
- [x] Validation layer: schema validation, totals = sum(lines) + VAT, date sanity
- [x] Self-correction loop: re-prompt with validation errors (max 2 retries)
- [x] Confidence flags and human-review queue for low-confidence fields
- [x] CLI: extract a file or folder to JSON
- [x] FastAPI endpoint: POST /extract (PDF upload)
- [x] Unit tests for schema, validation and baseline extractor

## v0.2 — evaluation
- [x] Eval set: 30 synthetic invoices with ground truth
  - [x] Harder variants (other label wording, missing fields, multi-currency, totals block on the left) so the clean layouts don't make the rule baseline look perfect
- [x] Field-level metrics: exact match, numeric tolerance, line-item F1
- [ ] Baseline vs Claude comparison table in README
  - [x] Eval runner: extract the eval set, score it, write JSON + markdown reports split by variant
  - [x] Measured baseline numbers in the README
  - [ ] Claude run on the eval set (needs ANTHROPIC_API_KEY; not available in CI) and its column in the table
- [x] CI: lint + tests + offline eval gate
  - [x] CI: lint + tests on Python 3.11/3.12
  - [x] Offline eval gate
- [x] README: architecture, metrics, quickstart
  - [x] Architecture diagram and quickstart
  - [x] Measured baseline numbers
  - [x] Problem statement, metric definitions and eval quickstart

## v0.3
- [x] Finnish invoice support (Y-tunnus, viitenumero, IBAN validation)
  - [x] Identifier module: Y-tunnus, FI/RF payment references and IBAN checksums
  - [x] Synthetic generator reuses the identifier module
  - [x] Validation layer flags invalid IBAN, VAT id and payment reference
  - [x] Regex baseline reads Finnish labels (Laskun nro, Viite, Maksettava, ...)
  - [x] Re-measure the baseline and document Finnish support in the README
- [x] Export to ERP-ready CSV (IFS supplier invoice import format)
  - [x] Export module: header + line rows in an IFS-style supplier invoice layout
  - [x] `invoice-agent export-csv` CLI command
- [x] Dockerfile
  - [x] Image for the CLI and the API, non-root
  - [x] CI: build the image and run an offline extraction inside it

## v0.4 — safe unattended runs
Things that go wrong when the pipeline runs over a folder of real supplier PDFs with nobody watching.
- [x] Batch robustness: a corrupt or scanned PDF becomes a failed record instead of aborting the folder
- [x] Grounding compares whole numbers, so `99.00` is no longer "found" inside `199.00`
- [x] CSV export neutralises spreadsheet formulas in supplier-controlled text
- [x] Duplicate invoices (same supplier + invoice number) are held back from the ERP export
  - [x] Across runs, with an export ledger
- [x] Claude prompt treats the invoice text as data (injected instructions, fake closing tags)
- [x] Measure the review queue: inject known extraction errors and report how many get flagged
  - [x] Seeded fault injection into correct extractions
  - [x] `invoice-agent eval-review` with detection rate per fault, false alarms and a gate
  - [x] Close the blind spots the first run found: currency fallback, buyer, reference as number, lost due date, swapped quantity and price
  - [x] Add errors the checks are not designed for (right value, wrong place)
  - [x] CI gate + measured table in the README, including what is *not* caught
- [x] Credit notes (hyvityslasku)
  - [x] Schema and validation: document type, sign rules
  - [x] Synthetic credit notes and the regex baseline
  - [x] Document type in the ERP export
- [x] `invoice-agent review`: list the queue, approve or correct an invoice, export the result
- [x] Multi-page invoice coverage
  - [x] 90 line items over 3 pages through the offline pipeline
  - [x] Long invoices with Claude: enough output tokens, and a clear error when the answer is cut off

## v0.5 — supplier master data
Checks that need what the accounts-payable team already knows about its suppliers, not only what the PDF says. The costliest invoice fraud (a "new bank account" on an otherwise correct invoice) passes every checksum and every sum.
- [x] Supplier register: load a CSV of known suppliers (ERP supplier id, name, VAT id, bank accounts)
- [x] Register checks: unknown supplier, IBAN not on file for this supplier, name differs from the register
- [x] `extract --suppliers` / `INVOICE_AGENT_SUPPLIERS`: register issues lower the confidence and route to review
- [x] ERP export uses the supplier id from the register instead of the VAT id
- [x] `generate --supplier-register` writes a register that matches the synthetic invoices
- [x] Fault: supplier bank account replaced by another valid IBAN (invoice redirection)
- [x] `eval-review --suppliers`: detection with and without the register, and a CI gate
- [x] Batch summary: `extract --out` writes `_summary.json` with counts and the most common review reasons
- [x] README: supplier register section with measured numbers
- [x] Release 0.4.0: version bump and changelog

## v0.6 — purchase order matching
Accounts payable pays an invoice only when it matches what was ordered (two-way match). The common supplier mistakes are invisible to the arithmetic checks: a price above the agreed one, more units billed than ordered, a line nobody ordered, an invoice against someone else's order.
- [x] Schema: optional `po_number`; the Claude prompt reads it
- [x] Regex baseline reads PO labels (PO number, Order no, Tilausnumero)
- [x] Purchase order register: load a CSV of order lines (po_number, supplier VAT id, currency, description, quantity, unit price)
- [x] Match checks: unknown PO, PO of another supplier, other currency, price above the order, quantity above the order, line not on the order
- [x] `extract --purchase-orders` / `INVOICE_AGENT_PURCHASE_ORDERS`: PO issues route to review
- [x] Synthetic invoices with a PO number and `generate --purchase-orders` writing the matching orders
- [x] `invoice-agent eval-po`: end-to-end from PDF with seeded billing deviations (detection, false alarms, tolerance)
- [x] ERP export: `po_number` column on the header row
- [x] CI gate for `eval-po` and a Docker smoke test
- [x] README: purchase order section with measured numbers
- [x] Release 0.5.0: version bump and changelog

## v0.7 — order billed across invoices
v0.6 matches one invoice at a time, so a second invoice for the full quantity of the same order passes. Accounts payable needs to know what was already billed.
- [x] Billed-quantity ledger: JSONL of units billed per order line; credit notes give units back
- [x] `export-csv --po-ledger` records exported invoices; `extract --po-ledger` (and `INVOICE_AGENT_PO_LEDGER`) counts them in the quantity check
- [x] `eval-po`: deviation "order billed again in full" against a ledger, measured and gated
- [x] README and changelog: close the "not covered yet" note with measured numbers

## v0.8 — three-way match (goods receipts)
v0.6/v0.7 compare the invoice with the order only, so billing for units that were ordered but not delivered yet passes. A three-way match also checks the goods receipt: pay for what arrived.
- [x] Release 0.6.0 (v0.7): version bump and changelog
- [x] Goods receipt register: load a CSV of received quantities per order line (returns as negative rows)
- [x] Match check: more units billed (with earlier invoices) than received is an error; an order with nothing received yet is named in the message
- [x] `extract --goods-receipts` / `INVOICE_AGENT_GOODS_RECEIPTS`: receipt issues route to review
- [x] `generate --goods-receipts` writes receipts for the full ordered quantities
- [x] `eval-po`: deviations "billed before delivery" (flag) and "billed what was received" (pass), measured
- [x] Order lines marked `goods_receipt=no` (services) skip the receipt check
- [x] CI gate and a Docker smoke test with goods receipts
- [x] README and changelog: three-way match section with measured numbers

## v0.9 — payment proposal
Approved invoices still have to be paid: on time, once, to the account on file, net of credit notes, and on the discount date when the supplier offers an early-payment discount. The output is a proposal to review and a SEPA credit transfer file for the bank.
- [x] Release 0.7.0 (v0.8): version bump and changelog
- [x] Schema: optional cash discount (percent, days); a warning when the discount period ends after the due date
- [x] Regex baseline reads payment terms (`2 % 10 days, net 30`, `2 % 8 pv, 14 pv netto`); the Claude prompt asks for them
- [x] Synthetic invoices print payment terms; `generate --payment-terms`
- [x] Payment proposal: pay on the discount date while it is open, otherwise on the due date; overdue invoices on the run date; later ones deferred; no due date is held
- [x] Proposal safety: credit notes netted against the same supplier, invalid or unregistered IBANs held, invoices in a payment ledger not paid twice
- [x] SEPA credit transfer file (pain.001.001.03) with structured creditor references
- [x] `invoice-agent pay`: proposal CSV and pain.001 XML from extraction records
- [x] `invoice-agent eval-pay`: proposal from PDFs against the proposal from ground truth, with seeded payment hazards
- [x] CI gate and a Docker smoke test
- [x] README payment section with measured numbers and changelog

## v0.10 — bank reconciliation (camt.053)
A bank file sent is not a payment made: a transfer can be returned (closed account, wrong name), booked for a different amount, or not booked yet, and the statement can show debits nobody sent. Reconciliation reads the bank's account statement and closes the loop: cleared payments stay in the payment ledger, returned ones are released so the next run pays them again.
- [x] Release 0.8.0 (v0.9): version bump and changelog
- [x] Payment ledger rows carry the pain.001 EndToEndId of their transfer
- [x] Read a pain.001.001.03 file back into the transfers it requested
- [x] Read a camt.053.001.02 statement: booked entries, debit/credit, EndToEndId, references, return reason codes
- [x] Reconcile transfers with statement entries: cleared, amount differs, returned, not booked yet, unknown debit
- [x] Returned payments are released from the payment ledger so the next run pays them again
- [x] Bank simulator: a camt.053 statement for a pain.001 file, with seeded returns, short bookings, missing and unknown entries
- [x] `invoice-agent reconcile`: reconciliation CSV and summary, `--payment-ledger` releases returns
- [x] `invoice-agent simulate-bank`: a camt.053 statement for a pain.001 file from the command line, hazards by transfer number
- [x] `invoice-agent eval-reconcile`: eval set paid, booked by the simulator with hazards, reconciled and scored
- [ ] CI gate and a Docker smoke test
- [ ] README reconciliation section with measured numbers and changelog
