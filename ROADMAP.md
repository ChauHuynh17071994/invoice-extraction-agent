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
- [ ] Finnish invoice support (Y-tunnus, viitenumero, IBAN validation)
  - [x] Identifier module: Y-tunnus, FI/RF payment references and IBAN checksums
  - [x] Synthetic generator reuses the identifier module
  - [x] Validation layer flags invalid IBAN, VAT id and payment reference
  - [ ] Regex baseline reads Finnish labels (Laskun nro, Viite, Maksettava, ...)
  - [ ] Re-measure the baseline and document Finnish support in the README
- [ ] Export to ERP-ready CSV (IFS supplier invoice import format)
  - [ ] Export module: header + line rows in an IFS-style supplier invoice layout
  - [ ] `invoice-agent export-csv` CLI command
- [ ] Dockerfile
  - [ ] Image for the CLI and the API, non-root
  - [ ] CI: build the image and run an offline extraction inside it
