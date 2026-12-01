"""Whether a table can be drawn as a chart, and the Excel chart itself (SHEETTAILOR.md 功能 9).

The chart is a native one (DrawingML) that points at the cells of the sheet, so changing a
figure in Excel redraws it. Total and subtotal rows are never drawn.
"""

from __future__ import annotations

import re
from typing import Any
from xml.sax.saxutils import escape

from .model import SheetCell, SheetTable

TYPES = ("bar", "line", "pie")
MAX_BAR = 30
MAX_PIE = 7
_NAMES = {"bar": "長條圖", "line": "折線圖", "pie": "圓餅圖"}
_DOUBT = {"low", "ambiguous"}
_SERIAL_HEADER = re.compile(r"^(序號|序|編號|項次|項目編號|no\.?|id)$", re.IGNORECASE)

_C = "http://schemas.openxmlformats.org/drawingml/2006/chart"
_A = "http://schemas.openxmlformats.org/drawingml/2006/main"
_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_XDR = "http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing"
_DECL = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
# Office's own order of series colours, written out: a series with none is drawn empty by some programs
_COLOURS = ("4472C4", "ED7D31", "A5A5A5", "FFC000", "5B9BD5", "70AD47", "264478")


class ChartError(ValueError):
    """Why the chart cannot be made, in words for the user."""


# ---- what can be drawn --------------------------------------------------------------------
def data_rows(table: SheetTable) -> list[int]:
    filled = {c.r for c in table.cells if c.kind != "empty"}
    return [r for r in range(table.rows) if table.role(r) == "data" and r in filled]


def column_title(table: SheetTable, c: int) -> str:
    words = [x.text.strip() for x in sorted(table.cells, key=lambda x: x.r)
             if table.role(x.r) == "header" and x.c <= c < x.c + x.cs and x.text.strip()]
    return " ".join(words).replace("\n", " ") or f"第 {c + 1} 欄"


def _kind(table: SheetTable, c: int) -> str:
    return str(table.columns[c].get("kind", "")) if c < len(table.columns) else ""


def cells_of(table: SheetTable, c: int, rows: list[int]) -> list[SheetCell | None]:
    at = {x.r: x for x in table.cells if x.c == c}
    return [at.get(r) for r in rows]


def _lost(table: SheetTable, c: int, rows: list[int]) -> int:
    return sum(1 for x in cells_of(table, c, rows) if x is not None and x.kind == "lost")


def _structure(table: SheetTable) -> str:
    """The reason no choice of columns can help, or ""."""
    if not any(_kind(table, c) in ("number", "percent") for c in range(table.cols)):
        return "沒有可作圖的數字欄"
    rows = set(data_rows(table))
    if len(rows) < 2:
        return "資料列太少"
    if not any(_kind(table, c) in ("text", "date") for c in range(table.cols)):
        return "找不到分類或日期欄"
    header = sum(1 for r in range(table.rows) if table.role(r) == "header")
    merged = any((x.rs > 1 or x.cs > 1) and rows & set(range(x.r, x.r + x.rs)) for x in table.cells)
    if header > 1 or merged:
        return "表格結構太複雜，暫不支援"
    return ""


def _positive(cell: SheetCell | None) -> bool:
    return (cell is not None and cell.kind in ("number", "percent")
            and isinstance(cell.value, (int, float)) and cell.value > 0)


def _types(table: SheetTable, label: int, values: list[int], rows: list[int]) -> list[dict[str, Any]]:
    n = len(rows)
    why = {"bar": "", "line": "", "pie": ""}
    if n > MAX_BAR:
        why["bar"] = f"分類超過 {MAX_BAR} 個"
    elif n < 2:
        why["bar"] = "分類少於 2 個"
    if _kind(table, label) != "date" and n < 3:
        why["line"] = "標籤欄不是日期，且資料少於 3 列"
    if len(values) != 1:
        why["pie"] = "圓餅圖只能選 1 個數值欄"
    elif not 2 <= n <= MAX_PIE:
        why["pie"] = f"圓餅圖只能有 2～{MAX_PIE} 塊"
    elif not all(_positive(x) for x in cells_of(table, values[0], rows)):
        why["pie"] = "圓餅圖的數值必須全部大於 0"
    return [{"type": t, "name": _NAMES[t], "enabled": not why[t], "reason": why[t]} for t in TYPES]


def _default_type(table: SheetTable, label: int, types: list[dict[str, Any]]) -> str:
    open_ = [t["type"] for t in types if t["enabled"]]
    first = "line" if _kind(table, label) == "date" else "bar"
    return first if first in open_ else (open_[0] if open_ else "")


def options(table: SheetTable, label_col: int | None = None, value_cols: list[int] | None = None) -> dict[str, Any]:
    """What the shell needs to offer a chart. ``table`` has been normalised.

    ``fixable`` says that another choice of columns would help; a reason with ``fixable``
    false is about the table itself.
    """
    rows = data_rows(table)
    labels = [c for c in range(table.cols) if _kind(table, c) in ("text", "date")]
    figures = [c for c in range(table.cols) if _kind(table, c) in ("number", "percent")]
    out: dict[str, Any] = {
        "enabled": False, "reason": "", "fixable": False, "unconfirmed": 0, "types": [],
        "labels": [{"col": c, "name": column_title(table, c), "date": _kind(table, c) == "date",
                    "lost": _lost(table, c, rows)} for c in labels],
        "values": [{"col": c, "name": column_title(table, c), "percent": _kind(table, c) == "percent",
                    "lost": _lost(table, c, rows)} for c in figures],
        "defaults": {"type": "", "labelCol": -1, "valueCols": []},
    }
    out["reason"] = _structure(table)
    if out["reason"]:
        return out

    best_label = next((c for c in labels if not _lost(table, c, rows)), labels[0])
    plain = [c for c in figures if _kind(table, c) == "number"] or figures
    # running numbers and columns with missing figures are poor defaults when there is a choice
    named = [c for c in plain if not _SERIAL_HEADER.match(column_title(table, c).strip())] or plain
    best_values = [c for c in named if not _lost(table, c, rows)] or named

    label = best_label if label_col is None or int(label_col) not in labels else int(label_col)
    values = best_values if value_cols is None else [c for c in figures if c in {int(v) for v in value_cols}]
    out["types"] = _types(table, label, values, rows)
    out["defaults"] = {"type": _default_type(table, label, out["types"]), "labelCol": label, "valueCols": values}
    out["unconfirmed"] = sum(1 for c in [label, *values] for x in cells_of(table, c, rows)
                             if x is not None and _DOUBT & set(x.flags))
    out["fixable"] = True
    if not values:
        out["reason"] = "請至少選一個數值欄"
        return out
    for c in [label, *values]:
        n = _lost(table, c, rows)
        if n:
            out["reason"] = f"{column_title(table, c)}欄有 {n} 格原圖資料遺失"
            return out
    if not out["defaults"]["type"]:
        out["reason"] = out["types"][0]["reason"]
        return out
    out["enabled"] = True
    return out


def choose(table: SheetTable, request: dict[str, Any]) -> dict[str, Any]:
    """The chart asked for, checked against the table: {type, labelCol, valueCols, rows}."""
    value_cols = request.get("valueCols")
    found = options(table, request.get("labelCol"), None if value_cols is None else list(value_cols))
    if not found["enabled"]:
        raise ChartError(found["reason"])
    pick = found["defaults"]
    kind = str(request.get("type") or pick["type"])
    entry = next((t for t in found["types"] if t["type"] == kind), None)
    if entry is None:
        raise ChartError(f"不支援的圖表類型：{kind}")
    if not entry["enabled"]:
        raise ChartError(f"{entry['name']}：{entry['reason']}")
    return {"type": kind, "labelCol": pick["labelCol"], "valueCols": pick["valueCols"], "rows": data_rows(table)}


# ---- the chart parts ----------------------------------------------------------------------
def reference(sheet: str, column: str, rows: list[int]) -> str:
    """``'名稱'!$B$5:$B$7``, or a bracketed list when total rows break the run."""
    name = "'" + sheet.replace("'", "''") + "'"
    runs: list[list[int]] = []
    for r in rows:
        if runs and r == runs[-1][1] + 1:
            runs[-1][1] = r
        else:
            runs.append([r, r])
    parts = [f"{name}!${column}${a}" if a == b else f"{name}!${column}${a}:${column}${b}" for a, b in runs]
    return parts[0] if len(parts) == 1 else "(" + ",".join(parts) + ")"


def _cache(tag: str, values: list[str | None], code: str = "") -> str:
    points = "".join(f'<c:pt idx="{i}"><c:v>{escape(v)}</c:v></c:pt>' for i, v in enumerate(values) if v is not None)
    head = f"<c:formatCode>{escape(code)}</c:formatCode>" if code else ""
    return f'<c:{tag}>{head}<c:ptCount val="{len(values)}"/>{points}</c:{tag}>'


def _text(words: str, size: int, bold: bool) -> str:
    return (f'<c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="{size}" b="{int(bold)}"/></a:pPr>'
            f'<a:r><a:rPr lang="zh-TW" sz="{size}" b="{int(bold)}"/><a:t>{escape(words)}</a:t></a:r></a:p></c:rich></c:tx>')


def _fill(i: int) -> str:
    return f'<a:solidFill><a:srgbClr val="{_COLOURS[i % len(_COLOURS)]}"/></a:solidFill>'


def _look(kind: str, i: int, points: int) -> str:
    """What stands between a series' name and its categories."""
    if kind == "bar":
        return f'<c:spPr>{_fill(i)}</c:spPr><c:invertIfNegative val="0"/>'
    if kind == "line":
        return (f'<c:spPr><a:ln w="28575">{_fill(i)}</a:ln></c:spPr><c:marker><c:symbol val="circle"/>'
                f'<c:size val="6"/><c:spPr>{_fill(i)}<a:ln>{_fill(i)}</a:ln></c:spPr></c:marker>')
    return "".join(f'<c:dPt><c:idx val="{k}"/><c:bubble3D val="0"/><c:spPr>{_fill(k)}</c:spPr></c:dPt>'
                   for k in range(points))


def chart_xml(kind: str, title: str, series: list[dict[str, Any]], labels: dict[str, Any]) -> str:
    """``labels``: {ref, values, dates}; ``series``: [{name, name_ref, ref, values, code}]."""
    if labels["dates"]:
        category = (f'<c:cat><c:numRef><c:f>{escape(labels["ref"])}</c:f>'
                    f'{_cache("numCache", labels["values"], "yyyy/mm/dd")}</c:numRef></c:cat>')
    else:
        category = (f'<c:cat><c:strRef><c:f>{escape(labels["ref"])}</c:f>'
                    f'{_cache("strCache", labels["values"])}</c:strRef></c:cat>')
    built = []
    for i, s in enumerate(series):
        if s["name_ref"]:
            name = (f'<c:tx><c:strRef><c:f>{escape(s["name_ref"])}</c:f>'
                    f'{_cache("strCache", [s["name"]])}</c:strRef></c:tx>')
        else:
            name = f'<c:tx><c:v>{escape(s["name"])}</c:v></c:tx>'
        values = (f'<c:val><c:numRef><c:f>{escape(s["ref"])}</c:f>'
                  f'{_cache("numCache", s["values"], s["code"])}</c:numRef></c:val>')
        middle = _look(kind, i, len(s["values"]))
        after = '<c:smooth val="0"/>' if kind == "line" else ""
        built.append(f'<c:ser><c:idx val="{i}"/><c:order val="{i}"/>{name}{middle}{category}{values}{after}</c:ser>')
    body = "".join(built)
    axes = '<c:axId val="50010001"/><c:axId val="50010002"/>'
    if kind == "bar":
        plot = (f'<c:barChart><c:barDir val="col"/><c:grouping val="clustered"/><c:varyColors val="0"/>{body}'
                f'<c:gapWidth val="150"/>{axes}</c:barChart>')
    elif kind == "line":
        plot = (f'<c:lineChart><c:grouping val="standard"/><c:varyColors val="0"/>{body}'
                f'<c:marker val="1"/>{axes}</c:lineChart>')
    else:
        shares = ('<c:dLbls><c:showLegendKey val="0"/><c:showVal val="0"/><c:showCatName val="0"/>'
                  '<c:showSerName val="0"/><c:showPercent val="1"/><c:showBubbleSize val="0"/>'
                  '<c:showLeaderLines val="1"/></c:dLbls>')
        plot = f'<c:pieChart><c:varyColors val="1"/>{body}{shares}<c:firstSliceAng val="0"/></c:pieChart>'
    if kind != "pie":
        code = escape(series[0]["code"], {'"': "&quot;"})
        plot += ('<c:catAx><c:axId val="50010001"/><c:scaling><c:orientation val="minMax"/></c:scaling>'
                 '<c:delete val="0"/><c:axPos val="b"/><c:numFmt formatCode="General" sourceLinked="1"/>'
                 '<c:majorTickMark val="out"/><c:minorTickMark val="none"/><c:tickLblPos val="low"/>'
                 '<c:crossAx val="50010002"/><c:crosses val="autoZero"/><c:auto val="0"/><c:lblAlgn val="ctr"/>'
                 '<c:lblOffset val="100"/><c:noMultiLvlLbl val="0"/></c:catAx>'
                 '<c:valAx><c:axId val="50010002"/><c:scaling><c:orientation val="minMax"/></c:scaling>'
                 '<c:delete val="0"/><c:axPos val="l"/><c:majorGridlines/>'
                 f'<c:numFmt formatCode="{code}" sourceLinked="1"/>'
                 '<c:majorTickMark val="out"/><c:minorTickMark val="none"/><c:tickLblPos val="nextTo"/>'
                 '<c:crossAx val="50010001"/><c:crosses val="autoZero"/><c:crossBetween val="between"/></c:valAx>')
    return (f'{_DECL}<c:chartSpace xmlns:c="{_C}" xmlns:a="{_A}" xmlns:r="{_R}">'
            '<c:roundedCorners val="0"/><c:chart>'
            f'<c:title>{_text(title, 1400, True)}<c:overlay val="0"/></c:title>'
            f'<c:autoTitleDeleted val="0"/><c:plotArea><c:layout/>{plot}</c:plotArea>'
            f'<c:legend><c:legendPos val="{"r" if kind == "pie" else "b"}"/><c:overlay val="0"/></c:legend>'
            '<c:plotVisOnly val="1"/><c:dispBlanksAs val="gap"/></c:chart></c:chartSpace>')


def drawing_xml(row: int, columns: int, rows: int = 20) -> str:
    """A frame from the left edge of ``row`` (counted from 0), ``columns`` wide and ``rows`` tall."""
    def corner(tag: str, c: int, r: int) -> str:
        return f"<xdr:{tag}><xdr:col>{c}</xdr:col><xdr:colOff>0</xdr:colOff><xdr:row>{r}</xdr:row>" \
               f"<xdr:rowOff>0</xdr:rowOff></xdr:{tag}>"
    return (f'{_DECL}<xdr:wsDr xmlns:xdr="{_XDR}" xmlns:a="{_A}"><xdr:twoCellAnchor editAs="oneCell">'
            f'{corner("from", 0, row)}{corner("to", columns, row + rows)}'
            '<xdr:graphicFrame macro=""><xdr:nvGraphicFramePr><xdr:cNvPr id="2" name="圖表 1"/>'
            '<xdr:cNvGraphicFramePr/></xdr:nvGraphicFramePr>'
            '<xdr:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/></xdr:xfrm>'
            f'<a:graphic><a:graphicData uri="{_C}"><c:chart xmlns:c="{_C}" xmlns:r="{_R}" r:id="rId1"/>'
            '</a:graphicData></a:graphic></xdr:graphicFrame><xdr:clientData/></xdr:twoCellAnchor></xdr:wsDr>')
