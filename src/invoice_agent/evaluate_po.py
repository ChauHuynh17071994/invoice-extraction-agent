"""Measure the purchase order match end to end: PDF in, review decision out.

    invoice-agent eval-po                    # the fixed 30-invoice eval set
    invoice-agent eval-po --held-out 200     # other invoices
    invoice-agent eval-po --min-detection 1.0 --max-false-alarms 0

Every invoice gets a PO number and an open order that matches it exactly. Then
known *billing deviations* are applied to the invoice (not to the order): a
price above the agreed one, more units than ordered, a line nobody ordered, the
order of another supplier, the whole order billed a second time... The deviating
invoice is rendered as its own PDF, so the page and the sums agree with each
other, read back with the offline regex baseline and matched against the orders,
exactly as ``extract --purchase-orders --po-ledger`` does. Deviations that need
history put the earlier invoices into a fresh billed-quantity ledger.

Some deviations must *not* be flagged: a partial delivery, the rest of one, a
lower price, a price within the rounding tolerance. Flagging those is a false alarm that makes
people stop trusting the queue.

Invoices the baseline cannot read at all (alternative English labels, see the
README) are counted under ``not_extracted`` and left out of the rates: a failed
extraction never reaches the ERP, but it does not say anything about the match.
"""

from __future__ import annotations

import dataclasses
import json
import random
import tempfile
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path
from typing import Any

from .evaluate import EVAL_TODAY
from .extractors import ExtractionError, RegexExtractor
from .pdf_text import pdf_to_text
from .pipeline import run_extraction
from .purchase_orders import PRICE_TOLERANCE, BilledLedger, PurchaseOrderRegister, po_issues
from .review import low_confidence, triage
from .schema import Invoice, LineItem
from .synth import (
    PRODUCTS,
    SyntheticInvoice,
    eval_set,
    money,
    purchase_orders,
    render_pdf,
    with_purchase_orders,
)

Billed = tuple[Invoice, list[Invoice]]
"""An invoice and the invoices exported before it against the same order."""
Deviation = Callable[[Invoice, list[Invoice], random.Random], Invoice | Billed | None]


def rebill(invoice: Invoice, lines: list[LineItem], **update: Any) -> Invoice:
    """``invoice`` with new lines and totals that add up again (VAT rounded per line)."""
    lines = [ln.model_copy(update={"amount": money(ln.quantity * ln.unit_price)}) for ln in lines]
    subtotal = money(sum((ln.amount for ln in lines), Decimal(0)))
    vat = money(sum((money(ln.amount * ln.vat_rate / 100) for ln in lines), Decimal(0)))
    return invoice.model_copy(
        update={
            "line_items": lines,
            "subtotal": subtotal,
            "vat_total": vat,
            "total": subtotal + vat,
        }
        | update
    )


def _change_line(rng: random.Random, inv: Invoice, **change: Callable[[Decimal], Decimal]):
    i = rng.randrange(len(inv.line_items))
    lines = list(inv.line_items)
    line = lines[i]
    lines[i] = line.model_copy(update={k: f(getattr(line, k)) for k, f in change.items()})
    return rebill(inv, lines)


def _price_up(factor: Decimal) -> Deviation:
    def deviation(inv: Invoice, others: list[Invoice], rng: random.Random) -> Invoice | None:
        def raise_price(p: Decimal) -> Decimal:
            return money(p * factor)

        changed = _change_line(rng, inv, unit_price=raise_price)
        return None if changed.line_items == inv.line_items else changed

    return deviation


def _within_tolerance(inv: Invoice, others: list[Invoice], rng: random.Random) -> Invoice | None:
    """A rounding difference the tolerance is there for: just under the limit."""
    i = rng.randrange(len(inv.line_items))
    line = inv.line_items[i]
    limit = line.unit_price * (1 + PRICE_TOLERANCE)
    price = limit.quantize(Decimal("0.01"), rounding="ROUND_DOWN")
    if price <= line.unit_price:
        return None  # a cheap item: half a percent is less than a cent
    lines = list(inv.line_items)
    lines[i] = line.model_copy(update={"unit_price": price})
    return rebill(inv, lines)


def _more_units(inv: Invoice, others: list[Invoice], rng: random.Random) -> Invoice:
    return _change_line(rng, inv, quantity=lambda q: q + rng.choice([1, 2, q]))


def _fewer_units(inv: Invoice, others: list[Invoice], rng: random.Random) -> Invoice | None:
    """A partial delivery: billing fewer units than ordered is fine."""
    if all(ln.quantity <= 1 for ln in inv.line_items):
        return None
    i = rng.choice([n for n, ln in enumerate(inv.line_items) if ln.quantity > 1])
    lines = list(inv.line_items)
    lines[i] = lines[i].model_copy(update={"quantity": lines[i].quantity - 1})
    return rebill(inv, lines)


def _cheaper(inv: Invoice, others: list[Invoice], rng: random.Random) -> Invoice:
    return _change_line(rng, inv, unit_price=lambda p: money(p * Decimal("0.9")))


def _extra_line(inv: Invoice, others: list[Invoice], rng: random.Random) -> Invoice | None:
    billed = {ln.description for ln in inv.line_items}
    options = [(d, p) for d, p in PRODUCTS if d not in billed]
    description, price = rng.choice(options)
    extra = LineItem(
        description=description,
        quantity=Decimal(1),
        unit_price=price,
        vat_rate=inv.line_items[0].vat_rate,
        amount=price,
    )
    return rebill(inv, [*inv.line_items, extra])


def _other_suppliers_po(inv: Invoice, others: list[Invoice], rng: random.Random) -> Invoice | None:
    candidates = [o for o in others if o.supplier.vat_id != inv.supplier.vat_id and o.po_number]
    if not candidates:
        return None
    return inv.model_copy(update={"po_number": rng.choice(candidates).po_number})


def _po_missing(inv: Invoice, others: list[Invoice], rng: random.Random) -> Invoice:
    return inv.model_copy(update={"po_number": None})


def _po_unknown(inv: Invoice, others: list[Invoice], rng: random.Random) -> Invoice:
    return inv.model_copy(update={"po_number": f"PO-{rng.randint(7000000, 7999999)}"})


def _other_currency(inv: Invoice, others: list[Invoice], rng: random.Random) -> Invoice:
    return inv.model_copy(update={"currency": "SEK" if inv.currency != "SEK" else "NOK"})


def _billed_again(inv: Invoice, others: list[Invoice], rng: random.Random) -> Billed:
    """The whole order was invoiced and exported already; now it is billed again under a
    new invoice number, so the duplicate check does not see it."""
    return inv.model_copy(update={"invoice_number": f"{inv.invoice_number}-2"}), [inv]


def _rest_of_delivery(inv: Invoice, others: list[Invoice], rng: random.Random) -> Billed | None:
    """One unit of a line was delivered and billed first; this invoice bills the rest."""
    split = [n for n, ln in enumerate(inv.line_items) if ln.quantity > 1]
    if not split:
        return None
    i = rng.choice(split)
    line = inv.line_items[i]
    first = rebill(inv, [line.model_copy(update={"quantity": Decimal(1)})])
    first = first.model_copy(update={"invoice_number": f"{inv.invoice_number}-1"})
    lines = list(inv.line_items)
    lines[i] = line.model_copy(update={"quantity": line.quantity - 1})
    return rebill(inv, lines), [first]


SHOULD_FLAG: dict[str, Deviation] = {
    "unit price 5% above the order": _price_up(Decimal("1.05")),
    "unit price 1% above the order": _price_up(Decimal("1.01")),
    "more units than ordered": _more_units,
    "line not on the order": _extra_line,
    "PO of another supplier": _other_suppliers_po,
    "no PO number": _po_missing,
    "unknown PO number": _po_unknown,
    "other currency than the order": _other_currency,
    "order billed again in full": _billed_again,
}
SHOULD_PASS: dict[str, Deviation] = {
    "partial delivery (fewer units)": _fewer_units,
    "lower price than the order": _cheaper,
    "price within the 0.5% tolerance": _within_tolerance,
    "rest of a partial delivery": _rest_of_delivery,
}


def _review(
    item: SyntheticInvoice,
    orders: PurchaseOrderRegister,
    folder: Path,
    billed: BilledLedger | None = None,
) -> bool | None:
    """True when the invoice reaches the review queue; None when it cannot be extracted."""
    text = pdf_to_text(render_pdf(item, folder / f"{item.id}.pdf")).text
    try:
        result = run_extraction(RegexExtractor(), text, today=EVAL_TODAY)
    except ExtractionError:
        return None
    result.issues = [*result.issues, *po_issues(result.invoice, orders, ledger=billed)]
    scores, _ = triage(item.id, result, text)
    return bool(low_confidence(scores))


def run_po_eval(items: list[SyntheticInvoice] | None = None) -> dict[str, Any]:
    items = with_purchase_orders(items if items is not None else eval_set())
    orders = purchase_orders(items)
    invoices = [it.invoice for it in items]
    rows = {name: {"applied": 0, "flagged": 0, "cases": []} for name in SHOULD_FLAG | SHOULD_PASS}
    not_extracted, false_alarms, matched = [], [], 0
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        for seed, item in enumerate(items):
            flagged = _review(item, orders, folder)
            if flagged is None:
                not_extracted.append(item.id)
                continue
            matched += 1
            if flagged:
                false_alarms.append(item.id)
            for name, deviation in (SHOULD_FLAG | SHOULD_PASS).items():
                changed = deviation(item.invoice, invoices, random.Random(f"{name}:{seed}"))
                if changed is None:
                    continue
                billed = None
                if isinstance(changed, tuple):  # earlier invoices go into the ledger
                    changed, earlier = changed
                    billed = BilledLedger()
                    for invoice in earlier:
                        billed.record(invoice, "earlier")
                variant = dataclasses.replace(item, invoice=changed)
                outcome = _review(variant, orders, folder, billed)
                if outcome is None:
                    continue  # the deviation made the page unreadable for the baseline
                rows[name]["applied"] += 1
                rows[name]["flagged"] += outcome
                if outcome != (name in SHOULD_FLAG):
                    rows[name]["cases"].append(item.id)

    def total(names: dict[str, Deviation], key: str) -> int:
        return sum(rows[n][key] for n in names)

    applied, caught = total(SHOULD_FLAG, "applied"), total(SHOULD_FLAG, "flagged")
    ok_applied, ok_flagged = total(SHOULD_PASS, "applied"), total(SHOULD_PASS, "flagged")
    return {
        "invoices": len(items),
        "extracted": matched,
        "not_extracted": not_extracted,
        "price_tolerance": str(PRICE_TOLERANCE),
        "deviations": applied,
        "flagged": caught,
        "detection_rate": caught / applied if applied else 0.0,
        "acceptable_changes": ok_applied,
        "acceptable_flagged": ok_flagged,
        "false_alarms": false_alarms,
        "false_alarm_rate": (len(false_alarms) + ok_flagged) / (matched + ok_applied)
        if matched + ok_applied
        else 0.0,
        "by_deviation": {
            name: {**row, "expected": "flag" if name in SHOULD_FLAG else "pass"}
            for name, row in rows.items()
        },
    }


def to_markdown(report: dict[str, Any]) -> str:
    lines = [
        "### Purchase order match: billing deviations, end to end from PDF",
        "",
        "| deviation | expected | applied | flagged |",
        "|---|---|---|---|",
    ]
    for name, row in report["by_deviation"].items():
        lines.append(f"| {name} | {row['expected']} | {row['applied']} | {row['flagged']} |")
    lines += [
        "",
        f"Detection: {report['flagged']} of {report['deviations']} deviations flagged "
        f"({report['detection_rate'] * 100:.1f}%). False alarms: "
        f"{len(report['false_alarms'])} of {report['extracted']} matching invoices and "
        f"{report['acceptable_flagged']} of {report['acceptable_changes']} acceptable changes "
        f"({report['false_alarm_rate'] * 100:.1f}%). "
        f"{len(report['not_extracted'])} of {report['invoices']} invoices could not be read "
        "by the regex baseline and are left out.",
    ]
    return "\n".join(lines) + "\n"


def write_report(report: dict[str, Any], out_dir: str | Path) -> tuple[Path, Path]:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    json_path, md_path = out / "eval-po.json", out / "eval-po.md"
    json_path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    md_path.write_text(to_markdown(report), encoding="utf-8")
    return json_path, md_path
