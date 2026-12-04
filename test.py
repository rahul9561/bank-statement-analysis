"""Try the service on real PDFs.

    python test.py                        # both SBI samples
    python test.py input/aniket.pdf       # any other statement(s)

Writes the JSON and the report PDF to output/test_run/.
"""

import json
import sys
from pathlib import Path

import bank_statement_engine
from bank_statement_engine import BankStatementError
from bank_statement_service import analyze_bank_statement

ROOT = Path(__file__).resolve().parent
OUTPUT = ROOT / "output" / "test_run"
SAMPLES = [
    ROOT / "input" / "statement_sbibank_statement_947af53e5752.pdf",
    ROOT / "input" / "sbibankstatement.pdf",
]


def run(path: Path) -> bool:
    print(f"\n{path.name}")
    try:
        response = analyze_bank_statement(path.read_bytes())
    except BankStatementError as exc:
        print(f"  ERROR {exc.code} (HTTP {exc.http_status}): {exc.safe_message}")
        return False
    except (OSError, ValueError) as exc:
        print(f"  ERROR {exc}")
        return False

    data = response["data"]
    OUTPUT.mkdir(parents=True, exist_ok=True)
    (OUTPUT / f"{path.stem}.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    (OUTPUT / f"{path.stem}_report.pdf").write_bytes(response["pdf_bytes"])

    print(f"  Status       : {response['status']}")
    print(f"  Report ID    : {response['report_id']}")
    print(f"  Bank         : {data['metadata']['bank_name']}")
    for key in ("transaction_count", "total_credits", "total_debits", "closing_balance"):
        print(f"  {key:<13}: {data['summary'][key]}")
    for issue in data["validation"]["issues"]:
        if issue["severity"] == "ERROR":
            where = f"page {issue['page']}" if issue["page"] else "statement"
            print(f"  ! {where}: {issue['message']}")
    return True


if __name__ == "__main__":
    print("Engine:", Path(bank_statement_engine.__file__).parent)
    files = [Path(arg) for arg in sys.argv[1:]] or SAMPLES
    results = [run(path) for path in files]
    print(f"\n{sum(results)} of {len(results)} processed. Output: {OUTPUT}")
    sys.exit(0 if all(results) else 1)
