# invoice-extraction-agent

Turn invoice PDFs into structured, schema-validated JSON with an LLM, check the numbers add up, retry with the validation errors when they don't, and measure field-level accuracy against ground truth.

## Problem

Accounts-payable teams still key supplier invoices into the ERP by hand. Every supplier lays its PDF out differently, so template rules break on the first new layout, and a plain LLM call is not safe either: it can return totals that do not add up or invent a due date that is not on the page. This project treats extraction as a pipeline with checks: a structured schema, arithmetic and date validation, a retry that hands the model its own errors, a per-field confidence score that routes doubtful invoices to a person, and an eval set that measures field-level accuracy so a prompt or model change can be compared with numbers instead of impressions.

## Status

v0.1 (extraction pipeline) is complete; v0.2 (evaluation) is in progress: eval set, metrics and offline gate are done, the Claude run is pending. See [ROADMAP.md](ROADMAP.md).

## Features

- **Schema**: `Invoice` (pydantic) with exact `Decimal` money, normalised VAT ids and IBANs, ISO currency codes.
- **Extractors**
  - `regex-baseline`: offline rule-based extractor, no API key, used in CI and as the floor to beat.
  - `claude`: Anthropic Messages API with one forced tool, `record_invoice`, whose input schema is the `Invoice` JSON schema.
- **Validation**: line `qty x unit_price = amount`, `sum(lines) = subtotal`, per-line VAT = `vat_total`, `subtotal + VAT = total`, due date after issue date, no future dates. Every problem is reported, not just the first.
- **Self-correction**: schema or validation errors go back to Claude as an `is_error` tool result in the same conversation; at most 2 retries, then the best attempt is returned with its remaining issues.
- **Confidence and review queue**: each field scores 1.0 when its value is found in the PDF text and passes the checks, 0.5 when it cannot be found (possible hallucination), 0.2 when a check fails on it. Invoices with any field below 0.7 are appended to a JSONL review queue.
- **CLI** and **FastAPI** (`POST /extract`) on top of the same service function.
- **Synthetic data**: seeded fictional Finnish/Nordic invoices rendered to PDF with ground-truth JSON (valid IBAN, Y-tunnus and reference check digits).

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
    V --> S[confidence per field]
    S -->|all fields >= 0.7| OUT[JSON record]
    S -->|any field < 0.7| Q[(review queue JSONL)]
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

Measured with `invoice-agent eval` (offline, 2026-12-05):

| extractor | set | extraction rate | exact match | field accuracy | line-item F1 |
|---|---|---|---|---|---|
| regex baseline | clean (15) | 100.0% | 100.0% | 100.0% | 100.0% |
| regex baseline | hard (15) | 0.0% | 0.0% | 0.0% | 0.0% |
| regex baseline | all (30) | 50.0% | 50.0% | 50.0% | 50.0% |
| Claude | all (30) | not run yet: needs `ANTHROPIC_API_KEY` | | | |

The rule baseline is all-or-nothing: on the hard variants its patterns miss the invoice number, dates or totals, the schema check fails and nothing is returned. That gap is what the Claude extractor is for; its numbers will be added here only after a real run (`invoice-agent eval --extractor claude`).

CI runs the offline eval on every push and fails if the clean-set exact match drops below 100% or the overall field accuracy below 50% (the measured baseline).

## License

MIT
