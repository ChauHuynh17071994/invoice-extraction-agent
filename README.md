# invoice-extraction-agent

> 🚧 **Work in progress.** Built in small, tested increments. See [ROADMAP.md](ROADMAP.md) for live progress.

Turn invoice PDFs into structured, schema-validated JSON with an LLM, check the numbers add up, retry with the validation errors when they don't, and measure field-level accuracy against ground truth.

## Status

v0.1 in progress. Working today (all offline, no API key):

- `Invoice` schema (pydantic) with exact `Decimal` money, normalised VAT ids, IBANs and ISO currency codes.
- Seeded generator of fictional Finnish/Nordic invoices: PDF plus ground-truth JSON, two layouts, three date formats, Finnish and English number formats, valid IBAN, Y-tunnus and reference-number check digits.
- PDF to text with pypdf layout mode (table rows stay intact), plain-mode fallback and detection of scans without a text layer.
- Rule-based baseline extractor. On the clean generated layouts it recovers the full invoice; harder variants come with the eval set (see the roadmap) so the LLM comparison is meaningful.

```bash
pip install -e ".[dev]"
pytest -q
python -c "from invoice_agent.synth import generate; generate('samples', 5)"
```

Next: Claude extractor with tool use, a validation layer (totals, VAT, dates) and a self-correction loop. See [ROADMAP.md](ROADMAP.md).

## License

MIT
