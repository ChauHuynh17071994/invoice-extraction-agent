"""SEPA credit transfer file (ISO 20022 ``pain.001.001.03``) for a payment proposal.

The file every Finnish and euro-area bank accepts for a batch of supplier payments.
Layout:

- one ``PmtInf`` block per execution date (``ReqdExctnDt``), debiting the payer's account
- one ``CdtTrfTxInf`` per supplier account and date. A single invoice with a payment
  reference carries it as a structured creditor reference (``Strd/CdtrRefInf``, code
  ``SCOR``; RF references and Finnish viitenumero both go there), so the supplier's
  bank matches it automatically. Several documents paid together (an invoice and the
  credit note netted against it) list their numbers as unstructured text instead.
- texts are reduced to the SEPA Latin character set (``Mänty`` -> ``Manty``) and cut
  to the schema's lengths

The structure follows the pain.001.001.03 schema element order; it is not validated
against the XSD here (that file is not vendored), so run your bank's file check
before the first real batch.
"""

from __future__ import annotations

import re
import unicodedata
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal

from .duplicates import invoice_key
from .finnish import is_valid_iban, is_valid_payment_reference
from .payments import Proposal, ProposalLine
from .suppliers import normalise_iban

NAMESPACE = "urn:iso:std:iso:20022:tech:xsd:pain.001.001.03"
_NOT_SEPA = re.compile(r"[^A-Za-z0-9/\-?:().,'+ ]")


def sepa_text(value: str, limit: int) -> str:
    """Basic Latin only (accents dropped, other characters become spaces), at most ``limit``."""
    plain = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode()
    plain = " ".join(_NOT_SEPA.sub(" ", plain).split())
    return plain[:limit].rstrip()


@dataclass(frozen=True)
class Debtor:
    """The paying company and the account the batch is debited from."""

    name: str
    iban: str
    bic: str | None = None

    def __post_init__(self) -> None:
        if not is_valid_iban(self.iban):
            raise ValueError(f"debtor IBAN {self.iban} is not valid")


@dataclass
class Transfer:
    """One credit transfer: everything paid to one supplier account on one day."""

    pay_date: date
    creditor: str
    iban: str
    lines: list[ProposalLine] = field(default_factory=list)
    end_to_end: str = ""
    """``EndToEndId``, set by ``transfers``; the bank returns it on the statement."""

    @property
    def amount(self) -> Decimal:
        return sum((line.amount for line in self.lines), Decimal(0))

    @property
    def reference(self) -> str | None:
        """Structured reference: only for a single document with a check-digit reference."""
        if len(self.lines) == 1:
            ref = (self.lines[0].invoice.payment_reference or "").replace(" ", "")
            return ref if ref and is_valid_payment_reference(ref) else None
        return None

    @property
    def remittance(self) -> str:
        return ", ".join(line.invoice.invoice_number for line in self.lines)


def transfers(proposal: Proposal) -> list[Transfer]:
    """Group the proposal's payments into transfers (credit notes join their supplier's)."""
    invoices = [line for line in proposal.to_pay if line.invoice.document_type != "credit_note"]
    credits = [line for line in proposal.to_pay if line.invoice.document_type == "credit_note"]
    groups: dict[tuple[str, str, date], Transfer] = {}
    for line in invoices:
        iban = normalise_iban(line.invoice.iban)
        key = (invoice_key(line.invoice)[0], iban, line.pay_date)
        transfer = groups.setdefault(key, Transfer(line.pay_date, line.invoice.supplier.name, iban))
        transfer.lines.append(line)
    for line in credits:
        supplier = invoice_key(line.invoice)[0]
        same = [t for k, t in groups.items() if k[0] == supplier and k[2] == line.pay_date]
        if not same:
            raise ValueError(f"credit note {line.invoice.invoice_number} has no invoice to offset")
        max(same, key=lambda t: t.amount).lines.append(line)
    out = sorted(groups.values(), key=lambda t: (t.pay_date, t.creditor, t.iban))
    numbering: dict[date, int] = {}
    for transfer in out:
        if transfer.amount <= 0:
            raise ValueError(
                f"transfer to {transfer.creditor} on {transfer.pay_date} is not positive"
            )
        n = numbering[transfer.pay_date] = numbering.get(transfer.pay_date, 0) + 1
        first = transfer.lines[0].invoice.invoice_number
        transfer.end_to_end = sepa_text(f"{transfer.pay_date:%Y%m%d}-{n:04d}-{first}", 35)
    return out


def _sub(parent: ET.Element, tag: str, text: str | None = None, **attrib: str) -> ET.Element:
    el = ET.SubElement(parent, tag, attrib)
    if text is not None:
        el.text = text
    return el


def _amount(value: Decimal) -> str:
    return f"{value:.2f}"


def build_pain001(
    proposal: Proposal,
    debtor: Debtor,
    message_id: str,
    created: datetime | None = None,
) -> bytes:
    """The pain.001.001.03 document for every payment in ``proposal``, as UTF-8 XML."""
    items = transfers(proposal)
    if not items:
        raise ValueError("nothing to pay in this proposal")
    created = created or datetime.now().replace(microsecond=0)
    ET.register_namespace("", NAMESPACE)
    root = ET.Element(f"{{{NAMESPACE}}}Document")
    init = _sub(root, "CstmrCdtTrfInitn")
    head = _sub(init, "GrpHdr")
    _sub(head, "MsgId", sepa_text(message_id, 35))
    _sub(head, "CreDtTm", created.isoformat())
    _sub(head, "NbOfTxs", str(len(items)))
    _sub(head, "CtrlSum", _amount(sum((t.amount for t in items), Decimal(0))))
    _sub(_sub(head, "InitgPty"), "Nm", sepa_text(debtor.name, 70))
    for pay_date in sorted({t.pay_date for t in items}):
        batch = [t for t in items if t.pay_date == pay_date]
        info = _sub(init, "PmtInf")
        _sub(info, "PmtInfId", sepa_text(f"{message_id}-{pay_date:%Y%m%d}", 35))
        _sub(info, "PmtMtd", "TRF")
        _sub(info, "NbOfTxs", str(len(batch)))
        _sub(info, "CtrlSum", _amount(sum((t.amount for t in batch), Decimal(0))))
        _sub(_sub(_sub(info, "PmtTpInf"), "SvcLvl"), "Cd", "SEPA")
        _sub(info, "ReqdExctnDt", pay_date.isoformat())
        _sub(_sub(info, "Dbtr"), "Nm", sepa_text(debtor.name, 70))
        _sub(_sub(_sub(info, "DbtrAcct"), "Id"), "IBAN", normalise_iban(debtor.iban))
        agent = _sub(_sub(info, "DbtrAgt"), "FinInstnId")
        if debtor.bic:
            _sub(agent, "BIC", debtor.bic.upper())
        else:
            _sub(_sub(agent, "Othr"), "Id", "NOTPROVIDED")
        _sub(info, "ChrgBr", "SLEV")
        for transfer in batch:
            tx = _sub(info, "CdtTrfTxInf")
            _sub(_sub(tx, "PmtId"), "EndToEndId", transfer.end_to_end)
            _sub(_sub(tx, "Amt"), "InstdAmt", _amount(transfer.amount), Ccy="EUR")
            _sub(_sub(tx, "Cdtr"), "Nm", sepa_text(transfer.creditor, 70))
            _sub(_sub(_sub(tx, "CdtrAcct"), "Id"), "IBAN", transfer.iban)
            remit = _sub(tx, "RmtInf")
            if ref := transfer.reference:
                ref_info = _sub(_sub(remit, "Strd"), "CdtrRefInf")
                _sub(_sub(_sub(ref_info, "Tp"), "CdOrPrtry"), "Cd", "SCOR")
                _sub(ref_info, "Ref", ref)
            else:
                _sub(remit, "Ustrd", sepa_text(transfer.remittance, 140))
    ET.indent(root)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


@dataclass(frozen=True)
class SentTransfer:
    """A credit transfer as requested in a pain.001 file (what the bank was asked to pay)."""

    end_to_end: str
    pay_date: date
    creditor: str
    iban: str
    amount: Decimal
    currency: str
    reference: str | None = None
    remittance: str | None = None


def read_pain001(data: bytes | str) -> list[SentTransfer]:
    """The transfers in a pain.001.001.03 file, in file order.

    Raises ``ValueError`` for a document that is not pain.001.001.03, a transfer
    without an ``EndToEndId`` or a repeated one (reconciliation matches on it).
    """
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError(f"not an XML document: {exc}") from exc
    if root.tag != f"{{{NAMESPACE}}}Document":
        raise ValueError(f"not a pain.001.001.03 document: {root.tag}")
    ns = {"p": NAMESPACE}
    out: list[SentTransfer] = []
    seen: set[str] = set()
    for info in root.findall("p:CstmrCdtTrfInitn/p:PmtInf", ns):
        pay_date = date.fromisoformat(info.findtext("p:ReqdExctnDt", "", ns))
        for tx in info.findall("p:CdtTrfTxInf", ns):
            end_to_end = (tx.findtext("p:PmtId/p:EndToEndId", "", ns) or "").strip()
            if not end_to_end or end_to_end == "NOTPROVIDED":
                raise ValueError("a transfer has no EndToEndId")
            if end_to_end in seen:
                raise ValueError(f"EndToEndId {end_to_end} appears twice")
            seen.add(end_to_end)
            amount = tx.find("p:Amt/p:InstdAmt", ns)
            if amount is None or not amount.text:
                raise ValueError(f"transfer {end_to_end} has no amount")
            out.append(
                SentTransfer(
                    end_to_end=end_to_end,
                    pay_date=pay_date,
                    creditor=tx.findtext("p:Cdtr/p:Nm", "", ns),
                    iban=normalise_iban(tx.findtext("p:CdtrAcct/p:Id/p:IBAN", "", ns)),
                    amount=Decimal(amount.text),
                    currency=amount.get("Ccy", "EUR"),
                    reference=tx.findtext("p:RmtInf/p:Strd/p:CdtrRefInf/p:Ref", None, ns),
                    remittance=tx.findtext("p:RmtInf/p:Ustrd", None, ns),
                )
            )
    return out
