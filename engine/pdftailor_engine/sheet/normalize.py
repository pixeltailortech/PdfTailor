"""What a cell says → what it means: numbers, percentages, dates, lost cells (SHEETTAILOR.md 3).

The one place with these rules. Every cell keeps ``raw`` (what was read); ``text`` and
``value`` are derived from it — or from what the user typed — each time a table is
normalised, so switching the ROC-date option back and forth loses nothing.

A number that cannot be read without guessing stays text and is flagged: a wrong figure
costs far more than a yellow cell.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass

from ..pii import fold
from .model import SheetCell, SheetTable

LOW_CONF = 80.0  # the same limit as ocr_image's "low"
COLUMN_SHARE = 0.8  # a column is numeric / a date column when this share of its values parse as such
MAX_DIGITS = 15  # Excel keeps 15 significant digits: longer strings of digits are identifiers

_TOTAL = re.compile(r"合計|總計|小計|累計|grandtotal|subtotal|total", re.IGNORECASE)
_SUBTOTAL = re.compile(r"小計|subtotal", re.IGNORECASE)
# columns whose figures are identifiers, never quantities
_ID_HEADER = re.compile(r"帳號|卡號|身分證|身份證|電話|手機|傳真|統編|統一編號")
_CURRENCY = re.compile(r"^(?:NT\$|NTD|US\$|USD|\$|¥|￥)", re.IGNORECASE)
_UNIT = re.compile(r"[元圓]$")
_NUMBER = re.compile(r"(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?")
_ROC = re.compile(r"(民國)?(\d{2,3})([/.\-年])(\d{1,2})([/.\-月])(\d{1,2})日?")
_AD_YMD = re.compile(r"(\d{4})([/.\-年])(\d{1,2})([/.\-月])(\d{1,2})日?")
_AD_XXY = re.compile(r"(\d{1,2})([/.\-])(\d{1,2})\2(\d{4})")
_DASHES = "-−—–"


@dataclass
class Parsed:
    kind: str  # empty | lost | number | percent | date | text
    value: object = None
    decimals: int = 0
    leading_zero: bool = False
    long_digits: bool = False
    bad_grouping: bool = False
    date: tuple[int, int, int] | None = None  # (year, first, second) for m/d/y; else (year, month, day)
    order: str = ""  # ymd | roc | xxy (month and day order still open)


def _compact(text: str) -> str:
    return re.sub(r"\s+", "", fold(text))


def is_lost(text: str) -> bool:
    """``########``: the spreadsheet column was too narrow, the figure is not in the picture."""
    return bool(re.fullmatch(r"#{3,}", _compact(text)))


def total_role(text: str) -> str | None:
    t = _compact(text)
    if not t or len(t) > 10 or not _TOTAL.search(t):
        return None
    return "subtotal" if _SUBTOTAL.search(t) else "total"


def _valid(y: int, m: int, d: int) -> bool:
    try:
        dt.date(y, m, d)
        return True
    except ValueError:
        return False


def _parse_date(s: str) -> Parsed | None:
    m = _AD_YMD.fullmatch(s)
    if m:
        y, mo, d = int(m[1]), int(m[3]), int(m[5])
        if 1900 <= y <= 2200 and _valid(y, mo, d):
            return Parsed("date", date=(y, mo, d), order="ymd")
        return None
    m = _AD_XXY.fullmatch(s)
    if m:
        a, b, y = int(m[1]), int(m[3]), int(m[4])
        if 1900 <= y <= 2200 and (_valid(y, a, b) or _valid(y, b, a)):
            return Parsed("date", date=(y, a, b), order="xxy")
        return None
    m = _ROC.fullmatch(s)
    if m:
        y, mo, d = int(m[2]), int(m[4]), int(m[6])
        sep_ok = m[3] == m[5] or (m[3] == "年" and m[5] == "月")
        if sep_ok and (m[1] or 50 <= y <= 199) and _valid(y + 1911, mo, d):
            return Parsed("date", date=(y + 1911, mo, d), order="roc")
    return None


def _parse_number(s: str) -> Parsed | None:
    negative = 0
    currency = percent = False
    while True:  # peel signs and units, in whatever order they were written
        before = s
        if len(s) > 2 and s[0] == "(" and s[-1] == ")":
            s, negative = s[1:-1], negative + 1
        if s[:1] in ("△", "▲") or (s[:1] and s[0] in _DASHES and len(s) > 1):
            s, negative = s[1:], negative + 1
        m = _CURRENCY.match(s)
        if m and not currency:
            s, currency = s[m.end():], True
        if _UNIT.search(s) and len(s) > 1 and not currency:
            s, currency = s[:-1], True
        if s.endswith("%") and not percent:
            s, percent = s[:-1], True
        if s == before:
            break
    if currency and len(s) == 1 and s in _DASHES + "一":
        return Parsed("number", 0)  # the accounting format's way of writing zero
    if negative > 1:
        return None
    m = _NUMBER.fullmatch(s)
    if not m:
        if re.fullmatch(r"\d[\d,.]*", s) and "," in s:
            return Parsed("text", bad_grouping=True)
        return None
    whole, frac = m[1].replace(",", ""), m[2] or ""
    decimals = max(0, len(frac) - 1)
    if len(whole) + decimals > MAX_DIGITS:
        return Parsed("text", long_digits=True)
    if len(whole) > 1 and whole[0] == "0":
        return Parsed("text", leading_zero=True)
    value: float | int = float(whole + frac) if frac else int(whole)
    if negative:
        value = -value
    if percent:
        return Parsed("percent", round(value / 100.0, decimals + 2), decimals)
    return Parsed("number", value, decimals)


def parse(text: str) -> Parsed:
    t = fold(text or "").strip()
    if not t:
        return Parsed("empty")
    if is_lost(t):
        return Parsed("lost")
    spaced_digits = bool(re.search(r"\d\s+\d", t))  # "12 345" is two things, or a misreading
    s = re.sub(r"\s+", "", t)
    date = _parse_date(s)
    if date:
        return date
    if not spaced_digits:
        num = _parse_number(s)
        if num:
            return num
    return Parsed("text")


def _format_number(value: float, decimals: int) -> str:
    return f"{value:.{decimals}f}"


def _data_rows(table: SheetTable) -> set[int]:
    return {r for r in range(table.rows) if table.role(r) == "data"}


def _column_info(table: SheetTable, parsed: list[Parsed]) -> list[dict]:
    data = _data_rows(table)
    headers = [""] * table.cols
    for cell in table.cells:
        if table.role(cell.r) == "header":
            for c in range(cell.c, min(table.cols, cell.c + cell.cs)):
                headers[c] += _compact(cell.source())
    columns = []
    for c in range(table.cols):
        mine = [(cell, p) for cell, p in zip(table.cells, parsed)
                if cell.c == c and cell.cs == 1 and cell.r in data and p.kind not in ("empty", "lost")]
        every = [p for cell, p in zip(table.cells, parsed)
                 if cell.c == c and cell.cs == 1 and table.role(cell.r) != "header"]
        info = {"index": c, "kind": "empty", "decimals": 0, "dateOrder": ""}
        if mine:
            n = len(mine)
            numbers = [p for _c, p in mine if p.kind in ("number", "percent")]
            # identifiers with a leading zero or too many digits count towards "these are figures",
            # but they turn the whole column into text
            codes = [p for _c, p in mine if p.leading_zero or p.long_digits]
            dates = [p for _c, p in mine if p.kind == "date"]
            if codes or _ID_HEADER.search(headers[c]):
                info["kind"] = "text"
            elif len(numbers) >= COLUMN_SHARE * n:
                percents = sum(1 for p in numbers if p.kind == "percent")
                info["kind"] = "percent" if percents * 2 >= len(numbers) else "number"
                info["decimals"] = max((p.decimals for p in numbers), default=0)
            elif len(dates) >= COLUMN_SHARE * n:
                info["kind"] = "date"
            else:
                info["kind"] = "text"
        xxy = [p.date for p in every if p.order == "xxy"]
        if xxy:
            day_first = any(d[1] > 12 for d in xxy)
            month_first = any(d[2] > 12 for d in xxy)
            info["dateOrder"] = ("dmy" if day_first and not month_first else
                                 "mdy" if month_first and not day_first else "ambiguous")
        elif any(p.order == "roc" for p in every):
            info["dateOrder"] = "roc"
        elif any(p.order == "ymd" for p in every):
            info["dateOrder"] = "ymd"
        columns.append(info)
    return columns


def normalize(table: SheetTable, roc_date: str = "keep") -> SheetTable:
    """Fills ``text``, ``value``, ``kind``, ``flags`` and the column types, in place."""
    parsed = [parse(cell.source()) for cell in table.cells]
    table.columns = _column_info(table, parsed)
    for cell, p in zip(table.cells, parsed):
        _apply(table, cell, p, roc_date)
    return table


def _apply(table: SheetTable, cell: SheetCell, p: Parsed, roc_date: str) -> None:
    source = cell.source().strip()
    role = table.role(cell.r)
    column = table.columns[cell.c] if cell.c < len(table.columns) else {"kind": "text", "dateOrder": ""}
    kept = [f for f in cell.flags if f in ("confirmed", "edited")]
    flags: list[str] = []
    cell.decimals = 0

    if p.kind == "empty":
        cell.kind, cell.text, cell.value = "empty", "", None
    elif p.kind == "lost":
        cell.kind, cell.text, cell.value = "lost", "########", None  # however many were read
        cell.flags = [*kept, "lost"]  # confirming cannot bring the figure back
        return
    elif role == "header" or column["kind"] == "text" and (p.leading_zero or p.long_digits
                                                            or _id_column(table, cell.c)):
        cell.kind, cell.text, cell.value = "text", source, source
    elif p.kind in ("number", "percent"):
        cell.kind, cell.value, cell.decimals = p.kind, p.value, p.decimals
        cell.text = (_format_number(p.value * 100, p.decimals) + "%" if p.kind == "percent"
                     else _format_number(p.value, p.decimals))
    elif p.kind == "date":
        y, a, b = p.date
        if p.order == "xxy":
            order = column.get("dateOrder") or "ambiguous"
            if a > 12:
                month, day = b, a
            elif b > 12:
                month, day = a, b
            else:
                month, day = (b, a) if order == "dmy" else (a, b)
                if order == "ambiguous":
                    flags.append("ambiguous")
        else:
            month, day = a, b
        if p.order == "roc" and roc_date != "ad":
            cell.kind, cell.text, cell.value = "text", source, source
        else:
            cell.kind = "date"
            cell.value = f"{y:04d}-{month:02d}-{day:02d}"
            cell.text = f"{y:04d}/{month:02d}/{day:02d}"
    else:
        cell.kind, cell.text, cell.value = "text", source, source

    if cell.kind != "empty" and cell.conf < LOW_CONF:
        flags.append("low")
    if p.bad_grouping:
        flags.append("low")
    # something in a column of figures (or dates) that does not read as one: likely a misreading
    wanted = {"number": ("number", "percent"), "percent": ("number", "percent"), "date": ("date",)}.get(column["kind"])
    if (wanted and cell.cs == 1 and p.kind not in ("empty", *wanted)
            and (role == "data" or role in ("total", "subtotal") and not total_role(source))):
        flags.append("low")
    if kept:  # looked at by a person
        flags = []
    cell.flags = kept + list(dict.fromkeys(flags))


def _id_column(table: SheetTable, c: int) -> bool:
    head = "".join(_compact(x.source()) for x in table.cells
                   if table.role(x.r) == "header" and x.c <= c < x.c + x.cs)
    if _ID_HEADER.search(head):
        return True
    return any(x.c == c and x.cs == 1 and table.role(x.r) != "header"
               and (q := parse(x.source())) and (q.leading_zero or q.long_digits) for x in table.cells)
