# invoice-extraction-agent

Turn invoice PDFs into structured, schema-validated JSON with an LLM, check the numbers add up, retry with the validation errors when they don't, and measure field-level accuracy against ground truth.

## Status

v0.1 (extraction pipeline) is complete; v0.2 (evaluation) is in progress. See [ROADMAP.md](ROADMAP.md).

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

# with Claude (needs ANTHROPIC_API_KEY)
pip install -e ".[anthropic]"
invoice-agent extract samples/inv-001.pdf --extractor claude

# HTTP API
uvicorn invoice_agent.api:app
curl -F file=@samples/inv-001.pdf http://127.0.0.1:8000/extract
```

The baseline recovers the clean generated layouts exactly; harder variants and field-level metrics come with the v0.2 eval set, so no accuracy numbers are claimed yet.

## License

MIT
