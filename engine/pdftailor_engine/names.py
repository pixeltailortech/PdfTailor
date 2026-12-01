"""Finding Chinese personal names in Taiwanese documents.

A name has no fixed shape, so every candidate carries the evidence it was found by and a
score from :mod:`twnames` (how common its surname and given-name characters are, minus a
penalty when it begins an ordinary word such as 林業 or 陳列):

* ``high`` — the document says it is a name: a label in front ("立約人：", "被告",
  "書記官"), a title behind ("先生", "律師", "經理"), an ID number right after it in
  brackets, a "姓名" table column, or a list ("王小明、陳美玲") that continues one of these.
* ``medium`` — nothing says so, but a common surname plus name-like characters stands
  alone between punctuation or next to words that go with people ("由…負責", "…表示").

Callers mask ``high`` names and ``medium`` ones scoring at least :data:`AUTO_SCORE` when
nobody reviews them; the review screen shows everything and lets the user decide.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from . import twnames as tw

AUTO_SCORE = 0.75  # a medium name this sure is masked without review
MIN_SCORE = 0.45  # below this a boundary-only candidate is not even offered

_CJK = r"[㐀-鿿豈-﫿]"
_CJK_RE = re.compile(_CJK)
_SP = " 　"
_DOTS = "·‧・．•"

# characters that end a name even though they are Chinese
_STOP = set("之的於為與及和等身電住地出性年手聯簽在是有已將或並請即")
_TITLES = (
    "先生", "小姐", "女士", "同學", "老師", "律師", "醫師", "法官", "檢察官", "書記官", "經理", "主任", "科長",
    "課長", "組長", "處長", "局長", "院長", "校長", "董事長", "總經理", "執行長", "教授", "博士", "碩士", "議員", "委員", "立委",
    "護理師", "社工師", "會計師", "建築師", "技師", "專員", "襄理", "協理", "副理", "店長", "隊長", "所長", "里長",
)
_TITLE_RE = re.compile("(?=(" + "|".join(sorted(_TITLES, key=len, reverse=True)) + "))")

_LABELS = "|".join([
    # forms and contracts
    r"姓\s*名", r"名\s*字", "中文姓名", "立約人", "立書人", "立切結書人", "申請人", "負責人", "聯絡人", "連絡人", "承辦人",
    "經辦人", "收件人", "寄件人", "被保險人", "要保人", "受益人", "受款人", r"戶\s*名", "持卡人", "代表人", "連帶保證人",
    "保證人", "借款人", "當事人", "委託人", "受託人", "監護人", "法定代理人", "緊急聯絡人", "配偶", "父親", "母親", "家長",
    "學生姓名", "員工姓名", "病患", "患者", "客戶", r"簽\s*名", "具結人", "證人", "出租人", "承租人", "買方", "賣方", "甲方",
    "乙方", "收款人", "付款人", "領款人", "填表人", "報案人", "切結人", "同意人", "陳情人", "檢舉人", "受訪者", "受文者",
    # court documents
    "再審原告", "再審被告", "原告", "被上訴人", "被告", "上訴人", "聲請人", "相對人", "再抗告人", "抗告人", "債務人", "債權人",
    "告訴人", "告發人", "鑑定人", "受刑人", "被害人", "自訴人", "參加人", "選任辯護人", "辯護人", "訴訟代理人", "代理人",
    "輔佐人", "受處分人", "被移送人", "移送人", "異議人", "審判長法官", "審判長", r"法\s*官", r"書\s*記\s*官", "檢察官",
    "司法事務官", "公證人", "調解委員",
    # titles written before the name
    "總經理", "經理", "主任", "科長", "課長", "組長", "處長", "局長", "院長", "校長", "董事長", "執行長", "教授", "老師", "導師",
    "醫師", "律師", "會計師", "專員", "職員", "員工", "會員", "學員", "學生", "用戶", "病人",
])
_SEP = r"\s*[：:]?\s*"
_LABEL_RE = re.compile("(?:" + _LABELS + r")(?:\s*[（(][^）)]{0,8}[）)])?" + _SEP)
_ABORIGINAL_RE = re.compile(_CJK + r"{1,6}(?:[" + _DOTS + "]" + _CJK + r"{1,8}){1,2}")
_ENGLISH_RE = re.compile(
    r"(?:英文(?:姓名|名字|名)|English\s*Name|Name\s*in\s*English|護照(?:英文)?姓名)\s*[：:]?\s*"
    r"([A-Z][A-Za-z'\-]+(?:\s*,\s*|\s+)[A-Z][A-Za-z'\-]+(?:[\s\-][A-Z][A-Za-z'\-]+)?)"
)
_ID_AFTER_RE = re.compile(r"\s*[（(]\s*(?:身[分份]證(?:字號|統一編號|號碼)?\s*[：:]?\s*)?[A-Za-z][1289A-Da-d]\d{8}")

# what may stand on either side of a name nobody labelled
_LEFT_OK = set("由與和及跟向對請經被讓交給據為即、，。；：:,（(「『【《 \t\n　")
_RIGHT_OK = set("、，。；：:,）)」』】》 \t\n　")
_RIGHT_WORDS = ("先生", "小姐", "女士", "等人", "等", "於", "表示", "說", "指出", "負責", "簽收", "簽名", "簽章", "蓋章", "同意",
                "稱", "為", "係", "與", "和", "及", "已", "將", "擔任", "前往", "辦理", "出席", "主持", "報告", "陳述", "聲請",
                "委任", "同學", "老師", "律師", "醫師", "經理", "主任", "協助", "處理", "參加", "提供", "確認", "填寫", "聯繫",
                "說明", "回覆", "簽署", "核准", "核定", "審核", "代理", "接任", "離職", "到職", "報到", "提出", "申請", "持有",
                "所有", "名下", "本人", "親自", "代表", "電話", "手機", "地址", "身分證")


@dataclass(frozen=True)
class NameHit:
    start: int
    end: int
    name: str  # without the spaces a form may put between the characters
    source: str
    score: float
    level: str  # "high" | "medium"


def split(name: str) -> tuple[str, str]:
    if name[:2] in tw.COMPOUND:
        return name[:2], name[2:]
    if name[:1] in tw.SURNAME_COUNT:
        return name[:1], name[1:]
    return "", name


def score(name: str) -> float:
    """How much ``name`` looks like a Taiwanese personal name, 0…1."""
    if not name or any(ch in _DOTS for ch in name):
        return 0.8 if name else 0.0  # aboriginal names come with their label
    sur, given = split(name)
    if not sur or not 1 <= len(given) <= 2:
        return 0.0
    ws = tw.surname_weight(sur)
    gw = [tw.given_weight(c) for c in given]
    if min(gw) == 0:
        return 0.0
    g = sum(gw) / len(gw)
    if given in tw.TOP_GIVEN:
        g = 1.15
    s = ws * g * (0.75 if len(given) == 1 else 1.0)
    if (name[:2] in tw.COMMON_WORDS or given in tw.COMMON_WORDS) and given not in tw.TOP_GIVEN:
        s *= 0.15  # "林業", "陳列"; but 張家豪 is a name whatever "張家" means
    return round(min(1.0, s), 3)


def _is_cjk(ch: str) -> bool:
    return bool(_CJK_RE.match(ch))


def _options(text: str, i: int, spaced: bool) -> list[tuple[int, str]]:
    """(end, name) for the names that could start at ``i``: surname + one or two characters."""
    n = len(text)
    out: list[tuple[int, str]] = []
    for slen in (2, 1):
        sur = text[i : i + slen]
        if len(sur) < slen or (slen == 2 and sur not in tw.COMPOUND) or (slen == 1 and sur not in tw.SURNAME_COUNT):
            continue
        j, chars = i + slen, sur
        for _ in range(2):
            k = j
            if spaced and k < n and text[k] in _SP and k + 1 < n and _is_cjk(text[k + 1]):
                k += 1
            if k >= n or not _is_cjk(text[k]) or text[k] in _STOP or text.startswith(_TITLES, k):
                break
            chars += text[k]
            j = k + 1
            out.append((j, chars))
        if out:
            break  # a compound surname wins over its first character
    return out


def _best(text: str, i: int, spaced: bool) -> tuple[int, str, float] | None:
    best = None
    for end, nm in _options(text, i, spaced):
        sc = score(nm)
        if sc > 0 and (best is None or sc > best[2] or (sc == best[2] and len(nm) > len(best[1]))):
            best = (end, nm, sc)
    return best


def _ending_at(text: str, e: int) -> tuple[int, str, float] | None:
    """The best name that ends right before ``e`` (a title, a bracket, a 、)."""
    best = None
    for size in (4, 3, 2):
        s = e - size
        if s < 0:
            continue
        for end, nm in _options(text, s, False):
            if end == e:
                sc = score(nm)
                if sc > 0 and (best is None or sc > best[2]):
                    best = (s, nm, sc)
    return best


def _right_ok(text: str, e: int) -> bool:
    return e >= len(text) or text[e] in _RIGHT_OK or text.startswith(_RIGHT_WORDS, e) or not _is_cjk(text[e])


def _left_ok(text: str, s: int) -> bool:
    return s == 0 or text[s - 1] in _LEFT_OK or not _is_cjk(text[s - 1])


def find_names(text: str) -> list[NameHit]:
    """Every name candidate in ``text`` (already folded to half-width), best evidence first."""
    hits: dict[tuple[int, int], NameHit] = {}

    def add(s: int, e: int, nm: str, source: str, sc: float, level: str) -> None:
        key = (s, e)
        old = hits.get(key)
        if old is None or (old.level != "high" and level == "high"):
            hits[key] = NameHit(s, e, nm, source, sc, level)

    # 1. a label in front
    for m in _LABEL_RE.finditer(text):
        i = m.end()
        label = re.sub(r"[\s：:]", "", re.split(r"[（(]", m.group())[0]) or m.group().strip()
        ab = _ABORIGINAL_RE.match(text, i)
        if ab and any(d in ab.group() for d in _DOTS):
            add(i, ab.end(), ab.group(), f"標籤「{label}」", 0.8, "high")
            continue
        b = _best(text, i, spaced=True)
        if b:
            end, nm, sc = b
            add(i, end, nm, f"標籤「{label}」", sc, "high" if sc >= 0.12 else "medium")
    for m in _ENGLISH_RE.finditer(text):
        add(m.start(1), m.end(1), m.group(1), "英文姓名欄", 0.8, "high")

    # 2. a title behind
    for m in _TITLE_RE.finditer(text):
        e = m.start()
        b = _ending_at(text, e) or (_ending_at(text, e - 1) if e > 0 and text[e - 1] in _SP else None)
        if b:
            s, nm, sc = b
            add(s, s + len(nm), nm, f"稱謂「{m.group(1)}」", sc, "high" if sc >= 0.4 else "medium")

    # 3. an ID number right after it, in brackets
    for m in _ID_AFTER_RE.finditer(text):
        b = _ending_at(text, m.start())
        if b:
            s, nm, sc = b
            add(s, m.start(), nm, "後接身分證字號", sc, "high" if sc >= 0.2 else "medium")

    # 4. a list continuing a name: 王小明、陳美玲、林志明
    changed = True
    while changed:
        changed = False
        for h in list(hits.values()):
            e = h.end
            if e < len(text) and text[e] in "、與和及":
                b = _best(text, e + 1, spaced=False)
                if b and (e + 1, b[0]) not in hits and _right_ok(text, b[0]) and b[2] >= 0.2:
                    add(e + 1, b[0], b[1], "與姓名並列", b[2], h.level if b[2] >= 0.3 else "medium")
                    changed = True
            s = h.start
            if s > 0 and text[s - 1] == "、":
                b = _ending_at(text, s - 1)
                if b and (b[0], s - 1) not in hits and _left_ok(text, b[0]) and b[2] >= 0.2:
                    add(b[0], s - 1, b[1], "與姓名並列", b[2], h.level if b[2] >= 0.3 else "medium")
                    changed = True

    # 5. nothing said: a likely name standing alone
    taken = [(h.start, h.end) for h in hits.values()]
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if (ch in tw.SURNAME_COUNT or text[i : i + 2] in tw.COMPOUND) and _left_ok(text, i) \
                and not any(a <= i < b for a, b in taken):
            for end, nm in sorted(_options(text, i, False), key=lambda o: -len(o[1])):
                if not _right_ok(text, end):
                    continue
                sc = score(nm)
                given = split(nm)[1]
                if len(given) == 1 and not text.startswith(_RIGHT_WORDS[:6], end):
                    sc *= 0.6  # a two-character "name" needs a title-like word behind it
                if sc >= MIN_SCORE:
                    add(i, end, nm, "姓名統計判斷", round(sc, 3), "medium")
                    i = end - 1
                break
        i += 1

    # overlapping candidates: the better evidence wins
    order = sorted(hits.values(), key=lambda h: (h.level != "high", -h.score, h.start))
    out: list[NameHit] = []
    for h in order:
        if all(h.end <= o.start or h.start >= o.end for o in out):
            out.append(h)
    return sorted(out, key=lambda h: h.start)


# --------------------------------------------------------------------------- known names
def _pattern(name: str) -> str:
    if re.fullmatch(r"[A-Za-z'\-, ]+", name):
        parts = [re.escape(p) for p in re.split(r"[\s,\-]+", name) if p]
        return r"(?<![A-Za-z])" + r"[\s,\-]*".join(parts) + r"(?![A-Za-z])"
    return r"[ 　]?".join(re.escape(c) for c in name if not c.isspace())


def find_known(text: str, names: dict[str, str], given_only: bool = False) -> list[tuple[int, int, str, str]]:
    """(start, end, name, source) for every place a confirmed name appears, spaced or not;
    with ``given_only`` also "小明" for 王小明 where it stands on its own."""
    out: list[tuple[int, int, str, str]] = []
    for name, source in sorted(names.items(), key=lambda kv: -len(kv[0])):
        if not name.strip():
            continue
        flags = re.IGNORECASE if re.search(r"[A-Za-z]", name) else 0
        for m in re.finditer(_pattern(name), text, flags):
            out.append((m.start(), m.end(), name, source))
        if given_only:
            sur, given = split(name)
            if sur and len(given) == 2:
                for m in re.finditer(re.escape(given), text):
                    s, e = m.start(), m.end()
                    if text[max(0, s - len(sur)) : s] == sur:
                        continue  # the full name, found above
                    if s > 0 and (text[s - 1] in tw.SURNAME_COUNT or text[max(0, s - 2) : s] in tw.COMPOUND):
                        continue  # 陳小明 is someone else
                    if _left_ok(text, s) or _right_ok(text, e):  # opted in: one clear edge is enough
                        out.append((s, e, name, "名字（簡稱）"))
    out.sort(key=lambda t: (t[0], -(t[1] - t[0])))
    kept: list[tuple[int, int, str, str]] = []
    for t in out:
        if not kept or t[0] >= kept[-1][1]:
            kept.append(t)
    return kept
