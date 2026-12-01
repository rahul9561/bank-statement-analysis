"""Bandhan Bank "Current and Savings Account Statement" parser.

Layout (Apache FOP generated, A4)::

    Current and Savings Account Statement
    MR. <holder name> / <address lines>          Account Statement as on <Month><DD>, <YYYY>
    Customer Account Details: Account Number, Account Type, Branch Details, Customer ID,
    IFSC (BDBL0XXXXXX), MICR Code, ..., Statement period  From 01 Jun 2026 to 30 Nov 2026
    Statement Details
    Transaction Date | Value Date | Description | Amount | Dr / Cr | Balance
    November30, 2026   November30, 2026   UPI/DR/123456789012/   INR1,000.00   Dr   INR5,000.00
                                          <narration continues on 1-4 more lines>
    ...                                   (header repeated on every page)
    Statement Summary
    Opening Balance | Total Credits | Total Debits | Closing Balance
    INR...            INR...          INR...         INR...
    Statement generated on ...
    <debit-card insurance notices: several pages without transactions>

Facts the generic parser cannot handle, and how they are treated here:

* dates are printed as ``November30, 2026`` (no space between month and day);
  both date cells are centred under their headers and are read by content
  (``parse_date`` after separating the month name from the day), so a short
  first narration word next to the Value Date is never taken as part of a date;
* amounts carry an ``INR`` prefix and sit in one **Amount** column with a
  separate **Dr / Cr** marker column; direction always comes from the marker;
* rows are **newest first** (the normaliser re-orders them, verified by the
  running balance);
* a narration that does not fit at the bottom of a page continues at the top of
  the next page, above its first dated row;
* the closing **Statement Summary** (opening / closing balance, total credits /
  debits) is printed after the last row, followed by notice pages. Its figures
  are passed on as printed figures, and no rows are read after it.

Only the layout is assumed — no transaction data. ``detect`` returns ``False``
for any Bandhan document without this table header, which then falls back to
the generic parser.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from ..extractors.base import PageContent, Word
from ..normalizers.amounts import is_amount_token
from ..normalizers.dates import find_statement_period, parse_date
from . import layout as L
from .base import ParsedStatement, RawRow
from .generic import GenericTableParser, join_lines

_SUMMARY_HEADING = re.compile(r"^statement\s+summary\b", re.I)
_MARKER = {"dr": "DR", "dr.": "DR", "cr": "CR", "cr.": "CR"}
# "November30," -> "November 30,": the month name is printed glued to the day.
_GLUED_MONTH_DAY = re.compile(r"([A-Za-z])(\d)")
# References printed inside the narration (the statement has no reference column).
_REFERENCE_PATTERNS = (
    re.compile(r"^UPI/(?:DR|CR)/([A-Za-z0-9]{6,})/", re.I),
    re.compile(r"^(?:IMPS|NEFT|RTGS)[-/]([A-Za-z0-9]{8,})[-/]", re.I),
)
_SUMMARY_FIELDS = ("opening_balance", "closing_balance", "total_credits", "total_debits")


@dataclass(frozen=True)
class _Columns:
    """Column boundaries (x, PDF points) derived from the repeated table header."""

    header_top: float
    header_bottom: float
    date_split: float    # Transaction Date | Value Date (by word centre)
    dates_right: float   # Value Date | Description (date words are centred left of this)
    text_right: float    # Description | Amount (by word centre)
    amount_right: float  # Amount | Dr / Cr
    marker_right: float  # Dr / Cr | Balance

    def kind(self, word: Word) -> str:
        """Column of a word, by its centre (all cells except Description are centred)."""
        xc = word.xc
        if xc < self.date_split:
            return L.DATE
        if xc < self.dates_right:
            return L.VALUE_DATE
        if xc < self.text_right:
            return L.NARRATION
        if xc < self.amount_right:
            return L.AMOUNT
        if xc < self.marker_right:
            return L.DRCR
        return L.BALANCE


def _find_columns(lines: list[L.Line]) -> _Columns | None:
    """Locate the ``Transaction Date | Value Date | Description | Amount | Dr / Cr | Balance`` header."""
    for line in lines:
        words = line.words
        texts = [w.text.lower() for w in words]
        try:
            i_txn = texts.index("transaction")
            i_value = texts.index("value", i_txn + 1)
            i_desc = texts.index("description", i_value + 1)
            i_amount = texts.index("amount", i_desc + 1)
            i_dr = texts.index("dr", i_amount + 1)
            i_cr = texts.index("cr", i_dr + 1)
            i_bal = texts.index("balance", i_cr + 1)
        except ValueError:
            continue
        if texts[i_txn + 1] != "date" or texts[i_value + 1] != "date":
            continue
        txn_date_end = words[i_txn + 1].x1
        value_hdr = words[i_value], words[i_value + 1]
        desc, amount, dr, cr, bal = (words[i] for i in (i_desc, i_amount, i_dr, i_cr, i_bal))
        if not (txn_date_end < value_hdr[0].x0 < desc.x0 < amount.x0 < dr.x0 < cr.x0 < bal.x0):
            return None
        date_split = (txn_date_end + value_hdr[0].x0) / 2
        value_centre = (value_hdr[0].x0 + value_hdr[1].x1) / 2
        return _Columns(
            header_top=line.top,
            header_bottom=line.bottom,
            date_split=date_split,
            # The Value Date cell is centred under its header: mirror the left boundary.
            dates_right=min(value_centre + (value_centre - date_split), desc.x0),
            text_right=(desc.x1 + amount.x0) / 2,
            amount_right=(amount.x1 + dr.x0) / 2,
            marker_right=(cr.x1 + bal.x0) / 2,
        )
    return None


def _parse_date_words(words: list[Word]) -> tuple[date | None, list[Word]]:
    """Longest leading run of ``words`` that reads as a date, and the words after it."""
    for n in range(min(len(words), 4), 0, -1):
        text = _GLUED_MONTH_DAY.sub(r"\1 \2", " ".join(w.text for w in words[:n]))
        parsed = parse_date(text)
        if parsed is not None:
            return parsed, words[n:]
    return None, words


def reference_from_narration(narration: str) -> str | None:
    """The UPI / IMPS / NEFT / RTGS reference printed at the start of a narration, if any."""
    for pattern in _REFERENCE_PATTERNS:
        m = pattern.match(narration.strip())
        if m:
            return m.group(1)
    return None


class BandhanParser(GenericTableParser):
    name = "bandhan"
    bank_codes = ("BANDHAN",)

    @classmethod
    def detect(cls, first_page: PageContent, bank_code: str | None) -> bool:
        if bank_code not in cls.bank_codes:
            return False
        return _find_columns(L.cluster_lines(first_page.words)) is not None

    def parse(self, pages: Iterable[PageContent]) -> ParsedStatement:
        result = ParsedStatement(rows=[], parser=self.name)
        tail: deque[tuple[int, list[Word]]] = deque(maxlen=2)
        cols: _Columns | None = None
        last_row: RawRow | None = None
        ended = False  # the Statement Summary has been read: later pages are notices

        for page in pages:
            result.page_count += 1
            lines = L.cluster_lines(page.words)
            found = None if ended else _find_columns(lines)
            if found is not None:
                cols = found
                result.header_found = True
                if not result.layout_columns:
                    result.layout_columns = [L.DATE, L.VALUE_DATE, L.NARRATION, L.AMOUNT, L.DRCR, L.BALANCE]
            if ended or cols is None or found is None:
                # Pages before the table, or notice pages after the summary.
                result.row_census[page.number] = [0, 0]
                self._keep_context(result, tail, page.number, page.words)
                self._record_period(result, page.number, page.words)
                continue

            above = [w for w in page.words if w.yc < cols.header_top]
            self._record_period(result, page.number, above)

            body: list[L.Line] = []
            summary_lines: list[L.Line] = []
            for line in lines:
                if line.top <= cols.header_bottom + 0.1:
                    continue
                if summary_lines or _SUMMARY_HEADING.match(line.text):
                    summary_lines.append(line)
                else:
                    body.append(line)

            groups: list[list[L.Line]] = []
            leading: list[L.Line] = []
            census = 0
            for line in body:
                kinds = self._classify(line, cols)
                if any(is_amount_token(w.text) for w in kinds.get(L.AMOUNT, []) + kinds.get(L.BALANCE, [])):
                    census += 1
                starts_row = _parse_date_words(kinds.get(L.DATE, []))[0] is not None
                if starts_row:
                    groups.append([line])
                elif groups:
                    groups[-1].append(line)
                else:
                    leading.append(line)

            used: set[int] = set()
            result.row_modes["first_line_anchor"] = result.row_modes.get("first_line_anchor", 0) + 1
            if leading:
                extra = join_lines([" ".join(w.text for w in self._classify(l, cols).get(L.NARRATION, []))
                                    for l in leading])
                if last_row is not None and extra:
                    last_row.narration = join_lines([last_row.narration, extra])
                    if "NARRATION_CONTINUED_ACROSS_PAGE" not in last_row.flags:
                        last_row.flags.append("NARRATION_CONTINUED_ACROSS_PAGE")
                    used.update(id(w) for l in leading for w in l.words)
                elif extra:
                    result.warnings.append(
                        f"Page {page.number}: text above the first transaction could not be attached to a row."
                    )

            rows_before = len(result.rows)
            for group in groups:
                row = self._build(group, cols, page.number, result)
                if row is None:
                    continue
                used.update(id(w) for l in group for w in l.words)
                row = self.postprocess_row(row)
                result.rows.append(row)
                last_row = row

            if summary_lines:
                ended = True
                self._summary(result, page.number, summary_lines)
                used.update(id(w) for l in summary_lines for w in l.words)

            result.row_census[page.number] = [census, len(result.rows) - rows_before]
            if len(result.rows) > rows_before:
                result.pages_with_rows.append(page.number)
            else:
                result.table_pages_without_rows.append(page.number)

            header_band = (cols.header_top - 0.5, cols.header_bottom + 0.5)
            context = [w for w in page.words
                       if id(w) not in used and not header_band[0] <= w.yc <= header_band[1]]
            self._keep_context(result, tail, page.number, context)

        for number, words in tail:
            result.context_words[number] = words
        if result.pages_with_rows:
            last = result.pages_with_rows[-1]
            result.table_pages_without_rows = [p for p in result.table_pages_without_rows if p < last]
        if result.rows and not ended:
            result.warnings.append("The closing Statement Summary was not found; printed totals were not read.")
        return result

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _classify(line: L.Line, cols: _Columns) -> dict[str, list[Word]]:
        out: dict[str, list[Word]] = {}
        for w in line.words:
            kind = cols.kind(w)
            # Only amounts and markers belong right of the Description: a long narration
            # token whose centre crosses the boundary stays narration.
            if kind in (L.AMOUNT, L.BALANCE) and not is_amount_token(w.text):
                kind = L.NARRATION
            elif kind == L.DRCR and w.text.lower() not in _MARKER:
                kind = L.NARRATION
            out.setdefault(kind, []).append(w)
        return out

    def _build(self, group: list[L.Line], cols: _Columns, page: int, result: ParsedStatement) -> RawRow | None:
        anchor = self._classify(group[0], cols)
        txn_date, rest = _parse_date_words(anchor.get(L.DATE, []))
        value_date, value_rest = _parse_date_words(anchor.get(L.VALUE_DATE, []))
        flags: list[str] = []
        if rest:
            flags.append("UNPARSED_DATE")
        if anchor.get(L.VALUE_DATE) and value_date is None and not value_rest:
            flags.append("UNPARSED_VALUE_DATE")

        narration_parts: list[str] = []
        amounts: list[str] = []
        markers: list[str] = []
        balances: list[str] = []
        for i, line in enumerate(group):
            kinds = anchor if i == 0 else self._classify(line, cols)
            # Words left in the date cells (e.g. a short first narration word) are narration.
            stray = value_rest if i == 0 else kinds.get(L.DATE, []) + kinds.get(L.VALUE_DATE, [])
            text_words = sorted(stray + kinds.get(L.NARRATION, []), key=lambda w: w.x0)
            narration_parts.append(" ".join(w.text for w in text_words))
            amounts += [w.text for w in kinds.get(L.AMOUNT, [])]
            markers += [_MARKER[w.text.lower()] for w in kinds.get(L.DRCR, [])]
            balances += [w.text for w in kinds.get(L.BALANCE, [])]

        if txn_date is None:  # rows are anchored on a readable date; defensive only
            return None
        row = RawRow(date=txn_date, page=page, value_date=value_date, flags=flags)
        row.narration = join_lines(narration_parts)
        row.reference = reference_from_narration(row.narration)
        row.amount = self._amount(" ".join(amounts), row, "AMOUNT")
        row.balance = self._balance(" ".join(balances), row)
        if len(set(markers)) == 1:
            row.drcr = markers[0]
        elif markers:
            row.flags.append("CONFLICTING_DR_CR_MARKERS")
        if row.amount is None:
            row.flags.append("NO_AMOUNT")
        elif row.drcr is None:
            result.warnings.append(f"Page {page}: a row has an amount without a Dr / Cr marker.")
        if self.keep_source_text:
            row.source_text = " | ".join(l.text for l in group)
        return row

    @staticmethod
    def _summary(result: ParsedStatement, page: int, lines: list[L.Line]) -> None:
        from .metadata import extract_printed_summary  # metadata imports the registry

        summary = extract_printed_summary({page: [w for l in lines for w in l.words]})
        missing = []
        for name in _SUMMARY_FIELDS:
            value = getattr(summary, name)
            if value is None:
                missing.append(name.replace("_", " "))
            else:
                result.printed_figures[name] = (value, page)
        if missing:
            result.warnings.append(f"Page {page}: the Statement Summary has no readable {', '.join(missing)}.")
