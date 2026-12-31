from datetime import date
from decimal import Decimal

import pytest

from invoice_agent.camt import NAMESPACE, RETURN_REASONS, read_camt053

STATEMENT = f"""<?xml version="1.0" encoding="UTF-8"?>
<Document xmlns="{NAMESPACE}">
  <BkToCstmrStmt>
    <GrpHdr><MsgId>STMT-1</MsgId><CreDtTm>2026-03-11T06:00:00</CreDtTm></GrpHdr>
    <Stmt>
      <Id>STMT-20260310</Id>
      <Acct><Id><IBAN>FI21 1234 5600 0007 85</IBAN></Id></Acct>
      <Ntry>
        <NtryRef>E1</NtryRef>
        <Amt Ccy="EUR">124.00</Amt><CdtDbtInd>DBIT</CdtDbtInd><Sts>BOOK</Sts>
        <BookgDt><Dt>2026-03-10</Dt></BookgDt>
        <NtryDtls><TxDtls>
          <Refs><EndToEndId>20260310-0001-INV-1</EndToEndId></Refs>
          <RltdPties><Cdtr><Nm>Mänty Retail Oy</Nm></Cdtr>
            <CdtrAcct><Id><IBAN>FI37 1590 3000 0001 03</IBAN></Id></CdtrAcct></RltdPties>
          <RmtInf><Strd><CdtrRefInf><Ref>RF18539007547034</Ref></CdtrRefInf></Strd></RmtInf>
        </TxDtls></NtryDtls>
      </Ntry>
      <Ntry>
        <NtryRef>E2</NtryRef>
        <Amt Ccy="EUR">300.00</Amt><CdtDbtInd>DBIT</CdtDbtInd><Sts>BOOK</Sts>
        <BookgDt><Dt>2026-03-10</Dt></BookgDt>
        <NtryDtls>
          <TxDtls><Refs><EndToEndId>A</EndToEndId></Refs>
            <AmtDtls><TxAmt><Amt Ccy="EUR">100.00</Amt></TxAmt></AmtDtls></TxDtls>
          <TxDtls><Refs><EndToEndId>B</EndToEndId></Refs>
            <AmtDtls><TxAmt><Amt Ccy="EUR">200.00</Amt></TxAmt></AmtDtls></TxDtls>
        </NtryDtls>
      </Ntry>
      <Ntry>
        <NtryRef>E3</NtryRef>
        <Amt Ccy="EUR">124.00</Amt><CdtDbtInd>CRDT</CdtDbtInd><Sts>BOOK</Sts>
        <BookgDt><Dt>2026-03-12</Dt></BookgDt>
        <NtryDtls><TxDtls>
          <Refs><EndToEndId>20260310-0001-INV-1</EndToEndId></Refs>
          <RltdPties><Cdtr><Nm>Mänty Retail Oy</Nm></Cdtr></RltdPties>
          <RtrInf><Rsn><Cd>AC04</Cd></Rsn></RtrInf>
        </TxDtls></NtryDtls>
      </Ntry>
      <Ntry>
        <Amt Ccy="EUR">9.90</Amt><CdtDbtInd>DBIT</CdtDbtInd><Sts>PDNG</Sts>
        <BookgDt><Dt>2026-03-10</Dt></BookgDt>
      </Ntry>
    </Stmt>
  </BkToCstmrStmt>
</Document>"""


def test_reads_booked_entries_with_their_transaction_details():
    [stmt] = read_camt053(STATEMENT)
    assert (stmt.statement_id, stmt.iban) == ("STMT-20260310", "FI2112345600000785")
    first = stmt.entries[0]
    assert first.direction == "debit" and first.amount == Decimal("124.00")
    assert first.booking_date == date(2026, 3, 10)
    assert first.end_to_end == "20260310-0001-INV-1"
    assert (first.counterparty, first.iban) == ("Mänty Retail Oy", "FI3715903000000103")
    assert first.reference == "RF18539007547034"
    assert not first.is_return


def test_a_batch_booking_becomes_one_entry_per_transaction():
    [stmt] = read_camt053(STATEMENT)
    batch = [e for e in stmt.entries if e.entry_ref.startswith("E2/")]
    assert [(e.end_to_end, e.amount) for e in batch] == [("A", 100), ("B", 200)]


def test_a_return_is_a_credit_with_a_reason_code():
    [stmt] = read_camt053(STATEMENT)
    back = next(e for e in stmt.entries if e.entry_ref == "E3")
    assert back.is_return and back.return_reason == "AC04"
    assert RETURN_REASONS[back.return_reason] == "closed account"
    assert back.counterparty == "Mänty Retail Oy"


def test_pending_entries_are_not_booked():
    [stmt] = read_camt053(STATEMENT)
    assert len(stmt.entries) == 5
    assert len(stmt.booked) == 4
    assert stmt.entries[-1].entry_ref == "4"  # no NtryRef: numbered


@pytest.mark.parametrize(
    ("xml", "message"),
    [
        ("<nope", "not an XML"),
        ("<Document/>", "not a camt.053"),
        (f'<Document xmlns="{NAMESPACE}"><BkToCstmrStmt/></Document>', "no statement"),
        (STATEMENT.replace("<CdtDbtInd>DBIT</CdtDbtInd><Sts>PDNG", "<Sts>PDNG"), "CdtDbtInd"),
        (STATEMENT.replace('<Amt Ccy="EUR">100.00</Amt>', ""), "without amounts"),
    ],
)
def test_rejects_documents_it_cannot_reconcile(xml, message):
    with pytest.raises(ValueError, match=message):
        read_camt053(xml)
