"""Synthetic invoices: fictional companies, ground-truth JSON and rendered PDFs.

Everything is generated from a seed, so the eval set is reproducible. Two
layouts and several date/number formats make the extraction task non-trivial
(the PDF never contains the JSON verbatim).

Requires the ``generate`` extra (fpdf2) for PDF rendering only; the
ground-truth side has no extra dependencies.
"""

from __future__ import annotations

import dataclasses
import json
import random
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from .finnish import make_iban, make_reference, y_tunnus_check_digit
from .goods_receipts import GoodsReceiptRegister, ReceiptLine
from .purchase_orders import OrderLine, PurchaseOrder, PurchaseOrderRegister, normalise_po
from .schema import CashDiscount, Invoice, LineItem, Party
from .suppliers import Supplier, SupplierRegister, normalise_iban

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
    return make_reference(base)


def finnish_iban(bban: str) -> str:
    """Valid FI IBAN (mod-97 check digits) for a 14-digit fictional BBAN."""
    return make_iban("FI", bban)


def finnish_vat_id(rng: random.Random) -> str:
    """Fictional Y-tunnus with a valid mod-11 check digit, as a VAT id (FI + 8 digits)."""
    while True:
        body = f"{rng.randint(1000000, 3299999):07d}"
        check = y_tunnus_check_digit(body)
        if check is not None:
            return f"FI{body}{check}"


DEFAULT_LABELS = {
    "number": "Invoice number",
    "date": "Invoice date",
    "due": "Due date",
    "ref": "Reference",
    "subtotal": "Subtotal",
    "vat": "VAT",
    "total": "Total",
}
HARD_LABELS = [
    {
        "number": "Bill no.",
        "date": "Document date",
        "due": "Payment due",
        "ref": "Payment reference",
        "subtotal": "Net amount",
        "vat": "Tax",
        "total": "Amount due",
    },
    {
        "number": "Laskun nro",
        "date": "Laskun pvm",
        "due": "Maksettava viimeistään",
        "ref": "Viite",
        "subtotal": "Veroton yhteensä",
        "vat": "ALV yhteensä",
        "total": "Maksettava",
    },
    {
        "number": "Our ref. no",
        "date": "Dated",
        "due": "Pay by",
        "ref": "RF ref",
        "subtotal": "Sum excl. VAT",
        "vat": "VAT amount",
        "total": "Grand total",
    },
]
HARD_CURRENCIES = ["EUR", "SEK", "NOK", "USD"]


@dataclass(frozen=True)
class SyntheticInvoice:
    id: str
    invoice: Invoice
    layout: str
    date_format: str
    variant: str = "clean"
    """``clean`` (standard labels and layout) or ``hard`` (see ``make_hard_invoice``)."""
    labels: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_LABELS))
    totals_left: bool = False
    money_style: str | None = None
    """``None`` follows the layout; ``dot-comma`` prints 1.234,50."""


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


def make_hard_invoice(seed: int) -> SyntheticInvoice:
    """A harder variant of ``make_invoice(seed)``.

    Uses a separate random stream so the clean invoice for the same seed is
    unchanged, then applies some of: other label wording (English or Finnish),
    missing buyer / due date / reference, a non-EUR currency, totals block on
    the left and ``1.234,50`` number formatting. The ground truth reflects what
    the PDF actually shows (missing fields are ``None``).
    """
    base = make_invoice(seed)
    rng = random.Random(seed * 7919 + 17)
    update: dict = {}
    if rng.random() < 0.35:
        update["buyer"] = None
    if rng.random() < 0.35:
        update["due_date"] = None
    if rng.random() < 0.35:
        update["payment_reference"] = None
    if rng.random() < 0.5:
        update["currency"] = rng.choice(HARD_CURRENCIES[1:])
    return SyntheticInvoice(
        id=f"hard-{seed:03d}",
        invoice=base.invoice.model_copy(update=update),
        layout=base.layout,
        date_format=rng.choice([*DATE_FORMATS, "%d/%m/%Y"]),
        variant="hard",
        labels=dict(rng.choice(HARD_LABELS)),
        totals_left=rng.random() < 0.5,
        money_style="dot-comma" if rng.random() < 0.4 else None,
    )


def make_credit_note(seed: int) -> SyntheticInvoice:
    """``make_invoice(seed)`` turned into a credit note: negative amounts, no due date.

    Kept out of ``eval_set`` so its published numbers stay comparable.
    """
    base = make_invoice(seed)
    inv = base.invoice
    lines = [
        line.model_copy(update={"unit_price": -line.unit_price, "amount": -line.amount})
        for line in inv.line_items
    ]
    credit = inv.model_copy(
        update={
            "document_type": "credit_note",
            "invoice_number": f"CN-{inv.invoice_number}",
            "due_date": None,
            "line_items": lines,
            "subtotal": -inv.subtotal,
            "vat_total": -inv.vat_total,
            "total": -inv.total,
        }
    )
    finnish = base.layout == "compact"
    labels = DEFAULT_LABELS | {
        "number": "Hyvityslaskun nro" if finnish else "Credit note number",
        "date": "Päiväys" if finnish else "Date",
    }
    return SyntheticInvoice(
        id=f"credit-{seed:03d}",
        invoice=credit,
        layout=base.layout,
        date_format=base.date_format,
        variant="credit",
        labels=labels,
    )


def _title(item: SyntheticInvoice) -> str:
    if item.invoice.document_type == "credit_note":
        return "CREDIT NOTE" if item.layout == "classic" else "HYVITYSLASKU / CREDIT NOTE"
    return "INVOICE" if item.layout == "classic" else "LASKU / INVOICE"


def _fmt_money(value: Decimal, layout: str, style: str | None = None) -> str:
    """Classic layout prints 1,234.50; compact prints the Finnish style 1 234,50."""
    text = f"{value:,.2f}"
    if style == "dot-comma":
        return text.replace(",", "X").replace(".", ",").replace("X", ".")
    return text if layout == "classic" else text.replace(",", " ").replace(".", ",")


def render_pdf(item: SyntheticInvoice, path: str | Path) -> Path:
    from fpdf import FPDF

    inv, layout, labels = item.invoice, item.layout, item.labels
    fmt_money = lambda v: _fmt_money(v, layout, item.money_style)  # noqa: E731
    fmt_date = lambda d: d.strftime(item.date_format)  # noqa: E731
    pdf = FPDF(format="A4")
    pdf.set_auto_page_break(auto=True, margin=15)
    pdf.add_page()
    pdf.set_font("Helvetica", "B", 16)
    pdf.cell(
        0,
        10,
        _title(item),
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.set_font("Helvetica", size=10)
    supplier = inv.supplier
    for text in (supplier.name, supplier.address or "", f"VAT ID: {supplier.vat_id}"):
        pdf.cell(0, 5, text, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    if inv.buyer:
        pdf.cell(
            0,
            5,
            "Bill to:" if layout == "classic" else "Asiakas / Customer:",
            new_x="LMARGIN",
            new_y="NEXT",
        )
        for text in (inv.buyer.name, inv.buyer.address or ""):
            pdf.cell(0, 5, text, new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)
    meta = [
        (labels["number"], inv.invoice_number),
        (labels["date"], fmt_date(inv.issue_date)),
        (labels["due"], fmt_date(inv.due_date) if inv.due_date else "-"),
        (labels["ref"], inv.payment_reference or "-"),
    ]
    if inv.po_number:  # only printed when set, so the eval set PDFs stay as they were
        finnish = labels["number"].startswith("Laskun")
        meta.append((labels.get("po", "Tilausnumero" if finnish else "PO number"), inv.po_number))
    if inv.cash_discount:  # only printed when set, like the PO number
        meta.append(payment_terms_line(inv, finnish=labels["number"].startswith("Laskun")))
    for label, value in meta:
        if item.variant != "clean" and value == "-":
            continue  # only clean invoices print "-" for a missing field
        pdf.cell(50, 5, f"{label}:")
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
            fmt_money(line.unit_price),
            f"{line.vat_rate}",
            fmt_money(line.amount),
        )
        for width, text in zip(widths, cells, strict=True):
            pdf.cell(width, 6, text)
        pdf.ln()
    pdf.ln(2)
    for label, value in (
        (labels["subtotal"], inv.subtotal),
        (labels["vat"], inv.vat_total),
        (f"{labels['total']} {inv.currency}", inv.total),
    ):
        if item.totals_left:
            pdf.cell(45, 6, label)
            pdf.cell(30, 6, fmt_money(value), align="R", new_x="LMARGIN", new_y="NEXT")
        else:
            pdf.cell(150, 6, label, align="R")
            pdf.cell(30, 6, fmt_money(value), align="R", new_x="LMARGIN", new_y="NEXT")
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


EVAL_CLEAN_SEEDS = range(1, 16)
EVAL_HARD_SEEDS = range(16, 31)


def eval_set() -> list[SyntheticInvoice]:
    """The fixed 30-invoice eval set: 15 clean layouts (seeds 1-15), 15 hard (seeds 16-30)."""
    return [make_invoice(s) for s in EVAL_CLEAN_SEEDS] + [
        make_hard_invoice(s) for s in EVAL_HARD_SEEDS
    ]


def write_items(out_dir: str | Path, items: list[SyntheticInvoice]) -> Path:
    """Write ``<id>.pdf``, ``<id>.json`` and a ``manifest.json`` describing each item."""
    out = Path(out_dir)
    manifest = []
    for item in items:
        render_pdf(item, out / f"{item.id}.pdf")
        (out / f"{item.id}.json").write_text(
            json.dumps(item.invoice.to_json_dict(), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        manifest.append(
            {
                "id": item.id,
                "variant": item.variant,
                "layout": item.layout,
                "date_format": item.date_format,
                "labels": item.labels,
                "totals_left": item.totals_left,
                "money_style": item.money_style,
            }
        )
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return out


def supplier_register(items: list[SyntheticInvoice]) -> SupplierRegister:
    """A supplier register that knows every supplier and bank account in ``items``.

    Each generated invoice draws its own VAT id, so one register row per VAT id
    (ERP ids ``S-1001``, ``S-1002``, ... in order of first appearance). This is the
    "all is well" master data: extracting ``items`` against it raises no register issue.
    """
    rows: dict[str, tuple[str, set[str]]] = {}
    for item in items:
        party = item.invoice.supplier
        key = party.vat_id or party.name
        _, ibans = rows.setdefault(key, (party.name, set()))
        if item.invoice.iban:
            ibans.add(normalise_iban(item.invoice.iban))
    return SupplierRegister(
        [
            Supplier(f"S-{1001 + n}", name, vat_id=key if key != name else "", ibans=frozenset(ib))
            for n, (key, (name, ib)) in enumerate(rows.items())
        ]
    )


PO_START = 4500001


def with_purchase_order(item: SyntheticInvoice, po_number: str) -> SyntheticInvoice:
    """The same invoice, now citing the buyer's purchase order (printed and in the truth)."""
    invoice = item.invoice.model_copy(update={"po_number": po_number})
    return dataclasses.replace(item, invoice=invoice)


def with_purchase_orders(items: list[SyntheticInvoice]) -> list[SyntheticInvoice]:
    """Number the orders ``PO-4500001``, ``PO-4500002``, ... in order."""
    return [with_purchase_order(it, f"PO-{PO_START + n}") for n, it in enumerate(items)]


def purchase_orders(items: list[SyntheticInvoice]) -> PurchaseOrderRegister:
    """The open orders behind ``items``: exactly what each invoice bills, at its prices.

    Like ``supplier_register`` this is the "all is well" case; matching ``items``
    against it raises no issue. Items without a PO number are left out.
    """
    orders: dict[str, PurchaseOrder] = {}
    for item in items:
        inv = item.invoice
        if not inv.po_number:
            continue
        lines = [
            OrderLine(line.description, line.quantity, abs(line.unit_price))
            for line in inv.line_items
        ]
        order = PurchaseOrder(inv.po_number, inv.supplier.vat_id or "", inv.currency, lines)
        orders[normalise_po(inv.po_number)] = order
    return PurchaseOrderRegister(orders)


def goods_receipts(items: list[SyntheticInvoice]) -> GoodsReceiptRegister:
    """Receipts for everything the invoices in ``items`` bill, booked on the issue date.

    The "all delivered" case for a three-way match. Items without a PO number and
    credit notes are left out.
    """
    lines = [
        ReceiptLine(inv.po_number, line.description, line.quantity, inv.issue_date.isoformat())
        for inv in (item.invoice for item in items)
        if inv.po_number and inv.document_type != "credit_note"
        for line in inv.line_items
    ]
    return GoodsReceiptRegister(lines)


DISCOUNT_TERMS = {
    "Pohjola Tools Oy": Decimal("2"),
    "Lumikki Office Supplies Oy": Decimal("1.5"),
    "Saimaa Freight Oy": Decimal("1"),
}
"""Suppliers that offer an early-payment discount, and how much (percent)."""
DISCOUNT_DAYS = {14: 7, 30: 10}
"""Discount period for each net term; 7-day invoices offer no discount."""


def payment_terms_line(invoice: Invoice, finnish: bool = False) -> tuple[str, str]:
    """``("Payment terms", "2 % 10 days, net 30 days")`` or the Finnish wording."""
    discount = invoice.cash_discount
    net = (invoice.due_date - invoice.issue_date).days if invoice.due_date else None
    pct = f"{discount.percent.normalize():f}" if discount else ""
    if finnish:
        pct = pct.replace(".", ",")
        terms = f"{pct} % {discount.days} pv" if discount else ""
        if net is not None:
            terms = f"{terms}, {net} pv netto" if terms else f"{net} pv netto"
        return "Maksuehto", terms
    terms = f"{pct} % {discount.days} days" if discount else ""
    if net is not None:
        terms = f"{terms}, net {net} days" if terms else f"net {net} days"
    return "Payment terms", terms


def with_payment_terms(items: list[SyntheticInvoice]) -> list[SyntheticInvoice]:
    """Give invoices of the ``DISCOUNT_TERMS`` suppliers their early-payment discount.

    Only invoices with 14 or 30 days net get one (7 or 10 days to take it); the
    others and credit notes are returned unchanged.
    """
    out = []
    for item in items:
        inv = item.invoice
        pct = DISCOUNT_TERMS.get(inv.supplier.name)
        net = (inv.due_date - inv.issue_date).days if inv.due_date else None
        if pct and net in DISCOUNT_DAYS and inv.document_type == "invoice":
            discount = CashDiscount(percent=pct, days=DISCOUNT_DAYS[net])
            item = dataclasses.replace(
                item, invoice=inv.model_copy(update={"cash_discount": discount})
            )
        out.append(item)
    return out
