"""Streaming job exports (xlsx / csv) - built for lakhs of rows.

- Rows come from a server-side cursor in batches, never all in memory.
- xlsx uses openpyxl write-only mode (constant memory); one sheet per crawl
  city, rolling over to "City (2)" past Excel's 1,048,576-row sheet limit.
- Text is sanitized: control characters that make Excel files invalid are
  stripped, and values starting with = + - @ cannot run as formulas.
"""
from __future__ import annotations

import csv
import io
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.styles import Font
from sqlalchemy import desc, func, select

from core.gulf import GULF_COUNTRIES
from database.db import get_engine
from database.filters import JobFilters
from database.models import Job

HEADERS = (
    "Title",
    "Company",
    "Location",
    "Salary",
    "Posted At (UTC)",
    "URL",
    "Job ID",
    "Search Location",
    "Industry",
    "Portal",
    "Country",
    "Category",
)
_WIDTHS = (36, 28, 28, 18, 20, 48, 16, 16, 12, 12, 14, 10)
_BAD_SHEET_CHARS = re.compile(r"[\\/*?:\[\]]+")
# XML 1.0 forbids these; openpyxl raises IllegalCharacterError on them.
_ILLEGAL_XML = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_FORMULA_START = ("=", "+", "-", "@")
EXCEL_MAX_DATA_ROWS = 1_048_575  # + 1 header row
_BATCH = 5000

_COLUMNS = (
    Job.title,
    Job.company_name,
    Job.location,
    Job.salary,
    Job.posted_at,
    Job.url,
    Job.job_id,
    Job.search_location,
    Job.industry,
    Job.source_portal,
    Job.country,
    Job.sector,
)


# ── query ───────────────────────────────────────────────────────────────────

def count_rows(filters: JobFilters) -> int:
    stmt = select(func.count()).select_from(Job).where(*filters.clauses())
    with get_engine().connect() as conn:
        return int(conn.execute(stmt).scalar() or 0)


def iter_rows(filters: JobFilters) -> Iterator[tuple[Any, ...]]:
    """Yield rows ordered by sheet (city) then newest first, via a server-side cursor."""
    sheet_key = func.coalesce(Job.search_location, Job.location, "Unknown")
    stmt = (
        select(*_COLUMNS)
        .where(*filters.clauses())
        .order_by(sheet_key, desc(Job.posted_at))
    )
    with get_engine().connect() as conn:
        result = conn.execution_options(stream_results=True, max_row_buffer=_BATCH).execute(stmt)
        for batch in result.partitions(_BATCH):
            yield from batch


# ── cell helpers ────────────────────────────────────────────────────────────

_COUNTRY_COL, _SECTOR_COL = 10, 11
_SECTOR_LABELS = {"ict": "ICT", "non_ict": "Non-ICT"}


def _display(i: int, value: Any) -> Any:
    """Readable labels for the stored keys (uae → UAE, non_ict → Non-ICT)."""
    if i == _COUNTRY_COL and value in GULF_COUNTRIES:
        return GULF_COUNTRIES[value].label
    if i == _SECTOR_COL:
        return _SECTOR_LABELS.get(value, value)
    return value


def _clean(value: Any) -> str:
    if value is None:
        return ""
    text = _ILLEGAL_XML.sub("", str(value))
    return text[:32_000]  # Excel cell limit is 32,767 chars


def _posted(value: Any) -> Any:
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc).replace(tzinfo=None)
        return value  # real Excel date → sortable/filterable
    return _clean(value)


def _sheet_name(raw: str, used: set[str]) -> str:
    """Excel sheet title: max 31 chars, no illegal characters, unique."""
    base = _BAD_SHEET_CHARS.sub("-", _clean(raw).strip() or "Unknown") or "Unknown"
    base = base[:31]
    name, n = base, 2
    while name.lower() in used:
        suffix = f" ({n})"
        name = f"{base[: 31 - len(suffix)]}{suffix}"
        n += 1
    used.add(name.lower())
    return name


# ── xlsx ────────────────────────────────────────────────────────────────────

def write_xlsx(
    rows: Iterable[tuple[Any, ...]],
    path: Path,
    *,
    on_progress: Callable[[int], None] | None = None,
) -> int:
    wb = Workbook(write_only=True)
    used: set[str] = set()
    bold = Font(bold=True)
    ws = None
    current_key: str | None = None
    rows_in_sheet = 0
    written = 0

    def new_sheet(key: str):
        sheet = wb.create_sheet(_sheet_name(key, used))
        for idx, width in enumerate(_WIDTHS):
            sheet.column_dimensions[chr(ord("A") + idx)].width = width
        sheet.freeze_panes = "A2"
        header = []
        for h in HEADERS:
            c = WriteOnlyCell(sheet, value=h)
            c.font = bold
            header.append(c)
        sheet.append(header)
        return sheet

    for row in rows:
        key = (row[7] or row[2] or "Unknown").strip() or "Unknown"
        if ws is None or key != current_key or rows_in_sheet >= EXCEL_MAX_DATA_ROWS:
            ws = new_sheet(key)
            current_key = key
            rows_in_sheet = 0
        out: list[Any] = []
        for i, v in enumerate(row):
            if i == 4:
                out.append(_posted(v))
                continue
            text = _clean(_display(i, v))
            if text.startswith("="):
                cell = WriteOnlyCell(ws, value=text)
                cell.data_type = "s"  # plain text, never a formula
                out.append(cell)
            else:
                out.append(text)
        ws.append(out)
        rows_in_sheet += 1
        written += 1
        if on_progress and written % _BATCH == 0:
            on_progress(written)

    if ws is None:
        new_sheet("Empty")
    wb.save(str(path))
    if on_progress:
        on_progress(written)
    return written


# ── csv ─────────────────────────────────────────────────────────────────────

def _csv_safe(value: Any) -> str:
    text = _clean(value)
    if text.startswith(_FORMULA_START):
        return "'" + text  # CSV-injection guard when opened in Excel
    return text


def _csv_row(row: tuple[Any, ...]) -> list[str]:
    out = []
    for i, v in enumerate(row):
        if i == 4 and isinstance(v, datetime):
            out.append(_posted(v).strftime("%Y-%m-%d %H:%M:%S"))
        else:
            out.append(_csv_safe(_display(i, v)))
    return out


def write_csv(
    rows: Iterable[tuple[Any, ...]],
    path: Path,
    *,
    on_progress: Callable[[int], None] | None = None,
) -> int:
    written = 0
    # utf-8-sig: Excel opens Arabic / accented text correctly
    with path.open("w", encoding="utf-8-sig", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(HEADERS)
        for row in rows:
            w.writerow(_csv_row(row))
            written += 1
            if on_progress and written % _BATCH == 0:
                on_progress(written)
    if on_progress:
        on_progress(written)
    return written


def stream_csv(rows: Iterable[tuple[Any, ...]]) -> Iterator[bytes]:
    """Chunked CSV for a direct StreamingResponse."""
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(HEADERS)
    yield ("﻿" + buf.getvalue()).encode("utf-8")
    buf.seek(0)
    buf.truncate()
    n = 0
    for row in rows:
        w.writerow(_csv_row(row))
        n += 1
        if n % 1000 == 0:
            yield buf.getvalue().encode("utf-8")
            buf.seek(0)
            buf.truncate()
    if buf.tell():
        yield buf.getvalue().encode("utf-8")
