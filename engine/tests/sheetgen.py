"""Fake table screenshots with known content, drawn with Pillow (SHEETTAILOR.md 6.1).

``draw`` returns the picture and where every piece of writing is, so the grid search can
be tested without an OCR engine and the reading can be measured against the truth.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field

import numpy as np
from PIL import Image, ImageDraw, ImageFont

FONT = "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"
HAVE_FONT = os.path.exists(FONT)
TC = 3  # "Noto Sans CJK TC" inside the .ttc

GREEN = (33, 115, 70)
PALE = (212, 212, 212)  # Excel's gridlines


@dataclass
class Spec:
    rows: list[list[str]]
    widths: list[int]
    style: str = "ruled"  # ruled | excel | borderless | hlines | zebra
    row_h: int = 36
    size: int = 18
    header: int = 1  # rows filled green with white writing
    total_fill: bool = False  # the last row likewise
    merges: list[tuple[int, int, int, int]] = field(default_factory=list)  # r, c, rowspan, colspan
    margin: int = 30
    above: list[tuple[str, int]] = field(default_factory=list)  # (text, size) printed over the table


@dataclass
class Drawn:
    rgb: np.ndarray
    boxes: list[tuple[float, float, float, float]]  # as a text detector would give them
    xs: list[int]
    ys: list[int]


def draw(spec: Spec) -> Drawn:
    n_rows, n_cols = len(spec.rows), len(spec.widths)
    top = spec.margin + sum(int(s * 1.9) for _t, s in spec.above)
    xs = [spec.margin]
    for w in spec.widths:
        xs.append(xs[-1] + w)
    ys = [top + i * spec.row_h for i in range(n_rows + 1)]
    img = Image.new("RGB", (xs[-1] + spec.margin, ys[-1] + spec.margin), "white")
    d = ImageDraw.Draw(img)
    boxes: list[tuple[float, float, float, float]] = []

    def write(text: str, font, x: float, y: float, colour) -> None:
        d.text((x, y), text, font=font, fill=colour, anchor="lm")
        a, b, c, e = d.textbbox((x, y), text, font=font, anchor="lm")
        pad = 0.2 * font.size
        boxes.append((a - pad, y - 0.7 * font.size, c + pad, y + 0.7 * font.size))

    y = spec.margin
    for text, size in spec.above:
        write(text, ImageFont.truetype(FONT, size, index=TC), spec.margin, y + size * 0.8, (30, 30, 30))
        y += int(size * 1.9)

    covered = {(r, c): (r0, c0, rs, cs) for r0, c0, rs, cs in spec.merges
               for r, c in ((r, c) for r in range(r0, r0 + rs) for c in range(c0, c0 + cs))}
    filled = set(range(spec.header)) | ({n_rows - 1} if spec.total_fill else set())
    for r in range(n_rows):
        colour = GREEN if r in filled else (242, 242, 242) if spec.style == "zebra" and (r - spec.header) % 2 else None
        if colour:
            d.rectangle([xs[0], ys[r], xs[-1], ys[r + 1]], fill=colour)

    line = (60, 60, 60) if spec.style == "ruled" else PALE
    if spec.style in ("ruled", "excel", "hlines"):
        for r in range(n_rows + 1):
            for c in range(n_cols):
                a, b = covered.get((r - 1, c)), covered.get((r, c))
                if not (a and a == b):
                    d.line([xs[c], ys[r], xs[c + 1], ys[r]], fill=line, width=1)
    if spec.style in ("ruled", "excel"):
        for c in range(n_cols + 1):
            for r in range(n_rows):
                a, b = covered.get((r, c - 1)), covered.get((r, c))
                if not (a and a == b):
                    d.line([xs[c], ys[r], xs[c], ys[r + 1]], fill=line, width=1)

    font = ImageFont.truetype(FONT, spec.size, index=TC)
    for r, row in enumerate(spec.rows):
        for c, text in enumerate(row):
            if not text:
                continue
            m = covered.get((r, c), (r, c, 1, 1))
            x0, x1 = xs[m[1]], xs[m[1] + m[3]]
            cy = (ys[m[0]] + ys[m[0] + m[2]]) / 2
            w = d.textlength(text, font=font)
            figure = text[0].isdigit() or text[0] in "(△-$N"
            x = x1 - w - 10 if figure else x0 + 10
            write(text, font, x, cy, (255, 255, 255) if r in filled else (30, 30, 30))
    return Drawn(np.asarray(img).copy(), boxes, xs, ys)


class TruthEngine:
    """Stands in for the OCR engine: finds the writing where it was drawn, reads nothing."""

    two_models = False

    def __init__(self, drawn: Drawn):
        self.drawn = drawn

    def detect(self, rgb: np.ndarray):
        from pdftailor_engine import imagetext

        p = imagetext.prepare(self.drawn.rgb)
        return [tuple(v * p.scale + p.pad for v in b) for b in self.drawn.boxes]

    def read_line(self, rgb: np.ndarray, careful: bool = False) -> tuple[str, float]:
        return "字", 99.0


# --------------------------------------------------------------------------- the samples
SALES = [
    ["編號", "客戶名稱", "銷售日期", "數量", "金額", "比例", "備註"],
    ["00123", "大同公司", "113/05/07", "1,200", "(1,234)", "5%", "已收款"],
    ["00124", "中華電信", "113/05/08", "35", "△2,500", "12.5%", "########"],
    ["00125", "台灣企業", "113/05/09", "480", "76,500", "6%", "分期"],
    ["00126", "新光商行", "113/05/10", "7", "108,000", "7%", "月結"],
    ["合計", "", "", "1,722", "180,766", "", ""],
]
SALES_W = [90, 130, 130, 90, 120, 80, 130]

ACCOUNTS = [
    ["部門", "姓名", "帳號", "實發金額"],
    ["財務部", "王小明", "0123456789012345678", "NT$ 52,300"],
    ["人事部", "陳美玲", "9876543210987654", "NT$ 48,150"],
    ["資訊部", "林志豪", "1111222233334444", "NT$ 61,000"],
]
ACCOUNTS_W = [110, 110, 240, 160]


def sales(style: str = "ruled", **kw) -> Spec:
    return Spec(SALES, SALES_W, style=style, **{"total_fill": True, **kw})


def accounts(style: str = "ruled", **kw) -> Spec:
    return Spec(ACCOUNTS, ACCOUNTS_W, style=style, **kw)


def merged() -> Spec:
    rows = [
        ["項目", "上半年", "", "下半年", ""],
        ["", "收入", "支出", "收入", "支出"],
        ["北區", "1,000", "800", "1,100", "900"],
        ["南區", "2,000", "1,500", "2,200", "1,600"],
        ["備註：本表金額單位為千元", "", "", "", ""],
    ]
    return Spec(rows, [140, 110, 110, 110, 110], header=2,
                merges=[(0, 0, 2, 1), (0, 1, 1, 2), (0, 3, 1, 2), (4, 0, 1, 5)])
