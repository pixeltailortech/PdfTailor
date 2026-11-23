"""Removing single glyphs from a page's text, leaving the rest of each line where it was.

``redact.redact_page`` removes whole show-text operators, which is right when a line is
retyped but wrong for masking: a national ID in the middle of a sentence is usually inside
one ``TJ`` with the words around it, and removing the operator would blank the sentence,
while keeping it would leave the ID in the file under the black box.

Here every glyph of a show-text operator is placed (font widths, Tc, Tw, Tz, TJ kerning),
and the glyphs whose centre falls inside a region are cut out of the string. Each cut
glyph is replaced by a TJ adjustment of exactly its advance, so every glyph after it stays
in place. A font whose codes cannot be measured (vertical writing, an unknown CMap) is
handled the old way — the whole operator goes when it touches a region — and counted in
``whole_runs`` so the caller can report it.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import pikepdf

from .contentstream import IDENTITY, Matrix, T, Token, mmul, tokenize
from .redact import _inherited, _private_resources, flate_stream, page_content_bytes

Region = tuple[float, float, float, float]  # left, bottom, right, top (user space)
_MAX_DEPTH = 4
_STREAM_ONLY_KEYS = {"/Length", "/Filter", "/DecodeParms", "/DL"}


@dataclass
class GlyphResult:
    glyphs: int = 0  # glyphs cut out
    whole_runs: int = 0  # operators removed whole (font could not be measured)


# --------------------------------------------------------------------------- fonts
class _Font:
    """Code length and advance width (text space, per unit font size) of a PDF font."""

    def __init__(self, font) -> None:
        self.ok = True
        self.two_byte = False
        self.widths: dict[int, float] = {}
        self.default = 0.5
        self.scale = 0.001
        sub = str(font.get("/Subtype", ""))
        try:
            if sub == "/Type0":
                enc = font.get("/Encoding")
                name = str(enc) if isinstance(enc, pikepdf.Name) else ""
                if name.endswith("-V"):
                    self.ok = False  # vertical writing: advances go down, not across
                    return
                if name not in ("/Identity-H",) and not ("UCS2" in name or "UTF16" in name):
                    self.ok = False
                    return
                self.two_byte = True
                desc = font["/DescendantFonts"][0]
                self.default = float(desc.get("/DW", 1000)) / 1000
                if name == "/Identity-H":
                    self._read_w(desc.get("/W"))
            else:
                if sub == "/Type3":
                    fm = font.get("/FontMatrix")
                    self.scale = float(fm[0]) if fm is not None else 0.001
                first = int(font.get("/FirstChar", 0))
                ws = font.get("/Widths")
                if ws is not None:
                    for i, w in enumerate(ws):
                        self.widths[first + i] = float(w) * self.scale
                fd = font.get("/FontDescriptor")
                missing = float(fd.get("/MissingWidth", 0)) if fd is not None else 0.0
                self.default = missing * self.scale if missing else (0.0 if ws is not None else 0.5)
        except Exception:
            self.ok = False

    def _read_w(self, w) -> None:
        if w is None:
            return
        items = list(w)
        i = 0
        while i < len(items):
            c0 = int(items[i])
            nxt = items[i + 1] if i + 1 < len(items) else None
            if isinstance(nxt, pikepdf.Array):
                for k, v in enumerate(nxt):
                    self.widths[c0 + k] = float(v) / 1000
                i += 2
            elif i + 2 < len(items):
                c1, v = int(items[i + 1]), float(items[i + 2]) / 1000
                for c in range(c0, c1 + 1):
                    self.widths[c] = v
                i += 3
            else:
                break

    def codes(self, data: bytes) -> list[tuple[int, bytes]]:
        if self.two_byte:
            if len(data) % 2:
                data = data + b"\x00"
            return [(data[i] << 8 | data[i + 1], data[i : i + 2]) for i in range(0, len(data), 2)]
        return [(b, bytes([b])) for b in data]

    def width(self, code: int) -> float:
        return self.widths.get(code, self.default)


# --------------------------------------------------------------------------- strings
def _lit_bytes(raw: bytes) -> bytes:
    """The bytes of a literal string token ``(…)``."""
    s = raw[1:-1] if raw.endswith(b")") else raw[1:]
    out = bytearray()
    i = 0
    esc = {ord("n"): 10, ord("r"): 13, ord("t"): 9, ord("b"): 8, ord("f"): 12, ord("("): 40, ord(")"): 41, ord("\\"): 92}
    while i < len(s):
        c = s[i]
        if c != 0x5C:
            out.append(c)
            i += 1
            continue
        i += 1
        if i >= len(s):
            break
        c = s[i]
        if c in esc:
            out.append(esc[c])
            i += 1
        elif 0x30 <= c <= 0x37:
            j = i
            while j < len(s) and j < i + 3 and 0x30 <= s[j] <= 0x37:
                j += 1
            out.append(int(s[i:j], 8) & 0xFF)
            i = j
        elif c in (10, 13):  # line continuation
            i += 1
            if c == 13 and i < len(s) and s[i] == 10:
                i += 1
        else:
            out.append(c)
            i += 1
    return bytes(out)


def _hex_bytes(raw: bytes) -> bytes:
    h = bytes(ch for ch in raw[1:-1] if chr(ch) in "0123456789abcdefABCDEF")
    if len(h) % 2:
        h += b"0"
    return bytes.fromhex(h.decode("ascii"))


def _string_bytes(buf: bytes, tok: Token) -> bytes:
    raw = buf[tok.start : tok.end]
    return _lit_bytes(raw) if tok.kind is T.LSTRING else _hex_bytes(raw)


def _num(v: float) -> str:
    s = f"{v:.3f}".rstrip("0").rstrip(".")
    return s if s not in ("", "-0") else "0"


# --------------------------------------------------------------------------- the scan
@dataclass
class _State:
    font: str | None = None
    size: float = 0.0
    hscale: float = 1.0
    rise: float = 0.0
    leading: float = 0.0
    tc: float = 0.0
    tw: float = 0.0

    def clone(self) -> "_State":
        return _State(self.font, self.size, self.hscale, self.rise, self.leading, self.tc, self.tw)


def _apply(m: Matrix, x: float, y: float) -> tuple[float, float]:
    return m[0] * x + m[2] * y + m[4], m[1] * x + m[3] * y + m[5]


def _inside(regions: list[Region], x: float, y: float) -> bool:
    return any(l <= x <= r and b <= y <= t for l, b, r, t in regions)


@dataclass
class _ScanResult:
    content: bytes | None
    glyphs: int = 0
    whole: int = 0
    xcalls: list[tuple[str, Matrix]] = field(default_factory=list)


def _scan(buf: bytes, regions: list[Region], fonts_res, ctm0: Matrix) -> _ScanResult:
    tokens = tokenize(buf)
    cache: dict[str, _Font | None] = {}

    def font_of(name: str | None) -> _Font | None:
        if name is None:
            return None
        if name not in cache:
            fd = None
            try:
                if fonts_res is not None and ("/" + name) in fonts_res:
                    fd = fonts_res["/" + name]
            except Exception:
                fd = None
            cache[name] = _Font(fd) if fd is not None else None
        return cache[name]

    ctm = ctm0
    tm = tlm = IDENTITY
    st = _State()
    stack: list[tuple[Matrix, _State]] = []
    operands: list[Token] = []
    edits: list[tuple[int, int, bytes]] = []  # (start, end, replacement) in buf
    res = _ScanResult(None)
    op_start = None  # byte offset of the first operand of the current operator

    for tok in tokens:
        if tok.is_operand:
            if not operands:
                op_start = tok.start
            operands.append(tok)
            continue
        if tok.kind is not T.OPERATOR:
            operands = []
            continue
        op = tok.text
        if op == "q":
            stack.append((ctm, st.clone()))
        elif op == "Q":
            if stack:
                ctm, st = stack.pop()
        elif op == "cm" and len(operands) >= 6:
            ctm = mmul(tuple(t.number for t in operands[-6:]), ctm)  # type: ignore[arg-type]
        elif op == "BT":
            tm = tlm = IDENTITY
        elif op == "Tf" and len(operands) >= 2:
            st.font = operands[-2].text if operands[-2].kind is T.NAME else st.font
            st.size = operands[-1].number
        elif op == "Tc" and operands:
            st.tc = operands[-1].number
        elif op == "Tw" and operands:
            st.tw = operands[-1].number
        elif op == "Tz" and operands:
            st.hscale = operands[-1].number / 100.0
        elif op == "Ts" and operands:
            st.rise = operands[-1].number
        elif op == "TL" and operands:
            st.leading = operands[-1].number
        elif op == "Tm" and len(operands) >= 6:
            tm = tlm = tuple(t.number for t in operands[-6:])  # type: ignore[assignment]
        elif op in ("Td", "TD") and len(operands) >= 2:
            tx, ty = operands[-2].number, operands[-1].number
            if op == "TD":
                st.leading = -ty
            tlm = mmul((1, 0, 0, 1, tx, ty), tlm)
            tm = tlm
        elif op == "T*":
            tlm = mmul((1, 0, 0, 1, 0, -st.leading), tlm)
            tm = tlm
        elif op == "Do" and operands and operands[-1].kind is T.NAME:
            res.xcalls.append((operands[-1].text or "", ctm))
        elif op in ("Tj", "TJ", "'", '"'):
            prefix = b""
            if op in ("'", '"'):
                if op == '"' and len(operands) >= 3:
                    st.tw, st.tc = operands[0].number, operands[1].number
                    prefix = f"{_num(st.tw)} Tw {_num(st.tc)} Tc ".encode()
                tlm = mmul((1, 0, 0, 1, 0, -st.leading), tlm)
                tm = tlm
                prefix += b"T* "
            font = font_of(st.font)
            elements: list[tuple[str, object]] = []  # ("s", bytes) | ("n", float)
            for t in operands:
                if t.is_string:
                    elements.append(("s", _string_bytes(buf, t)))
                elif t.kind is T.NUMBER and op == "TJ":
                    elements.append(("n", t.number))
            trm = mmul(tm, ctm)
            fs, th = st.size, st.hscale
            if font is None or not font.ok or fs == 0 or th == 0:
                # cannot measure: the whole operator goes if its origin is in a region
                ox, oy = _apply(trm, 0, st.rise)
                if _inside(regions, ox, oy) or _touches(regions, trm, fs, th, elements):
                    edits.append((op_start if op_start is not None else tok.start, tok.end, prefix + b"[] TJ"))
                    res.whole += 1
                # the text matrix cannot be advanced either; later runs in this BT keep their own Td/Tm
                operands = []
                continue
            dx = 0.0
            out: list[tuple[str, object]] = []
            cut = 0
            cur = bytearray()
            for kind, val in elements:
                if kind == "n":
                    if cur:
                        out.append(("s", bytes(cur)))
                        cur = bytearray()
                    out.append(("n", val))
                    dx -= float(val) / 1000 * fs * th  # type: ignore[arg-type]
                    continue
                for code, raw in font.codes(val):  # type: ignore[arg-type]
                    w0 = font.width(code)
                    space = st.tw if (not font.two_byte and code == 32) else 0.0
                    adv = (w0 * fs + st.tc + space) * th
                    cx, cy = _apply(trm, dx + w0 * fs * th / 2, st.rise + 0.35 * fs)
                    if _inside(regions, cx, cy):
                        if cur:
                            out.append(("s", bytes(cur)))
                            cur = bytearray()
                        out.append(("n", -(adv / th) * 1000 / fs))
                        cut += 1
                    else:
                        cur.extend(raw)
                    dx += adv
            if cur:
                out.append(("s", bytes(cur)))
            if cut:
                parts = []
                for kind, val in out:
                    parts.append("<" + val.hex() + ">" if kind == "s" else _num(float(val)))  # type: ignore[union-attr]
                edits.append((op_start if op_start is not None else tok.start, tok.end,
                              prefix + ("[" + " ".join(parts) + "] TJ").encode()))
                res.glyphs += cut
            tm = mmul((1, 0, 0, 1, dx, 0), tm)
        operands = []

    if edits:
        edits.sort()
        out_b = bytearray()
        last = 0
        for s, e, rep in edits:
            if s < last:
                continue
            out_b += buf[last:s] + rep
            last = e
        out_b += buf[last:]
        res.content = bytes(out_b)
    return res


def _touches(regions: list[Region], trm: Matrix, fs: float, th: float, elements) -> bool:
    """A rough extent for an operator whose font cannot be measured: half an em per byte."""
    n = sum(len(v) for k, v in elements if k == "s")
    if n == 0 or fs == 0:
        return False
    for i in range(n):
        x, y = _apply(trm, (i + 0.5) * 0.5 * fs * th, 0.35 * fs)
        if _inside(regions, x, y):
            return True
    return False


def _walk(pdf, owner, data: bytes, ctm: Matrix, regions: list[Region], depth: int, parent_res):
    res = owner.get("/Resources", parent_res) if hasattr(owner, "get") else parent_res
    fonts = res.get("/Font") if res is not None else None
    r = _scan(data, regions, fonts, ctm)
    replaced: dict[str, object] = {}
    glyphs, whole = r.glyphs, r.whole
    if depth < _MAX_DEPTH and res is not None and "/XObject" in res:
        xobjs = res["/XObject"]
        for name, call_ctm in r.xcalls:
            key = "/" + name
            if key in replaced or key not in xobjs:
                continue
            xo = xobjs[key]
            if str(xo.get("/Subtype", "")) != "/Form":
                continue
            matrix: Matrix = tuple(float(v) for v in xo.get("/Matrix", IDENTITY))  # type: ignore[assignment]
            nb, g, w, child_replaced = _walk(pdf, xo, xo.read_bytes(), mmul(matrix, call_ctm), regions, depth + 1, res)
            glyphs += g
            whole += w
            if nb is None and not child_replaced:
                continue
            copy = flate_stream(pdf, nb if nb is not None else xo.read_bytes())
            for k, v in xo.items():
                if k not in _STREAM_ONLY_KEYS:
                    copy[k] = v
            if child_replaced:
                copy["/Resources"] = _private_resources(xo.get("/Resources", res), child_replaced)
            replaced[key] = copy
    return r.content, glyphs, whole, replaced


def redact_glyphs(pdf: pikepdf.Pdf, page: pikepdf.Page, regions: list[Region]) -> GlyphResult:
    """Cuts the glyphs whose centre lies in ``regions`` (user space) out of the page and its forms."""
    if not regions:
        return GlyphResult()
    data = page_content_bytes(page)
    res = _inherited(page.obj, "/Resources")
    new, glyphs, whole, replaced = _walk(pdf, page.obj, data, IDENTITY, regions, 0, res)
    if new is not None:
        page.obj["/Contents"] = flate_stream(pdf, new)
    if replaced:
        page.obj["/Resources"] = _private_resources(res, replaced)
    return GlyphResult(glyphs, whole)
