"""Finding personal data (個資) in text: Taiwanese identifiers, contact details, names.

Every detector returns character spans of the text it was given. Formats with a check
digit (national ID, resident certificate, credit card, business number) are validated, so
a ten-character code that merely looks like an ID is left alone. Values without a fixed
format — bank accounts, passports, birthdays, names — are only taken after a label that
says what they are ("帳號：", "出生日期", "立約人"), or, in a table, under a column
header that does (see :func:`column_type`).

Text is compared after folding full-width ASCII (Ａ１２３) to half-width, one character for
one character, so spans index the original string.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

TYPES: dict[str, str] = {
    "name": "姓名",
    "id": "身分證／居留證",
    "mobile": "手機",
    "phone": "市話",
    "email": "Email",
    "address": "地址",
    "birthday": "出生日期",
    "card": "信用卡",
    "bank": "銀行帳號",
    "passport": "護照號碼",
    "nhi": "健保卡號",
    "ubn": "統一編號",
    "plate": "車牌",
    "custom": "自訂關鍵字",
}
DEFAULT_TYPES = ["name", "id", "mobile", "phone", "email", "address", "birthday", "card", "bank", "passport", "nhi"]


@dataclass(frozen=True)
class Hit:
    type: str
    start: int
    end: int
    text: str

    @property
    def label(self) -> str:
        return TYPES.get(self.type, self.type)


# --------------------------------------------------------------------------- folding
_FOLD = {c: c - 0xFEE0 for c in range(0xFF01, 0xFF5F)}
_FOLD[0x3000] = 0x20
_FOLD[0x2010] = _FOLD[0x2011] = _FOLD[0x2012] = _FOLD[0x2013] = _FOLD[0x2212] = 0x2D  # dashes
_FOLD[0xFE63] = 0x2D


def fold(text: str) -> str:
    """Full-width ASCII and dashes to plain ASCII; the length never changes."""
    return text.translate(_FOLD)


# --------------------------------------------------------------------------- check digits
_ID_LETTER = {c: v for c, v in zip("ABCDEFGHJKLMNPQRSTUVXYWZIO", range(10, 36))}


def tw_id_valid(s: str) -> bool:
    """National ID (A123456789), new resident certificate (A800000014) and the old one (AB12345678)."""
    s = s.upper()
    if len(s) != 10 or s[0] not in _ID_LETTER:
        return False
    head = _ID_LETTER[s[0]]
    if s[1].isdigit():
        if s[1] not in "1289" or not s[2:].isdigit():
            return False
        second = int(s[1])
    elif s[1] in "ABCD":  # old resident certificate: the second letter counts by its last digit
        if not s[2:].isdigit():
            return False
        second = _ID_LETTER[s[1]] % 10
    else:
        return False
    digits = [head // 10, head % 10, second] + [int(c) for c in s[2:]]
    weights = [1, 9, 8, 7, 6, 5, 4, 3, 2, 1, 1]
    return sum(d * w for d, w in zip(digits, weights)) % 10 == 0


def luhn_valid(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def ubn_valid(s: str) -> bool:
    """統一編號 (8 digits); the 2023 rule (divisible by 5) also accepts the old ones (by 10)."""
    if len(s) != 8 or not s.isdigit():
        return False
    total = 0
    for d, w in zip(s, (1, 2, 1, 2, 1, 2, 4, 1)):
        p = int(d) * w
        total += p // 10 + p % 10
    if total % 5 == 0:
        return True
    return s[6] == "7" and (total + 1) % 5 == 0


# --------------------------------------------------------------------------- patterns
_CJK = r"[㐀-鿿豈-﫿]"
_SEP = r"\s*[：:]?\s*"

_SURNAMES_2 = "歐陽 司馬 諸葛 上官 司徒 東方 皇甫 夏侯 尉遲 公孫 慕容 長孫 宇文 范姜 張簡 張廖 簡廖 周黃 江謝".split()
_SURNAMES = set(
    "陳林黃張李王吳劉蔡楊許鄭謝洪郭邱曾廖賴徐周葉蘇莊呂江何蕭羅高潘簡朱鍾游彭詹胡施沈余盧梁趙顏柯翁魏孫戴范方宋鄧杜傅侯曹薛丁卓阮馬董温溫唐藍石蔣古紀姚連馮歐程湯黃田康姜白汪鄒尤巫鐘黎涂龔嚴韓袁金童陸夏柳凃邵錢伍倪溫于譚駱熊任甘秦顧毛章史官萬俞雷粘饒張闕凌崔尹孔辛武辜陶段龍韋葛池孟褚殷麥賀賈莫文管關向包丘梅華利裴樊房全佘左花鄞鮑耿成符鄔明植邢屠祝湛冷郝喬卜邴麻鄺"
)
_NAME_STOP = set("君之的於為與及和等身電住地出性年手聯簽在是有已將或並請、，。；：:,.() （）「」\n\t ")
_NAME_STOP2 = ("先生", "小姐", "女士", "同學", "老師", "醫師", "律師", "經理", "主任", "科長", "董事", "君")

_NAME_LABELS = (
    r"姓\s*名|名\s*字|立約人|立書人|申請人|負責人|聯絡人|連絡人|承辦人|收件人|寄件人|被保險人|要保人|受益人|受款人|戶\s*名|"
    r"持卡人|代表人|保證人|借款人|當事人|委託人|受託人|監護人|法定代理人|緊急聯絡人|配偶|父親|母親|家長|學生姓名|員工姓名|"
    r"病患|患者|客戶|簽\s*名|具結人|證人|出租人|承租人|買方|賣方|甲方|乙方|經辦人|收款人|付款人|領款人|填表人|報案人"
)

_RE_ID = re.compile(r"(?<![A-Za-z0-9])[A-Za-z](?:[12890]\d{8}|[A-Da-d]\d{8})(?![A-Za-z0-9])")
_RE_MOBILE = re.compile(r"(?<![\d+])(?:\+?886[-\s]?|0)9\d{2}[-\s]?\d{3}[-\s]?\d{3}(?!\d)")
_RE_PHONE = re.compile(
    r"(?<![\d+])(?:\(0\d{1,2}\)\s?|\+?886[-\s]?\d{1,2}[-\s]|0[2-8]\d{0,2}[-\s])\d{3,4}[-\s]?\d{3,4}"
    r"(?:\s?(?:#|轉|分機|ext\.?|EXT\.?)\s?\d{1,6})?(?!\d)"
)
_RE_PHONE_CTX = re.compile(r"(?:電\s*話|TEL|Tel|tel|傳\s*真|FAX|Fax|室\s*話|市\s*話|住家電話|聯絡電話)" + _SEP + r"(0[2-8]\d{7,8})(?!\d)")
_RE_EMAIL = re.compile(r"(?<![\w.+-])[\w.+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)+(?![\w-])")
_RE_CARD = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])")
_RE_BANK = re.compile(r"(?:帳\s*號|帳\s*戶|戶\s*頭|匯款帳號|存款帳號|銀行帳號|Account(?:\s*No\.?)?)" + _SEP + r"((?:\(?\d{3}\)?[-\s]?)?\d[\d-]{7,19}\d)(?![\d])")
_RE_PASSPORT = re.compile(r"護照(?:號碼|號)?" + _SEP + r"([A-Za-z]{0,2}\d{7,9})(?![\dA-Za-z])")
_RE_NHI = re.compile(r"健保(?:卡)?(?:號碼|卡號|號)" + _SEP + r"(\d{4}\s?\d{4}\s?\d{4})(?!\d)")
_RE_UBN = re.compile(r"(?<!\d)\d{8}(?!\d)")
_RE_UBN_CTX = re.compile(r"(?:統一編號|統編|營利事業統一編號)" + _SEP + r"(\d{8})(?!\d)")
_RE_PLATE = re.compile(r"(?<![A-Za-z0-9-])(?:[A-Za-z]{2,3}-\d{3,4}|\d{3,4}-[A-Za-z]{2,3})(?![A-Za-z0-9-])")
_DATE = r"(?:民國\s*)?\d{2,4}\s*[年/.\-]\s*\d{1,2}\s*[月/.\-]\s*\d{1,2}\s*日?"
_RE_BIRTH = re.compile(r"(?:出生(?:年月日|日期|日)?|生\s*日|生日|出生於|DOB|Date of Birth|Birthday|Birth Date)" + _SEP + "(" + _DATE + ")")

_ROAD = r"(?:" + _CJK + r"{1,8}?(?:路|街|大道)(?:[一二三四五六七八九十\d]+段)?)"
_NUM_TAIL = r"\s*(?:\d+\s*巷)?\s*(?:\d+\s*弄)?\s*(?:\d+\s*衖)?\s*\d+(?:\s*之\s*\d+)?\s*號(?:\s*之\s*\d+)?(?:\s*\d+\s*樓(?:\s*之\s*\d+)?)?(?:\s*[A-Za-z\d]+\s*室)?"
_RE_ADDR = re.compile(
    r"(?:\d{3}(?:\d{2,3})?\s*)?(?:[臺台]灣省?)?"
    r"(?:" + _CJK + r"{1,3}[縣市]\s*(?:" + _CJK + r"{1,4}?[鄉鎮市區]\s*)?|" + _CJK + r"{1,4}?[鄉鎮區]\s*)"
    r"(?:" + _CJK + r"{1,4}?[村里]\s*)?(?:\d+\s*鄰\s*)?"
    r"(?:" + _ROAD + _NUM_TAIL + r"|" + _CJK + r"{1,6}?[村里]" + _NUM_TAIL + r")"
)
_RE_ADDR_CTX = re.compile(r"(?:地\s*址|住\s*址|戶籍(?:地址)?|通訊(?:地址|處)|居住地|送達地址)" + _SEP + "(" + _ROAD + _NUM_TAIL + ")")

_RE_NAME_LABEL = re.compile("(?:" + _NAME_LABELS + r")(?:\s*[（(][^）)]{0,8}[）)])?" + _SEP)
_RE_HONORIFIC = re.compile(r"(?=(?:先生|小姐|女士))")


def _name_at(text: str, i: int) -> int:
    """Length of a Chinese name starting at ``i`` (0 if none): a surname and one or two
    given-name characters, stopping before words that cannot be part of a name."""
    n = len(text)
    if i < n - 1 and text[i : i + 2] in _SURNAMES_2:
        base = 2
    elif i < n and text[i] in _SURNAMES:
        base = 1
    else:
        return 0
    k = base
    while (k < base + 2 and i + k < n and re.match(_CJK, text[i + k]) and text[i + k] not in _NAME_STOP
           and not text.startswith(_NAME_STOP2, i + k)):
        k += 1
    if k == base:
        return 0
    # "王小明身分證…": a three-character name followed by more Chinese is still three characters;
    # but "王小" + "姐" was caught by the stop list above.
    return k


def _add(hits: list[Hit], kind: str, text: str, start: int, end: int) -> None:
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    if end > start:
        hits.append(Hit(kind, start, end, text[start:end]))


def find(text: str, types: list[str] | None = None, terms: list[str] | None = None) -> list[Hit]:
    """Personal data in ``text``: non-overlapping hits in reading order.

    ``types`` are keys of :data:`TYPES` (default :data:`DEFAULT_TYPES`); ``terms`` are
    words to mask wherever they appear (names the rules cannot know, case numbers…).
    """
    want = set(DEFAULT_TYPES if types is None else types)
    t = fold(text)
    hits: list[Hit] = []

    if terms:
        for term in sorted({x.strip() for x in terms if x and x.strip()}, key=len, reverse=True):
            ft = fold(term)
            for m in re.finditer(re.escape(ft), t, flags=re.IGNORECASE):
                _add(hits, "custom", text, m.start(), m.end())
    if "id" in want:
        for m in _RE_ID.finditer(t):
            if tw_id_valid(m.group()):
                _add(hits, "id", text, m.start(), m.end())
    if "email" in want:
        for m in _RE_EMAIL.finditer(t):
            _add(hits, "email", text, m.start(), m.end())
    if "card" in want:
        for m in _RE_CARD.finditer(t):
            digits = re.sub(r"\D", "", m.group())
            if 13 <= len(digits) <= 19 and digits[0] in "3456" and luhn_valid(digits):
                _add(hits, "card", text, m.start(), m.end())
    if "mobile" in want:
        for m in _RE_MOBILE.finditer(t):
            _add(hits, "mobile", text, m.start(), m.end())
    if "phone" in want:
        for m in _RE_PHONE.finditer(t):
            if len(re.sub(r"\D", "", m.group())) >= 9:
                _add(hits, "phone", text, m.start(), m.end())
        for m in _RE_PHONE_CTX.finditer(t):
            _add(hits, "phone", text, m.start(1), m.end(1))
    if "bank" in want:
        for m in _RE_BANK.finditer(t):
            if len(re.sub(r"\D", "", m.group(1))) >= 8:
                _add(hits, "bank", text, m.start(1), m.end(1))
    if "passport" in want:
        for m in _RE_PASSPORT.finditer(t):
            _add(hits, "passport", text, m.start(1), m.end(1))
    if "nhi" in want:
        for m in _RE_NHI.finditer(t):
            _add(hits, "nhi", text, m.start(1), m.end(1))
    if "ubn" in want:
        for m in _RE_UBN_CTX.finditer(t):
            if ubn_valid(m.group(1)):
                _add(hits, "ubn", text, m.start(1), m.end(1))
    if "plate" in want:
        for m in _RE_PLATE.finditer(t):
            if re.search(r"[A-Za-z]", m.group()) and re.search(r"\d", m.group()):
                _add(hits, "plate", text, m.start(), m.end())
    if "birthday" in want:
        for m in _RE_BIRTH.finditer(t):
            _add(hits, "birthday", text, m.start(1), m.end(1))
    if "address" in want:
        for m in _RE_ADDR.finditer(t):
            _add(hits, "address", text, m.start(), m.end())
        for m in _RE_ADDR_CTX.finditer(t):
            _add(hits, "address", text, m.start(1), m.end(1))
    if "name" in want:
        for m in _RE_NAME_LABEL.finditer(t):
            k = _name_at(t, m.end())
            if k:
                _add(hits, "name", text, m.end(), m.end() + k)
        for m in _RE_HONORIFIC.finditer(t):
            e = m.start()  # "王小明先生": try the longest name that ends right before the title
            for size in (4, 3, 2):
                s = e - size
                if s >= 0 and _name_at(t, s) == size:
                    _add(hits, "name", text, s, e)
                    break
    return _resolve(hits)


# the more specific detector wins where two claim the same characters
_PRIORITY = {k: i for i, k in enumerate(["custom", "id", "email", "card", "mobile", "nhi", "passport", "bank", "ubn",
                                         "birthday", "address", "phone", "plate", "name"])}


def _resolve(hits: list[Hit]) -> list[Hit]:
    hits = sorted(hits, key=lambda h: (_PRIORITY.get(h.type, 99), -(h.end - h.start), h.start))
    taken: list[Hit] = []
    for h in hits:
        clash = [o for o in taken if h.start < o.end and o.start < h.end]
        if not clash:
            taken.append(h)
        elif h.type == "address" and all(o.type in ("phone", "plate", "name") for o in clash):
            # an address swallowing a "number": the address is the real thing
            taken = [o for o in taken if o not in clash] + [h]
    return sorted(taken, key=lambda h: h.start)


# --------------------------------------------------------------------------- table columns
_COLUMN = [
    ("name", re.compile(r"^(?:" + _NAME_LABELS + r"|姓名|名字|中文姓名|英文姓名|聯絡人姓名|Name|NAME|name)$")),
    ("birthday", re.compile(r"^(?:出生(?:年月日|日期)?|生日|Birthday|DOB)$")),
    ("address", re.compile(r"^(?:地址|住址|戶籍地址|通訊地址|居住地址|聯絡地址|Address)$")),
    ("phone", re.compile(r"^(?:電話|聯絡電話|住家電話|市話|室話|傳真|Tel|TEL|Phone)$")),
    ("mobile", re.compile(r"^(?:手機|行動電話|手機號碼|Mobile)$")),
    ("bank", re.compile(r"^(?:帳號|帳戶|銀行帳號|匯款帳號|存款帳號|Account)$")),
    ("passport", re.compile(r"^(?:護照號碼|護照號|護照)$")),
    ("nhi", re.compile(r"^(?:健保卡號|健保號碼)$")),
    ("id", re.compile(r"^(?:身分證(?:字號|號碼|統一編號)?|身份證(?:字號|號碼)?|居留證(?:號碼)?|ID)$")),
    ("email", re.compile(r"^(?:E-?mail|e-?mail|EMAIL|電子郵件|電子信箱|信箱)$")),
]


def column_type(header: str, types: list[str] | None = None) -> str | None:
    """The kind of personal data a table column holds, judged from its header cell."""
    want = set(DEFAULT_TYPES if types is None else types)
    h = re.sub(r"[\s：:*＊]", "", fold(header))
    for kind, rx in _COLUMN:
        if kind in want and rx.match(h):
            return kind
    return None


def looks_like_value(kind: str, cell: str) -> bool:
    """A cell under a personal-data header that is a value, not a note like "無" or "同上"."""
    c = cell.strip()
    if not c or c in ("無", "同上", "-", "—", "N/A", "n/a", "NA", "略", "免填"):
        return False
    if kind == "name":
        return bool(re.fullmatch(r"(?:" + _CJK + r"{2,4}|[A-Za-z][A-Za-z .,'-]{1,40})", c))
    return len(c) >= 4


# --------------------------------------------------------------------------- masking text
def mask_char(ch: str) -> str:
    if ch.isspace():
        return ch
    return "＊" if _wide(ch) else "*"


def _wide(ch: str) -> bool:
    o = ord(ch)
    return 0x2E80 <= o <= 0x9FFF or 0xAC00 <= o <= 0xD7AF or 0xF900 <= o <= 0xFAFF or 0xFF00 <= o <= 0xFFEF or 0x3000 <= o <= 0x303F


def mask_text(text: str, hits: list[Hit]) -> str:
    """Every character of every hit replaced by ＊ (wide) or * (narrow), so the layout keeps its width."""
    chars = list(text)
    for h in hits:
        for i in range(h.start, h.end):
            chars[i] = mask_char(chars[i])
    return "".join(chars)


def context(text: str, hit: Hit, hits: list[Hit], width: int = 12) -> str:
    """A little text around the hit, every hit in it masked: where it was, without what it was."""
    a, b = max(0, hit.start - width), min(len(text), hit.end + width)
    near = [h for h in hits if h.start < b and a < h.end]
    shown = mask_text(text, near)[a:b].replace("\n", " ").replace("\t", " ")
    return ("…" if a > 0 else "") + shown + ("…" if b < len(text) else "")
