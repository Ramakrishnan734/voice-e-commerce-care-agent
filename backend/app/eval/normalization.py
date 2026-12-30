"""Offline normalization, Unicode-safe tokenization, and leakage helpers for M29 eval."""

import re
import unicodedata
from typing import Literal

ScriptBucket = Literal["tamil_script", "latin_only", "mixed_script"]

# Bounded synthetic ID regex (rejects 5+ digit IDs such as ORD-90010).
_SYNTHETIC_ID_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9])(?:ord|cmp|ref)[\s_-]?9\d{3}(?![A-Za-z0-9])"
)
_CANONICAL_ID_ANY_RE = re.compile(
    r"(?i)(?<![a-z0-9])(ord|cmp|ref)[\s_-]*(\d{3,6})(?![a-z0-9])"
)
_CANONICAL_ID_TOKEN_RE = re.compile(r"(?i)(?<![a-z0-9])(?:ord|cmp|ref)-\d{3,6}(?![a-z0-9])")
_ORDER_ID_EXTRACT_RE = re.compile(r"(?i)(?<![a-z0-9])ord[\s_-]?(\d{3,6})(?![a-z0-9])")
_REFUND_ID_EXTRACT_RE = re.compile(r"(?i)(?<![a-z0-9])ref[\s_-]?(\d{3,6})(?![a-z0-9])")
_TICKET_ID_EXTRACT_RE = re.compile(r"(?i)(?<![a-z0-9])cmp[\s_-]?(\d{3,6})(?![a-z0-9])")
_DECIMAL_NUMBER_RE = re.compile(r"(?<![a-z0-9-])\d+\.\d+(?![a-z0-9-])")
_NUMBER_EXTRACT_RE = re.compile(r"(?<![a-z0-9-])\d+(?:\.\d+)?(?![a-z0-9-])")
_GROUPING_COMMA_RE = re.compile(r"(?<=\d),(?=(?:\d{2},|\d{3},)*\d{3}(?:\b|\.))")
_RS_CURRENCY_RE = re.compile(r"\brs\.(?=\s*\d)|\brs(?=\s+\d)")
_RUPEE_WORD_RE = re.compile(r"\brupees?\b|\broobai?\b")
_TAMIL_RUPEE_RE = re.compile(r"(?<![\u0b80-\u0bff])ரூபாய்(?![\u0b80-\u0bff])")
_TAMIL_CHAR_RE = re.compile(r"[\u0b80-\u0bff]")
_LATIN_WORD_RE = re.compile(r"[A-Za-z]+")
_SYNTHETIC_MOBILE_RE = re.compile(r"(?<!\d)(555010\d{4})(?!\d)")

_SPOKEN_DIGITS: dict[str, str] = {
    "zero": "0",
    "oh": "0",
    "one": "1",
    "two": "2",
    "three": "3",
    "four": "4",
    "five": "5",
    "six": "6",
    "seven": "7",
    "eight": "8",
    "nine": "9",
}

# Explicit, auditable Romanized Tamil orthographic spelling equivalents only.
# Zero identity no-ops, zero currency tokens already normalized by normalize_text_basic(),
# and zero semantic/grammatical collisions (e.g., no 'yen'->'en', 'irukka'->'irukku', 'vandhuru'->'vandhuchu').
TANGLISH_VARIANT_MAP: dict[str, str] = {
    "iruku": "irukku",
    "irukey": "irukku",
    "pana": "panna",
    "panunga": "pannunga",
    "pannungalen": "pannunga",
    "pananum": "pannanum",
    "panren": "pannuren",
    "panidunga": "pannidunga",
    "solunga": "sollunga",
    "varla": "varala",
    "varale": "varala",
    "ayiduchu": "aagiduchu",
    "aayiduchu": "aagiduchu",
    "aagidichi": "aagiduchu",
    "agiduchu": "aagiduchu",
    "aagudhu": "aaguthu",
    "agudhu": "aaguthu",
    "yenga": "enga",
    "yenna": "enna",
    "yenakku": "enakku",
    "kudunga": "kodunga",
    "kuduthuten": "koduthuten",
    "vandhuduchu": "vandhuchu",
    "vanthuchu": "vandhuchu",
    "eppa": "eppo",
    "yeppoh": "eppo",
    "agala": "aagala",
    "mudiyale": "mudiyala",
    "kedaikala": "kidaikala",
    "thappa": "thappu",
    "thappana": "thappu",
    "intha": "indha",
    "inaiku": "innaiku",
    "inum": "innum",
    "color": "colour",
    "madhiri": "maari",
    "pakathu": "pakkathu",
    "ketadhu": "kettadhu",
    "parunga": "paarunga",
    "anupunga": "anuppunga",
    "kita": "kitta",
    "yarum": "yaarum",
    "sari": "seri",
    "vangina": "vaangina",
    "munadi": "munnadi",
    "apram": "appuram",
    "nyabagam": "nyaabagam",
    "ana": "aana",
    "nalla": "nallaa",
}


def normalize_unicode_nfc(text: str) -> str:
    """Return NFC-normalized Unicode string."""
    return unicodedata.normalize("NFC", text)


def _is_tamil_or_combining(ch: str) -> bool:
    code = ord(ch)
    if 0x0B80 <= code <= 0x0BFF:
        return True
    return unicodedata.category(ch) in ("Mn", "Mc")


def has_tamil_script(text: str) -> bool:
    """Return True if text contains any Tamil Unicode code point (U+0B80..U+0BFF)."""
    return bool(_TAMIL_CHAR_RE.search(text))


def has_non_id_latin_prose(text: str) -> bool:
    """Return True if text contains ASCII Latin letters outside bounded synthetic IDs."""
    cleaned = _SYNTHETIC_ID_RE.sub(" ", text)
    return bool(_LATIN_WORD_RE.search(cleaned))


def detect_script_bucket(text: str) -> ScriptBucket:
    """Classify text into tamil_script, mixed_script, or latin_only (ignoring synthetic IDs)."""
    tamil = has_tamil_script(text)
    latin = has_non_id_latin_prose(text)
    if tamil and latin:
        return "mixed_script"
    if tamil:
        return "tamil_script"
    return "latin_only"


def normalize_text_basic(text: str) -> str:
    """Deterministic NFC, ASCII-lowercase, currency/decimal/ID-canonicalized normalization.

    Preserves Tamil Unicode letters and combining marks (`Mn`/`Mc`), decimal numbers
    (`1499.50`), Indian/Western grouped digits (`1,00,000` -> `100000`), and canonical
    hyphenated identifiers (`ord-9001`, `cmp-9001`, `ref-9001`). ISO dates (`2027-01-04`)
    split on hyphens into `2027 01 04`.
    """
    s = normalize_unicode_nfc(text)
    s = s.replace("₹", " inr ")
    while _GROUPING_COMMA_RE.search(s):
        s = _GROUPING_COMMA_RE.sub("", s)
    s = s.lower()
    s = _RS_CURRENCY_RE.sub("inr ", s)
    s = _RUPEE_WORD_RE.sub("inr", s)
    s = _TAMIL_RUPEE_RE.sub(" inr ", s)
    # Canonicalize IDs and isolate from attached Tamil/Latin case suffixes (e.g., ORD-9001க்கு or ORD-9001-ku).
    s = _CANONICAL_ID_ANY_RE.sub(r" \1-\2 ", s)

    protected: dict[str, str] = {}

    def _stash(match: re.Match[str]) -> str:
        key = f"\x00tok{len(protected)}\x00"
        protected[key] = match.group(0).lower()
        return f" {key} "

    s = _CANONICAL_ID_TOKEN_RE.sub(_stash, s)
    s = _DECIMAL_NUMBER_RE.sub(_stash, s)

    out_chars: list[str] = []
    for ch in s:
        if ch == "\x00" or ch.isalnum() or _is_tamil_or_combining(ch):
            out_chars.append(ch)
        else:
            out_chars.append(" ")
    cleaned = "".join(out_chars)

    for key, original in protected.items():
        cleaned = cleaned.replace(key, original)

    return " ".join(cleaned.split())


def tokenize_multilingual(text: str) -> list[str]:
    """Tokenize NFC Tamil/Tanglish/English text without splitting Tamil combining marks."""
    normalized = normalize_text_basic(text)
    if not normalized:
        return []
    return normalized.split(" ")


def normalize_text_tanglish(text: str) -> str:
    """Apply basic normalization plus scoped Tanglish orthographic canonicalization."""
    tokens = tokenize_multilingual(text)
    mapped = [TANGLISH_VARIANT_MAP.get(tok, tok) for tok in tokens]
    return " ".join(mapped)


def skeletonize_for_leakage(text: str) -> str:
    """Replace synthetic IDs, mobiles, and standalone numbers with placeholders for leakage checks."""
    s = normalize_text_tanglish(text)
    s = re.sub(r"(?<![a-z0-9])ord-\d{3,6}(?![a-z0-9])", "<ORD>", s)
    s = re.sub(r"(?<![a-z0-9])cmp-\d{3,6}(?![a-z0-9])", "<CMP>", s)
    s = re.sub(r"(?<![a-z0-9])ref-\d{3,6}(?![a-z0-9])", "<REF>", s)
    s = _SYNTHETIC_MOBILE_RE.sub("<MOB>", s)
    s = _NUMBER_EXTRACT_RE.sub("<NUM>", s)
    return " ".join(s.split())


def _extract_spoken_mobiles(tokens: list[str], *, synthetic_only: bool = True) -> list[str]:
    found: list[str] = []
    run: list[str] = []
    for tok in tokens:
        if tok in _SPOKEN_DIGITS:
            run.append(_SPOKEN_DIGITS[tok])
            if len(run) == 10:
                candidate = "".join(run)
                if not synthetic_only or candidate.startswith("555010"):
                    found.append(candidate)
                run = []
        else:
            run = []
    return found


def extract_critical_tokens(text: str) -> dict[str, list[str]]:
    """Extract normalized IDs, synthetic mobiles, and standalone numbers from text."""
    basic = normalize_text_basic(text)
    order_ids = sorted({f"ORD-{m}" for m in _ORDER_ID_EXTRACT_RE.findall(basic)})
    refund_ids = sorted({f"REF-{m}" for m in _REFUND_ID_EXTRACT_RE.findall(basic)})
    ticket_ids = sorted({f"CMP-{m}" for m in _TICKET_ID_EXTRACT_RE.findall(basic)})
    mobiles = set(_SYNTHETIC_MOBILE_RE.findall(basic))
    mobiles.update(_extract_spoken_mobiles(basic.split(), synthetic_only=True))

    stripped = _CANONICAL_ID_TOKEN_RE.sub(" ", basic)
    stripped = _SYNTHETIC_MOBILE_RE.sub(" ", stripped)
    numbers = sorted(set(_NUMBER_EXTRACT_RE.findall(stripped)))
    return {
        "order_ids": order_ids,
        "refund_ids": refund_ids,
        "ticket_ids": ticket_ids,
        "mobile_numbers": sorted(mobiles),
        "numbers": numbers,
    }
