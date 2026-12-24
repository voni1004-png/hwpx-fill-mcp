"""Korean personal-information detection and masking for HWPX text.

Adapted from the tablegate-mcp PII module (same portfolio, MIT) and extended for
free-form Korean document text: label-gated resident numbers without separators,
birth dates, passport and driver-licence numbers, and bank accounts gated by
nearby words such as 계좌/은행/입금.

Only masked previews are ever returned to callers; raw matched text stays local.
"""

from __future__ import annotations

import datetime as _dt
import re
from dataclasses import dataclass

PII_TYPES = (
    "kr_rrn",
    "kr_frn",
    "kr_mobile",
    "kr_landline",
    "email",
    "kr_bank_account",
    "credit_card",
    "kr_passport",
    "kr_driver_license",
    "kr_birth_date",
    "kr_brn",
)
# Personal identifiers by default; business registration numbers are opt-in.
DEFAULT_TYPES = tuple(t for t in PII_TYPES if t != "kr_brn")

CONF_RANK = {"low": 0, "medium": 1, "high": 2}


@dataclass
class Finding:
    start: int
    end: int
    type: str
    confidence: str


def rrn_check_digit(d: list[int]) -> int:
    w = [2, 3, 4, 5, 6, 7, 8, 9, 2, 3, 4, 5]
    s = sum(a * b for a, b in zip(d[:12], w))
    return (11 - s % 11) % 10


def frn_check_digit(d: list[int]) -> int:
    w = [2, 3, 4, 5, 6, 7, 8, 9, 2, 3, 4, 5]
    s = sum(a * b for a, b in zip(d[:12], w))
    return (13 - s % 11) % 10


def brn_checksum_ok(d: list[int]) -> bool:
    w = [1, 3, 7, 1, 3, 7, 1, 3, 5]
    s = sum(a * b for a, b in zip(d[:9], w)) + (d[8] * 5) // 10
    return (10 - s % 10) % 10 == d[9]


def luhn_ok(num: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(num)):
        x = int(ch)
        if i % 2 == 1:
            x *= 2
            if x > 9:
                x -= 9
        total += x
    return total % 10 == 0


def _card_brand_ok(num: str) -> bool:
    n = len(num)
    if num[0] == "4":
        return n in (13, 16, 19)
    p2 = int(num[:2])
    p4 = int(num[:4])
    if 51 <= p2 <= 55 or 2221 <= p4 <= 2720:
        return n == 16
    if p2 in (34, 37):
        return n == 15
    if 3528 <= p4 <= 3589:
        return 16 <= n <= 19
    if num.startswith("6011") or 644 <= int(num[:3]) <= 649 or p2 == 65:
        return 16 <= n <= 19
    if p2 == 62:
        return 16 <= n <= 19
    if 300 <= int(num[:3]) <= 305 or p2 == 36 or 38 <= p2 <= 39:
        return 14 <= n <= 19
    return False


def _valid_birth(yy: int, mm: int, dd: int, century: int) -> _dt.date | None:
    try:
        d = _dt.date(century + yy, mm, dd)
    except ValueError:
        return None
    return d if d <= _dt.date.today() else None


def _digits(s: str) -> list[int]:
    return [int(c) for c in s if c.isdigit()]


_NB = r"(?<!\d)(?<!\d[\-])"
_RRN_RE = re.compile(r"(?<![0-9A-Za-z])(\d{6})([\- ]?)(\d{7})(?![0-9A-Za-z])")
_BRN_RE = re.compile(r"(?<!\d)(\d{3})-(\d{2})-(\d{5})(?!\d)")
_MOBILE_RE = re.compile(
    _NB + r"(?:(?:\+?82)[\- .]?\(?0?\)?[\- .]?|0)1[016789](?:[\- .]?)\d{3,4}(?:[\- .]?)\d{4}(?!\d)"
)
_LANDLINE_RE = re.compile(
    _NB + r"(?:\(0(?:2|3[1-3]|4[1-4]|5[1-5]|6[1-4]|70|50\d)\)[\- .]?|0(?:2|3[1-3]|4[1-4]|5[1-5]|6[1-4]|70|50\d)([\- .]))\d{3,4}(?:[\- .])\d{4}(?!\d)"
)
_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9\-]{0,61}[A-Za-z0-9])?)*\.[A-Za-z]{2,24}(?![A-Za-z0-9\-])"
)
_CARD_RE = re.compile(_NB + r"\d(?:[ \-]?\d){12,18}(?!\d)(?!-\d)")
_PASSPORT_RE = re.compile(r"(?<![0-9A-Za-z])[MSRODmsrod](?:\d{8}|\d{3}[A-Za-z]\d{4})(?![0-9A-Za-z])")
_PASSPORT_LABEL_RE = re.compile(r"여권|passport", re.IGNORECASE)
_LICENSE_RE = re.compile(r"(?<![\d가-힣])(?:\d{2}|서울|부산|경기|경기남부|경기북부|강원|충북|충남|전북|전남|경북|경남|제주|대구|인천|광주|대전|울산|세종)-\d{2}-\d{6}-\d{2}(?!\d)")
_BIRTH_RE = re.compile(
    r"(?<!\d)((?:19|20)\d{2})\s*(?:[./\-]|년)\s*(\d{1,2})\s*(?:[./\-]|월)\s*(\d{1,2})\s*일?(?!\d)"
)
_BIRTH_LABEL_RE = re.compile(r"생년월일|생일|출생")
_ACCOUNT_RE = re.compile(_NB + r"\d{2,6}(?:-\d{2,8}){1,4}(?!\d)(?!-\d)|(?<!\d)\d{10,16}(?!\d)")
_ACCOUNT_CTX_RE = re.compile(r"계좌|입금|예금주|은행(?!나무)|(?:농협|국민|신한|우리|하나|기업|새마을|우체국|수협)(?=\s*은행|\s*[:：]?\s*\d)|카카오뱅크|케이뱅크|토스뱅크")
_RRN_LABEL_RE = re.compile(r"주민|등록번호|식별번호|외국인")
_FILE_EXT_TLDS = {"png", "jpg", "jpeg", "gif", "csv", "txt", "json", "pdf", "zip", "svg", "md", "hwpx", "xlsx"}


def _overlaps(a: Finding, b: Finding) -> bool:
    return a.start < b.end and b.start < a.end


def _near_before(text: str, start: int, rx: re.Pattern[str], window: int = 14) -> bool:
    return bool(rx.search(text[max(0, start - window) : start]))


def scan_text(value: str, context: str = "", types: set[str] | None = None) -> list[Finding]:
    """Return non-overlapping PII spans in ``value``.

    ``context`` is extra surrounding text (e.g. the whole table row or the
    previous paragraph) used only for label gating.
    """
    if not value or len(value) > 200_000:
        return []
    want = set(types) if types else set(DEFAULT_TYPES)
    found: list[Finding] = []

    def add(s: int, e: int, t: str, c: str) -> None:
        if t in want:
            found.append(Finding(s, e, t, c))

    if "email" in want:
        for m in _EMAIL_RE.finditer(value):
            local = m.group(0).split("@", 1)[0]
            tld = m.group(0).rsplit(".", 1)[-1].lower()
            if local.startswith(".") or local.endswith(".") or ".." in local or tld in _FILE_EXT_TLDS:
                continue
            add(m.start(), m.end(), "email", "high")

    if want & {"kr_rrn", "kr_frn"}:
        for m in _RRN_RE.finditer(value):
            front, sep, back = m.group(1), m.group(2), m.group(3)
            d = _digits(front + back)
            g = d[6]
            if g in (1, 2, 5, 6):
                century = 1900
            elif g in (3, 4, 7, 8):
                century = 2000
            elif g in (9, 0):
                century = 1800
            else:
                continue
            birth = _valid_birth(d[0] * 10 + d[1], d[2] * 10 + d[3], d[4] * 10 + d[5], century)
            if birth is None:
                continue
            is_frn = g in (5, 6, 7, 8)
            kind = "kr_frn" if is_frn else "kr_rrn"
            ok = (frn_check_digit(d) if is_frn else rrn_check_digit(d)) == d[12]
            labeled = _near_before(value, m.start(), _RRN_LABEL_RE) or bool(_RRN_LABEL_RE.search(context))
            if sep:
                conf = "high" if ok else "medium"
            else:
                if not labeled:
                    continue  # bare 13-digit numbers without a label are usually not IDs
                conf = "high" if ok else "medium"
            add(m.start(), m.end(), kind, conf)

    if "kr_brn" in want:
        for m in _BRN_RE.finditer(value):
            d = _digits(m.group(0))
            if d[0] == 0 or (d[3] == 0 and d[4] == 0):
                continue
            if brn_checksum_ok(d):
                add(m.start(), m.end(), "kr_brn", "high")

    if "kr_mobile" in want:
        for m in _MOBILE_RE.finditer(value):
            txt = m.group(0)
            digits = "".join(c for c in txt if c.isdigit())
            intl = txt.startswith("+") or txt.startswith("82")
            national = digits[2:] if intl and digits.startswith("82") else digits
            if not national.startswith("0"):
                national = "0" + national
            if national.startswith("010") and len(national) != 11:
                continue
            if not (10 <= len(national) <= 11):
                continue
            seps = {c for c in txt if c in "-. "}
            if len(seps) > 1 and not intl:
                continue
            add(m.start(), m.end(), "kr_mobile", "high" if (seps or national.startswith("010")) else "medium")

    if "kr_landline" in want:
        for m in _LANDLINE_RE.finditer(value):
            add(m.start(), m.end(), "kr_landline", "high")

    if "credit_card" in want:
        for m in _CARD_RE.finditer(value):
            txt = m.group(0)
            num = re.sub(r"[ \-]", "", txt)
            if not (13 <= len(num) <= 19) or len(set(num)) == 1:
                continue
            if not luhn_ok(num) or not _card_brand_ok(num):
                continue
            add(m.start(), m.end(), "credit_card", "high" if re.search(r"[ \-]", txt) else "medium")

    if "kr_passport" in want:
        for m in _PASSPORT_RE.finditer(value):
            if _near_before(value, m.start(), _PASSPORT_LABEL_RE, 16) or _PASSPORT_LABEL_RE.search(context):
                add(m.start(), m.end(), "kr_passport", "high")

    if "kr_driver_license" in want:
        for m in _LICENSE_RE.finditer(value):
            add(m.start(), m.end(), "kr_driver_license", "high")

    if "kr_birth_date" in want:
        for m in _BIRTH_RE.finditer(value):
            y, mo, dd = int(m.group(1)), int(m.group(2)), int(m.group(3))
            try:
                b = _dt.date(y, mo, dd)
            except ValueError:
                continue
            if b > _dt.date.today():
                continue
            if _near_before(value, m.start(), _BIRTH_LABEL_RE, 12) or _BIRTH_LABEL_RE.search(context):
                add(m.start(), m.end(), "kr_birth_date", "medium")

    if "kr_bank_account" in want:
        for m in _ACCOUNT_RE.finditer(value):
            txt = m.group(0)
            nd = sum(c.isdigit() for c in txt)
            if not (10 <= nd <= 16):
                continue
            if "-" in txt and re.fullmatch(r"\d{4}-\d{2}-\d{2}", txt):
                continue
            before = value[max(0, m.start() - 24) : m.start()]
            before_ext = value[max(0, m.start() - 24) : m.end()]  # includes the number so 'bank name + digits' hints match
            if not (_ACCOUNT_CTX_RE.search(before_ext) or _ACCOUNT_CTX_RE.search(context)):
                continue
            if "-" not in txt and not (_ACCOUNT_CTX_RE.search(before_ext) or _ACCOUNT_CTX_RE.search(context)):
                continue
            add(m.start(), m.end(), "kr_bank_account", "high" if _ACCOUNT_CTX_RE.search(before_ext) else "medium")

    prio = {t: i for i, t in enumerate(PII_TYPES)}
    found.sort(key=lambda f: (-CONF_RANK[f.confidence], -(f.end - f.start), prio[f.type], f.start))
    kept: list[Finding] = []
    for f in found:
        if any(_overlaps(f, k) for k in kept):
            continue
        kept.append(f)
    kept.sort(key=lambda f: f.start)
    return kept


def mask_value(text: str, kind: str) -> str:
    """Return a masked form that keeps the shape but hides identifying digits."""
    d = "".join(c for c in text if c.isdigit())
    if kind in ("kr_rrn", "kr_frn"):
        return "******-*******" if "-" in text else "*" * 13
    if kind in ("kr_mobile", "kr_landline"):
        if kind == "kr_mobile":
            m = re.search(r"0?1[016789]", d)
            prefix = m.group(0) if m else "01*"
        else:
            prefix = "02" if d.startswith("02") else d[:3]
        return f"{prefix}-****-****"
    if kind == "kr_bank_account":
        return "*" * max(len(d) - 2, 4) + d[-2:] if len(d) >= 4 else "****"
    if kind == "email":
        local, _, domain = text.partition("@")
        labels = domain.split(".")
        tld = labels[-1] if len(labels) > 1 else ""
        return f"{local[:1]}***@***{('.' + tld) if tld else ''}"
    if kind == "credit_card":
        return "****-****-****-****"
    if kind == "kr_passport":
        return f"{text[0]}{'*' * (len(text) - 1)}"
    if kind == "kr_driver_license":
        return "**-**-******-**"
    if kind == "kr_birth_date":
        return "****-**-**"
    if kind == "kr_brn":
        return "***-**-*****"
    return "*" * len(text)
