"""Export rows to CSV, JSON or XLSX."""
from __future__ import annotations

import csv
import io
import json
from typing import Any

FORMULA_STARTS = ("=", "+", "@", "\t", "\r")


def columns(rows: list[dict[str, Any]]) -> list[str]:
    """Union of all keys, in first-seen order."""
    seen: dict[str, None] = {}
    for row in rows:
        for key in row:
            seen.setdefault(key, None)
    return list(seen)


def _safe_text(value: Any) -> str:
    """Stop spreadsheet apps from running scraped text as a formula."""
    text = "" if value is None else str(value)
    if text.startswith(FORMULA_STARTS) or (text.startswith("-") and not _is_number(text)):
        return "'" + text
    return text


def _is_number(text: str) -> bool:
    try:
        float(text.replace(",", ".").replace(" ", ""))
        return True
    except ValueError:
        return False


def to_json(rows: list[dict[str, Any]]) -> bytes:
    return json.dumps(rows, ensure_ascii=False, indent=2).encode("utf-8")


def to_csv(rows: list[dict[str, Any]]) -> bytes:
    cols = columns(rows)
    buf = io.StringIO(newline="")
    writer = csv.writer(buf)
    writer.writerow([_safe_text(c) for c in cols])
    for row in rows:
        writer.writerow([_safe_text(row.get(c)) for c in cols])
    # BOM so Excel on Windows opens UTF-8 (Polish characters) correctly.
    return b"\xef\xbb\xbf" + buf.getvalue().encode("utf-8")


def _xlsx_cell_value(value: Any, illegal_re: Any) -> Any:
    if isinstance(value, (list, dict)):
        value = json.dumps(value, ensure_ascii=False)
    if isinstance(value, str):
        return illegal_re.sub("", value)[:32_000]
    return value


def to_xlsx(rows: list[dict[str, Any]]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

    cols = columns(rows)
    wb = Workbook()
    ws = wb.active
    ws.title = "Results"
    ws.append([_xlsx_cell_value(c, ILLEGAL_CHARACTERS_RE) for c in cols])
    for cell in ws[ws.max_row]:
        if isinstance(cell.value, str):
            cell.data_type = "s"  # never interpret scraped header names as formulas
    for row in rows:
        cells = [_xlsx_cell_value(row.get(c), ILLEGAL_CHARACTERS_RE) for c in cols]
        ws.append(cells)
        for cell in ws[ws.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"  # never interpret scraped text as a formula
    ws.freeze_panes = "A2"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


EXPORTERS = {
    "json": (to_json, "application/json", "json"),
    "csv": (to_csv, "text/csv; charset=utf-8", "csv"),
    "xlsx": (
        to_xlsx,
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "xlsx",
    ),
}
