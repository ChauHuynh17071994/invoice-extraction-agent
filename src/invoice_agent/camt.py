"""Bank account statement (ISO 20022 ``camt.053.001.02``): what actually left the account.

Finnish and other euro-area banks send the end-of-day statement as camt.053. For
reconciliation only a few parts of each entry (``Ntry``) matter:

- ``Amt`` with its currency and ``CdtDbtInd``: ``DBIT`` money out, ``CRDT`` money in
- ``Sts``: only ``BOOK`` entries are on the account; ``PDNG`` ones may still change
- ``BookgDt``: the booking date
- per transaction (``NtryDtls/TxDtls``): ``Refs/EndToEndId`` (the id the payer put in
  the pain.001 file), the counterparty name and IBAN, the creditor reference and,
  for a returned payment, ``RtrInf/Rsn/Cd`` (``AC04`` closed account, ``AC01``
  wrong account number, ``MS03`` no reason given, ...)

A batch-booked entry with several transactions becomes one ``StatementEntry`` per
transaction, each with its own amount (``AmtDtls/TxAmt``).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from .suppliers import normalise_iban

NAMESPACE = "urn:iso:std:iso:20022:tech:xsd:camt.053.001.02"
NS = {"c": NAMESPACE}

Direction = Literal["debit", "credit"]

RETURN_REASONS = {
    "AC01": "incorrect account number",
    "AC04": "closed account",
    "AC06": "blocked account",
    "AG01": "transaction forbidden on this account",
    "BE04": "missing creditor address",
    "MD07": "end customer deceased",
    "MS02": "not specified by the customer",
    "MS03": "not specified by the agent",
    "RC01": "bank identifier incorrect",
    "RR04": "regulatory reason",
}
"""SEPA return reason codes (ISO ExternalReturnReason1Code) a statement may carry."""


@dataclass(frozen=True)
class StatementEntry:
    """One booked transaction on the account."""

    entry_ref: str
    booking_date: date | None
    direction: Direction
    amount: Decimal
    currency: str
    status: str = "BOOK"
    end_to_end: str | None = None
    counterparty: str | None = None
    iban: str | None = None
    reference: str | None = None
    return_reason: str | None = None

    @property
    def is_return(self) -> bool:
        """Money coming back for a transfer that was sent (it carries a return reason)."""
        return self.direction == "credit" and self.return_reason is not None


@dataclass(frozen=True)
class Statement:
    statement_id: str
    iban: str
    entries: tuple[StatementEntry, ...]

    @property
    def booked(self) -> list[StatementEntry]:
        return [e for e in self.entries if e.status == "BOOK"]


def _text(el: ET.Element | None, path: str) -> str | None:
    if el is None:
        return None
    value = el.findtext(path, None, NS)
    value = value.strip() if value else None
    return value if value and value != "NOTPROVIDED" else None


def _date(el: ET.Element, path: str) -> date | None:
    value = _text(el, path)
    return date.fromisoformat(value[:10]) if value else None


def _amount(el: ET.Element | None) -> tuple[Decimal, str] | None:
    if el is None or not el.text:
        return None
    return Decimal(el.text.strip()), el.get("Ccy", "EUR")


def _party(tx: ET.Element, direction: Direction) -> tuple[str | None, str | None]:
    """The other side: the creditor of a debit, the debtor of a credit (or of a return)."""
    first, second = ("Cdtr", "Dbtr") if direction == "debit" else ("Dbtr", "Cdtr")
    for role in (first, second):
        name = _text(tx, f"c:RltdPties/c:{role}/c:Nm")
        iban = _text(tx, f"c:RltdPties/c:{role}Acct/c:Id/c:IBAN")
        if name or iban:
            return name, normalise_iban(iban) if iban else None
    return None, None


def _entries(ntry: ET.Element, n: int) -> list[StatementEntry]:
    total = _amount(ntry.find("c:Amt", NS))
    if total is None:
        raise ValueError(f"statement entry {n} has no amount")
    indicator = _text(ntry, "c:CdtDbtInd")
    if indicator not in ("DBIT", "CRDT"):
        raise ValueError(f"statement entry {n} has CdtDbtInd {indicator!r}")
    direction: Direction = "debit" if indicator == "DBIT" else "credit"
    entry_ref = _text(ntry, "c:NtryRef") or _text(ntry, "c:AcctSvcrRef") or str(n)
    common = {
        "booking_date": _date(ntry, "c:BookgDt/c:Dt"),
        "direction": direction,
        "status": _text(ntry, "c:Sts") or "BOOK",
    }
    details = ntry.findall("c:NtryDtls/c:TxDtls", NS)
    if not details:
        amount, currency = total
        return [StatementEntry(entry_ref, amount=amount, currency=currency, **common)]
    out = []
    for i, tx in enumerate(details, start=1):
        own = _amount(tx.find("c:AmtDtls/c:TxAmt/c:Amt", NS))
        if own is None and len(details) > 1:
            raise ValueError(f"statement entry {n} batches transactions without amounts")
        amount, currency = own or total
        name, iban = _party(tx, direction)
        ref = entry_ref if len(details) == 1 else f"{entry_ref}/{i}"
        out.append(
            StatementEntry(
                ref,
                amount=amount,
                currency=currency,
                end_to_end=_text(tx, "c:Refs/c:EndToEndId"),
                counterparty=name,
                iban=iban,
                reference=_text(tx, "c:RmtInf/c:Strd/c:CdtrRefInf/c:Ref"),
                return_reason=_text(tx, "c:RtrInf/c:Rsn/c:Cd"),
                **common,
            )
        )
    return out


def read_camt053(data: bytes | str) -> list[Statement]:
    """Every statement (``Stmt``) in a camt.053.001.02 document."""
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError(f"not an XML document: {exc}") from exc
    if root.tag != f"{{{NAMESPACE}}}Document":
        raise ValueError(f"not a camt.053.001.02 document: {root.tag}")
    statements = []
    for stmt in root.findall("c:BkToCstmrStmt/c:Stmt", NS):
        entries: list[StatementEntry] = []
        for n, ntry in enumerate(stmt.findall("c:Ntry", NS), start=1):
            entries.extend(_entries(ntry, n))
        iban = _text(stmt, "c:Acct/c:Id/c:IBAN")
        statements.append(
            Statement(_text(stmt, "c:Id") or "", normalise_iban(iban or ""), tuple(entries))
        )
    if not statements:
        raise ValueError("the document has no statement")
    return statements
