import xml.etree.ElementTree as ET
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from invoice_agent.payments import build_proposal
from invoice_agent.schema import CashDiscount
from invoice_agent.sepa import (
    NAMESPACE,
    Debtor,
    build_pain001,
    read_pain001,
    sepa_text,
    transfers,
)
from invoice_agent.synth import make_credit_note, make_invoice

NS = {"p": NAMESPACE}
ISSUE = date(2026, 3, 2)
RUN = ISSUE + timedelta(days=8)
DEBTOR = Debtor("Kide Logistics Ltd", "FI21 1234 5600 0007 85", "NDEAFIHH")
CREATED = datetime(2026, 3, 10, 9, 0)


def _inv(seed, net=14, discount=None, **update):
    inv = make_invoice(seed).invoice
    cd = CashDiscount(percent=Decimal(discount), days=7) if discount else None
    return inv.model_copy(
        update={
            "issue_date": ISSUE,
            "due_date": ISSUE + timedelta(days=net),
            "cash_discount": cd,
            **update,
        }
    )


def _doc(proposal):
    return ET.fromstring(build_pain001(proposal, DEBTOR, "RUN-20260310", CREATED))


def test_sepa_text_drops_accents_and_cuts():
    assert sepa_text("Mänty Retail Oy & Co", 70) == "Manty Retail Oy Co"
    assert sepa_text("x" * 50, 35) == "x" * 35


def test_debtor_iban_must_be_valid():
    with pytest.raises(ValueError, match="debtor IBAN"):
        Debtor("Kide", "FI0012345600000785")


def test_one_payment_info_per_date_with_control_sums():
    a, b = _inv(1, net=14), _inv(2, net=12)
    c = _inv(3, discount="2")  # discount until ISSUE + 7, before the run: paid on due
    proposal = build_proposal([("a", a), ("b", b), ("c", c)], RUN)
    doc = _doc(proposal)
    head = doc.find("p:CstmrCdtTrfInitn/p:GrpHdr", NS)
    assert head.findtext("p:NbOfTxs", namespaces=NS) == "3"
    assert Decimal(head.findtext("p:CtrlSum", namespaces=NS)) == proposal.total
    infos = doc.findall("p:CstmrCdtTrfInitn/p:PmtInf", NS)
    dates = [i.findtext("p:ReqdExctnDt", namespaces=NS) for i in infos]
    assert dates == sorted({str(a.due_date), str(b.due_date)})
    for info in infos:
        amounts = [Decimal(x.text) for x in info.findall("p:CdtTrfTxInf/p:Amt/p:InstdAmt", NS)]
        assert Decimal(info.findtext("p:CtrlSum", namespaces=NS)) == sum(amounts)
        assert info.findtext("p:DbtrAcct/p:Id/p:IBAN", namespaces=NS) == "FI2112345600000785"
        assert info.findtext("p:DbtrAgt/p:FinInstnId/p:BIC", namespaces=NS) == "NDEAFIHH"


def test_single_invoice_carries_its_reference_as_structured_scor():
    a = _inv(1)
    tx = _doc(build_proposal([("a", a)], RUN)).find(".//p:CdtTrfTxInf", NS)
    assert tx.findtext("p:Amt/p:InstdAmt", namespaces=NS) == f"{a.total:.2f}"
    assert tx.find("p:Amt/p:InstdAmt", NS).get("Ccy") == "EUR"
    assert tx.findtext("p:CdtrAcct/p:Id/p:IBAN", namespaces=NS) == a.iban
    ref = tx.find("p:RmtInf/p:Strd/p:CdtrRefInf", NS)
    assert ref.findtext("p:Tp/p:CdOrPrtry/p:Cd", namespaces=NS) == "SCOR"
    assert ref.findtext("p:Ref", namespaces=NS) == a.payment_reference


def test_free_text_reference_and_netted_credit_note_go_unstructured():
    a = _inv(1, payment_reference="Order 77")
    assert _doc(build_proposal([("a", a)], RUN)).find(".//p:Ustrd", NS).text == a.invoice_number
    cn = make_credit_note(9).invoice.model_copy(
        update={"supplier": a.supplier, "issue_date": ISSUE, "total": Decimal("-5.00")}
    )
    proposal = build_proposal([("a", _inv(1)), ("cn", cn)], RUN)
    [transfer] = transfers(proposal)
    assert transfer.amount == _inv(1).total - 5
    doc = _doc(proposal)
    assert doc.find(".//p:Ustrd", NS).text == f"{a.invoice_number}, {cn.invoice_number}"
    assert doc.find(".//p:Strd", NS) is None


def test_nothing_to_pay_is_an_error():
    later = _inv(1, net=60)
    with pytest.raises(ValueError, match="nothing to pay"):
        build_pain001(build_proposal([("a", later)], RUN), DEBTOR, "RUN-1")


def test_end_to_end_ids_are_unique_per_date_and_written_to_the_file():
    a, b = _inv(1, net=14), _inv(2, net=14)
    proposal = build_proposal([("a", a), ("b", b)], RUN)
    items = transfers(proposal)
    ids = [t.end_to_end for t in items]
    assert len(set(ids)) == 2 and all(len(i) <= 35 for i in ids)
    assert ids[0].startswith(f"{a.due_date:%Y%m%d}-0001-")
    written = [e.text for e in _doc(proposal).findall(".//p:PmtId/p:EndToEndId", NS)]
    assert written == ids


def test_read_pain001_round_trips_the_transfers():
    a, b = _inv(1, net=14), _inv(2, net=12, payment_reference="Order 77")
    proposal = build_proposal([("a", a), ("b", b)], RUN)
    sent = read_pain001(build_pain001(proposal, DEBTOR, "RUN-1", CREATED))
    items = transfers(proposal)
    assert [s.end_to_end for s in sent] == [t.end_to_end for t in items]
    assert [s.amount for s in sent] == [t.amount for t in items]
    assert [s.pay_date for s in sent] == [t.pay_date for t in items]
    by_iban = {s.iban: s for s in sent}
    assert by_iban[a.iban.replace(" ", "")].reference == a.payment_reference
    assert by_iban[b.iban.replace(" ", "")].remittance == b.invoice_number
    assert all(s.currency == "EUR" for s in sent)


@pytest.mark.parametrize(
    ("xml", "message"),
    [
        (b"<nope", "not an XML"),
        (b"<Document/>", "not a pain.001"),
    ],
)
def test_read_pain001_rejects_other_documents(xml, message):
    with pytest.raises(ValueError, match=message):
        read_pain001(xml)


def test_read_pain001_rejects_a_repeated_end_to_end_id():
    proposal = build_proposal([("a", _inv(1, net=14)), ("b", _inv(2, net=14))], RUN)
    xml = build_pain001(proposal, DEBTOR, "RUN-1", CREATED).decode()
    first, second = [t.end_to_end for t in transfers(proposal)]
    with pytest.raises(ValueError, match="appears twice"):
        read_pain001(xml.replace(second, first))
