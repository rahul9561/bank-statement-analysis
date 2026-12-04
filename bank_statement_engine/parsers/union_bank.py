"""Union Bank of India "Details of Statement" parser (Union Ease app / net banking).

Layout (A4, ruled table, header repeated on every page)::

    Date   | Transaction | Remarks                        | Debit      | Credit     | Balance(₹)
           | Id          |                                | Amount(₹)  | Amount(₹)  |
    -------+-------------+--------------------------------+------------+------------+-------------
    01-01- | U10000001   | UPIAR/100000000001/DR/SHOP/ABCD| 30.00(Dr)  |            | 970.00(Cr)
    2026   |             | /shop@upi                      |            |            |

The generic parser reads this table except for one thing: the Date cell is too
narrow, so each date is wrapped over two lines (``01-01-`` / ``2026``) and no line
holds a complete date to anchor a row on. This parser joins the two halves and
leaves columns, row segmentation and amounts to ``GenericTableParser``.

Other Union Bank layouts are not claimed by ``detect`` and keep using the generic
parser. To support a further layout, register another parser for ``UNION``.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from dataclasses import replace

from ..extractors.base import PageContent, Word
from ..normalizers.dates import parse_date
from . import layout as L
from .base import ParsedStatement, RawRow
from .generic import GenericTableParser

_ID_LABEL = "Transaction Id"
_COLUMNS = (L.DATE, L.OTHER, L.NARRATION, L.DEBIT, L.CREDIT, L.BALANCE)


def _find_table(page: PageContent) -> L.TableLayout | None:
    """The ``Date | Transaction Id | Remarks | Debit | Credit | Balance`` header, if printed on the page."""
    found = L.find_header(L.cluster_lines(page.words), page.width)
    if found is None or tuple(c.kind for c in found.columns) != _COLUMNS:
        return None
    return found if found.columns[1].label.lower() == _ID_LABEL.lower() else None


def join_wrapped_dates(words: list[Word], date_right: float, top: float) -> tuple[list[Word], int]:
    """Join dates wrapped inside the date column (left of ``date_right``, below ``top``).

    Returns the page's words with each ``01-01-`` / ``2026`` pair replaced by one word
    centred between the two lines, and the number of first halves left without a year.
    """
    cell = sorted((w for w in words if w.xc < date_right and w.yc > top), key=lambda w: w.yc)
    joined: dict[int, Word | None] = {}
    unpaired = 0
    for i, first in enumerate(cell):
        if not (first.text[0].isdigit() and first.text[-1] in "-/."):
            continue
        second = cell[i + 1] if i + 1 < len(cell) else None
        if (second is None or second.yc - first.yc > 1.6 * first.height
                or parse_date(first.text + second.text) is None):
            unpaired += 1
            continue
        yc, half = (first.yc + second.yc) / 2, first.height / 2
        joined[id(first)] = Word(first.text + second.text, min(first.x0, second.x0), yc - half,
                                 max(first.x1, second.x1), yc + half)
        joined[id(second)] = None
    out = [joined.get(id(w), w) for w in words]
    return [w for w in out if w is not None], unpaired


class UnionBankParser(GenericTableParser):
    name = "union_bank"
    bank_codes = ("UNION",)

    @classmethod
    def detect(cls, first_page: PageContent, bank_code: str | None) -> bool:
        return bank_code in cls.bank_codes and _find_table(first_page) is not None

    def parse(self, pages: Iterable[PageContent]) -> ParsedStatement:
        unpaired: dict[int, int] = {}
        result = super().parse(self._with_joined_dates(pages, unpaired))
        for number, count in unpaired.items():
            # A row without a readable date cannot be parsed: count it as missed, never ignore it.
            result.row_census[number][0] += count
            result.warnings.append(f"Page {number}: {count} transaction date(s) could not be read.")
        return result

    @staticmethod
    def _with_joined_dates(pages: Iterable[PageContent], unpaired: dict[int, int]) -> Iterator[PageContent]:
        date_right: float | None = None
        for page in pages:
            table = _find_table(page)
            if table is not None:
                date_right = table.columns[0].right
            if date_right is not None:
                words, missed = join_wrapped_dates(page.words, date_right, table.header_bottom if table else 0.0)
                if missed:
                    unpaired[page.number] = missed
                page = replace(page, words=words)
            yield page

    def _build_row(self, geom: L.RowGeometry, layout: L.TableLayout) -> RawRow | None:
        # Cells are vertically centred, so the lines of a wrapped narration sit half a line off
        # the date/amount line. Regroup them on their own, whatever the page-wide clustering did.
        narration = [w for w in geom.words if (c := layout.column_for(w)) and c.kind == L.NARRATION]
        ids = {id(w) for w in narration}
        other = [w for w in geom.words if id(w) not in ids]
        geom.lines = L.cluster_lines(other) + L.cluster_lines(narration)
        return super()._build_row(geom, layout)

    def postprocess_row(self, row: RawRow) -> RawRow:
        row.reference = row.reference or row.extra.get(_ID_LABEL)
        return row
