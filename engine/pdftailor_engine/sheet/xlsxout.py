"""Tables as an .xlsx file, written by hand with ``zipfile`` (SHEETTAILOR.md 功能 4).

One sheet per table: the title and the notes above it, an empty row, then the grid with its
merged cells. Numbers, percentages and dates keep their type; everything else is written as
text, so an account number or a figure that looks like a formula stays what it was.
"""

from __future__ import annotations

import datetime as dt
import io
import math
import os
import re
import tempfile
import unicodedata
import zipfile
from xml.sax.saxutils import escape

from .. import pii
from . import chart as charts
from .maskcells import LOG_NAME, Record
from .model import SheetCell, SheetTable
from .textout import layout

_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_PKG = "http://schemas.openxmlformats.org/package/2006"
_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml"
_DECL = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
_FONT = "微軟正黑體"
_DATE_FORMAT = r"yyyy\/mm\/dd"
_MAX_TEXT = 32767  # what one Excel cell holds
_MAX_PLACES = 15
_LINE_POINTS = 16.5  # one line of 11 pt text
_DRAWING = "application/vnd.openxmlformats-officedocument.drawing+xml"
_CHART = "application/vnd.openxmlformats-officedocument.drawingml.chart+xml"
_CHART_WIDTH = 90  # characters
_ILLEGAL = re.compile(r"[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")
_BUILTIN = {"General": 0, "#,##0": 3, "#,##0.00": 4, "0%": 9, "0.00%": 10, "@": 49}

_PLAIN, _BOLD, _TITLE = 0, 1, 2  # fonts
_NO_FILL, _HEAD_FILL = 0, 2  # fills (1 is the gray125 Excel insists on)


def _clean(text: str) -> str:
    text = _ILLEGAL.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))[:_MAX_TEXT]
    # Excel reads _x000D_ in a string as that character: such an underscore is itself escaped
    return re.sub(r"_(?=x[0-9A-Fa-f]{4}_)", "_x005F_", text)


def _attr(text: str) -> str:
    return escape(text, {'"': "&quot;"})


def column_name(c: int) -> str:
    name = ""
    c += 1
    while c:
        c, rest = divmod(c - 1, 26)
        name = chr(ord("A") + rest) + name
    return name


def _ref(r: int, c: int) -> str:
    return f"{column_name(c)}{r + 1}"


class _Styles:
    """The cell formats used, numbered in the order they are first asked for."""

    def __init__(self) -> None:
        self.formats: dict[str, int] = {}  # custom number formats
        self.xfs: list[tuple] = [(0, _PLAIN, _NO_FILL, 0, "", "", False)]

    def _format(self, code: str) -> int:
        if code in _BUILTIN:
            return _BUILTIN[code]
        return self.formats.setdefault(code, 164 + len(self.formats))

    def of(self, code: str = "General", font: int = _PLAIN, fill: int = _NO_FILL, border: int = 0,
           across: str = "", down: str = "", wrap: bool = False) -> int:
        key = (self._format(code), font, fill, border, across, down, wrap)
        if key not in self.xfs:
            self.xfs.append(key)
        return self.xfs.index(key)

    def xml(self) -> str:
        formats = "".join(f'<numFmt numFmtId="{i}" formatCode="{_attr(code)}"/>' for code, i in self.formats.items())
        fonts = "".join(f'<font>{b}<sz val="{size}"/><name val="{_FONT}"/><family val="2"/></font>'
                        for b, size in (("", 11), ("<b/>", 11), ("<b/>", 14)))
        fills = ('<fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill>'
                 '<fill><patternFill patternType="solid"><fgColor rgb="FFD9EAD3"/><bgColor indexed="64"/></patternFill></fill>')
        side = "".join(f'<{s} style="thin"><color rgb="FFBFBFBF"/></{s}>' for s in ("left", "right", "top", "bottom"))
        borders = f"<border><left/><right/><top/><bottom/><diagonal/></border><border>{side}<diagonal/></border>"
        xfs = []
        for number, font, fill, border, across, down, wrap in self.xfs:
            attrs = f'numFmtId="{number}" fontId="{font}" fillId="{fill}" borderId="{border}" xfId="0"'
            for name, on in (("applyNumberFormat", number), ("applyFont", font), ("applyFill", fill),
                             ("applyBorder", border)):
                if on:
                    attrs += f' {name}="1"'
            align = "".join(f' {k}="{v}"' for k, v in (("horizontal", across), ("vertical", down),
                                                     ("wrapText", "1" if wrap else "")) if v)
            xfs.append(f'<xf {attrs} applyAlignment="1"><alignment{align}/></xf>' if align else f"<xf {attrs}/>")
        return (f'{_DECL}<styleSheet xmlns="{_MAIN}">'
                + (f'<numFmts count="{len(self.formats)}">{formats}</numFmts>' if self.formats else "")
                + f'<fonts count="3">{fonts}</fonts><fills count="3">{fills}</fills><borders count="2">{borders}</borders>'
                + '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
                + f'<cellXfs count="{len(xfs)}">{"".join(xfs)}</cellXfs>'
                + '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')


def _number_code(cell: SheetCell) -> str:
    places = "0" * max(0, min(cell.decimals, _MAX_PLACES))
    tail = "." + places if places else ""
    return f"0{tail}%" if cell.kind == "percent" else f"#,##0{tail}"


def _serial(value: object) -> int | None:
    """Excel's day number for ``yyyy-mm-dd``; None for what Excel cannot hold as a date."""
    try:
        day = dt.date.fromisoformat(str(value))
    except ValueError:
        return None
    # Excel counts a 29 February 1900 that never was: earlier days stay text
    return (day - dt.date(1899, 12, 30)).days if day >= dt.date(1900, 3, 1) else None


def _typed(cell: SheetCell) -> tuple[str, str] | None:
    """(number format, value) for a cell Excel holds as a number; None for text."""
    if cell.kind in ("number", "percent"):
        v = cell.value
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            return None
        return _number_code(cell), repr(v)
    if cell.kind == "date":
        day = _serial(cell.value)
        return None if day is None else (_DATE_FORMAT, str(day))
    return None


def _string(ref: str, text: str, style: int) -> str:
    return f'<c r="{ref}" s="{style}" t="inlineStr"><is><t xml:space="preserve">{escape(_clean(text))}</t></is></c>'


def _width(text: str) -> int:
    """How wide a line is in half-width characters."""
    return max((sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in line)
                for line in text.split("\n")), default=0)


def _sheet(table: SheetTable, styles: _Styles, drawing: bool = False) -> tuple[str, dict]:
    """The worksheet, and where things ended up on it (for a chart that points at them)."""
    rows: dict[int, list[str]] = {}
    heights: dict[int, float] = {}
    merges: list[str] = []
    cols = max(1, table.cols)
    widths = [8] * cols
    spread: list[tuple[int, int, int, int, str]] = []  # sheet row, column, rows, columns, text
    title = table.title.strip()
    top = 0
    if title:
        rows[top] = [_string(_ref(top, 0), title, styles.of(font=_TITLE, down="center"))]
        heights[top] = 21.0
        top += 1
    noted: dict[int, int] = {}  # which note -> sheet row
    for i, item in enumerate(table.meta):
        key, value = str(item.get("key") or "").strip(), str(item.get("value") or "").strip()
        if key or value:
            rows[top] = [_string(_ref(top, 0), f"{key}：{value}" if key else value, styles.of("@"))]
            noted[i] = top
            top += 1
    if top:
        top += 1  # an empty row keeps the table apart, so filtering and sorting find its edges

    shown = layout(table)
    at = {r: i for i, (r, _cells) in enumerate(shown)}  # source row -> row of the table as written
    placed: dict[tuple[int, int], str] = {}
    taken: set[tuple[int, int]] = set()
    for i, (source, cells) in enumerate(shown):
        header = table.role(source) == "header"
        for c, cell in enumerate(cells[:cols]):
            if cell is None or (i, c) in taken:
                continue
            tall = sum(1 for k in range(cell.r, cell.r + cell.rs) if k in at)
            wide = max(1, min(cell.cs, cols - c))
            area = [(i + a, c + b) for a in range(max(1, tall)) for b in range(wide)]
            if any(p in taken for p in area):  # two cells over one place would make Excel "repair" the file
                area, tall, wide = [(i, c)], 1, 1
            taken.update(area)
            merged = len(area) > 1
            if merged:
                merges.append(f"{_ref(top + i, c)}:{_ref(top + i + tall - 1, c + wide - 1)}")
            text = cell.text
            lines = text.count("\n") + 1
            # a merged cell cannot spill over its neighbours, so a long text has to wrap inside it
            wrap = lines > 1 or (wide > 1 and bool(text))
            look = {"border": 1, "wrap": wrap, "down": "center" if merged or wrap else ""}
            if header:
                look.update(font=_BOLD, fill=_HEAD_FILL, across="center", down="center")
            typed = None if header else _typed(cell)
            if typed:
                style = styles.of(typed[0], **look)
                placed[i, c] = f'<c r="{_ref(top + i, c)}" s="{style}"><v>{typed[1]}</v></c>'
            elif text:
                style = styles.of("@", **look)
                placed[i, c] = _string(_ref(top + i, c), text, style)
            else:
                style = styles.of(**look)
                placed[i, c] = f'<c r="{_ref(top + i, c)}" s="{style}"/>'
            for a, b in area[1:]:  # the places under a merged cell carry its frame
                placed[a, b] = f'<c r="{_ref(top + a, b)}" s="{style}"/>'
            if wide == 1:
                room = _width(text) + (4 if header else 2)
                widths[c] = max(widths[c], min(50, max(room, 12 if typed and cell.kind == "date" else 0)))
            if wrap:
                spread.append((top + i, c, max(1, tall), wide, text))
    for r, c, tall, wide, text in spread:  # row heights, now that the column widths are known
        room = max(1, sum(widths[c:c + wide]) - 1)
        lines = sum(max(1, math.ceil(_width(line) / room)) for line in text.split("\n"))
        if lines > 1:
            need = min(409.0, _LINE_POINTS * lines / tall)
            for a in range(tall):
                heights[r + a] = max(heights.get(r + a, _LINE_POINTS), need)
    # the title is centred over the table when it fits; a longer one is left to spill to the right
    if title and cols > 1 and _width(title) * 1.3 <= sum(widths):
        merges.insert(0, f"A1:{_ref(0, cols - 1)}")
    for i in range(len(shown)):
        rows[top + i] = [placed.get((i, c)) or f'<c r="{_ref(top + i, c)}" s="{styles.of(border=1)}"/>'
                         for c in range(cols)]

    last = max([top + len(shown) - 1, *rows, 0])
    data = []
    for r in sorted(set(rows) | set(heights)):
        tall_attr = f' ht="{heights[r]:g}" customHeight="1"' if r in heights else ""
        data.append(f'<row r="{r + 1}"{tall_attr}>{"".join(rows.get(r, []))}</row>')
    xml = [f'{_DECL}<worksheet xmlns="{_MAIN}" xmlns:r="{_REL}">',
           f'<dimension ref="A1:{_ref(last, cols - 1)}"/>',
           '<sheetViews><sheetView workbookViewId="0"/></sheetViews><sheetFormatPr defaultRowHeight="16.5"/><cols>',
           "".join(f'<col min="{c + 1}" max="{c + 1}" width="{w}" customWidth="1"/>' for c, w in enumerate(widths)),
           f'</cols><sheetData>{"".join(data)}</sheetData>']
    if merges:
        xml.append(f'<mergeCells count="{len(merges)}">'
                   + "".join(f'<mergeCell ref="{m}"/>' for m in merges) + "</mergeCells>")
    xml.append('<pageMargins left="0.5" right="0.5" top="0.75" bottom="0.75" header="0.3" footer="0.3"/>')
    if shown:  # identifiers kept as text on purpose: no green corner on each of them
        xml.append(f'<ignoredErrors><ignoredError sqref="A{top + 1}:{_ref(top + len(shown) - 1, cols - 1)}" '
                   'numberStoredAsText="1"/></ignoredErrors>')
    if drawing:
        xml.append('<drawing r:id="rId1"/>')
    xml.append("</worksheet>")
    return "".join(xml), {"top": top, "at": at, "widths": widths, "last": last, "meta": noted}


def _chart_parts(table: SheetTable, sheet: str, where: dict, pick: dict) -> tuple[str, str]:
    """(chart XML, drawing XML) for a chart chosen with ``chart.choose``."""
    rows = pick["rows"]

    def number(r: int) -> int:  # the sheet row, counted from 1, of a table row
        return where["top"] + where["at"][r] + 1

    def ref(c: int) -> str:
        return charts.reference(sheet, column_name(c), [number(r) for r in rows])

    label = pick["labelCol"]
    cells = charts.cells_of(table, label, rows)
    days = [None if x is None or x.kind != "date" else _serial(x.value) for x in cells]
    dates = all(d is not None for d in days)
    words = [str(d) for d in days] if dates else [None if x is None or not x.text else _clean(x.text) for x in cells]
    labels = {"ref": ref(label), "values": words, "dates": dates}
    series = []
    for c in pick["valueCols"]:
        typed = [None if x is None else _typed(x) for x in charts.cells_of(table, c, rows)]
        head = next((x for x in table.cells if table.role(x.r) == "header" and x.r in where["at"]
                     and x.c <= c < x.c + x.cs and x.text.strip()), None)
        name = charts.column_title(table, c)
        series.append({
            "name": _clean(name),
            "name_ref": "" if head is None else charts.reference(sheet, column_name(head.c), [number(head.r)]),
            "ref": ref(c), "values": [None if t is None else t[1] for t in typed],
            # the finest format of the column, so the axis does not round the figures away
            "code": max((t[0] for t in typed if t), key=len, default="General"),
        })
    title = "、".join(s["name"] for s in series) + f"（依{_clean(charts.column_title(table, label))}）"
    if len(title) > 60:
        title = title[:59] + "…"
    wide, columns = 0.0, 0
    while wide < _CHART_WIDTH and columns < 40:
        wide += where["widths"][columns] if columns < len(where["widths"]) else 9
        columns += 1
    return (charts.chart_xml(pick["type"], title, series, labels),
            charts.drawing_xml(where["last"] + 2, columns))


def sheet_names(tables: list[SheetTable]) -> list[str]:
    """A name Excel accepts for each table: its title when it has one, else 表格1, 表格2…"""
    used: set[str] = {"history"}  # reserved by Excel
    names = []
    for i, table in enumerate(tables, start=1):
        base = re.sub(r"[\\/?*\[\]:\x00-\x1f]", "", _ILLEGAL.sub("", table.title)).strip().strip("'")[:31].strip()
        base = base or f"表格{i}"
        name, n = base, 2
        while name.lower() in used:
            tail = f"({n})"
            name, n = base[:31 - len(tail)] + tail, n + 1
        used.add(name.lower())
        names.append(name)
    return names


def _address(table: SheetTable, where: dict, place: tuple) -> str:
    """Where a place of a table (see ``maskcells``) is on its sheet; "" when it is not written."""
    if place[0] == "title":
        return "A1"
    if place[0] == "meta":
        row = where["meta"].get(place[1])
        return "" if row is None else _ref(row, 0)
    r, c = place[1], place[2]
    tall = next((x.rs for x in table.cells if x.r == r and x.c == c), 1)
    first = next((k for k in range(r, r + tall) if k in where["at"]), None)
    return "" if first is None else _ref(where["top"] + where["at"][first], c)


def _mask_log(tables: list[SheetTable], wheres: list[dict], names: list[str],
              masked: list[list[Record]]) -> SheetTable:
    """The sheet 遮碼紀錄: which kind of personal data was masked where, never what it was."""
    rows = [("工作表", "儲存格", "類型")]
    rank = {"title": 0, "meta": 1, "cell": 2}
    for table, where, name, records in zip(tables, wheres, names, masked):
        found: dict[tuple, list[str]] = {}
        for place, kind in records:
            kinds = found.setdefault(place, [])
            if pii.TYPES.get(kind, kind) not in kinds:
                kinds.append(pii.TYPES.get(kind, kind))
        for place in sorted(found, key=lambda x: (rank[x[0]], x[1:])):
            if ref := _address(table, where, place):
                rows.append((name, ref, "、".join(found[place])))
    if len(rows) == 1:
        rows.append(("沒有找到需要遮碼的內容", "", ""))
    cells = [SheetCell(r, c, raw=v, text=v, value=v, kind="text" if v else "empty")
             for r, row in enumerate(rows) for c, v in enumerate(row)]
    return SheetTable(id="masklog", rows=len(rows), cols=3, header_rows=1,
                      row_roles=["header"] + ["data"] * (len(rows) - 1), cells=cells)


def package(tables: list[SheetTable], chart: dict | None = None, names: list[str] | None = None,
            masked: list[list[Record]] | None = None) -> bytes:
    """The bytes of the workbook. ``chart``: what ``chart.choose`` returned, plus "table" (its index).
    ``names``: the sheet names (already acceptable to Excel and all different), else made from the titles.
    ``masked``: for each table, what was masked in it; adds the sheet 遮碼紀錄."""
    styles = _Styles()
    drawn = None if chart is None else int(chart.get("table", 0))
    built = [_sheet(t, styles, i == drawn) for i, t in enumerate(tables)]
    names = list(names or sheet_names(tables))
    if masked is not None:
        log = _mask_log(tables, [where for _xml, where in built], names, masked)
        name, n = LOG_NAME, 2
        while name.lower() in {x.lower() for x in names}:
            name, n = f"{LOG_NAME}({n})", n + 1
        names.append(name)
        built.append(_sheet(log, styles))
    sheets = [xml for xml, _where in built]
    numbers = range(1, len(sheets) + 1)
    parts = {
        "[Content_Types].xml":
            f'{_DECL}<Types xmlns="{_PKG}/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            f'<Override PartName="/xl/workbook.xml" ContentType="{_TYPE}.sheet.main+xml"/>'
            + "".join(f'<Override PartName="/xl/worksheets/sheet{n}.xml" ContentType="{_TYPE}.worksheet+xml"/>'
                      for n in numbers)
            + f'<Override PartName="/xl/styles.xml" ContentType="{_TYPE}.styles+xml"/></Types>',
        "_rels/.rels":
            f'{_DECL}<Relationships xmlns="{_PKG}/relationships">'
            f'<Relationship Id="rId1" Type="{_REL}/officeDocument" Target="xl/workbook.xml"/></Relationships>',
        "xl/workbook.xml":
            f'{_DECL}<workbook xmlns="{_MAIN}" xmlns:r="{_REL}"><bookViews><workbookView/></bookViews><sheets>'
            + "".join(f'<sheet name="{_attr(name)}" sheetId="{n}" r:id="rId{n}"/>' for n, name in zip(numbers, names))
            + "</sheets></workbook>",
        "xl/_rels/workbook.xml.rels":
            f'{_DECL}<Relationships xmlns="{_PKG}/relationships">'
            + "".join(f'<Relationship Id="rId{n}" Type="{_REL}/worksheet" Target="worksheets/sheet{n}.xml"/>'
                      for n in numbers)
            + f'<Relationship Id="rId{len(sheets) + 1}" Type="{_REL}/styles" Target="styles.xml"/></Relationships>',
        "xl/styles.xml": styles.xml(),
        **{f"xl/worksheets/sheet{n}.xml": xml for n, xml in zip(numbers, sheets)},
    }
    if drawn is not None:
        graph, frame = _chart_parts(tables[drawn], names[drawn], built[drawn][1], chart)
        parts["[Content_Types].xml"] = parts["[Content_Types].xml"].replace(
            "</Types>", f'<Override PartName="/xl/drawings/drawing1.xml" ContentType="{_DRAWING}"/>'
                        f'<Override PartName="/xl/charts/chart1.xml" ContentType="{_CHART}"/></Types>')
        link = (f'{_DECL}<Relationships xmlns="{_PKG}/relationships"><Relationship Id="rId1" '
                f'Type="{_REL}/{{kind}}" Target="{{target}}"/></Relationships>')
        parts[f"xl/worksheets/_rels/sheet{drawn + 1}.xml.rels"] = link.format(kind="drawing",
                                                                           target="../drawings/drawing1.xml")
        parts["xl/drawings/drawing1.xml"] = frame
        parts["xl/drawings/_rels/drawing1.xml.rels"] = link.format(kind="chart", target="../charts/chart1.xml")
        parts["xl/charts/chart1.xml"] = graph
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in parts.items():
            z.writestr(name, text.encode("utf-8"))
    return out.getvalue()


def write(tables: list[SheetTable], out: str, chart: dict | None = None,
          names: list[str] | None = None, masked: list[list[Record]] | None = None) -> None:
    """Writes the workbook; a file already there is replaced only once the new one is complete."""
    data = package(tables, chart, names, masked)
    handle, temp = tempfile.mkstemp(suffix=".tmp", prefix="~sheet", dir=os.path.dirname(os.path.abspath(out)))
    try:
        with os.fdopen(handle, "wb") as f:
            f.write(data)
        os.replace(temp, out)
    finally:
        if os.path.exists(temp):
            os.remove(temp)
