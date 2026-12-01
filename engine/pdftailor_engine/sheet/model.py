"""The table the shell edits, and its JSON form (SHEETTAILOR.md 5.1)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class SheetCell:
    r: int
    c: int
    rs: int = 1
    cs: int = 1
    raw: str = ""  # what was read; never rewritten by normalising
    text: str = ""  # what is shown
    value: Any = None  # number, "yyyy-mm-dd" for a date, or text
    kind: str = "empty"  # text | number | percent | date | empty | lost
    conf: float = 100.0  # 0..100
    flags: list[str] = field(default_factory=list)  # low ambiguous lost confirmed edited
    box: list[float] = field(default_factory=lambda: [0, 0, 0, 0])  # x y w h on the picture
    edit: str | None = None  # what the user typed; it replaces ``raw`` as the source
    decimals: int = 0
    lines: list[str] = field(default_factory=list)  # what was read, line by line, when more than one

    def source(self) -> str:
        if self.edit is not None:
            return self.edit
        return self.text if "edited" in self.flags else self.raw

    def to_json(self) -> dict[str, Any]:
        d = {"r": self.r, "c": self.c, "rs": self.rs, "cs": self.cs, "raw": self.raw, "text": self.text,
             "value": self.value, "kind": self.kind, "conf": round(float(self.conf), 1),
             "flags": list(self.flags), "box": [round(float(v), 1) for v in self.box],
             "decimals": self.decimals}
        if self.edit is not None:
            d["edit"] = self.edit
        if len(self.lines) > 1:
            d["lines"] = list(self.lines)
        return d

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "SheetCell":
        return cls(
            r=int(d["r"]), c=int(d["c"]), rs=max(1, int(d.get("rs", 1))), cs=max(1, int(d.get("cs", 1))),
            raw=str(d.get("raw") or ""), text=str(d.get("text") or ""), value=d.get("value"),
            kind=str(d.get("kind", "empty")), conf=float(d.get("conf", 100.0)),
            flags=[str(f) for f in d.get("flags") or []], box=list(d.get("box") or [0, 0, 0, 0]),
            # a line break is "\n" whatever the text box that took it down writes
            edit=None if d.get("edit") is None else str(d["edit"]).replace("\r\n", "\n").replace("\r", "\n"),
            decimals=int(d.get("decimals", 0)), lines=[str(x) for x in d.get("lines") or []],
        )


@dataclass
class SheetTable:
    id: str = "t1"
    source: dict[str, Any] = field(default_factory=dict)
    image: str = ""
    scale: float = 1.0  # picture pixels per source unit (1 for pictures, px per pt for PDF)
    bounds: list[float] = field(default_factory=lambda: [0, 0, 0, 0])
    ruled: bool = True
    title: str = ""
    meta: list[dict[str, str]] = field(default_factory=list)
    rows: int = 0
    cols: int = 0
    header_rows: int = 0
    row_roles: list[str] = field(default_factory=list)  # header | data | total | subtotal | ignore
    columns: list[dict[str, Any]] = field(default_factory=list)
    cells: list[SheetCell] = field(default_factory=list)
    # a table put together from several pictures or pages: where each row came from
    pages: list[dict[str, Any]] = field(default_factory=list)  # label image bounds scale
    row_pages: list[int] = field(default_factory=list)  # one per row, into ``pages``; -1: typed in

    def role(self, r: int) -> str:
        return self.row_roles[r] if 0 <= r < len(self.row_roles) else "data"

    def page_of(self, r: int) -> int:
        i = self.row_pages[r] if 0 <= r < len(self.row_pages) else -1
        return i if 0 <= i < len(self.pages) else -1

    def to_json(self) -> dict[str, Any]:
        d = {"id": self.id, "source": self.source, "image": self.image, "scale": round(self.scale, 5),
                "bounds": [round(float(v), 1) for v in self.bounds], "ruled": self.ruled, "title": self.title,
                "meta": self.meta, "rows": self.rows, "cols": self.cols, "headerRows": self.header_rows,
                "rowRoles": self.row_roles, "columns": self.columns,
                "cells": [c.to_json() for c in self.cells]}
        if self.pages:
            d["pages"] = self.pages
            d["rowPages"] = [self.page_of(r) for r in range(self.rows)]
        return d

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "SheetTable":
        cells = [SheetCell.from_json(c) for c in d.get("cells") or []]
        rows = int(d.get("rows") or max((c.r + c.rs for c in cells), default=0))
        cols = int(d.get("cols") or max((c.c + c.cs for c in cells), default=0))
        roles = [str(x) for x in d.get("rowRoles") or []]
        head = int(d.get("headerRows", 0))
        if len(roles) != rows:
            roles = (roles + ["header" if i < head else "data" for i in range(len(roles), rows)])[:rows]
        pages = [dict(p) for p in d.get("pages") or []]
        row_pages = [int(i) for i in d.get("rowPages") or []] if pages else []
        if pages:
            row_pages = (row_pages + [-1] * rows)[:rows]
        return cls(
            id=str(d.get("id", "t1")), source=dict(d.get("source") or {}), image=str(d.get("image") or ""),
            scale=float(d.get("scale", 1.0)), bounds=list(d.get("bounds") or [0, 0, 0, 0]),
            ruled=bool(d.get("ruled", True)), title=str(d.get("title") or ""), meta=list(d.get("meta") or []),
            rows=rows, cols=cols, header_rows=head, row_roles=roles,
            columns=list(d.get("columns") or []), cells=cells, pages=pages, row_pages=row_pages,
        )
