"""Many pictures and PDFs into one workbook (SHEETTAILOR.md 功能 7).

Either one sheet for each table, or everything appended under the columns of the first table,
with what does not fit on a sheet of its own. A sheet of results lists every file and page:
what was found, what is doubtful, whether the totals add up, and what went wrong. One file
failing does not stop the others. With masking on (功能 8), everything written is masked, file
names included; what is reported back to the shell is not.
"""

from __future__ import annotations

import os
import re
from typing import Any

from ..imagetext import IMAGE_EXTS
from ..service import Cancelled, EngineError, Progress, Session
from . import api, maskcells, merge, normalize, verify, xlsxout
from .model import SheetCell, SheetTable

MODES = ("sheets", "append")
RESULTS, PENDING, COMBINED = "處理結果", "待處理", "總表"
_DOUBT = {"low", "ambiguous"}
_BAD_NAME = re.compile(r"[\\/?*\[\]:\x00-\x1f]")


def _natural(name: str) -> list:
    return [int(p) if p.isdigit() else p.lower() for p in re.split(r"(\d+)", name)]


def supported(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in (*IMAGE_EXTS, ".pdf")


def list_files(folder: str | None, paths: Any) -> list[str]:
    """The files of a batch: the top level of a folder, or the files that were picked."""
    if folder:
        if not os.path.isdir(folder):
            raise EngineError(f"找不到資料夾：{folder}")
        try:
            names = os.listdir(folder)
        except OSError as ex:
            raise EngineError(f"無法讀取資料夾：{folder}（{ex.strerror}）") from ex
        found = [os.path.join(folder, n) for n in sorted(names, key=_natural)
                 if not n.startswith(("~$", ".")) and supported(n)]
        return [p for p in found if os.path.isfile(p)]
    if not isinstance(paths, list):
        raise EngineError("沒有指定要處理的資料夾或檔案。")
    seen: dict[str, str] = {}
    for p in paths:
        seen.setdefault(os.path.normcase(os.path.abspath(str(p))), str(p))
    return list(seen.values())


def _items(files: list[str]) -> list[dict[str, Any]]:
    """One entry per picture file and per PDF page."""
    out = []
    for path in files:
        name = os.path.basename(path)
        entry = {"path": path, "name": name, "kind": "image", "page": None, "error": ""}
        if not os.path.isfile(path):
            out.append({**entry, "error": "找不到檔案。"})
        elif not supported(path):
            out.append({**entry, "error": "不支援的檔案類型。"})
        elif path.lower().endswith(".pdf"):
            try:
                count = api.pdf_info(path)["pageCount"]
            except Exception as ex:  # one unreadable file must not stop the batch
                out.append({**entry, "kind": "pdf", "error": _why(ex)})
                continue
            out += [{**entry, "kind": "pdf", "page": p} for p in range(1, count + 1)]
        else:
            out.append(entry)
    return out


def _why(ex: Exception) -> str:
    if isinstance(ex, MemoryError):
        return "記憶體不足，無法處理這個檔案。"
    if isinstance(ex, EngineError):
        return str(ex)
    return f"處理失敗：{ex}" if str(ex) else f"處理失敗（{type(ex).__name__}）。"


def _doubts(table: SheetTable) -> int:
    return sum(1 for c in table.cells if _DOUBT & set(c.flags))


def _scan(session: Session, item: dict, quality: str, roc_date: str, progress: Progress) -> list[tuple[int, SheetTable]]:
    """(page, table) for what one item holds."""
    source = {"kind": item["kind"], "path": item["path"]}
    if item["page"]:
        source["page"] = item["page"]
    found = api.table_scan(session, source, quality, roc_date, progress)
    tables = [SheetTable.from_json(t) for t in found["tables"]]
    # the pictures made on the way are not needed again
    for path in {t.image for t in tables} | {found.get("image") or ""}:
        if path and path != item["path"] and os.path.dirname(os.path.abspath(path)) == os.path.abspath(session.workdir):
            session._drop(path)
    return [(int(t.source.get("page") or item["page"] or 1), t) for t in tables]


def _label(item: dict, page: int, number: int, of: int) -> str:
    label = f"{item['name']} p{page}" if item["kind"] == "pdf" or page > 1 else item["name"]
    return f"{label}（表 {number}）" if of > 1 else label


class _Names:
    """Sheet names Excel accepts, never twice the same."""

    def __init__(self) -> None:
        self.used = {"history", RESULTS.lower(), PENDING.lower(), COMBINED.lower(), maskcells.LOG_NAME.lower()}

    def take(self, stem: str, tail: str) -> str:
        stem = _BAD_NAME.sub("", xlsxout._ILLEGAL.sub("", stem)).strip().strip("'") or "表格"
        n, extra = 1, ""
        while True:
            end = tail + extra
            name = stem[:31 - len(end)].rstrip() + end
            if name.lower() not in self.used:
                self.used.add(name.lower())
                return name
            n += 1
            extra = f"({n})"


# --------------------------------------------------------------------------- one combined table
def _data_under_heading(master: SheetTable, table: SheetTable) -> bool:
    """A "header" row holding figures where the combined table has figures is really data."""
    kinds = {int(c.get("index", i)): c.get("kind") for i, c in enumerate(master.columns)}
    return any(table.role(x.r) == "header" and kinds.get(x.c) in ("number", "percent", "date")
               and normalize.parse(x.source()).kind in ("number", "percent", "date", "lost") for x in table.cells)


def fit(master: SheetTable, table: SheetTable) -> tuple[list[int] | None, str]:
    """(column map, "") when ``table`` can go under the first one; (None, why not) otherwise."""
    if table.cols != master.cols:
        return None, f"欄數不同（{table.cols} 欄，總表 {master.cols} 欄）"
    same = list(range(master.cols))
    mine, theirs = merge.titles(table), merge.titles(master)
    if not any(mine) or not any(theirs):
        return same, ""  # no header to go by
    if merge.repeated_header(master, table, same):
        return (None, "欄位順序和總表不同") if merge._moved(theirs, mine) >= 2 else (same, "")
    if all(mine) and len(set(mine)) == len(mine) and sorted(mine) == sorted(theirs):
        return [theirs.index(n) for n in mine], ""  # the same names, in another order
    if _data_under_heading(master, table):
        return same, ""
    return None, "表頭和總表不同"


def _results(rows: list[dict[str, Any]], masking: maskcells.Mask | None = None) -> tuple[SheetTable, list]:
    """The sheet 處理結果, and what had to be masked in it."""
    heads = ["檔案", "頁", "找到表格數", "疑慮格數", "驗算結果", "寫入位置", "訊息"]
    cells = [SheetCell(0, c, raw=h, text=h, value=h, kind="text") for c, h in enumerate(heads)]
    records: list = []
    for r, row in enumerate(rows, start=1):
        values = [row["file"], row["page"], row["tables"], row["doubts"], row["verify"], "、".join(row["sheets"]),
                  row["message"]]
        for c, v in enumerate(values):
            if isinstance(v, int):
                cells.append(SheetCell(r, c, raw=str(v), text=str(v), value=v, kind="number"))
                continue
            text = "" if v is None else str(v)
            if masking:  # a file name or an error message may name a person
                text, found = maskcells.plain(text, masking)
                records += [(("cell", r, c), k) for k in found]
            cells.append(SheetCell(r, c, raw=text, text=text, value=text, kind="text" if text else "empty"))
    table = SheetTable(id="results", rows=len(rows) + 1, cols=len(heads), header_rows=1,
                       row_roles=["header"] + ["data"] * len(rows), cells=cells)
    return table, records


def _pending(pieces: list[tuple[str, str, SheetTable, list]]) -> tuple[SheetTable, list]:
    """Tables that did not fit, one under another, each with where it came from and why.
    A piece: (label, reason, table, what was masked in it); the records come back moved to
    where the cells are now."""
    cells: list[SheetCell] = []
    roles: list[str] = []
    records: list = []
    cols = 1 + max(t.cols for _l, _w, t, _m in pieces)
    for label, why, table, masked in pieces:
        if roles:
            roles.append("data")  # an empty row between two tables
        at = len(roles)
        note = f"{label}：{why}"
        cells.append(SheetCell(at, 0, 1, cols, raw=note, text=note, value=note, kind="text"))
        roles.append("data")
        records += [(("cell", at, 0), kind) for place, kind in masked if place == ("label",)]
        at += 1
        rows = [r for r in range(table.rows) if table.role(r) != "ignore"]
        to = {r: at + i for i, r in enumerate(rows)}
        for r in rows:
            head = table.role(r) == "header"
            text = "來源" if head else label
            cells.append(SheetCell(to[r], 0, raw=text, text=text, value=text, kind="text"))
            roles.append(table.role(r))
            if not head:
                records += [(("cell", to[r], 0), kind) for place, kind in masked if place == ("label",)]
        moved: dict[tuple[int, int], tuple[int, int]] = {}
        for cell in table.cells:
            inside = [r for r in range(cell.r, cell.r + cell.rs) if r in to]
            if inside:
                was = cell.r, cell.c
                cell.r, cell.rs, cell.c = to[inside[0]], len(inside), cell.c + 1
                moved[was] = cell.r, cell.c
                cells.append(cell)
        records += [(("cell", *moved[place[1], place[2]]), kind) for place, kind in masked
                    if place[0] == "cell" and (place[1], place[2]) in moved]
    out = SheetTable(id="pending", rows=len(roles), cols=cols, header_rows=0, row_roles=roles, cells=cells)
    merge.edit._tidy(out)
    return out, records


def run(session: Session, out: str, folder: str | None = None, paths: Any = None, mode: str = "sheets",
        roc_date: str = "keep", quality: str = "auto", progress: Progress | None = None,
        mask: Any = None) -> dict[str, Any]:
    if mode not in MODES:
        raise EngineError(f"不認得的批次模式：{mode}")
    if not out or not out.lower().endswith(".xlsx"):
        raise EngineError("批次處理的輸出必須是 .xlsx 檔案。")
    if not os.path.isdir(os.path.dirname(os.path.abspath(out))):
        raise EngineError("輸出的資料夾不存在。")
    roc_date, quality = api._roc(roc_date), "max" if quality == "max" else "auto"
    masking = api._mask(mask)
    files = list_files(folder, paths)
    if not files:
        raise EngineError("資料夾裡沒有可以處理的圖片或 PDF（只看最上層）。" if folder else "沒有可以處理的檔案。")

    def step(stage: str, f: float) -> None:
        if progress is not None and progress(stage, f) is False:
            raise Cancelled()

    step("列出檔案", 0.0)
    items = _items(files)
    if any(not i["error"] for i in items):
        api._engine(session)  # a missing OCR engine is one error, not one for every file

    rows: list[dict[str, Any]] = []
    tables: list[SheetTable] = []
    names: list[str] = []
    taken = _Names()
    master: SheetTable | None = None
    width = 0
    pending: list[tuple[str, str, SheetTable, list]] = []
    records: list[list] = []  # what was masked, one list for each sheet in ``tables``
    masked = 0
    combined = 0
    for i, item in enumerate(items):
        what = f"{item['name']} 第 {item['page']} 頁" if item["page"] else item["name"]
        title = f"{what}（{i + 1}/{len(items)}）"

        def part(_stage: str, f: float, i: int = i, title: str = title) -> bool:
            return progress is None or progress(title, (i + 0.97 * min(max(f, 0.0), 1.0)) / len(items)) is not False

        step(title, i / len(items))
        row = {"file": item["name"], "page": item["page"], "tables": 0, "doubts": 0, "verify": "", "sheets": [],
               "message": "", "error": item["error"]}
        found: list[tuple[int, SheetTable]] = []
        if not item["error"]:
            try:
                found = _scan(session, item, quality, roc_date, part)
            except Cancelled:
                raise
            except Exception as ex:
                row["error"] = _why(ex)
        if row["error"]:
            row["message"] = row["error"]
            rows.append(row)
            continue
        row["tables"] = len(found)
        if not found:
            row["message"] = "沒有找到表格，已跳過。"
            rows.append(row)
            continue
        verdicts, messages = [], []
        per_page: dict[int, int] = {}
        for page, _t in found:
            per_page[page] = per_page.get(page, 0) + 1
        seen: dict[int, int] = {}
        for page, table in found:
            seen[page] = seen.get(page, 0) + 1
            label = _label(item, page, seen[page], per_page[page])
            table.source = {**table.source, "label": label}
            row["doubts"] += _doubts(table)
            verdict = verify.verify(table)["summary"] or "沒有合計列"
            verdicts.append(verdict if len(found) == 1 else f"表 {len(verdicts) + 1}：{verdict}")
            if mode == "sheets":
                stem = os.path.splitext(item["name"])[0]
                if masking:
                    stem = maskcells.plain(stem, masking)[0]
                    table, found_here = maskcells.apply(table, masking)  # after the totals were checked
                    records.append(found_here)
                    masked += maskcells.places(table, found_here)
                name = taken.take(stem, f"_p{page}")
                tables.append(table)
                names.append(name)
                row["sheets"].append(name)
                continue
            if master is None:
                merge.tidy_rows(table)
                if not table.rows:
                    continue
                master, width, combined = merge.start(table), table.cols, 1
                row["sheets"].append(COMBINED)
                continue
            merge.tidy_rows(table)
            if not table.rows:
                continue
            mapping, why = fit(master, table)
            if mapping is None:
                found_here: list = []
                if masking:
                    table, found_here = maskcells.apply(table, masking)
                    # only the grid goes to that sheet, under a label that is masked as well
                    found_here = [x for x in found_here if x[0][0] == "cell"]
                    label, in_label = maskcells.plain(label, masking)
                    found_here += [(("label",), k) for k in in_label]
                pending.append((label, why, table, found_here))
                row["sheets"].append(PENDING)
                messages.append(f"{why}，放到「{PENDING}」工作表。")
                continue
            combined += 1
            messages += [n.split("：", 1)[-1] for n in merge.append(master, table, mapping, True, combined)]
            row["sheets"].append(COMBINED)
        row["verify"] = "；".join(verdicts)
        row["sheets"] = list(dict.fromkeys(row["sheets"]))
        row["message"] = " ".join(dict.fromkeys(messages))
        rows.append(row)

    step("寫入 Excel", 0.98)
    if master is not None:
        normalize.normalize(master, roc_date)
        if masking:  # masked as one table: only here is every column under its heading
            copy, found_here = maskcells.apply(master, masking)
            joined = merge.with_source_column(copy)
            found_here += maskcells.source_records(master, joined, masking)
            records.insert(0, found_here)
            masked += maskcells.places(joined, found_here)
        else:
            joined = merge.with_source_column(master)
        tables.insert(0, joined)
        names.insert(0, COMBINED)
    if pending:
        sheet, found_here = _pending(pending)
        tables.append(sheet)
        names.append(PENDING)
        if masking:
            records.append(found_here)
            masked += maskcells.places(sheet, found_here)
    sheet, found_here = _results(rows, masking)
    tables.append(sheet)
    names.append(RESULTS)
    if masking:
        records.append(found_here)
        masked += maskcells.places(sheet, found_here)
    try:
        xlsxout.write(tables, out, names=names, masked=records if masking and masking.log else None)
    except OSError as ex:
        raise EngineError(f"無法寫入檔案（可能正被其他程式開啟）：{os.path.basename(out)}（{ex.strerror}）") from ex
    step("done", 1.0)
    result = {"out": out, "summary": rows, "files": len(files),
              "tables": sum(r["tables"] for r in rows), "doubts": sum(r["doubts"] for r in rows),
              "errors": sum(1 for r in rows if r["error"]), "pending": len(pending)}
    if masking:
        result["masked"] = masked
    return result
