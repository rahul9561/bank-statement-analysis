"""Analyse a bank statement PDF and return JSON-ready data plus the report PDF."""

from functools import lru_cache

from bank_statement_engine import BankStatementAnalyzer


@lru_cache(maxsize=1)
def get_analyzer() -> BankStatementAnalyzer:
    """Reuse one analyzer instance."""
    return BankStatementAnalyzer(
        {
            "ocr": {"mode": "auto"},  # OCR runs only on pages without readable text
            "limits": {
                "max_file_size_bytes": 100 * 1024 * 1024,
                "max_processing_seconds": 600,  # long OCR statements can exceed the default 300
            },
        }
    )


def analyze_bank_statement(pdf_bytes: bytes, holder_names=None, password=None) -> dict:
    """Return ``data`` (JSON-ready dict), ``pdf_bytes``, ``report_id`` and ``status``.

    ``status`` is VERIFIED, REQUIRES_REVIEW or FAILED: a result can be returned even when
    the balances do not reconcile, so check it before trusting the figures.

    Raises ``BankStatementError`` (with ``code``, ``safe_message`` and ``http_status``)
    when the statement cannot be read.
    """
    if not pdf_bytes:
        raise ValueError("Uploaded PDF is empty.")
    if isinstance(holder_names, str):
        holder_names = [holder_names]

    analyzer = get_analyzer()
    result = analyzer.analyze(pdf_bytes, holder_names=holder_names, password=password)

    return {
        "data": result.to_dict(),
        "pdf_bytes": analyzer.generate_pdf(result),
        "report_id": result.report_id,
        "status": result.status,
    }
