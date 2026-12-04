"""Synthetic invoices: fictional companies, ground-truth JSON and rendered PDFs.

Everything is generated from a seed, so the eval set is reproducible. Two
layouts and several date/number formats make the extraction task non-trivial
(the PDF never contains the JSON verbatim).

Requires the ``generate`` extra (fpdf2) for PDF rendering only; the
ground-truth side has no extra dependencies.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from .schema import Invoice, LineItem, Party

CENT = Decimal("0.01")

SUPPLIERS = [
    ("Pohjola Tools Oy", "Teollisuustie 4, 02150 Espoo"),
    ("Lumikki Office Supplies Oy", "Hämeenkatu 12, 33100 Tampere"),
    ("Kajaste Software Ltd", "Linnankatu 9, 20100 Turku"),
    ("Revontuli Cleaning Oy", "Kauppakatu 21, 40100 Jyväskylä"),
    ("Saimaa Freight Oy", "Satamatie 3, 53900 Lappeenranta"),
    ("Nordbyte Consulting AB", "Storgatan 18, 111 51 Stockholm"),
]
BUYERS = [
    ("Kide Logistics Ltd", "Ratapihantie 11, 00520 Helsinki"),
    ("Aalto Bakery Oy", "Leipurinkuja 2, 90100 Oulu"),
    ("Mänty Retail Oy", "Torikatu 5, 15100 Lahti"),
]
PRODUCTS = [
    ("Torque wrench", Decimal("45.50")),
    ("Safety gloves (pair)", Decimal("6.90")),
    ("A4 copy paper, 500 sheets", Decimal("5.40")),
    ("Office chair", Decimal("189.00")),
    ("Consulting, hour", Decimal("95.00")),
    ("Software licence, monthly", Decimal("29.00")),
    ("Floor cleaning, m2", Decimal("1.85")),
    ("Pallet transport", Decimal("62.00")),
    ("Printer toner", Decimal("74.90")),
    ("Cable ties, 100 pcs", Decimal("3.20")),
]
VAT_RATES = [Decimal("25.5"), Decimal("14"), Decimal("10")]
DATE_FORMATS = ["%Y-%m-%d", "%d.%m.%Y", "%d %b %Y"]


def money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def finnish_reference(base: int) -> str:
    """Finnish payment reference (viitenumero): base digits + 7-3-1 check digit."""
    digits = str(base)
    weights = [7, 3, 1]
    total = sum(int(d) * weights[i % 3] for i, d in enumerate(reversed(digits)))
    return digits + str((10 - total % 10) % 10)


def finnish_iban(bban: str) -> str:
    """Valid FI IBAN (mod-97 check digits) for a 14-digit fictional BBAN."""
    rearranged = bban + "1518" + "00"  # F=15, I=18
    check = 98 - int(rearranged) % 97
    return f"FI{check:02d}{bban}"


def finnish_vat_id(rng: random.Random) -> str:
    """Fictional Y-tunnus with a valid mod-11 check digit, as a VAT id (FI + 8 digits)."""
    while True:
        body = f"{rng.randint(1000000, 3299999):07d}"
        remainder = sum(int(d) * w for d, w in zip(body, [7, 9, 10, 5, 8, 4, 2], strict=True)) % 11
        if remainder == 1:
            continue
        return f"FI{body}{0 if remainder == 0 else 11 - remainder}"


@dataclass(frozen=True)
class SyntheticInvoice:
    id: str
    invoice: Invoice
    layout: str
    date_format: str


def make_invoice(seed: int) -> SyntheticInvoice:
    rng = random.Random(seed)
    supplier_name, supplier_addr = rng.choice(SUPPLIERS)
    buyer_name, buyer_addr = rng.choice(BUYERS)
    vat_id = (
        f"SE{rng.randint(10**9, 10**10 - 1)}01"
        if supplier_name.endswith("AB")
        else finnish_vat_id(rng)
    )
    issue = date(2026, 1, 1) + timedelta(days=rng.randint(0, 330))
    lines = []
    for description, price in rng.sample(PRODUCTS, rng.randint(1, 5)):
        qty = Decimal(rng.choice([1, 1, 2, 3, 5, 10, 12, 40]))
        lines.append(
            LineItem(
                description=description,
                quantity=qty,
                unit_price=price,
                vat_rate=rng.choice(VAT_RATES),
                amount=money(qty * price),
            )
        )
    subtotal = money(sum((line.amount for line in lines), Decimal(0)))
    vat_total = money(sum((money(line.amount * line.vat_rate / 100) for line in lines), Decimal(0)))
    prefix = rng.choice(["INV", "LASKU", "F"])
    invoice = Invoice(
        supplier=Party(name=supplier_name, vat_id=vat_id, address=supplier_addr),
        buyer=Party(name=buyer_name, address=buyer_addr),
        invoice_number=f"{prefix}-{issue.year}-{rng.randint(1, 9999):04d}",
        issue_date=issue,
        due_date=issue + timedelta(days=rng.choice([7, 14, 30])),
        currency="EUR",
        line_items=lines,
        subtotal=subtotal,
        vat_total=vat_total,
        total=subtotal + vat_total,
        payment_reference=finnish_reference(rng.randint(1000, 99999999)),
        iban=finnish_iban(f"{rng.randint(10**13, 10**14 - 1)}"),
    )
    return SyntheticInvoice(
        id=f"inv-{seed:03d}",
        invoice=invoice,
        layout=rng.choice(["classic", "compact"]),
        date_format=rng.choice(DATE_FORMATS),
    )


def _fmt_money(value: Decimal, layout: str) -> str:
    """Classic layout prints 1,234.50; compact prints the Finnish style 1 234,50."""
    text = f"{value:,.2f}"
    return text if layout == "classic" else text.replace(",", " ").replace(".", ",")


def render_pdf(item: SyntheticInvoice, path: str | Path) -> Path:
    from fpdf import FPDF

    inv, layout = item.invoice, item.layout
    fmt_date = lambda d: d.strftime(item.date_format)  # noqa: E731
    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(
        0,
        10,
        "INVOICE" if layout == "classic" else "LASKU / INVOICE",
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.set_font("Helvetica", size=10)
    supplier = inv.supplier
    for text in (supplier.name, supplier.address or "", f"VAT ID: {supplier.vat_id}"):
        pdf.cell(0, 5, text, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    pdf.cell(
        0,
        5,
        "Bill to:" if layout == "classic" else "Asiakas / Customer:",
        new_x="LMARGIN",
        new_y="NEXT",
    )
    if inv.buyer:
        for text in (inv.buyer.name, inv.buyer.address or ""):
            pdf.cell(0, 5, text, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    meta = [
        ("Invoice number", inv.invoice_number),
        ("Invoice date", fmt_date(inv.issue_date)),
        ("Due date", fmt_date(inv.due_date) if inv.due_date else "-"),
        ("Reference", inv.payment_reference or "-"),
    ]
    for label, value in meta:
        pdf.cell(40, 5, f"{label}:")
        pdf.cell(0, 5, value, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    widths = (80, 20, 30, 20, 30)
    pdf.set_font("Helvetica", "B", 10)
    for width, head in zip(
        widths, ("Description", "Qty", "Unit price", "VAT %", "Amount"), strict=True
    ):
        pdf.cell(width, 6, head, border="B")
    pdf.ln()
    pdf.set_font("Helvetica", size=10)
    for line in inv.line_items:
        cells = (
            line.description,
            f"{line.quantity}",
            _fmt_money(line.unit_price, layout),
            f"{line.vat_rate}",
            _fmt_money(line.amount, layout),
        )
        for width, text in zip(widths, cells, strict=True):
            pdf.cell(width, 6, text)
        pdf.ln()
    pdf.ln(2)
    for label, value in (
        ("Subtotal", inv.subtotal),
        ("VAT", inv.vat_total),
        (f"Total {inv.currency}", inv.total),
    ):
        pdf.cell(150, 6, label, align="R")
        pdf.cell(30, 6, _fmt_money(value, layout), align="R", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    pdf.cell(0, 5, f"IBAN: {inv.iban}", new_x="LMARGIN", new_y="NEXT")
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(out))
    return out


def generate(out_dir: str | Path, count: int, start_seed: int = 1) -> list[SyntheticInvoice]:
    """Write ``<id>.pdf`` and ``<id>.json`` (ground truth) for ``count`` invoices."""
    out = Path(out_dir)
    items = [make_invoice(seed) for seed in range(start_seed, start_seed + count)]
    for item in items:
        render_pdf(item, out / f"{item.id}.pdf")
        (out / f"{item.id}.json").write_text(
            json.dumps(item.invoice.to_json_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    return items
