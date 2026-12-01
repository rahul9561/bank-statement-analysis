"""Bandhan Bank statement parser.

Synthetic statements reproduce the Bandhan layout (``November30, 2026`` dates, ``INR``-prefixed
amounts in one Amount column with a separate Dr / Cr column, newest-first rows, multi-line
narrations continuing across pages, closing Statement Summary followed by notice pages) with
fictional data only. The real sample in ``input/`` is checked with aggregate, non-identifying
assertions.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

import pytest
from reportlab.pdfgen.canvas import Canvas

from conftest import INPUT_DIR

from bank_statement_engine.config import EngineConfig
from bank_statement_engine.extractors.base import PageContent, Word
from bank_statement_engine.extractors.pdf_text import DocumentExtractor
from bank_statement_engine.normalizers.narration import extract_counterparty
from bank_statement_engine.parsers.bandhan import BandhanParser, reference_from_narration
from bank_statement_engine.parsers.generic import GenericTableParser
from bank_statement_engine.parsers.registry import registry

D = Decimal
PAGE_W, PAGE_H = 595.3, 841.9
FONT = 9
LINE = 10.8
BANDHAN_SAMPLE = INPUT_DIR / "bandhanbankstatemenet.pdf"

MONTH_NAMES = ["January", "February", "March", "April", "May", "June", "July", "August",
               "September", "October", "November", "December"]


def inr(value: Decimal) -> str:
    return f"INR{value:,.2f}"


def printed_date(d: date) -> str:
    return f"{MONTH_NAMES[d.month - 1]}{d.day:02d}, {d.year}"


@dataclass
class Txn:
    day: int
    narration: list[str]
    debit: Decimal = D("0")
    credit: Decimal = D("0")
    #: Narration lines printed at the top of the *next* page (row split by a page break).
    spill: list[str] = field(default_factory=list)

    @property
    def date(self) -> date:
        return date(2026, 1, self.day)


OPENING = D("20000.00")

#: Chronological order (the statement prints them newest first).
TXNS: list[Txn] = [
    Txn(2, ["UPI/DR/100000000001/", "FICTIONAL GROCER/okbk/", "grocer@okbank/Payment fr/"], debit=D("1250.00")),
    Txn(5, ["NEFT Cr-TEST0000001-EXAMPLE", "EMPLOYER PVT LTD-SALARY JAN"], credit=D("150000.00")),
    Txn(5, ["SMS Charges Q4"], debit=D("10.00")),
    Txn(10, ["IMPS-200000000001-Demo", "traders-TEST0000002-"], debit=D("25000.00"), spill=["**********0001"]),
    Txn(15, ["Successful-ACH - Deposit-ACH Credit-", "Claim Payment for PF-123-456"], credit=D("5000.00")),
    Txn(20, ["ATW using 400000XXXXXX0001-Reference", "600000000001-Pune"], debit=D("2000.00")),
    Txn(31, ["CASA Credit Interest Capitalized"], credit=D("12.00")),
]
#: Printed pages, newest first: indexes into TXNS.
PAGES = [[6, 5, 4, 3], [2, 1, 0]]


def expected_balances() -> list[Decimal]:
    out, bal = [], OPENING
    for t in TXNS:
        bal = bal + t.credit - t.debit
        out.append(bal)
    return out


def build_bandhan_pdf(*, with_summary: bool = True) -> bytes:
    """Render TXNS in the Bandhan layout (coordinates as on the real statement)."""
    buf = io.BytesIO()
    c = Canvas(buf, pagesize=(PAGE_W, PAGE_H))
    balances = expected_balances()

    def put(x: float, top: float, text: str, centre: bool = False) -> None:
        y = PAGE_H - top - FONT
        (c.drawCentredString if centre else c.drawString)(x, y, text)

    def header(top: float) -> None:
        put(34, top, "Transaction"); put(88, top, "Date"); put(133, top, "Value"); put(159, top, "Date")
        put(237, top, "Description"); put(352, top, "Amount"); put(419, top, "Dr"); put(431, top, "/")
        put(436, top, "Cr"); put(479, top, "Balance")

    spill: list[str] = []
    for number, indexes in enumerate(PAGES, start=1):
        c.setFont("Helvetica", FONT)
        if number == 1:
            put(178, 73, "Current and Savings Account Statement")
            put(28, 124, "MR. TEST HOLDER SAMPLE")
            put(28, 137, "1 EXAMPLE STREET, TESTNAGAR")
            put(32, 263, "Account Number"); put(201, 263, "12345678901234")
            put(32, 282, "Account Type"); put(201, 282, "Saving Account")
            put(32, 301, "Branch Details"); put(201, 301, "Testnagar, 9999, Example Road")
            put(32, 339, "IFSC"); put(201, 339, "BDBL0009999")
            put(32, 416, "Statement period"); put(201, 416, "From 01 Jan 2026 to 31 Jan 2026")
            put(256, 445, "Statement Details")
            top = 469.0
        else:
            top = 78.0
        header(top)
        top += 21
        if spill:
            for line in spill:
                put(201, top, line); top += LINE
            top += 5
        spill = []
        for i in indexes:
            t = TXNS[i]
            put(61, top, printed_date(t.date), centre=True)
            put(157, top, printed_date(t.date), centre=True)
            put(368, top, inr(t.debit or t.credit), centre=True)
            put(433, top, "Dr" if t.debit else "Cr", centre=True)
            put(497, top, inr(balances[i]), centre=True)
            for line in t.narration:
                put(201, top, line); top += LINE
            top += 5
            spill = list(t.spill)
        if number == len(PAGES) and with_summary:
            credits = sum((t.credit for t in TXNS), D("0"))
            debits = sum((t.debit for t in TXNS), D("0"))
            put(28, top + 25, "Statement Summary")
            put(57, top + 45, "Opening Balance"); put(194, top + 45, "Total Credits")
            put(323, top + 45, "Total Debits"); put(441, top + 45, "Closing Balance")
            put(93, top + 64, inr(OPENING), centre=True); put(221, top + 64, inr(credits), centre=True)
            put(349, top + 64, inr(debits), centre=True); put(476, top + 64, inr(balances[-1]), centre=True)
            put(28, top + 93, "Statement generated on"); put(198, top + 93, "2026-01-31 18:00:00 IST")
        c.showPage()
    if with_summary:
        # Notice page after the summary: dated, amount-like text must never become a row.
        c.setFont("Helvetica", FONT)
        put(28, 60, "Please find the Details of Complimentary Insurance Cover on your Debit Card")
        put(34, 100, "January05, 2026"); put(201, 100, "Purchase Protection"); put(345, 100, "INR2,000.00")
        put(28, 140, "www.bandhanbank.com")
        c.showPage()
    c.save()
    return buf.getvalue()


@pytest.fixture(scope="module")
def bandhan_result(analyzer):
    return analyzer.analyze(build_bandhan_pdf())


# ---------------------------------------------------------------- synthetic: parsing


def test_detected_and_parsed_by_dedicated_parser(bandhan_result):
    meta = bandhan_result.metadata
    assert meta.bank_code == "BANDHAN" and meta.bank_name == "Bandhan Bank"
    assert meta.parser == "bandhan"
    assert meta.ifsc == "BDBL0009999"
    assert meta.account_number_masked.endswith("1234") and "123456789" not in meta.account_number_masked
    assert meta.account_type == "SAVINGS"
    assert (meta.period_start, meta.period_end) == (date(2026, 1, 1), date(2026, 1, 31))


def test_every_row_extracted_reordered_and_verified(bandhan_result):
    txns = bandhan_result.transactions
    assert len(txns) == len(TXNS)
    assert bandhan_result.status == "VERIFIED"
    assert bandhan_result.validation.balance_chain_breaks == 0
    assert bandhan_result.metadata.reverse_chronological
    assert [t.balance for t in txns] == expected_balances()
    assert [t.date for t in txns] == [t.date for t in TXNS]
    assert all(t.value_date == t.date for t in txns)


def test_direction_comes_from_dr_cr_marker(bandhan_result):
    for txn, src in zip(bandhan_result.transactions, TXNS):
        assert (txn.debit, txn.credit) == (src.debit, src.credit), txn.narration
        assert txn.transaction_type == ("CREDIT" if src.credit else "DEBIT")
        assert "DIRECTION_INFERRED_FROM_BALANCE" not in txn.flags


def test_multiline_narration_reference_and_page_continuation(bandhan_result):
    txns = bandhan_result.transactions
    assert txns[0].narration == "UPI/DR/100000000001/FICTIONAL GROCER/okbk/grocer@okbank/Payment fr/"
    assert txns[0].reference_number == "100000000001"
    assert txns[1].narration == "NEFT Cr-TEST0000001-EXAMPLE EMPLOYER PVT LTD-SALARY JAN"
    assert txns[1].reference_number is None          # NEFT Cr narration carries an IFSC, not a reference
    assert txns[2].narration == "SMS Charges Q4" and txns[2].reference_number is None
    # The last row of page 1 (newest first) continues at the top of page 2.
    assert txns[3].narration == "IMPS-200000000001-Demo traders-TEST0000002-**********0001"
    assert "NARRATION_CONTINUED_ACROSS_PAGE" in txns[3].flags
    assert txns[3].source_page == 1 and txns[3].reference_number == "200000000001"


def test_summary_figures_reconcile_and_notice_pages_ignored(bandhan_result):
    v = bandhan_result.validation
    printed = bandhan_result.metadata.printed_summary
    credits = sum((t.credit for t in TXNS), D("0"))
    debits = sum((t.debit for t in TXNS), D("0"))
    assert printed.opening_balance == OPENING and printed.closing_balance == expected_balances()[-1]
    assert printed.total_credits == credits and printed.total_debits == debits
    assert v.opening_balance_source == "statement" and v.completeness == "CONFIRMED_BY_PRINTED_BALANCES"
    assert v.computed_closing_balance == OPENING + credits - debits == v.closing_balance
    checks = {c.name: c.passed for c in v.checks}
    for name in ("running_balance_chain", "opening_balance_links_first_transaction",
                 "opening_plus_credits_minus_debits_equals_closing", "printed_total_debits",
                 "printed_total_credits"):
        assert checks[name], name
    assert {t.source_page for t in bandhan_result.transactions} == {1, 2}  # nothing from the notice page


def test_missing_summary_is_reported(analyzer):
    data = build_bandhan_pdf(with_summary=False)
    with DocumentExtractor(data, EngineConfig()) as extractor:
        parsed = BandhanParser().parse(extractor.pages())
    assert len(parsed.rows) == len(TXNS) and not parsed.printed_figures
    assert any("Statement Summary was not found" in w for w in parsed.warnings)
    # Without printed opening/closing figures the chain is still checked, but not confirmed.
    result = analyzer.analyze(data)
    assert len(result.transactions) == len(TXNS)
    assert result.validation.completeness == "CHAIN_ONLY"


# ---------------------------------------------------------------- units


def _page(words: list[tuple[str, float, float]]) -> PageContent:
    return PageContent(1, PAGE_W, PAGE_H, [Word(t, x, y, x + 5 * len(t), y + 9) for t, x, y in words])


HEADER = [("Transaction", 34, 469), ("Date", 88, 469), ("Value", 133, 469), ("Date", 159, 469),
          ("Description", 237, 469), ("Amount", 352, 469), ("Dr", 419, 469), ("/", 431, 469),
          ("Cr", 436, 469), ("Balance", 479, 469)]


def test_detect_requires_bank_code_and_table_header():
    assert BandhanParser.detect(_page(HEADER), "BANDHAN")
    assert not BandhanParser.detect(_page(HEADER), "HDFC")
    assert not BandhanParser.detect(_page(HEADER[:-1]), "BANDHAN")  # no Balance column


def test_unknown_bandhan_layout_falls_back_to_generic():
    parser = registry.select(_page([("Hello", 50, 50)]), "BANDHAN")
    assert isinstance(parser, GenericTableParser) and not isinstance(parser, BandhanParser)
    assert isinstance(registry.select(_page(HEADER), "BANDHAN"), BandhanParser)


@pytest.mark.parametrize("narration,expected", [
    ("UPI/DR/D898200000001/SHOP/ybl/q@ybl/Payment fr/", "D898200000001"),
    ("UPI/CR/600000000002/NAME/okax/", "600000000002"),
    ("IMPS-633400000003-Name-IBKL0000001-****1", "633400000003"),
    ("NEFT Cr-HDFC0000001-EXAMPLE LTD-HDFCN000001", None),
    ("Salary for Jan-2026-Emp:1", None),
    ("631995", None),
])
def test_reference_from_narration(narration, expected):
    assert reference_from_narration(narration) == expected


def test_ach_credit_counterparty_is_not_the_status_word():
    assert extract_counterparty("Successful-ACH - Deposit-ACH Credit-Claim Payment for PF-1-2") != "SUCCESSFUL"
    assert extract_counterparty("Successful-ACH - Debit-ACH Debit-EXAMPLE FINANCE LTD-1") == "EXAMPLE FINANCE LTD"
    assert extract_counterparty("ACH D- EXAMPLE HOUSING-7021") == "EXAMPLE HOUSING"  # existing style unchanged


# ---------------------------------------------------------------- real sample (aggregate checks only)


@pytest.fixture(scope="module")
def real_result(analyzer):
    if not BANDHAN_SAMPLE.is_file():
        pytest.skip("Bandhan sample not present")
    original = BANDHAN_SAMPLE.read_bytes()
    result = analyzer.analyze(file_path=BANDHAN_SAMPLE)
    assert BANDHAN_SAMPLE.read_bytes() == original
    return result


def test_real_sample_reconciles_exactly(real_result):
    r, v = real_result, real_result.validation
    assert r.metadata.bank_code == "BANDHAN" and r.metadata.parser == "bandhan"
    assert r.status == "VERIFIED" and v.balance_chain_breaks == 0
    assert v.completeness == "CONFIRMED_BY_PRINTED_BALANCES"
    checks = {c.name: c.passed for c in v.checks}
    assert checks["printed_total_debits"] and checks["printed_total_credits"]
    assert checks["opening_plus_credits_minus_debits_equals_closing"]
    debits = sum((t.debit for t in r.transactions), D("0"))
    credits = sum((t.credit for t in r.transactions), D("0"))
    assert v.opening_balance + credits - debits == v.closing_balance == r.transactions[-1].balance


def test_real_sample_rows_well_formed(real_result):
    txns = real_result.transactions
    assert all((t.debit > 0) != (t.credit > 0) for t in txns)
    assert all(t.balance is not None and t.value_date is not None and t.narration for t in txns)
    assert not any(f.startswith("UNPARSED_") or f == "DIRECTION_UNKNOWN" for t in txns for f in t.flags)
    p = real_result.metadata
    assert all(p.period_start <= t.date <= p.period_end for t in txns)
    assert not [i for i in real_result.validation.issues if i.code == "POSSIBLE_MISSED_ROWS"]
    # Every table page has rows; the notice pages after the summary contribute none.
    assert real_result.data_quality["table_pages_without_rows"] == []
    assert max(t.source_page for t in txns) < p.page_count
