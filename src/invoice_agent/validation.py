"""Cross-field checks on an extracted invoice.

The schema guarantees shape; this module checks that the numbers and dates
make sense together and reports *every* problem, so the self-correction loop
can hand the full list back to the model in one retry.

Checks:

- each line: ``quantity x unit_price == amount`` (within a rounding tolerance)
- ``sum(line amounts) == subtotal``
- ``sum(per-line VAT) == vat_total`` (lines with mixed rates are rounded per line,
  so a few cents of slack are allowed)
- ``subtotal + vat_total == total``
- signs: an invoice total is not negative, a credit note total is not positive
- dates: due date not before issue date, issue date not in the future, and not
  absurdly old
- payment terms: the cash discount period ends on or before the due date (warning)
- identifiers: IBAN mod-97 checksum, Finnish VAT ids (``FI`` + Y-tunnus) and
  numeric/RF payment references. A misread digit in one of these is the most
  expensive extraction error (money goes to the wrong account or the payment
  cannot be matched), and the check digits catch most of them.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from .finnish import is_valid_iban, is_valid_payment_reference, is_valid_y_tunnus
from .schema import Invoice

Severity = Literal["error", "warning"]
CENT = Decimal("0.01")


@dataclass(frozen=True)
class Issue:
    field: str
    """Dotted path to the offending field, e.g. ``line_items.2.amount``."""
    message: str
    severity: Severity = "error"

    def __str__(self) -> str:
        return f"{self.field}: {self.message}"


def _off(a: Decimal, b: Decimal, tolerance: Decimal) -> bool:
    return abs(a - b) > tolerance


def validate_invoice(
    invoice: Invoice,
    today: date | None = None,
    max_age_days: int = 3 * 365,
) -> list[Issue]:
    """Return all consistency problems; an empty list means the invoice adds up."""
    issues: list[Issue] = []
    lines = invoice.line_items

    for i, line in enumerate(lines):
        expected = line.quantity * line.unit_price
        if _off(expected, line.amount, CENT):
            issues.append(
                Issue(
                    f"line_items.{i}.amount",
                    f"quantity {line.quantity} x unit_price {line.unit_price} = "
                    f"{expected:.2f}, but amount is {line.amount}",
                )
            )

    line_sum = sum((line.amount for line in lines), Decimal(0))
    if _off(line_sum, invoice.subtotal, CENT / 2):
        issues.append(
            Issue("subtotal", f"line amounts sum to {line_sum}, but subtotal is {invoice.subtotal}")
        )

    vat_sum = sum((line.amount * line.vat_rate / 100 for line in lines), Decimal(0))
    if _off(vat_sum, invoice.vat_total, CENT * len(lines)):
        issues.append(
            Issue(
                "vat_total",
                f"line VAT sums to {vat_sum:.2f}, but vat_total is {invoice.vat_total}",
            )
        )

    gross = invoice.subtotal + invoice.vat_total
    if _off(gross, invoice.total, CENT / 2):
        issues.append(
            Issue(
                "total",
                f"subtotal {invoice.subtotal} + vat_total {invoice.vat_total} = {gross}, "
                f"but total is {invoice.total}",
            )
        )

    is_credit = invoice.document_type == "credit_note"
    for name in ("vat_total", "total"):
        value = getattr(invoice, name)
        if is_credit and value > 0:
            issues.append(Issue(name, f"credit note with a positive {name} {value}"))
        elif not is_credit and value < 0:
            issues.append(
                Issue(name, f"invoice with a negative {name} {value}; is it a credit note?")
            )

    today = today or date.today()
    if invoice.due_date and invoice.due_date < invoice.issue_date:
        issues.append(
            Issue(
                "due_date",
                f"due date {invoice.due_date} is before issue date {invoice.issue_date}",
            )
        )
    discount = invoice.cash_discount
    due = invoice.due_date
    if (
        discount
        and due
        and due >= invoice.issue_date
        and (due - invoice.issue_date).days < discount.days
    ):
        # A misread term (14 read as 41) would delay the payment past its due date.
        issues.append(
            Issue(
                "cash_discount.days",
                f"discount period of {discount.days} days ends after the due date "
                f"{invoice.due_date}",
                severity="warning",
            )
        )
    if invoice.issue_date > today:
        issues.append(Issue("issue_date", f"issue date {invoice.issue_date} is in the future"))
    elif (today - invoice.issue_date).days > max_age_days:
        issues.append(
            Issue(
                "issue_date",
                f"issue date {invoice.issue_date} is more than {max_age_days} days old",
                severity="warning",
            )
        )
    issues.extend(identifier_issues(invoice))
    return issues


def identifier_issues(invoice: Invoice) -> list[Issue]:
    """Checksum problems in IBAN, Finnish VAT ids and payment references."""
    issues: list[Issue] = []
    if invoice.iban and not is_valid_iban(invoice.iban):
        issues.append(Issue("iban", f"IBAN {invoice.iban} fails the mod-97 checksum or length"))
    for role, party in (("supplier", invoice.supplier), ("buyer", invoice.buyer)):
        vat = party.vat_id if party else None
        if vat and vat.startswith("FI") and not is_valid_y_tunnus(vat):
            issues.append(
                Issue(f"{role}.vat_id", f"Finnish VAT id {vat} has a wrong Y-tunnus check digit")
            )
    ref = invoice.payment_reference
    # Only numeric (viitenumero) and RF references have check digits; free-text
    # references on foreign invoices are left alone.
    has_check_digit = bool(ref) and (ref.replace(" ", "").isdigit() or ref.upper().startswith("RF"))
    if has_check_digit and not is_valid_payment_reference(ref):
        issues.append(
            Issue("payment_reference", f"payment reference {ref} has a wrong check digit")
        )
    if ref and ref.replace(" ", "") == invoice.invoice_number.replace(" ", ""):
        # Rare but legal, so a warning: a person checks it, Claude is not asked to change it.
        issues.append(
            Issue(
                "invoice_number",
                f"invoice number {invoice.invoice_number} is identical to the payment reference",
                severity="warning",
            )
        )
    return issues


def errors(issues: list[Issue]) -> list[Issue]:
    return [issue for issue in issues if issue.severity == "error"]
