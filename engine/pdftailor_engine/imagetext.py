"""Image to text: OCR of a picture file, a pasted screenshot or a folder of scans.

The PDF pipeline (``scanpage``) rebuilds a page to edit it; here only the words are wanted,
so the image goes straight to the OCR engine and the lines it returns are put back in
reading order. Two texts come back:

* ``text`` keeps every printed line as a line (what the picture shows), with a blank line
  where the picture leaves a gap between blocks;
* ``merged`` joins the lines a paragraph wrapped onto (Chinese without a space, English
  with one), so the text can be pasted into a document and reflow.

Screenshots differ from scans in ways that matter to the detector: the text is small
(12–16 px at 96 dpi), the crop is tight against the first letters, and the background
may be dark. They are scaled up, given a margin and turned dark-on-light before reading.
"""

from __future__ import annotations

import os
import re
import statistics
from dataclasses import dataclass

import numpy as np

from .ocr.base import OcrLine

IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".jfif", ".bmp", ".tif", ".tiff", ".webp", ".gif")
MAX_SIDE = 6000  # a larger picture is scaled down first (an A4 page at 500 dpi is 5850 px)


def is_image(path: str) -> bool:
    return os.path.splitext(path)[1].lower() in IMAGE_EXTS


# --------------------------------------------------------------------------- loading
def load_frames(path: str) -> list[np.ndarray]:
    """Every frame of an image file as RGB (a multi-page TIFF gives several).

    The EXIF orientation is applied (phone photos are stored sideways) and transparency is
    laid on white, as a screenshot of a transparent window is seen.
    """
    from PIL import Image, ImageOps, ImageSequence

    try:
        im = Image.open(path)
    except Exception as ex:
        raise ValueError(f"無法讀取圖片：{os.path.basename(path)}（{type(ex).__name__}）") from ex
    frames: list[np.ndarray] = []
    with im:
        seq = [im] if getattr(im, "format", "") == "GIF" else ImageSequence.Iterator(im)  # a GIF: its first frame
        for fr in seq:
            fr = ImageOps.exif_transpose(fr)
            if fr.mode in ("RGBA", "LA", "PA") or (fr.mode == "P" and "transparency" in fr.info):
                fr = fr.convert("RGBA")
                bg = Image.new("RGBA", fr.size, (255, 255, 255, 255))
                fr = Image.alpha_composite(bg, fr)
            if fr.mode == "I;16" or fr.mode == "I":
                fr = fr.point(lambda v: v / 256).convert("L")
            frames.append(np.asarray(fr.convert("RGB")).copy())
    if not frames:
        raise ValueError(f"圖片沒有內容：{os.path.basename(path)}")
    return frames


_SHOWABLE = (".png", ".jpg", ".jpeg", ".jfif", ".bmp", ".gif")  # what the desktop shell decodes as stored


def display_images(path: str, frames: list[np.ndarray], tmp_png) -> list[str]:
    """One picture per frame, oriented the way the OCR saw it, for the shell to draw boxes on.

    The original file is used when it already looks like that (one frame, no EXIF
    rotation, a format WPF reads); otherwise each frame is written to a PNG from
    ``tmp_png(index)`` — a phone photo stored sideways would put every box in the wrong
    place, and WPF has no WebP or multi-page TIFF navigation of its own.
    """
    from PIL import Image

    orientation = 1
    try:
        with Image.open(path) as im:
            orientation = int(im.getexif().get(0x0112, 1) or 1)
    except Exception:
        pass
    if len(frames) == 1 and orientation == 1 and os.path.splitext(path)[1].lower() in _SHOWABLE:
        return [path]
    out = []
    for i, rgb in enumerate(frames):
        p = tmp_png(i + 1)
        Image.fromarray(rgb).save(p, compress_level=1)
        out.append(p)
    return out


# --------------------------------------------------------------------------- preparing
@dataclass
class Prepared:
    rgb: np.ndarray
    scale: float  # prepared px per original px
    pad: int  # margin added on every side, in prepared px
    inverted: bool


def prepare(rgb: np.ndarray) -> Prepared:
    """Scales small pictures up, adds a margin and turns light-on-dark text dark-on-light."""
    import cv2

    h, w = rgb.shape[:2]
    long_side = max(h, w)
    if long_side > MAX_SIDE:
        f = MAX_SIDE / long_side
    elif long_side < 700:
        f = 3.0  # a snip of a line or two
    elif long_side < 1800:
        f = 2.0  # a screenshot at 96 dpi: 12–16 px characters read better at twice the size
    else:
        f = 1.0
    img = rgb
    if f != 1.0:
        img = cv2.resize(rgb, (max(1, round(w * f)), max(1, round(h * f))),
                         interpolation=cv2.INTER_AREA if f < 1 else cv2.INTER_CUBIC)

    gray = cv2.cvtColor(img, cv2.COLOR_RGB2GRAY)
    inverted = False
    if float(np.median(gray)) < 110:  # dark mode: light text on a dark background
        img = 255 - img
        gray = 255 - gray
        inverted = True

    # the detector misses letters that touch the edge of a tightly cropped snip
    pad = max(16, round(0.02 * max(img.shape[:2])))
    edge = np.concatenate([img[0], img[-1], img[:, 0], img[:, -1]])
    colour = tuple(int(v) for v in np.median(edge, axis=0))
    img = cv2.copyMakeBorder(img, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=colour)
    return Prepared(np.ascontiguousarray(img), f, pad, inverted)


def to_original(lines: list[OcrLine], p: Prepared) -> list[OcrLine]:
    """Line boxes from prepared-image pixels back to the picture's own pixels.

    Commas and colons beside Chinese become the full-width forms (Tesseract reads them as
    ASCII), as the scanned-page pipeline does.
    """
    from .scanpage import cjk_punctuation

    k = 1.0 / p.scale
    out = []
    for l in lines:
        out.append(OcrLine(cjk_punctuation(l.text), (l.x - p.pad) * k, (l.y - p.pad) * k, l.w * k, l.h * k, l.confidence))
    return out


# --------------------------------------------------------------------------- layout
def _wide(ch: str) -> bool:
    o = ord(ch)
    return (0x2E80 <= o <= 0x9FFF or 0xAC00 <= o <= 0xD7AF or 0xF900 <= o <= 0xFAFF
            or 0xFE30 <= o <= 0xFE4F or 0xFF00 <= o <= 0xFFEF or 0x3000 <= o <= 0x303F
            or 0x20000 <= o <= 0x2FFFF)


def join_text(a: str, b: str) -> str:
    """``b`` appended to ``a`` as the same flowing text."""
    a, b = a.rstrip(), b.lstrip()
    if not a or not b:
        return a + b
    if _wide(a[-1]) or _wide(b[0]):
        return a + b
    if a[-1] == "-" and len(a) > 1 and a[-2].isalpha() and b[0].islower():
        return a[:-1] + b  # "conver-" + "sion"
    if a[-1] in "/-([{" or b[0] in ".,;:!?)]}%":
        return a + b
    return a + " " + b


_MARKER = re.compile(
    r"^(?:[•·‧・●○■□◆◇▪▫◦‣⁃▶►➢➤✓✔☑☐※★☆\-–—*]\s*"  # bullets
    r"|\(?\d{1,3}[.)、．]\s*|[（(]\d{1,3}[)）]"  # 1. 1) (1)
    r"|[一二三四五六七八九十百]+[、．.]|[（(][一二三四五六七八九十]+[)）]"  # 一、 （一）
    r"|[A-Za-z][.)]\s+|第[一二三四五六七八九十百\d]+[條章節款項])"
)


@dataclass
class _Row:
    items: list[OcrLine]

    @property
    def x0(self) -> float:
        return min(l.x for l in self.items)

    @property
    def x1(self) -> float:
        return max(l.x + l.w for l in self.items)

    @property
    def top(self) -> float:
        return min(l.y for l in self.items)

    @property
    def bottom(self) -> float:
        return max(l.y + l.h for l in self.items)

    @property
    def h(self) -> float:
        return statistics.median(l.h for l in self.items)

    @property
    def cy(self) -> float:
        return (self.top + self.bottom) / 2

    def text(self) -> str:
        out = ""
        prev: OcrLine | None = None
        for l in self.items:
            t = l.text.strip()
            if prev is None:
                out = t
            else:
                gap = l.x - (prev.x + prev.w)
                # columns or a form's label and value: a tab survives a paste into Excel/Word
                out = out + "\t" + t if gap > 1.8 * max(l.h, prev.h) else join_text(out, t)
            prev = l
        return out


def _rows(lines: list[OcrLine]) -> list[_Row]:
    lines = sorted((l for l in lines if l.text.strip()), key=lambda l: (l.y + l.h / 2, l.x))
    rows: list[_Row] = []
    for l in lines:
        cy = l.y + l.h / 2
        best = None
        for r in rows[-4:]:  # rows are built top to bottom: only the latest can take it
            overlap = min(r.bottom, l.y + l.h) - max(r.top, l.y)
            if overlap >= 0.5 * min(r.h, l.h) and abs(r.cy - cy) <= 0.6 * max(r.h, l.h):
                best = r
        if best is None:
            rows.append(_Row([l]))
        else:
            best.items.append(l)
            best.items.sort(key=lambda i: i.x)
    rows.sort(key=lambda r: r.cy)
    return rows


def layout(lines: list[OcrLine]) -> tuple[str, str]:
    """(text with the picture's line breaks, text with wrapped lines joined into paragraphs)."""
    rows = _rows(lines)
    if not rows:
        return "", ""
    hs = [r.h for r in rows]
    hmed = statistics.median(hs)
    pitches = [b.cy - a.cy for a, b in zip(rows, rows[1:])]
    usual = [p for p in pitches if 0.8 * hmed <= p <= 2.6 * hmed]
    base = statistics.median(usual) if usual else 1.5 * hmed

    # blocks: runs of rows at the usual line pitch
    blocks: list[list[_Row]] = [[rows[0]]]
    for a, b in zip(rows, rows[1:]):
        pitch = b.cy - a.cy
        size_jump = max(a.h, b.h) > 1.35 * min(a.h, b.h)  # a heading above body text
        if pitch > 1.45 * base and pitch > 1.6 * max(a.h, b.h) or size_jump:
            blocks.append([b])
        else:
            blocks[-1].append(b)

    plain: list[str] = []
    merged: list[str] = []
    for blk in blocks:
        plain.append("\n".join(r.text() for r in blk))
        left = min(r.x0 for r in blk)
        right = max(r.x1 for r in blk)
        paras: list[str] = []
        cur = ""
        in_item = False  # the paragraph being built is a list item (its wrapped lines hang)
        for i, r in enumerate(blk):
            t = r.text()
            if i == 0:
                cur, in_item = t, bool(_MARKER.match(t))
                continue
            prev = blk[i - 1]
            h = max(prev.h, r.h)
            starts_new = (
                "\t" in t or "\t" in cur  # a table row stays a row
                or prev.x1 < right - 2.2 * h  # the previous line stopped short: its paragraph ended
                or not in_item and r.x0 > left + 1.2 * h and r.x0 > prev.x0 + 1.2 * h  # first-line indent
                or bool(_MARKER.match(t))  # a list item
            )
            if starts_new:
                paras.append(cur)
                cur, in_item = t, bool(_MARKER.match(t))
            else:
                cur = join_text(cur, t)
        paras.append(cur)
        merged.append("\n".join(paras))
    return "\n\n".join(plain), "\n\n".join(merged)
