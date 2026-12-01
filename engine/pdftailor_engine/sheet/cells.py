"""Reading one cell of a table from its pixels.

A whole-page OCR pass joins neighbouring figures, drops lone characters (「無」, 「-」) and
reads light-on-colour headers badly. Cut out and read on its own — dark on white, whatever
the cell's colours were — each cell is read far more reliably.
"""

from __future__ import annotations

import re
from typing import Callable

import cv2
import numpy as np

from ..imagetext import join_text
from ..pii import fold
from .grid import ink

LINE_HEIGHT = 64  # px a cut-out line is scaled to before it is read
SURE = 95.0  # below this the medium model is asked too (above it the two agreed on every sample)

Box = tuple[float, float, float, float]
# picture to read, where its ink is (picture pixels), and whether it ends in a drawn dash
Strip = tuple[np.ndarray, Box, bool]

_ACCOUNTING_ZERO = re.compile(r"(?:NT\$|US\$|[$¥￥])\s*[-−—–一]")
_FIGURE = re.compile(r"(?:NT\$|US\$|[\d\s,.:/+\-−()%$¥￥△▲#元年月日])+", re.IGNORECASE)


def is_figure(text: str) -> bool:
    t = fold(text).strip()
    return bool(t) and bool(_FIGURE.fullmatch(t)) and any(c.isdigit() or c == "#" for c in t)


def big5(text: str) -> bool:
    """True when every Chinese character of ``text`` is one traditional print uses."""
    try:
        "".join(c for c in text if "\u4e00" <= c <= "\u9fff").encode("cp950")
        return True
    except UnicodeEncodeError:
        return False


def _digits(text: str) -> str:
    return "".join(c for c in fold(text) if c.isdigit() or c in "#-−()△▲.%")


def runs(on: np.ndarray) -> list[tuple[int, int]]:
    edges = np.flatnonzero(np.diff(np.concatenate([[0], on.astype(np.int8), [0]])))
    return [(int(a), int(b)) for a, b in zip(edges[::2], edges[1::2])]


def _clean_ink(m: np.ndarray) -> np.ndarray:
    """Without the remains of the table's rules and the grain of a compressed picture."""
    H, W = m.shape
    m = m.copy()
    # a rule the inset did not cut off: a full row or column near an edge
    rows = np.flatnonzero(m.mean(axis=1) >= 0.95)
    m[rows[(rows < 4) | (rows >= H - 4)]] = False
    cols = np.flatnonzero(m.mean(axis=0) >= 0.95)
    m[:, cols[(cols < 4) | (cols >= W - 4)]] = False
    n, labels, stats, _c = cv2.connectedComponentsWithStats(m.astype(np.uint8), connectivity=8)
    for i in range(1, n):
        x, y, w, h, area = (int(v) for v in stats[i])
        upright = (x <= 2 or x + w >= W - 2) and w <= 4 and h >= 0.6 * H
        # on the very edge: a rule's soft fringe (in bits, if faint) rather than a stroke
        level = (y == 0 or y + h == H) and (h <= 2 or (h <= 3 and w >= 0.5 * W))
        if area < 3 or upright or level:
            m[labels == i] = False
    return m


def _text_lines(m: np.ndarray, th: float) -> list[tuple[int, int]]:
    lines: list[tuple[int, int]] = []
    for a, b in runs(m.any(axis=1)):
        # the parts of one character (二, 三, the dot of an i) are one line
        if lines and (b - lines[-1][0] <= 1.15 * th or a - lines[-1][1] < 0.12 * th):
            lines[-1] = (lines[-1][0], b)
        else:
            lines.append((a, b))
    return lines


def _strip(sub: np.ndarray, m: np.ndarray, bg: np.ndarray, x0: int, y0: int, x1: int, y1: int, th: float) -> np.ndarray:
    """The writing in ``sub[y0:y1, x0:x1]`` (ink mask ``m``) as dark print on white, with a margin."""
    px, py = int(round(0.3 * th)), int(round(0.18 * th))
    H, W = sub.shape[:2]
    a0, a1 = max(0, x0 - px), min(W, x1 + px)
    b0, b1 = max(0, y0 - py), min(H, y1 + py)
    patch = sub[b0:b1, a0:a1].astype(np.int16)
    diff = np.abs(patch - bg.astype(np.int16)).max(axis=2).astype(np.float32)
    inked = sub[y0:y1, x0:x1].astype(np.int16)
    top = float(np.percentile(np.abs(inked - bg.astype(np.int16)).max(axis=2), 98))
    gray = 255.0 - np.clip((diff - 6.0) * 255.0 / max(30.0, top - 6.0), 0, 255)
    # only the writing and its soft rim: a faint gridline in the margin would be read as "|"
    near = cv2.dilate(m[b0:b1, a0:a1].astype(np.uint8), np.ones((5, 5), np.uint8)) > 0
    gray[~near] = 255.0
    out = gray.astype(np.uint8)
    # what the margin lacks because the cell ends there is added as blank paper
    out = cv2.copyMakeBorder(out, py - (y0 - b0) + 2, py - (b1 - y1) + 2, px - (x0 - a0) + 2, px - (a1 - x1) + 2,
                             cv2.BORDER_CONSTANT, value=255)
    f = LINE_HEIGHT / max(1, out.shape[0])
    if f > 1.0:
        out = cv2.resize(out, (max(1, round(out.shape[1] * f)), LINE_HEIGHT), interpolation=cv2.INTER_CUBIC)
    return cv2.cvtColor(out, cv2.COLOR_GRAY2RGB)


def _in_corner(m: np.ndarray, a: int, b: int, t: int, u: int, th: float) -> bool:
    """A small mark in a corner of the cell: Excel's selection handle, not writing."""
    H, W = m.shape
    return max(b - a, u - t) <= 0.6 * th and (b >= W - 4 or a <= 3) and (u >= H - 4 or t <= 3)


def _is_dash(m: np.ndarray, a: int, b: int, t: int, u: int, th: float) -> bool:
    w, h = b - a, u - t
    return h <= 0.25 * th and 2 * h <= w <= 0.7 * th and 0.25 * m.shape[0] < (t + u) / 2 < 0.8 * m.shape[0]


def cut(rgb: np.ndarray, rect: Box, th: float, inset: int = 3) -> list[list[Strip | str]]:
    """The writing in a cell: its lines, each a list of pieces set far apart.

    A piece is a picture to be read, or the string it needs no reading for (a lone dash).
    ``th`` is the height of the print in this table.
    """
    H, W = rgb.shape[:2]
    x0, y0 = max(0, int(round(rect[0])) + inset), max(0, int(round(rect[1])) + inset)
    x1, y1 = min(W, int(round(rect[2])) - inset + 1), min(H, int(round(rect[3])) - inset + 1)
    if x1 - x0 < 4 or y1 - y0 < 4:
        return []
    sub = rgb[y0:y1, x0:x1]
    m = _clean_ink(ink(sub))
    least = max(5.0, 0.015 * th * th)
    if int(m.sum()) < least:
        return []
    bg = np.median(sub.reshape(-1, 3), axis=0)
    out: list[list[Strip | str]] = []
    for top, bottom in _text_lines(m, th):
        cols = runs(m[top:bottom].any(axis=0))
        if not cols:
            continue
        spans = [list(cols[0])]
        for a, b in cols[1:]:
            if a - spans[-1][1] > 1.8 * th:
                spans.append([a, b])
            else:
                spans[-1][1] = b
        pieces: list[tuple[int, int, int, int]] = []  # a, b, t, u of the ink of each
        for a, b in spans:
            rows = np.flatnonzero(m[top:bottom, a:b].any(axis=1))
            if rows.size == 0:
                continue
            t, u = top + int(rows[0]), top + int(rows[-1]) + 1
            # a sliver against the side of the cell is its rule, leaning in on a page not quite level
            sliver = b - a <= max(2, 0.08 * th) and (a == 0 or b == sub.shape[1])
            if int(m[t:u, a:b].sum()) >= least and not sliver and not _in_corner(m, a, b, t, u, th):
                pieces.append((a, b, t, u))
        if not pieces:
            continue
        # a symbol far from its figure (the ¥ of the accounting format) is unreadable on its
        # own: the blank between the pieces is closed up and the line is read as one
        if len(pieces) > 1 and any(b - a < 1.2 * th for a, b, _t, _u in pieces):
            px = int(round(0.3 * th))
            keep = [slice(max(0, a - px), min(sub.shape[1], b + px)) for a, b, _t, _u in pieces]
            narrow = np.concatenate([sub[:, k] for k in keep], axis=1)
            narrow_m = np.concatenate([m[:, k] for k in keep], axis=1)
            across = np.flatnonzero(narrow_m[top:bottom].any(axis=0))
            dash = _is_dash(m, *pieces[-1], th)
            t, u = min(p[2] for p in pieces), max(p[3] for p in pieces)
            t, u = _tall_enough(t, u, th, sub.shape[0])
            where = (x0 + pieces[0][0], y0 + min(p[2] for p in pieces), x0 + pieces[-1][1], y0 + max(p[3] for p in pieces))
            out.append([(_strip(narrow, narrow_m, bg, int(across[0]), t, int(across[-1]) + 1, u, th), where, dash)])
            continue
        line: list[Strip | str] = []
        for a, b, t, u in pieces:
            if _is_dash(m, a, b, t, u, th):
                line.append("-")
                continue
            where = (x0 + a, y0 + t, x0 + b, y0 + u)
            t, u = _tall_enough(t, u, th, sub.shape[0])
            line.append((_strip(sub, m, bg, a, t, b, u, th), where, False))
        out.append(line)
    return out


def _tall_enough(t: int, u: int, th: float, height: int) -> tuple[int, int]:
    """A flat character (一, -) is only recognisable in a line of normal height."""
    if u - t >= th:
        return t, u
    mid = (t + u) / 2
    return max(0, int(round(mid - th / 2))), min(height, int(round(mid + th / 2)))


def join_lines(lines: list[str]) -> str:
    """The lines of a cell as the one text they are."""
    text = ""
    for line in lines:
        text = join_text(text, line) if text else line
    return text


class Reader:
    """OCR of cut-out lines: the small model first, the medium one where it matters."""

    def __init__(self, read: Callable[[np.ndarray, bool], tuple[str, float]], two_models: bool, quality: str = "auto"):
        self._read = read
        self.two_models = two_models
        self.quality = quality

    def line(self, strip: np.ndarray) -> tuple[str, float]:
        if not self.two_models:
            return self._read(strip, True)
        if self.quality == "max":
            text, conf = self._read(strip, True)
            if is_figure(text):
                other, _c = self._read(strip, False)
                if _digits(other) != _digits(text):
                    conf = min(conf, 70.0)  # the models disagree about a figure: someone should look
            return text, conf
        text, conf = self._read(strip, False)
        if conf >= SURE:
            return text, conf
        other, c2 = self._read(strip, True)
        if not other:
            return text, conf
        disagree = (is_figure(text) or is_figure(other)) and _digits(text) != _digits(other)
        # two near-equal readings, one with a character traditional print does not use (冲 for 沖)
        variant = len(other) == len(text) and abs(c2 - conf) < 3 and big5(other) != big5(text)
        if big5(other) if variant else c2 >= conf:
            text, conf, c2 = other, c2, conf
        if disagree and min(conf, c2) > 60.0 and conf < 97.0:
            conf = min(conf, 75.0)
        return text, conf

    def cell(self, rgb: np.ndarray, rect: Box, th: float, inset: int = 3) -> tuple[str, float]:
        """(text, confidence 0..100) of everything written in ``rect``; an empty cell is certain."""
        lines, conf = self.cell_lines(rgb, rect, th, inset)
        return join_lines(lines), conf

    def cell_lines(self, rgb: np.ndarray, rect: Box, th: float, inset: int = 3) -> tuple[list[str], float]:
        """The same, keeping each written line apart."""
        lines, confs = [], []
        for line in cut(rgb, rect, th, inset):
            parts = []
            for piece in line:
                if isinstance(piece, str):
                    parts.append(piece)
                    continue
                t, c = self.line(piece[0])
                if piece[2] and _ACCOUNTING_ZERO.fullmatch(t.strip()):
                    c = max(c, 90.0)  # the dash is seen in the pixels; which currency sign does not change 0
                if t.strip():
                    parts.append(t.strip())
                    confs.append(c)
                else:
                    confs.append(0.0)  # something is written there and nothing was read
            if parts:
                lines.append(" ".join(parts))
        return lines, min(confs) if confs else 100.0
