"""Changing the shape of a table by hand, for what the reader got wrong (SHEETTAILOR.md 5.4).

Rows and columns can be added and taken away, a row that swallowed two can be cut in two (and
the other way round), cells can be merged and unmerged, and a row can be given another role.
What was read (``raw``) is only ever moved or hidden, never made up; text put together from
several cells is kept as the user's own (``edit``).
"""

from __future__ import annotations

from ..imagetext import join_text
from .model import SheetCell, SheetTable

ROLES = ("header", "data", "total", "subtotal", "ignore")
MAX_SIDE = 500  # far beyond any picture; keeps a bad request from growing the table without end


class EditError(ValueError):
    """A change that cannot be made; the message is for the user."""


def _row(table: SheetTable, r: int, end: int = 0) -> int:
    if not 0 <= r < table.rows + end:
        raise EditError(f"沒有第 {r + 1} 列。")
    return r


def _column(table: SheetTable, c: int, end: int = 0) -> int:
    if not 0 <= c < table.cols + end:
        raise EditError(f"沒有第 {c + 1} 欄。")
    return c


def _at(table: SheetTable, r: int, c: int) -> SheetCell:
    _row(table, r), _column(table, c)
    for cell in table.cells:
        if cell.r <= r < cell.r + cell.rs and cell.c <= c < cell.c + cell.cs:
            return cell
    raise EditError("找不到這一格。")


def _tidy(table: SheetTable) -> None:
    """Every place of the grid belongs to a cell, and the cells are in reading order."""
    taken = {(r, c) for cell in table.cells
             for r in range(cell.r, cell.r + cell.rs) for c in range(cell.c, cell.c + cell.cs)}
    table.cells += [SheetCell(r, c) for r in range(table.rows) for c in range(table.cols) if (r, c) not in taken]
    table.cells.sort(key=lambda x: (x.r, x.c))
    head = 0
    while head < table.rows and table.role(head) == "header":
        head += 1
    table.header_rows = head


def _roles(table: SheetTable) -> list[str]:
    return [table.role(r) for r in range(table.rows)]


def _pages(table: SheetTable, r: int, take: int, put: list[int]) -> None:
    """Keeps "which picture each row came from" in step when rows come and go."""
    if table.pages:
        rows = [table.page_of(i) for i in range(table.rows)]
        rows[r:r + take] = put
        table.row_pages = rows


# --------------------------------------------------------------------------- rows and columns
def insert_row(table: SheetTable, r: int) -> None:
    """A blank row that becomes row ``r`` (``r == rows``: after the last)."""
    _row(table, r, end=1)
    if table.rows >= MAX_SIDE:
        raise EditError("表格的列數太多了。")
    roles = _roles(table)
    among_headings = r < table.rows and roles[r] == "header" and (r == 0 or roles[r - 1] == "header")
    for cell in table.cells:
        if cell.r >= r:
            cell.r += 1
        elif cell.r + cell.rs > r:  # the new row runs through a merged cell
            cell.rs += 1
    roles.insert(r, "header" if among_headings else "data")
    _pages(table, r, 0, [-1])
    table.rows, table.row_roles = table.rows + 1, roles


def insert_column(table: SheetTable, c: int) -> None:
    _column(table, c, end=1)
    if table.cols >= MAX_SIDE:
        raise EditError("表格的欄數太多了。")
    for cell in table.cells:
        if cell.c >= c:
            cell.c += 1
        elif cell.c + cell.cs > c:
            cell.cs += 1
    table.cols += 1


def delete_row(table: SheetTable, r: int) -> None:
    _row(table, r)
    if table.rows <= 1:
        raise EditError("表格只剩一列，不能再刪除。")
    drop_row(table, r)


def drop_row(table: SheetTable, r: int) -> None:
    """Takes row ``r`` out, whatever is left."""
    roles = _roles(table)
    kept = []
    for cell in table.cells:
        if cell.r > r:
            cell.r -= 1
        elif cell.r + cell.rs > r:
            if cell.rs == 1:
                continue
            cell.rs -= 1  # a merged cell keeps what it says
        kept.append(cell)
    del roles[r]
    _pages(table, r, 1, [])
    table.rows, table.row_roles, table.cells = table.rows - 1, roles, kept


def delete_column(table: SheetTable, c: int) -> None:
    _column(table, c)
    if table.cols <= 1:
        raise EditError("表格只剩一欄，不能再刪除。")
    kept = []
    for cell in table.cells:
        if cell.c > c:
            cell.c -= 1
        elif cell.c + cell.cs > c:
            if cell.cs == 1:
                continue
            cell.cs -= 1
        kept.append(cell)
    table.cols, table.cells = table.cols - 1, kept


def _written_lines(cell: SheetCell) -> tuple[list[str], bool]:
    """(the lines of a cell, whether they are the user's own rather than the reader's)."""
    if cell.edit is not None or "edited" in cell.flags:
        return cell.source().split("\n"), True
    return list(cell.lines), False


def _joined(lines: list[str]) -> str:
    text = ""
    for line in lines:
        text = join_text(text, line) if text else line
    return text


def split_row(table: SheetTable, r: int) -> None:
    """Row ``r`` becomes two: the first line of each cell stays, the other lines move down."""
    _row(table, r)
    if table.rows >= MAX_SIDE:
        raise EditError("表格的列數太多了。")
    roles = _roles(table)
    below = []
    for cell in table.cells:
        if cell.r > r:
            cell.r += 1
        elif cell.r + cell.rs > r:
            if cell.rs > 1:
                cell.rs += 1
                continue
            lines, own = _written_lines(cell)
            lower = SheetCell(r + 1, cell.c, 1, cell.cs, conf=cell.conf)
            x, y, w, h = (list(cell.box) + [0, 0, 0, 0])[:4]
            top = h / max(2, len(lines))
            cell.box, lower.box = [x, y, w, top], [x, y + top, w, h - top]
            if len(lines) >= 2:
                rest = lines[1:]
                if own:
                    cell.edit, lower.edit = lines[0], "\n".join(rest)
                    lower.flags = ["edited"]
                else:
                    cell.raw, cell.lines = lines[0], []
                    lower.raw, lower.lines = _joined(rest), rest if len(rest) > 1 else []
            below.append(lower)
    # headings swallowed the first row under them more often than another heading
    roles.insert(r + 1, "data" if roles[r] == "header" else roles[r])
    _pages(table, r + 1, 0, [table.page_of(r)])
    table.rows, table.row_roles = table.rows + 1, roles
    table.cells += below


def _together(parts: list[SheetCell], into: SheetCell) -> None:
    """Puts what several cells say into ``into`` (one of them): a line for each row they were on."""
    said = [p for p in sorted(parts, key=lambda p: (p.r, p.c)) if p.source().strip()]
    if not said or len(said) == 1 and said[0] is into:
        return
    if len(said) == 1:  # one thing was said: it moves over as it is
        only = said[0]
        into.raw, into.edit, into.text = only.raw, only.edit, only.text
        into.conf, into.flags, into.lines = only.conf, list(only.flags), list(only.lines)
        return
    rows: dict[int, list[str]] = {}
    for p in said:
        rows.setdefault(p.r, []).append(p.source().strip())
    into.edit = "\n".join(" ".join(words) for _r, words in sorted(rows.items()))
    into.conf, into.flags, into.lines = min(p.conf for p in said), ["edited"], []


def _around(cells: list[SheetCell]) -> list[float]:
    boxes = [c.box for c in cells if len(c.box) == 4 and c.box[2] > 0 and c.box[3] > 0]
    if not boxes:
        return [0, 0, 0, 0]
    x0, y0 = min(b[0] for b in boxes), min(b[1] for b in boxes)
    x1, y1 = max(b[0] + b[2] for b in boxes), max(b[1] + b[3] for b in boxes)
    return [x0, y0, x1 - x0, y1 - y0]


def merge_rows(table: SheetTable, r: int) -> None:
    """Row ``r`` and the row under it become one."""
    _row(table, r)
    if r + 1 >= table.rows:
        raise EditError("下面沒有列可以併了。")
    upper = {(c.c, c.cs): c for c in table.cells if c.r + c.rs == r + 1}
    lower = [c for c in table.cells if c.r == r + 1]
    if sorted(upper) != sorted((c.c, c.cs) for c in lower):
        raise EditError("這兩列的合併儲存格範圍不一樣，請先取消合併再併列。")
    gone = set()
    for b in lower:
        a = upper[b.c, b.cs]
        box = _around([a, b])
        _together([a, b], a)
        a.box, a.rs = box, a.rs + b.rs - 1
        gone.add(id(b))
    roles = _roles(table)
    kept = [c for c in table.cells if id(c) not in gone]
    for cell in kept:
        if cell.r > r + 1:
            cell.r -= 1
        elif cell.r <= r and cell.r + cell.rs > r + 1 and (cell.c, cell.cs) not in upper:
            cell.rs -= 1  # a merged cell that ran through both rows
    del roles[r + 1]
    _pages(table, r + 1, 1, [])
    table.rows, table.row_roles, table.cells = table.rows - 1, roles, kept


# --------------------------------------------------------------------------- merged cells
def merge(table: SheetTable, r: int, c: int, rs: int, cs: int) -> None:
    """One cell over the block ``rs`` × ``cs`` at (r, c), widened to take in whole cells."""
    if rs < 1 or cs < 1:
        raise EditError("合併範圍不正確。")
    _row(table, r), _column(table, c)
    _row(table, r + rs - 1), _column(table, c + cs - 1)
    r0, c0, r1, c1 = r, c, r + rs, c + cs
    while True:
        inside = [x for x in table.cells if x.r < r1 and x.r + x.rs > r0 and x.c < c1 and x.c + x.cs > c0]
        wider = (min([r0, *(x.r for x in inside)]), min([c0, *(x.c for x in inside)]),
                 max([r1, *(x.r + x.rs for x in inside)]), max([c1, *(x.c + x.cs for x in inside)]))
        if wider == (r0, c0, r1, c1):
            break
        r0, c0, r1, c1 = wider
    if len(inside) < 2:
        return
    first = min(inside, key=lambda x: (x.r, x.c))
    box = _around(inside)
    _together(inside, first)
    first.r, first.c, first.rs, first.cs, first.box = r0, c0, r1 - r0, c1 - c0, box
    gone = {id(x) for x in inside if x is not first}
    table.cells = [x for x in table.cells if id(x) not in gone]


def unmerge(table: SheetTable, r: int, c: int) -> None:
    cell = _at(table, r, c)
    if cell.rs == 1 and cell.cs == 1:
        raise EditError("這一格沒有合併。")
    x, y, w, h = (list(cell.box) + [0, 0, 0, 0])[:4]
    w1, h1 = w / cell.cs, h / cell.rs
    table.cells += [SheetCell(cell.r + i, cell.c + j, box=[x + j * w1, y + i * h1, w1, h1])
                    for i in range(cell.rs) for j in range(cell.cs) if i or j]
    cell.rs, cell.cs, cell.box = 1, 1, [x, y, w1, h1]


def set_role(table: SheetTable, r: int, role: str) -> None:
    _row(table, r)
    if role not in ROLES:
        raise EditError(f"不認得的列類型：{role}")
    roles = _roles(table)
    roles[r] = role
    table.row_roles = roles


# operation → (function, the numbers it takes)
OPERATIONS = {
    "insertRow": (insert_row, ("r",)),
    "deleteRow": (delete_row, ("r",)),
    "splitRow": (split_row, ("r",)),
    "mergeRows": (merge_rows, ("r",)),
    "insertColumn": (insert_column, ("c",)),
    "deleteColumn": (delete_column, ("c",)),
    "merge": (merge, ("r", "c", "rs", "cs")),
    "unmerge": (unmerge, ("r", "c")),
}


def apply(table: SheetTable, op: str, args: dict) -> SheetTable:
    """Makes one change in place. Raises ``KeyError`` for a missing argument."""
    if op == "setRole":
        set_role(table, int(args["r"]), str(args["role"]))
    elif op in OPERATIONS:
        function, names = OPERATIONS[op]
        function(table, *[int(args[name]) for name in names])
    else:
        raise EditError(f"不認得的修改動作：{op}")
    _tidy(table)
    return table
