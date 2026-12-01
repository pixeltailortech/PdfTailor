"""Table grids in screenshots and rendered pages.

``tables.find_grids`` looks for dark strokes on paper, which suits PDF pages. Screenshots
draw tables differently: pale Excel gridlines, dotted rules, rows told apart only by a
band of colour, coloured header cells with white rules. All of these are an *edge* — a
step between neighbouring pixels — that runs straight for much longer than a letter does,
so that is what is searched for here. Text found by the OCR detector is blanked first,
because a row of Chinese characters also has long, level edges.

Coordinates are picture pixels. The result reuses ``tables.Grid``, so merged cells are
grouped by the same code as for ruled PDF tables.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from ..geometry import Rect
from ..tables import Grid

EDGE_STEP = 6  # smallest change between neighbouring pixels (any channel) that counts as an edge
SEP_COVERAGE = 0.7  # share of a cell side that must carry an edge for a rule to be there

Box = tuple[float, float, float, float]  # x0 y0 x1 y1


@dataclass
class Edges:
    h: np.ndarray  # long level edges outside text (where rules are looked for)
    v: np.ndarray
    h_raw: np.ndarray  # every level edge (whether a rule is drawn along a given cell side)
    v_raw: np.ndarray
    text_h: float  # typical height of a line of text


def edges(rgb: np.ndarray, text_boxes: list[Box]) -> Edges:
    # smoothing along the rule's own direction takes the grain out of a compressed picture
    # (it also closes the dots of a dotted rule) without widening or fading the rule itself
    a = cv2.blur(rgb, (5, 1)).astype(np.int16)
    b = cv2.blur(rgb, (1, 5)).astype(np.int16)
    dy = np.zeros(rgb.shape[:2], np.uint8)
    dx = dy.copy()
    dy[1:] = (np.abs(a[1:] - a[:-1]).max(axis=2) > EDGE_STEP) * 255
    dx[:, 1:] = (np.abs(b[:, 1:] - b[:, :-1]).max(axis=2) > EDGE_STEP) * 255
    # a few pixels of closing joins dotted rules and anti-aliased gaps
    h_raw = cv2.morphologyEx(dy, cv2.MORPH_CLOSE, np.ones((1, 5), np.uint8))
    v_raw = cv2.morphologyEx(dx, cv2.MORPH_CLOSE, np.ones((5, 1), np.uint8))

    heights = [b[3] - b[1] for b in text_boxes]
    th = float(np.median(heights)) if heights else 20.0
    my, mx = dy.copy(), dx.copy()
    for x0, y0, x1, y1 in text_boxes:
        hh = y1 - y0
        sx, sy = int(0.12 * hh), int(0.2 * hh)  # the detector's boxes are generous: keep the rim
        ys = slice(max(0, int(y0) + sy), max(0, int(y1) - sy))
        xs = slice(max(0, int(x0) + sx), max(0, int(x1) - sx))
        my[ys, xs] = 0
        mx[ys, xs] = 0
    lh = int(max(40, 2.2 * th))
    lv = int(max(20, 1.15 * th))
    h = cv2.morphologyEx(my, cv2.MORPH_CLOSE, np.ones((1, 5), np.uint8))
    h = cv2.morphologyEx(h, cv2.MORPH_OPEN, np.ones((1, lh), np.uint8))
    v = cv2.morphologyEx(mx, cv2.MORPH_CLOSE, np.ones((5, 1), np.uint8))
    v = cv2.morphologyEx(v, cv2.MORPH_OPEN, np.ones((lv, 1), np.uint8))
    return Edges(h, v, h_raw, v_raw, th)


@dataclass
class _Line:
    pos: float
    spans: list[tuple[int, int]]  # merged, sorted stretches along the line
    at: tuple[float, ...] = ()  # where the edges lie that were taken together as this line

    def covered(self, a: float, b: float) -> float:
        return sum(max(0.0, min(e, b) - max(s, a)) for s, e in self.spans) / max(1.0, b - a)


def _lines(mask: np.ndarray, horizontal: bool, tol: float) -> list[_Line]:
    n, _l, stats, _c = cv2.connectedComponentsWithStats(mask, connectivity=8)
    segs = []
    for i in range(1, n):
        x, y, w, h, _a = (int(v) for v in stats[i])
        segs.append((y + h / 2, x, x + w) if horizontal else (x + w / 2, y, y + h))
    segs.sort()
    groups: list[list[tuple[float, int, int]]] = []
    for s in segs:
        if groups and s[0] - groups[-1][-1][0] <= tol:
            groups[-1].append(s)
        else:
            groups.append([s])
    out = []
    for g in groups:
        spans: list[tuple[int, int]] = []
        for _p, a, b in sorted(g, key=lambda s: s[1]):
            if spans and a <= spans[-1][1] + 6:
                spans[-1] = (spans[-1][0], max(spans[-1][1], b))
            else:
                spans.append((a, b))
        weight = sum(b - a for _p, a, b in g)
        out.append(_Line(sum(p * (b - a) for p, a, b in g) / weight, spans, tuple(p for p, _a, _b in g)))
    return out


def _drawn(raw: np.ndarray, line: _Line, horizontal: bool) -> _Line:
    """The same rule as every edge pixel shows it — also where writing runs over it."""
    # a thick rule has an edge on each side and none in the middle, where its position is:
    # so every edge that went into the line is looked at, not only the middle
    limit = raw.shape[0 if horizontal else 1]
    near = sorted({q for p in (line.pos, *line.at)
                   for q in range(max(0, int(round(p)) - 2), min(limit, int(round(p)) + 3))})
    band = raw[near, :] if horizontal else raw[:, near].T
    on = np.concatenate([[False], band.any(axis=0), [False]])
    flips = np.flatnonzero(on[1:] != on[:-1])
    return _Line(line.pos, [(int(a), int(b)) for a, b in zip(flips[::2], flips[1::2])])


def _full(line: _Line, seen: _Line, cross: list[float], extent: tuple[float, float], min_side: float,
          zone: float) -> bool:
    """True when ``line`` runs along whole cell sides, from one crossing rule to the next.

    The edge under a line of text can be long, but it stops short of the cells' own sides —
    so the ends of each side are looked at, and most of what the line covers must lie on
    sides it covers completely.

    ``line`` is every edge pixel along the position, ``seen`` the long stretches outside text
    that made it a candidate: only the sides those touch are judged.
    """
    if line.covered(*extent) >= 0.85:
        return True
    stops = sorted(set(cross))
    whole = total = 0.0
    for a, b in zip(stops, stops[1:]):
        if seen.covered(a, b) * (b - a) < min(0.2 * (b - a), min_side):
            continue
        covered = line.covered(a, b) * (b - a)
        total += covered
        if b - a < min_side or line.covered(a + 1, b - 1) < 0.92:
            continue
        z = min(zone, (b - a) / 4)
        if line.covered(a + 1, a + 1 + z) >= 0.8 and line.covered(b - 1 - z, b - 1) >= 0.8:
            whole += covered
    return whole > 0 and whole >= 0.7 * total


def _in_writing(line: _Line, vertical: bool, boxes: list[Box]) -> bool:
    """True when most of a short rule runs inside boxes known to hold text: a letter's stroke."""
    inside = total = 0.0
    for a, b in line.spans:
        total += b - a
        parts = []
        for x0, y0, x1, y1 in boxes:
            lo, hi, s, e = (x0, x1, y0, y1) if vertical else (y0, y1, x0, x1)
            if lo + 2 < line.pos < hi - 2 and min(b, e) > max(a, s):
                parts.append((max(a, s), min(b, e)))
        end = a
        for s, e in sorted(parts):
            inside += max(0.0, e - max(s, end))
            end = max(end, e)
    return inside >= 0.6 * max(1.0, total)


def _dedupe(pos: list[float], gap: float) -> list[float]:
    out: list[float] = []
    for p in sorted(pos):
        if out and p - out[-1] < gap:
            continue
        out.append(p)
    return out


def _thick_rules(rgb: np.ndarray, pos: list[float], lo: float, hi: float, horizontal: bool,
                 th: float) -> tuple[list[float], dict[float, float]]:
    """(boundaries, half widths). Two boundaries too close to hold writing between them, with one
    flat colour from one to the other that stands out from what lies on both sides, are the two
    sides of one thick rule (the divider under a frozen heading): they become one boundary in the
    middle, remembered with half the rule's width.
    """
    def band(a: int, b: int) -> np.ndarray:
        cut = slice(max(0, a), max(0, b))
        return (rgb[cut, int(lo):int(hi)] if horizontal else rgb[int(lo):int(hi), cut]).reshape(-1, 3)

    out: list[float] = []
    half: dict[float, float] = {}
    ordered = sorted(pos)
    i = 0
    while i < len(ordered):
        a = ordered[i]
        if i + 1 < len(ordered) and ordered[i + 1] - a <= 0.75 * th:
            b = ordered[i + 1]
            strip = band(int(a) + 2, int(b) - 1)
            sides = band(int(a) - 6, int(a) - 1), band(int(b) + 2, int(b) + 7)
            if strip.size and all(side.size for side in sides):
                colour = np.median(strip, axis=0)
                flat = np.abs(strip - colour).max(axis=1) <= 12
                distinct = all(np.abs(np.median(side, axis=0) - colour).max() > 12 for side in sides)
                if distinct and flat.mean() >= 0.9:
                    mid = (a + b) / 2
                    out.append(mid)
                    half[mid] = (b - a) / 2
                    i += 2
                    continue
        out.append(a)
        i += 1
    return out, half


def _link_level_rules(joined: np.ndarray, h: np.ndarray, v: np.ndarray, th: float) -> None:
    """Ties together rules that lie one under the other with the same ends.

    A table with no upright rules — lines between the rows only, or rows told apart by bands
    of colour — has nothing that touches all its rows.
    """
    n, _l, stats, _c = cv2.connectedComponentsWithStats(v, connectivity=8)
    tall = np.zeros_like(v)  # upright rules running past one row: such a table already hangs together
    for x, y, w, hh, _a in stats[1:n]:
        if hh >= 1.8 * th:
            tall[max(0, y - 5):y + hh + 5, max(0, x - 5):x + w + 5] = 255
    n, _l, stats, _c = cv2.connectedComponentsWithStats(h, connectivity=8)
    long = sorted(((int(y + hh // 2), int(x), int(x + w)) for x, y, w, hh, _a in stats[1:n] if w >= 8 * th))
    framed = [bool(tall[y, a:b].any()) for y, a, b in long]
    for i, (y, a, b) in enumerate(long):
        for j, (y2, a2, b2) in enumerate(long[i + 1:], start=i + 1):
            if y2 - y > 3.5 * th:
                break
            if abs(a2 - a) <= th and abs(b2 - b) <= th:
                if framed[i] and framed[j]:
                    break  # two framed things one above the other are two things

                for x in (max(a, a2) + 8, min(b, b2) - 8):
                    cv2.line(joined, (int(x), y), (int(x), y2), 255, 1)
                break


def _regions(rgb: np.ndarray, e: Edges, text_boxes: list[Box]):
    """Candidate tables: (xs, ys, horizontal lines, vertical lines, half widths of thick rules)
    per group of touching rules."""
    th = e.text_h
    joined = cv2.dilate(e.h | e.v, np.ones((7, 7), np.uint8))
    _link_level_rules(joined, e.h, e.v, th)
    n, labels, stats, _c = cv2.connectedComponentsWithStats(joined, connectivity=8)
    tol = max(5.0, 0.25 * th)
    out = []
    for i in range(1, n):
        x, y, w, h, _a = (int(v) for v in stats[i])
        if w < 3 * th or h < 1.2 * th:
            continue
        here = labels[y:y + h, x:x + w] == i
        hm = np.zeros_like(e.h)
        vm = np.zeros_like(e.v)
        hm[y:y + h, x:x + w] = e.h[y:y + h, x:x + w] * here
        vm[y:y + h, x:x + w] = e.v[y:y + h, x:x + w] * here
        hl = _lines(hm, True, tol)
        vl = _lines(vm, False, tol)
        if len(hl) < 2:
            continue
        zone = max(6.0, 0.2 * th)
        wide, tall = (x + 3, x + w - 3), (y + 3, y + h - 3)

        def level(l: _Line, cross: list[float]) -> bool:
            return _full(_drawn(e.h_raw, l, True), l, cross if len(cross) >= 2 else cross + list(wide),
                         wide, th, zone)

        def upright(l: _Line, cross: list[float]) -> bool:
            return _full(_drawn(e.v_raw, l, False), l, cross, tall, 0.8 * th, zone)

        # long rules first; a shorter one (beside merged cells) must run from one long rule to another
        long_x = [l.pos for l in vl if l.covered(*tall) >= 0.5]
        long_y = [l.pos for l in hl if l.covered(*wide) >= 0.5 and level(l, long_x)]
        if len(long_y) < 2:
            long_y = [l.pos for l in hl if level(l, long_x)]
        if len(long_y) < 2:
            continue
        ys = long_y + [l.pos for l in hl if l.pos not in long_y and level(l, long_x)
                       and not _in_writing(l, False, text_boxes)]
        xs = [l.pos for l in vl if upright(l, long_y)
              and (l.pos in long_x or not _in_writing(l, True, text_boxes))]
        if len(ys) < 2:
            continue
        # open-sided tables: the level rules say where the table starts and ends
        starts = [a for l in hl if l.pos in ys for a, _b in l.spans]
        ends = [b for l in hl if l.pos in ys for _a, b in l.spans]
        left, right = float(np.percentile(starts, 10)), float(np.percentile(ends, 90))
        if not xs or min(xs) - left > 1.2 * th:
            xs.append(left)
        if right - max(xs) > 1.2 * th:
            xs.append(right)
        ys = _dedupe(ys, max(6.0, 0.2 * th))
        xs = _dedupe(xs, max(8.0, 0.35 * th))
        if len(ys) >= 2 and len(xs) >= 2:
            ys, wide_y = _thick_rules(rgb, ys, min(xs), max(xs), True, th)
            xs, wide_x = _thick_rules(rgb, xs, min(ys), max(ys), False, th)
        if len(ys) >= 2 and len(xs) >= 2:
            out.append((xs, ys, hl, vl, {**{("y", k): v for k, v in wide_y.items()},
                                         **{("x", k): v for k, v in wide_x.items()}}))
    return out


def _split_rows(xs, ys, vl: list[_Line], th: float) -> list[list[float]]:
    """Cuts a candidate where it is not one table: a sliver no rule crosses, or a row so tall
    that it is something else (a chart drawn right under the table)."""
    gaps = [b - a for a, b in zip(ys, ys[1:])]
    med = float(np.median(gaps)) if gaps else th
    parts: list[list[float]] = [[ys[0]]]
    for a, b in zip(ys, ys[1:]):
        inner = xs[1:-1] or xs  # a frame's sides run past a banner above the table; its columns do not
        crossed = any(l.covered(a, b) >= 0.6 for l in vl if any(abs(l.pos - x) <= 6 for x in inner))
        if b - a > max(5 * med, 7 * th) or (vl and b - a < 0.6 * th and not crossed):
            parts.append([b])
        elif b - a >= 0.45 * th or not parts[-1]:  # else a double rule: one boundary
            parts[-1].append(b)
    return [p for p in parts if len(p) >= 2]


def ink(rgb: np.ndarray) -> np.ndarray:
    """Pixels that differ clearly from the background of a patch (its median colour)."""
    if rgb.size == 0:
        return np.zeros(rgb.shape[:2], bool)
    bg = np.median(rgb.reshape(-1, 3), axis=0)
    diff = np.abs(rgb.astype(np.int16) - bg.astype(np.int16)).max(axis=2)
    top = float(diff.max())
    if top < 28:
        return np.zeros(diff.shape, bool)
    return diff > min(80.0, max(28.0, 0.3 * top))


def text_columns(rgb: np.ndarray, x0: float, x1: float, ys: list[float], th: float) -> list[float]:
    """Column boundaries from the white space that runs down all rows (tables without upright rules)."""
    a, b = int(x0) + 3, int(x1) - 3
    if b - a < 3 * th:
        return []
    occupancy = np.zeros(b - a, int)
    used = 0
    for top, bottom in zip(ys, ys[1:]):
        t, u = int(top) + 4, int(bottom) - 3
        if u - t < 4:
            continue
        cols = ink(rgb[t:u, a:b]).any(axis=0)
        if not cols.any():
            continue
        # a heading that runs across the table says nothing about its columns
        run = np.flatnonzero(cols)
        closed = cv2.morphologyEx(cols.astype(np.uint8)[None, :], cv2.MORPH_CLOSE,
                                  np.ones((1, max(3, int(0.6 * th))), np.uint8))[0]
        if closed[run[0]:run[-1] + 1].all() and run[-1] - run[0] > 0.6 * (b - a):
            continue
        occupancy += cols
        used += 1
    if used < 2:
        return []
    free = occupancy <= int(0.04 * used)
    inked = np.flatnonzero(~free)
    if inked.size == 0:
        return []
    cuts = []
    start = None
    for i in range(inked[0], inked[-1] + 1):
        if free[i] and start is None:
            start = i
        elif not free[i] and start is not None:
            if i - start >= max(6.0, 0.4 * th):
                cuts.append(a + (start + i) / 2)
            start = None
    return cuts


def _clear_of_text(a: int, b: int, pos: int, vertical: bool, boxes: list[Box]) -> np.ndarray | None:
    """The part of the cell side ``a``–``b`` that no writing runs across; None when none does.

    Text that straddles a boundary is the sign of a merged cell, and its own strokes must not
    be taken for the rule: only what lies beside the writing can show whether one is there.
    """
    clear = None
    for x0, y0, x1, y1 in boxes:
        h = y1 - y0
        x0, x1, y0, y1 = x0 + 0.2 * h, x1 - 0.2 * h, y0 + 0.12 * h, y1 - 0.12 * h
        lo, hi, s, e = (x0, x1, y0, y1) if vertical else (y0, y1, x0, x1)
        if not lo < pos - 2 or not hi > pos + 2:
            continue
        overlap = min(b, e) - max(a, s)
        if overlap < (0.5 * (e - s) if vertical else 0.3 * (b - a)):
            continue
        if clear is None:
            clear = np.ones(b - a, bool)
        clear[max(0, int(s) - a):max(0, int(np.ceil(e)) - a)] = False
    return clear


def _open_ends(xs: list[float], ys: list[float], boxes: list[Box], pitch: float) -> list[float]:
    """Rows nothing is drawn around: the last white row of a zebra table, one pitch below it.

    A row is taken in when words sit right next to the table, in two columns or more, each
    inside its own column.
    """
    ys = list(ys)
    for below in (True, False):
        while True:
            top, bottom = (ys[-1], ys[-1] + pitch) if below else (ys[0] - pitch, ys[0])
            near = [b for b in boxes
                    if top < (b[1] + b[3]) / 2 < bottom and b[2] > xs[0] and b[0] < xs[-1]]
            h = [b[3] - b[1] for b in near]
            used = set()
            for x0, _y0, x1, _y1 in near:
                slack = 0.3 * max(h)
                used.add(next((i for i, (a, b) in enumerate(zip(xs, xs[1:])) if a - slack <= x0 and x1 <= b + slack), None))
            if len(used) < 2 or None in used:
                break
            ys = ys + [bottom] if below else [top] + ys
    return ys


def _hanging_ends(v_raw: np.ndarray, xs: list[float], ys: list[float], boxes: list[Box], th: float) -> list[float]:
    """A first or last row whose outer rule is missing: a screenshot cut just short of it.

    The upright rules run on past the last level rule for about one more row and stop, and
    words stand between them in two columns or more.
    """
    pitch = float(np.median(np.diff(ys)))
    need = max(0.55 * pitch, 0.9 * th)
    height = v_raw.shape[0]
    ys = list(ys)
    for below in (True, False):
        edge = int(round(ys[-1] if below else ys[0]))
        runs = []
        for x in xs:
            x = int(round(x))
            on = v_raw[:, max(0, x - 2):x + 3].any(axis=1)
            ahead = on[edge + 1:] if below else on[:edge][::-1]
            # the rule may be interrupted for a few pixels where it meets the level one
            first = np.flatnonzero(ahead[:8])
            if first.size == 0:
                continue
            gaps = np.flatnonzero(~ahead[first[0]:])
            runs.append(int(first[0] + (gaps[0] if gaps.size else ahead.size - first[0])))
        runs = sorted(n for n in runs if n >= need)
        if len(runs) < max(2.0, 0.6 * len(xs)):
            continue
        length = runs[len(runs) // 2]
        if length > 1.5 * pitch:  # they run on into something else
            continue
        far = min(height - 1, edge + length + 1) if below else max(0, edge - length)
        top, bottom = sorted((edge, far))
        near = [b for b in boxes if top < (b[1] + b[3]) / 2 < bottom and b[2] > xs[0] and b[0] < xs[-1]]
        used = set()
        for x0, y0, x1, y1 in near:
            slack = 0.3 * (y1 - y0)
            used.add(next((i for i, (a, b) in enumerate(zip(xs, xs[1:])) if a - slack <= x0 and x1 <= b + slack), None))
        if len(used - {None}) >= 2:
            ys = ys + [float(far)] if below else [float(far)] + ys
    return ys


def _separators(rgb, e: Edges, xs, ys, ruled_x: set[float], boxes: list[Box], thick: dict):
    H, W = e.h.shape
    tol = int(max(4, 0.18 * e.text_h))
    rows, cols = len(ys) - 1, len(xs) - 1
    vsep = [[True] * max(0, cols - 1) for _ in range(rows)]
    hsep = [[True] * cols for _ in range(max(0, rows - 1))]

    def ruled(on: np.ndarray, clear: np.ndarray | None) -> bool:
        if clear is not None:
            on = on[clear[:on.size]]
            if on.size < 4:
                return False
        return on.size > 0 and float(on.mean()) >= SEP_COVERAGE

    for r in range(rows):
        y0, y1 = int(ys[r]) + 4, int(ys[r + 1]) - 3
        if y1 <= y0:
            continue
        for c in range(1, cols):
            x = int(round(xs[c]))
            if xs[c] in ruled_x:
                reach = tol + int(np.ceil(thick.get(("x", xs[c]), 0)))
                band = e.v_raw[y0:y1, max(0, x - reach):min(W, x + reach + 1)]
                vsep[r][c - 1] = band.size > 0 and ruled(band.any(axis=1), _clear_of_text(y0, y1, x, True, boxes))
            else:  # a boundary read off the white space: merged only where writing runs across it
                lo, hi = max(0, x - int(e.text_h)), min(W, x + int(e.text_h))
                m = ink(rgb[y0:y1, lo:hi])
                mid = x - lo
                crossing = m[:, max(0, mid - 3):mid + 4].any(axis=0)
                vsep[r][c - 1] = not (crossing.size and crossing.all())
    for c in range(cols):
        x0, x1 = int(xs[c]) + 4, int(xs[c + 1]) - 3
        if x1 <= x0:
            continue
        for r in range(1, rows):
            y = int(round(ys[r]))
            reach = tol + int(np.ceil(thick.get(("y", ys[r]), 0)))
            band = e.h_raw[max(0, y - reach):min(H, y + reach + 1), x0:x1]
            hsep[r - 1][c] = band.size > 0 and ruled(band.any(axis=0), _clear_of_text(x0, x1, y, False, boxes))
    return vsep, hsep


def _inside_big_text(box: Box, text_boxes: list[Box], th: float) -> bool:
    """True when the "grid" is really the strokes of a large heading."""
    x0, y0, x1, y1 = (int(v) for v in box)
    covered = np.zeros((max(1, y1 - y0), max(1, x1 - x0)), bool)
    for a, b, c, d in text_boxes:
        if d - b >= 2 * th:
            covered[max(0, int(b) - y0):max(0, int(d) - y0), max(0, int(a) - x0):max(0, int(c) - x0)] = True
    return float(covered.mean()) >= 0.7


def find_tables(rgb: np.ndarray, text_boxes: list[Box]) -> tuple[list[Grid], list[Box]]:
    """(grids, boxes). ``boxes`` are framed areas that are not tables (a chart, a banner)."""
    e = edges(rgb, text_boxes)
    th = e.text_h
    grids: list[Grid] = []
    rejected: list[Box] = []
    for xs, ys_all, _hl, vl, thick in _regions(rgb, e, text_boxes):
        for ys in _split_rows(xs, ys_all, vl, th):
            # only the upright rules that run through at least one of these rows belong to them
            own = [x for x in xs if x in (xs[0], xs[-1]) or any(
                abs(l.pos - x) <= 6 + thick.get(("x", x), 0)
                and any(l.covered(a, b) >= 0.6 for a, b in zip(ys, ys[1:])) for l in vl)]
            ruled_x = set(own)
            if len(own) >= 3:  # at least one upright rule between the outer two
                ys = _hanging_ends(e.v_raw, own, ys, text_boxes, th)
            rows = len(ys) - 1
            med = float(np.median([b - a for a, b in zip(ys, ys[1:])]))
            cols = len(own) - 1
            if rows >= 3 and med <= 3.5 * th:
                cuts = text_columns(rgb, own[0], own[-1], ys, th)
                n = len(cuts) + 1
                if n >= 2 and (cols == 1 or cols <= 3 and n >= 3 * cols + 2):
                    bare = cols == 1  # no upright rule at all
                    own = sorted(own + [c for c in cuts if all(abs(c - x) > 0.5 * th for x in own)])
                    cols = len(own) - 1
                    if bare:
                        ys = _open_ends(own, ys, text_boxes, med)
                        rows = len(ys) - 1
            box = (own[0], ys[0], own[-1], ys[-1])
            if _inside_big_text(box, text_boxes, th):
                continue
            width, height = box[2] - box[0], box[3] - box[1]
            if (width < 4 * th or height < 1.4 * th or rows * cols < 2
                    or (cols == 1 and (rows < 3 or med > 3.5 * th))
                    or (rows == 1 and cols < 3)
                    or med > 8 * th):
                rejected.append(box)
                continue
            vsep, hsep = _separators(rgb, e, own, ys, ruled_x, text_boxes, thick)
            grids.append(Grid(bounds=Rect.from_bounds(*box), xs=list(own), ys=list(ys),
                              vsep=vsep, hsep=hsep, line_pt=1.0))
    # a frame around a table is not a second table
    def inside(a: Grid, b: Grid) -> bool:
        p, q = a.bounds, b.bounds
        return p.x >= q.x - 4 and p.y >= q.y - 4 and p.right <= q.right + 4 and p.bottom <= q.bottom + 4

    keep = []
    for g in grids:
        inner = [o for o in grids if o is not g and inside(o, g)]
        if inner and g.rows * g.cols <= 4:
            continue
        keep.append(g)
    keep = [g for g in keep if not any(o is not g and inside(g, o) and o.rows * o.cols > g.rows * g.cols for o in keep)]
    keep.sort(key=lambda g: (g.bounds.y, g.bounds.x))
    return keep, rejected
