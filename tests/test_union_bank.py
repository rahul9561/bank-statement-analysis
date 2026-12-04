"""Union Bank of India parser ("Details of Statement" layout with dates wrapped in the Date cell).

Expected transactions are read from the real sample in ``input/`` at test time by an independent
table extractor (PyMuPDF ``find_tables``), so no customer data is stored here. The earlier Union Bank
layouts have no sample; their routing is checked with the shared fictional statement.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal

import pymupdf
import pytest

import helpers
from conftest import INPUT_DIR

from bank_statement_engine.config import EngineConfig
from bank_statement_engine.extractors.base import Word
from bank_statement_engine.extractors.pdf_text import DocumentExtractor
from bank_statement_engine.normalizers.narration import detect_channel, extract_counterparty
from bank_statement_engine.parsers.registry import registry
from bank_statement_engine.parsers.union_bank import UnionBankParser, join_wrapped_dates

D = Decimal
SAMPLE = INPUT_DIR / "unionbank_statement.pdf"
needs_sample = pytest.mark.skipif(not SAMPLE.is_file(), reason="Union Bank sample not present")


@dataclass(frozen=True)
class PrintedRow:
    page: int
    date: date
    txn_id: str
    remarks: str
    debit: Decimal
    credit: Decimal
    balance: Decimal


def _money(cell: str) -> Decimal:
    return D(cell.split("(")[0]) if cell else D("0")


def _letters(text: str) -> str:
    """Text without whitespace; underscores are dropped because ``find_tables`` misplaces them."""
    return "".join(text.split()).replace("_", "")


@pytest.fixture(scope="module")
def printed() -> list[PrintedRow]:
    rows = []
    with pymupdf.open(SAMPLE) as doc:
        for page in doc:
            for table in page.find_tables().tables:
                for cells in table.extract():
                    cells = [(c or "").strip() for c in cells]
                    if len(cells) != 6 or not cells[0][:1].isdigit():
                        continue
                    day = datetime.strptime("".join(cells[0].split()), "%d-%m-%Y").date()
                    rows.append(PrintedRow(page.number + 1, day, cells[1], cells[2], *map(_money, cells[3:])))
    return rows


@pytest.fixture(scope="module")
def result(analyzer):
    return analyzer.analyze(file_path=SAMPLE)


@pytest.fixture()
def first_page():
    with DocumentExtractor(SAMPLE.read_bytes(), EngineConfig()) as extractor:
        yield next(iter(extractor.pages()))


# ---------------------------------------------------------------- format detection


@needs_sample
def test_new_format_is_detected(result, first_page):
    assert result.metadata.bank_code == "UNION" and result.metadata.parser == "union_bank"
    assert isinstance(registry.select(first_page, "UNION"), UnionBankParser)
    assert not UnionBankParser.detect(first_page, "HDFC")


def test_other_union_layout_keeps_using_generic_parser(analyzer):
    data = helpers.build_statement_pdf(bank_line="UNION BANK OF INDIA", ifsc="UBIN0512345")
    r = analyzer.analyze(data)
    assert r.metadata.bank_code == "UNION" and r.metadata.parser == "generic"
    assert r.status == "VERIFIED" and len(r.transactions) == len(helpers.KNOWN_ROWS)
    assert sum(t.debit for t in r.transactions) == helpers.EXPECTED_TOTAL_DEBITS
    assert sum(t.credit for t in r.transactions) == helpers.EXPECTED_TOTAL_CREDITS


# ---------------------------------------------------------------- extraction


@needs_sample
def test_every_printed_row_extracted_once_in_order(result, printed):
    txns = result.transactions
    assert len(txns) == len(printed) == 1287
    assert [(t.source_page, t.date, t.reference_number) for t in txns] == [(p.page, p.date, p.txn_id) for p in printed]
    assert len({t.source_page for t in txns}) == 52


@needs_sample
def test_amounts_direction_and_balance_match_printed_cells(result, printed):
    assert [(t.debit, t.credit, t.balance) for t in result.transactions] == [
        (p.debit, p.credit, p.balance) for p in printed]
    assert all((t.debit > 0) != (t.credit > 0) for t in result.transactions)
    assert result.overview["debit_count"] == 841 and result.overview["credit_count"] == 446


@needs_sample
def test_wrapped_narration_is_complete(result, printed):
    assert sum("\n" in p.remarks for p in printed) > 1000
    assert [_letters(t.narration) for t in result.transactions] == [_letters(p.remarks) for p in printed]


@needs_sample
def test_balances_reconcile(result, printed):
    v, first, last = result.validation, printed[0], printed[-1]
    assert result.status == "VERIFIED"
    assert v.balance_links_checked == len(printed) - 1 and v.balance_chain_breaks == 0
    # The statement prints no opening/closing figures: they come from the first and last row.
    assert v.opening_balance == first.balance + first.debit - first.credit
    assert v.closing_balance == last.balance
    assert v.opening_balance + sum(p.credit for p in printed) - sum(p.debit for p in printed) == last.balance
    assert not [i for i in v.issues if i.severity != "INFO"]


# ---------------------------------------------------------------- failures are reported


@needs_sample
def test_unreadable_date_is_reported_not_ignored(first_page):
    year = max((w for w in first_page.words if w.x1 < 70 and w.text.isdigit()), key=lambda w: w.yc)
    complete = UnionBankParser().parse([first_page])
    assert complete.row_census[1][0] == complete.row_census[1][1] == len(complete.rows)
    first_page.words.remove(year)
    damaged = UnionBankParser().parse([first_page])
    assert len(damaged.rows) == len(complete.rows) - 1
    assert damaged.row_census[1][0] > damaged.row_census[1][1]  # raises POSSIBLE_MISSED_ROWS
    assert any("could not be read" in w for w in damaged.warnings)


def test_join_wrapped_dates_only_touches_the_date_column():
    words = [Word("01-02-", 35, 100, 61, 112), Word("2026", 38, 110, 58, 122),
             Word("01-02-", 165, 100, 191, 112), Word("2026", 165, 110, 185, 122),
             Word("02-02-2026", 30, 130, 70, 142)]
    out, unpaired = join_wrapped_dates(words, date_right=72, top=90)
    assert [w.text for w in out] == ["01-02-2026", "01-02-", "2026", "02-02-2026"]
    assert unpaired == 0 and out[0].yc == 111


# ---------------------------------------------------------------- narration codes


@pytest.mark.parametrize("narration,channel,counterparty", [
    ("UPIAR/100000000001/DR/EXAMPLE /ABCD/shop@upi", "UPI", "EXAMPLE"),
    ("UPIAB/100000000002/CR/EXAMPLE /ABCD/shop@upi", "UPI", "EXAMPLE"),
    ("IMPSAB/100000000003/DEMO TRADERS/9000000000", "IMPS", "DEMO TRADERS"),
    ("MAND DR- ABC1234-D000000001", "NACH", None),
    ("EMANCH/01012026/Rs1000/DEMOFINANCE", "CHARGES", "DEMOFINANCE"),
])
def test_union_transaction_codes(narration, channel, counterparty):
    assert detect_channel(narration) == channel
    assert extract_counterparty(narration) == counterparty
