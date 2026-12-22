"""Export extracted invoices as ERP-ready CSV.

The layout follows how an IFS Cloud supplier invoice is structured: one
**header** row per invoice (supplier, invoice number, dates, currency, net /
VAT / gross amounts, payment reference, IBAN) and one **item** row per invoice
line, joined on ``company`` + ``supplier_id`` + ``invoice_no``. Column names are
this project's own and are meant to be mapped once in an IFS external-file /
data-migration template; they are not an official IFS file definition.

Conventions chosen for a clean import:

- dates as ISO ``YYYY-MM-DD``; money with a ``.`` decimal point and two
  decimals; quantities without trailing zeros
- ``;`` as the default delimiter (what Finnish Excel opens without a wizard)
- the supplier is identified by its ERP supplier id when a supplier register
  is given, otherwise by its VAT id (or name) for the ERP to match
- text taken from the PDF cannot start a spreadsheet formula (see ``_text``)
- credit notes are ``document_type`` CREDIT with negative amounts, so the file
  sums to the net amount owed
- VAT rates map to tax codes through ``tax_codes`` (falls back to the rate)
- ``po_number`` is the last header column (empty without a PO), so templates that
  map the earlier columns by position keep working
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path

from .schema import Invoice
from .suppliers import SupplierRegister

HEADER_COLUMNS = (
    "company",
    "supplier_id",
    "supplier_name",
    "document_type",
    "invoice_no",
    "invoice_date",
    "due_date",
    "currency",
    "net_amount",
    "vat_amount",
    "gross_amount",
    "payment_reference",
    "iban",
    "line_count",
    "po_number",
)
ITEM_COLUMNS = (
    "company",
    "supplier_id",
    "invoice_no",
    "line_no",
    "description",
    "quantity",
    "unit_price",
    "tax_code",
    "vat_rate",
    "net_amount",
    "vat_amount",
)
DOCUMENT_TYPES = {"invoice": "INVOICE", "credit_note": "CREDIT"}
CENT = Decimal("0.01")


def _money(value: Decimal) -> str:
    return f"{value.quantize(CENT):.2f}"


def _number(value: Decimal) -> str:
    text = format(value.normalize(), "f")
    return text


def _text(value: str | None) -> str:
    """Text that came from the supplier's PDF, made safe to open in a spreadsheet.

    Excel and LibreOffice run a cell starting with ``= + - @`` (or tab / CR) as a
    formula, so a crafted supplier name or line description could execute when
    someone opens the CSV. A leading apostrophe makes it plain text (OWASP advice).
    """
    value = value or ""
    return f"'{value}" if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value


@dataclass(frozen=True)
class ExportOptions:
    company: str = "10"
    """IFS company id the invoices are posted to."""
    delimiter: str = ";"
    tax_codes: Mapping[str, str] = field(default_factory=dict)
    """VAT rate (as printed, e.g. ``"25.5"``) -> IFS tax code."""
    register: SupplierRegister | None = None
    """Supplier master data; its ``supplier_id`` replaces the VAT id in the files."""


def supplier_id(invoice: Invoice, register: SupplierRegister | None = None) -> str:
    if register is not None:
        known = register.find(invoice.supplier.vat_id, invoice.supplier.name)
        if known is not None:
            return known.supplier_id
    return invoice.supplier.vat_id or invoice.supplier.name


def header_row(invoice: Invoice, options: ExportOptions | None = None) -> dict[str, str]:
    options = options or ExportOptions()
    return {
        "company": options.company,
        "supplier_id": _text(supplier_id(invoice, options.register)),
        "supplier_name": _text(invoice.supplier.name),
        "document_type": DOCUMENT_TYPES[invoice.document_type],
        "invoice_no": _text(invoice.invoice_number),
        "invoice_date": invoice.issue_date.isoformat(),
        "due_date": invoice.due_date.isoformat() if invoice.due_date else "",
        "currency": invoice.currency,
        "net_amount": _money(invoice.subtotal),
        "vat_amount": _money(invoice.vat_total),
        "gross_amount": _money(invoice.total),
        "payment_reference": _text(invoice.payment_reference),
        "iban": _text(invoice.iban),
        "line_count": str(len(invoice.line_items)),
        "po_number": _text(invoice.po_number),
    }


def item_rows(invoice: Invoice, options: ExportOptions | None = None) -> list[dict[str, str]]:
    options = options or ExportOptions()
    rows = []
    for n, line in enumerate(invoice.line_items, start=1):
        rate = _number(line.vat_rate)
        rows.append(
            {
                "company": options.company,
                "supplier_id": _text(supplier_id(invoice, options.register)),
                "invoice_no": _text(invoice.invoice_number),
                "line_no": str(n),
                "description": _text(line.description),
                "quantity": _number(line.quantity),
                "unit_price": _money(line.unit_price),
                "tax_code": options.tax_codes.get(rate, rate),
                "vat_rate": rate,
                "net_amount": _money(line.amount),
                "vat_amount": _money(line.amount * line.vat_rate / 100),
            }
        )
    return rows


def _render(columns: tuple[str, ...], rows: Iterable[dict[str, str]], delimiter: str) -> str:
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=columns, delimiter=delimiter, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return buf.getvalue()


def to_csv(invoices: Iterable[Invoice], options: ExportOptions | None = None) -> tuple[str, str]:
    """Return ``(headers_csv, items_csv)`` for the given invoices."""
    options = options or ExportOptions()
    invoices = list(invoices)
    headers = _render(HEADER_COLUMNS, (header_row(i, options) for i in invoices), options.delimiter)
    items = _render(
        ITEM_COLUMNS,
        (row for i in invoices for row in item_rows(i, options)),
        options.delimiter,
    )
    return headers, items


def write_csv(
    invoices: Iterable[Invoice], out_dir: str | Path, options: ExportOptions | None = None
) -> tuple[Path, Path]:
    """Write ``supplier_invoices.csv`` and ``supplier_invoice_items.csv`` (UTF-8 with BOM)."""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    headers, items = to_csv(invoices, options)
    head_path, item_path = out / "supplier_invoices.csv", out / "supplier_invoice_items.csv"
    # BOM so Excel detects UTF-8 (ä, ö in Finnish supplier names).
    head_path.write_text(headers, encoding="utf-8-sig")
    item_path.write_text(items, encoding="utf-8-sig")
    return head_path, item_path
