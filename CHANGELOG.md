# Changelog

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
