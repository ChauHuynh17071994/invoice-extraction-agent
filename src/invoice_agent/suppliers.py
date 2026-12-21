"""Supplier register: what the accounts-payable team already knows about a supplier.

The PDF alone cannot tell a correct invoice from one whose bank account was
quietly changed: the new IBAN has valid check digits and every sum adds up.
The ERP supplier register can, because it holds the accounts each supplier has
been paid to before. This module loads such a register from a CSV export:

    supplier_id;name;vat_id;ibans
    S-1001;Pohjola Tools Oy;FI07375462;FI21 1234 5600 0007 85
    S-1002;Nordbyte Consulting AB;SE556677889901;SE45 5000 0000 0583 9825 7466 | SE...

``ibans`` may hold several accounts separated by ``|``. ``;`` and ``,`` are both
accepted as delimiters. VAT ids and IBANs are compared without spaces, dots and
dashes, and names without case, punctuation and legal-form suffixes.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .validation import Issue

if TYPE_CHECKING:
    from .schema import Invoice

REQUIRED_COLUMNS = ("supplier_id", "name")
_LEGAL_FORMS = re.compile(r"\b(oy|oyj|ab|ltd|limited|gmbh|as|a/s|aps|inc|llc|ky|tmi)\b\.?")


def normalise_vat_id(value: str | None) -> str:
    return re.sub(r"[\s.\-]", "", value or "").upper()


def normalise_iban(value: str | None) -> str:
    return re.sub(r"\s", "", value or "").upper()


def normalise_name(value: str | None) -> str:
    """``Pohjola Tools Oy`` and ``POHJOLA TOOLS OY.`` compare equal."""
    text = (value or "").casefold()
    text = _LEGAL_FORMS.sub(" ", text)
    return " ".join(re.sub(r"[^\w\s]", " ", text).split())


@dataclass(frozen=True)
class Supplier:
    supplier_id: str
    """The supplier's id in the ERP, used in the export."""
    name: str
    vat_id: str = ""
    ibans: frozenset[str] = field(default_factory=frozenset)
    """Bank accounts this supplier has been paid to before (normalised)."""


class RegisterError(ValueError):
    """The register file cannot be used (missing columns, duplicate ids)."""


@dataclass
class SupplierRegister:
    suppliers: list[Supplier]

    def __post_init__(self) -> None:
        self._by_vat: dict[str, Supplier] = {}
        self._by_name: dict[str, Supplier] = {}
        seen: set[str] = set()
        for supplier in self.suppliers:
            if supplier.supplier_id in seen:
                raise RegisterError(f"supplier_id {supplier.supplier_id} appears twice")
            seen.add(supplier.supplier_id)
            if supplier.vat_id:
                self._by_vat[supplier.vat_id] = supplier
            self._by_name.setdefault(normalise_name(supplier.name), supplier)

    def __len__(self) -> int:
        return len(self.suppliers)

    def by_vat_id(self, vat_id: str | None) -> Supplier | None:
        key = normalise_vat_id(vat_id)
        return self._by_vat.get(key) if key else None

    def by_name(self, name: str | None) -> Supplier | None:
        key = normalise_name(name)
        return self._by_name.get(key) if key else None

    def find(self, vat_id: str | None, name: str | None) -> Supplier | None:
        """VAT id first (it is unique); the name only when the invoice has no VAT id."""
        if vat_id:
            return self.by_vat_id(vat_id)
        return self.by_name(name)

    @classmethod
    def from_rows(cls, rows: Iterable[dict[str, str]]) -> SupplierRegister:
        suppliers = []
        for n, row in enumerate(rows, start=2):  # line 1 is the header
            row = {(k or "").strip().lower(): (v or "").strip() for k, v in row.items()}
            if not row.get("supplier_id") or not row.get("name"):
                raise RegisterError(f"line {n}: supplier_id and name are required")
            ibans = frozenset(
                normalise_iban(part) for part in row.get("ibans", "").split("|") if part.strip()
            )
            suppliers.append(
                Supplier(
                    supplier_id=row["supplier_id"],
                    name=row["name"],
                    vat_id=normalise_vat_id(row.get("vat_id")),
                    ibans=ibans,
                )
            )
        return cls(suppliers)

    @classmethod
    def from_csv(cls, text: str) -> SupplierRegister:
        first = text.lstrip("\ufeff").splitlines()[0] if text.strip() else ""
        delimiter = ";" if first.count(";") >= first.count(",") else ","
        reader = csv.DictReader(io.StringIO(text.lstrip("\ufeff")), delimiter=delimiter)
        columns = {(c or "").strip().lower() for c in reader.fieldnames or []}
        if missing := [c for c in REQUIRED_COLUMNS if c not in columns]:
            raise RegisterError(f"supplier register is missing column(s): {', '.join(missing)}")
        return cls.from_rows(reader)

    @classmethod
    def load(cls, path: str | Path) -> SupplierRegister:
        return cls.from_csv(Path(path).read_text(encoding="utf-8"))

    def to_csv(self, delimiter: str = ";") -> str:
        buf = io.StringIO()
        writer = csv.writer(buf, delimiter=delimiter, lineterminator="\n")
        writer.writerow(["supplier_id", "name", "vat_id", "ibans"])
        for s in self.suppliers:
            writer.writerow([s.supplier_id, s.name, s.vat_id, " | ".join(sorted(s.ibans))])
        return buf.getvalue()


def register_issues(invoice: Invoice, register: SupplierRegister) -> list[Issue]:
    """Compare the invoice with the register.

    - supplier not in the register: warning (a new supplier needs onboarding first)
    - IBAN not among the accounts on file: **error**. Every checksum passes on a
      redirected invoice, so this is the only check that can stop the payment.
      Approving it in ``invoice-agent review`` is the person confirming the new
      account with the supplier (by phone, not by replying to the invoice email).
    - supplier on file without any bank account, or a different name for the same
      VAT id: warning

    These are not sent back to Claude: re-reading the PDF cannot fix them.
    """
    party = invoice.supplier
    supplier = register.find(party.vat_id, party.name)
    field = "supplier.vat_id" if party.vat_id else "supplier.name"
    if supplier is None:
        return [
            Issue(
                field,
                f"supplier {party.name} ({party.vat_id or 'no VAT id'}) "
                "is not in the supplier register",
                severity="warning",
            )
        ]
    issues: list[Issue] = []
    if party.vat_id and normalise_name(party.name) != normalise_name(supplier.name):
        issues.append(
            Issue(
                "supplier.name",
                f"VAT id {party.vat_id} belongs to {supplier.name} in the register, "
                f"but the invoice says {party.name}",
                severity="warning",
            )
        )
    iban = normalise_iban(invoice.iban)
    if iban and not supplier.ibans:
        issues.append(
            Issue("iban", f"no bank account on file for {supplier.name}", severity="warning")
        )
    elif iban and iban not in supplier.ibans:
        issues.append(
            Issue(
                "iban",
                f"IBAN {iban} is not on file for {supplier.name} "
                f"({len(supplier.ibans)} known account(s)); confirm it with the supplier "
                "before paying",
            )
        )
    return issues
