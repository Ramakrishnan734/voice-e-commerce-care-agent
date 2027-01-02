"""Defense-in-depth redaction, structured safety checks, CSV/JSON serialization, and atomic IO."""

from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path
import re
import tempfile
from typing import Any, Iterable, Optional

from app.benchmark.contracts import (
    ISO_DATE_RE,
    RUN_ID_RE,
    SHA256_RE,
    TIMESTAMP_UTC_RE,
    GIT_REV_RE,
    BenchmarkReport,
    validate_iso_date_str,
    validate_timestamp_utc_str,
)
from app.core.logging import mask_mobile_number
from app.eval.quality import scan_text_for_pii

MAX_ARTIFACT_BYTES = 5 * 1024 * 1024  # 5 MiB UTF-8 byte cap on JSON and CSV exports

_ANSI_ESCAPE_RE = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\))"
)
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")
_MULTI_WS_RE = re.compile(r"\s+")

# Strictly linear O(n) composable value fragments using possessive quantifiers (zero backtracking, preserves JSON closures).
_GLUED_TAIL_ANY = r"""(?:[^\s,;}\]]++|[}\]]++(?=[^\s,;&}\]])[^\s,;}\]]*+)*+"""
_GLUED_TAIL_KV = r"""(?:[^&\s#,;}\]]++|[}\]]++(?=[^&\s#,;}\]])[^&\s#,;}\]]*+)*+"""
_REDACTED_RUN_ANY = r"""\[REDACTED(?:_OTP)?\]\]*+""" + _GLUED_TAIL_ANY
_REDACTED_RUN_KV = r"""\[REDACTED(?:_OTP)?\]\]*+""" + _GLUED_TAIL_KV
_QUOTED_DQ_ANY = r'"(?:\\[\s\S]|[^"\\])*+(?:\\)?(?:"' + _GLUED_TAIL_ANY + r")?"
_QUOTED_SQ_ANY = r"'(?:\\[\s\S]|[^'\\])*+(?:\\)?(?:'" + _GLUED_TAIL_ANY + r")?"
_QUOTED_DQ_KV = r'"(?:\\[\s\S]|[^"\\])*+(?:\\)?(?:"' + _GLUED_TAIL_KV + r")?"
_QUOTED_SQ_KV = r"'(?:\\[\s\S]|[^'\\])*+(?:\\)?(?:'" + _GLUED_TAIL_KV + r")?"
_VAL_ANY = (
    r"""(?:"""
    + _QUOTED_DQ_ANY
    + r"""|"""
    + _QUOTED_SQ_ANY
    + r"""|"""
    + _REDACTED_RUN_ANY
    + r"""|[^\s,;"'}\]]++"""
    + _GLUED_TAIL_ANY
    + r""")"""
)
_VAL_KV_EQ = (
    r"""(?:"""
    + _QUOTED_DQ_KV
    + r"""|"""
    + _QUOTED_SQ_KV
    + r"""|"""
    + _REDACTED_RUN_KV
    + r"""|[^&\s#"',;}\]]++"""
    + _GLUED_TAIL_KV
    + r""")"""
)
_AUTH_PARAM_ITEM = r"[A-Za-z0-9._-]++=" + _VAL_ANY
_AUTH_PARAM_LIST = _AUTH_PARAM_ITEM + r"(?:\s*+,\s*+" + _AUTH_PARAM_ITEM + r")*+"
_KV_SCHEME_PREFIX = r"(?:(?i:bearer|basic|token|digest|apikey)\s++)?"
_KV_KEY_NAMES = (
    r"(?:[a-z0-9_-]{1,32}[_-]api[_-]?key|api[_-]?key|apikey|key|token|"
    r"access_token|refresh_token|id_token|auth_token|twilio_auth_token|auth|"
    r"client_secret|secret_key|otp_secret_key|secret|password|passwd|credential|signature)"
)
_JSON_UNQUOTED_KEY_NAMES = (
    r"(?:[a-z0-9_-]{1,32}[_-]api[_-]?key|api[_-]?key|apikey|token|"
    r"access_token|refresh_token|id_token|auth_token|twilio_auth_token|auth|"
    r"client_secret|secret_key|otp_secret_key|secret|password|passwd|credential|signature)"
)
# Linear O(n) credential-shaped token (never combine with global (?i)!):
# - quoted string (incl. escaped quotes, unclosed quote, post-quote glued suffix), OR
# - >=5 delimiter-bounded chars containing digit or symbol [: = _ + / -], OR
# - >=5 delimiter-bounded chars containing [a-z] AND an uppercase [A-Z] at index >= 1
#   (catches AbCdEf, mySecret, dXNlcjpwYXNz while excluding TitleCase prose like Budget/Streaming/Header and ALLCAPS).
_CRED_TOKEN_PAT = (
    r"""(?:"""
    + _QUOTED_DQ_ANY
    + r"""|"""
    + _QUOTED_SQ_ANY
    + r"""|(?:(?=[^\s,;"'}\]]*[\d:=_+/-])|(?=[^\s,;"'}\]]*[a-z])(?=[^\s,;"'}\]][^\s,;"'}\]]*[A-Z]))[^\s,;"'}\]]{5,})"""
)
_SCHEME_TRAILING_TOK = r"""(?:""" + _CRED_TOKEN_PAT + r"""|[^\s,;"'}\]]{8,})"""
_BARE_CRED_VALUE = (
    r"(?:"
    + _REDACTED_RUN_ANY
    + r"|\[REDACTED(?!\])[^\s,;" + '"' + r"'}\]]*+\]?+"
    + _GLUED_TAIL_ANY
    + r"|"
    + _CRED_TOKEN_PAT
    + r")"
)
# Paired-quote strict [REDACTED] negative lookaheads:
# Rejects [REDACTED]], [REDACTED]leaked, [REDACTED]"leaked, [REDACTED (unclosed), and single/multi-char glued punctuation suffixes.
# Allows clean [REDACTED] followed by whitespace/delimiter or trailing closing punctuation run (incl. }]/];) before whitespace/delimiter/EOF.
_CLEAN_TAIL = r"""(?:[\s,;&]|[:.)}]++(?:\]++(?=[\s,;&]|$)|(?=[\s,;&]|$))|$)"""
_CLEAN_QUOTED_TAIL = r"""(?:[\s,;&]|[:.)}\]]++(?=[\s,;&]|$)|$)"""
_CLEAN_KV_TAIL = r"""(?:[&\s#,;]|[:.)}]++(?:\]++(?=[&\s#,;]|$)|(?=[&\s#,;]|$))|$)"""
_CLEAN_KV_QUOTED_TAIL = r"""(?:[&\s#,;]|[:.)}\]]++(?=[&\s#,;]|$)|$)"""

_CLEAN_REDACTED_LA = (
    r"""(?!(?:"\[REDACTED\]"|'\[REDACTED\]')"""
    + _CLEAN_QUOTED_TAIL
    + r"""|\[REDACTED\]"""
    + _CLEAN_TAIL
    + r""")"""
)
_CLEAN_KV_REDACTED_LA = (
    r"""(?!(?:"\[REDACTED\]"|'\[REDACTED\]')"""
    + _CLEAN_KV_QUOTED_TAIL
    + r"""|\[REDACTED\]"""
    + _CLEAN_KV_TAIL
    + r""")"""
)
_CLEAN_AUTH_REDACTED_LA = (
    r"""(?!(?:(?:[A-Za-z0-9._-]+\s+)?(?:"\[REDACTED\]"|'\[REDACTED\]')"""
    + _CLEAN_QUOTED_TAIL
    + r"""|(?:[A-Za-z0-9._-]+\s+)?\[REDACTED\]"""
    + _CLEAN_TAIL
    + r"""))"""
)

# Auth-scheme-aware header rule MUST run BEFORE generic header/key rules (M30-G2-H1, G2R3-L4, M30-P9-H1, P9R2-H1/H2/M2).
_AUTH_HEADER_REDACT_RE = re.compile(
    r"""(?i)\b(authorization|proxy-authorization)\s*[:=]\s*"""
    + _CLEAN_AUTH_REDACTED_LA
    + r"""(?:(?:[A-Za-z0-9._-]+\s+)?(?:"""
    + _AUTH_PARAM_LIST
    + r"""|"""
    + _VAL_ANY
    + r"""))"""
)
_AUTH_HEADER_DETECT_RE = re.compile(
    r"""(?i)\b(authorization|proxy-authorization)\s*[:=]\s*"""
    + _CLEAN_AUTH_REDACTED_LA
    + r"""(?:(?:[A-Za-z0-9._-]+\s+)?(?:"""
    + _AUTH_PARAM_LIST
    + r"""|"""
    + _VAL_ANY
    + r"""))"""
)
# Redact/detect trailing credential-shaped/quoted tokens or auth-params after [REDACTED] (no global (?i)!).
# Exclude immediately following header labels so adjacent "Authorization: [REDACTED]" is preserved (M30-P9R5-L2).
_NEXT_HEADER_LABEL_LA = (
    r"""(?!(?i:authorization|proxy-authorization|xi-api-key|x-api-key|x-goog-api-key|api-subscription-key)\s*[:=])"""
)
_REDACTED_CRED_AFTER_REDACT_RE = re.compile(
    r"""\b((?i:authorization|proxy-authorization)\s*[:=]\s*(?:(?i:bearer|basic|token|digest|apikey)\s+["']?\[REDACTED\]['"]?(?=\s+"""
    + _NEXT_HEADER_LABEL_LA
    + _SCHEME_TRAILING_TOK
    + r""")|(?:[A-Za-z0-9._-]+\s+)?["']?\[REDACTED\]['"]?(?=\s+"""
    + _NEXT_HEADER_LABEL_LA
    + _CRED_TOKEN_PAT
    + r"""))|\b(?i:bearer|apikey)\s+["']?\[REDACTED\]['"]?(?=\s+"""
    + _NEXT_HEADER_LABEL_LA
    + _SCHEME_TRAILING_TOK
    + r"""))(?:\s+"""
    + _NEXT_HEADER_LABEL_LA
    + _SCHEME_TRAILING_TOK
    + r""")+"""
)
_REDACTED_CRED_AFTER_DETECT_RE = re.compile(
    r"""\b(?:(?i:authorization|proxy-authorization)\s*[:=]\s*(?:(?i:bearer|basic|token|digest|apikey)\s+["']?\[REDACTED\]['"]?\s+"""
    + _NEXT_HEADER_LABEL_LA
    + _SCHEME_TRAILING_TOK
    + r"""|(?:[A-Za-z0-9._-]+\s+)?["']?\[REDACTED\]['"]?\s+"""
    + _NEXT_HEADER_LABEL_LA
    + _CRED_TOKEN_PAT
    + r""")|(?i:bearer|apikey)\s+["']?\[REDACTED\]['"]?\s+"""
    + _NEXT_HEADER_LABEL_LA
    + _SCHEME_TRAILING_TOK
    + r""")"""
)
_REDACTED_AUTH_PARAM_AFTER_REDACT_RE = re.compile(
    r"""\b((?i:authorization|proxy-authorization)\s*[:=]\s*(?:[A-Za-z0-9._-]+\s+)?["']?\[REDACTED\]['"]?|(?i:digest)\s+["']?\[REDACTED\]['"]?)(?:\s*+,\s*+"""
    + _AUTH_PARAM_ITEM
    + r""")+"""
)
_REDACTED_AUTH_PARAM_AFTER_DETECT_RE = re.compile(
    r"""\b(?:(?i:authorization|proxy-authorization)\s*[:=]\s*(?:[A-Za-z0-9._-]+\s+)?["']?\[REDACTED\]['"]?|(?i:digest)\s+["']?\[REDACTED\]['"]?)\s*+,\s*+"""
    + _AUTH_PARAM_ITEM
)
_OTHER_HEADER_REDACT_RE = re.compile(
    r"""(?i)\b(xi-api-key|x-api-key|x-goog-api-key|api-subscription-key)\s*([:=])\s*"""
    + _CLEAN_REDACTED_LA
    + _VAL_ANY
)
_OTHER_HEADER_DETECT_RE = re.compile(
    r"""(?i)\b(xi-api-key|x-api-key|x-goog-api-key|api-subscription-key)\s*[:=]\s*"""
    + _CLEAN_REDACTED_LA
    + _VAL_ANY
)
_KV_SECRET_REDACT_RE = re.compile(
    r"""(?i)((?<![A-Za-z0-9_-])["']?"""
    + _KV_KEY_NAMES
    + r"""["']?\s*=\s*)"""
    + _CLEAN_KV_REDACTED_LA
    + _KV_SCHEME_PREFIX
    + r"""(?:"""
    + _AUTH_PARAM_LIST
    + r"""|"""
    + _VAL_KV_EQ
    + r""")"""
)
_KV_SECRET_DETECT_RE = re.compile(
    r"""(?i)(?<![A-Za-z0-9_-])["']?"""
    + _KV_KEY_NAMES
    + r"""["']?\s*=\s*"""
    + _CLEAN_KV_REDACTED_LA
    + _KV_SCHEME_PREFIX
    + r"""(?:"""
    + _AUTH_PARAM_LIST
    + r"""|"""
    + _VAL_KV_EQ
    + r""")"""
)
_JSON_KV_SECRET_REDACT_RE = re.compile(
    r"""(?i)((?:\b"""
    + _JSON_UNQUOTED_KEY_NAMES
    + r"""\s*:\s*|["']"""
    + _KV_KEY_NAMES
    + r"""["']\s*:\s*))"""
    + _CLEAN_REDACTED_LA
    + _KV_SCHEME_PREFIX
    + r"""(?:"""
    + _AUTH_PARAM_LIST
    + r"""|"""
    + _VAL_ANY
    + r""")"""
)
_JSON_KV_SECRET_DETECT_RE = re.compile(
    r"""(?i)(?:\b"""
    + _JSON_UNQUOTED_KEY_NAMES
    + r"""\s*:\s*|["']"""
    + _KV_KEY_NAMES
    + r"""["']\s*:\s*)"""
    + _CLEAN_REDACTED_LA
    + _KV_SCHEME_PREFIX
    + r"""(?:"""
    + _AUTH_PARAM_LIST
    + r"""|"""
    + _VAL_ANY
    + r""")"""
)
# Bare auth schemes redacted/detected regardless of max_chars (M30-P9-H1, P9R2-H1/L1).
# Do NOT add global (?i) on _BARE_CRED_SCHEME_* so mixed-case lookahead stays case-sensitive.
_BARE_STRICT_SCHEME_REDACT_RE = re.compile(
    r"""(?i)\b(bearer|apikey)\s+""" + _CLEAN_REDACTED_LA + _VAL_ANY
)
_BARE_STRICT_SCHEME_DETECT_RE = re.compile(
    r"""(?i)\b(?:bearer|apikey)\s+""" + _CLEAN_REDACTED_LA + _VAL_ANY
)
_BARE_CRED_SCHEME_REDACT_RE = re.compile(
    r"""\b((?i:basic|token|digest))\s+"""
    + _CLEAN_REDACTED_LA
    + r"""(?:"""
    + _AUTH_PARAM_LIST
    + r"""|"""
    + _BARE_CRED_VALUE
    + r""")"""
)
_BARE_CRED_SCHEME_DETECT_RE = re.compile(
    r"""\b(?i:basic|token|digest)\s+"""
    + _CLEAN_REDACTED_LA
    + r"""(?:"""
    + _AUTH_PARAM_LIST
    + r"""|"""
    + _BARE_CRED_VALUE
    + r""")"""
)
# Alphanumeric lookbehind + min payload length 8 avoids redacting words like task_1 or disk-12.
_TOKEN_PREFIX_RE = re.compile(
    r"(?<![A-Za-z0-9])(?:"
    r"gsk[_-][A-Za-z0-9_-]{8,}|"
    r"sk[_-][A-Za-z0-9_-]{8,}|"
    r"ghp_[A-Za-z0-9]{8,}|"
    r"gho_[A-Za-z0-9]{8,}|"
    r"github_pat_[A-Za-z0-9_]{8,}|"
    r"AIza[0-9A-Za-z_-]{8,}|"
    r"xi-[A-Za-z0-9_-]{8,}"
    r")"
)
_INLINE_OTP_RE = re.compile(
    r"""(?i)\b((?:otp_code|otp|one[- ]time(?:[ -]pass(?:word|code))?|verification\s++code|passcode|security\s++code)(?:\s*+(?:is\b|[:=]))?\s*+["']?)(?!\d{4}-\d{2}-\d{2}\b)\d(?:[ -]++\d|\d){3,7}\b"""
)
_INDIAN_OR_PLUS_PHONE_RE = re.compile(
    r"(?<!\w)(?:\+?91[\s-]?)?(?:[6-9]\d{4}[\s-]?\d{5}|[6-9]\d{2}[\s-]?\d{3}[\s-]?\d{4})(?!\w)"
)
_GENERIC_10_DIGIT_RE = re.compile(r"(?<!\w)\d{10}(?!\w)")

_EXEMPT_PII_FIELDS: dict[str, str] = {
    "run_id": "run_id",
    "git_revision": "git_revision",
    "config_sha256": "sha256",
    "workload_sha256": "sha256",
    "timestamp_utc": "timestamp_utc",
    "pricing_as_of_date": "iso_date",
    "retrieved_date": "iso_date",
    "pricing_retrieved_date": "iso_date",
    "effective_from": "iso_date",
    "effective_until": "iso_date",
}

_FORMULA_PREFIXES = ("=", "+", "-", "@", "|")
_REPO_ROOT = Path(__file__).resolve().parents[3]
_PROTECTED_PREFIXES: tuple[Path, ...] = (
    (_REPO_ROOT / "backend" / "eval_data").resolve(),
    (_REPO_ROOT / "backend" / "app").resolve(),
    (_REPO_ROOT / "backend" / "tests").resolve(),
    (_REPO_ROOT / "backend" / "requirements.txt").resolve(),
    (_REPO_ROOT / "backend" / ".env").resolve(),
    (_REPO_ROOT / "frontend").resolve(),
    (_REPO_ROOT / "docs" / "STREAMING_PROTOCOL.md").resolve(),
    (_REPO_ROOT / ".git").resolve(),
    (_REPO_ROOT / ".env").resolve(),
)


class ReportSafetyError(ValueError):
    """Raised when a report contains unredacted secrets/PII, exceeds size caps, or targets a protected path."""


def _clean_secrets(secrets: Iterable[str]) -> list[str]:
    return sorted(
        {s.strip() for s in secrets if isinstance(s, str) and len(s.strip()) >= 4},
        key=len,
        reverse=True,
    )


_DANGLING_TRUNC_SECRET_LABEL_RE = re.compile(
    r"""(?<![A-Za-z0-9_])(?:"""
    r"""["']?(?i:authorization|proxy-authorization)["']?\s*+[:=]\s*+["']?(?:(?i:bearer|apikey|basic|token|digest)\s++)*+(?:[A-Za-z0-9._-]++(?:\s++["']?)?)?"""
    r"""|["']?(?i:xi-api-key|x-api-key|x-goog-api-key|api-subscription-key|"""
    + _KV_KEY_NAMES
    + r""")["']?\s*+[:=]\s*+["']?"""
    r"""|\b(?i:bearer|apikey|basic|token|digest)\s++["']?"""
    r""")\s*+$"""
)


def _safe_truncate(text: str, max_chars: int) -> str:
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return text[:max_chars]
    cut = text[: max_chars - 3]
    last_open = cut.rfind("[")
    trimmed_redaction = False
    if last_open != -1 and (
        "[REDACTED]".startswith(cut[last_open:])
        or "[REDACTED_OTP]".startswith(cut[last_open:])
    ):
        cut = cut[:last_open]
        trimmed_redaction = True
    if trimmed_redaction or _DANGLING_TRUNC_SECRET_LABEL_RE.search(cut):
        # Drop dangling header/key/scheme labels (up to 6 passes for chained mid-scheme cuts).
        for _ in range(6):
            new_cut = _DANGLING_TRUNC_SECRET_LABEL_RE.sub("", cut)
            if new_cut == cut:
                break
            cut = new_cut
    return cut.rstrip() + "..."


def sanitize_benchmark_text(
    text: Any,
    *,
    secrets: Iterable[str] = (),
    max_chars: Optional[int] = 240,
) -> str:
    """Redact credentials/auth headers/OTPs/ANSI/control chars and truncate safely."""
    cleaned = str(text) if text is not None else ""
    cleaned = _ANSI_ESCAPE_RE.sub("", cleaned)
    cleaned = _CONTROL_CHARS_RE.sub(" ", cleaned)
    cleaned = _MULTI_WS_RE.sub(" ", cleaned).strip()

    cleaned_secrets = _clean_secrets(secrets)
    for secret in cleaned_secrets:
        cleaned = cleaned.replace(secret, "[REDACTED]")

    # Step 2: Auth-scheme-aware Authorization / Proxy-Authorization FIRST, then trailing tokens/auth-params.
    cleaned = _AUTH_HEADER_REDACT_RE.sub(r"\1: [REDACTED]", cleaned)
    cleaned = _REDACTED_CRED_AFTER_REDACT_RE.sub(r"\1", cleaned)
    cleaned = _REDACTED_AUTH_PARAM_AFTER_REDACT_RE.sub(r"\1", cleaned)
    # Step 3: Remaining headers, query/kv secrets, JSON/colon kv secrets, bare schemes, prefixes, OTPs.
    cleaned = _OTHER_HEADER_REDACT_RE.sub(r"\1\2[REDACTED]", cleaned)
    cleaned = _KV_SECRET_REDACT_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _JSON_KV_SECRET_REDACT_RE.sub(r"\1[REDACTED]", cleaned)
    cleaned = _BARE_STRICT_SCHEME_REDACT_RE.sub(r"\1 [REDACTED]", cleaned)
    cleaned = _BARE_CRED_SCHEME_REDACT_RE.sub(r"\1 [REDACTED]", cleaned)
    cleaned = _TOKEN_PREFIX_RE.sub("[REDACTED]", cleaned)
    cleaned = _INLINE_OTP_RE.sub(r"\1[REDACTED_OTP]", cleaned)

    cleaned = _INDIAN_OR_PLUS_PHONE_RE.sub(lambda m: mask_mobile_number(m.group(0)), cleaned)
    cleaned = _GENERIC_10_DIGIT_RE.sub(lambda m: mask_mobile_number(m.group(0)), cleaned)
    if max_chars is None:
        return cleaned
    return _safe_truncate(cleaned, max_chars)


def _is_valid_exempt_structural_value(field_name: str, value: str) -> bool:
    rule = _EXEMPT_PII_FIELDS.get(field_name)
    if rule is None:
        return False
    if rule == "run_id":
        return bool(RUN_ID_RE.fullmatch(value))
    if rule == "git_revision":
        return bool(GIT_REV_RE.fullmatch(value))
    if rule == "sha256":
        return bool(SHA256_RE.fullmatch(value))
    if rule == "iso_date":
        if not ISO_DATE_RE.fullmatch(value):
            return False
        try:
            validate_iso_date_str(value, field_name)
            return True
        except ValueError:
            return False
    if rule == "timestamp_utc":
        if not TIMESTAMP_UTC_RE.fullmatch(value):
            return False
        try:
            validate_timestamp_utc_str(value, field_name)
            return True
        except ValueError:
            return False
    return False


def _scan_string_for_secrets(text: str, cleaned_secrets: list[str]) -> list[str]:
    hits: list[str] = []
    for secret in cleaned_secrets:
        if secret in text:
            hits.append("configured_secret")
            break
    if (
        _AUTH_HEADER_DETECT_RE.search(text)
        or _REDACTED_CRED_AFTER_DETECT_RE.search(text)
        or _REDACTED_AUTH_PARAM_AFTER_DETECT_RE.search(text)
    ):
        hits.append("auth_header_secret")
    if _OTHER_HEADER_DETECT_RE.search(text):
        hits.append("api_key_header")
    if _KV_SECRET_DETECT_RE.search(text) or _JSON_KV_SECRET_DETECT_RE.search(text):
        hits.append("kv_or_query_secret")
    if _BARE_STRICT_SCHEME_DETECT_RE.search(text) or _BARE_CRED_SCHEME_DETECT_RE.search(text):
        hits.append("bare_auth_scheme")
    if _TOKEN_PREFIX_RE.search(text):
        hits.append("token_prefix")
    if _INLINE_OTP_RE.search(text):
        hits.append("inline_otp")
    return hits


def _scan_text_for_pii_linear(text: str) -> list[str]:
    """Run scan_text_for_pii in linear O(n) time via bounded windows on very long strings."""
    n = len(text)
    if n <= 1024:
        return scan_text_for_pii(text)
    hits: set[str] = set()
    window = 768
    overlap = 260
    start = 0
    while start < n:
        end = min(n, start + window)
        if end < n:
            ws_idx = text.rfind(" ", max(start + overlap + 1, end - 64), end)
            if ws_idx != -1:
                end = ws_idx
        hits.update(scan_text_for_pii(text[start:end]))
        if end >= n:
            break
        start = max(start + 1, end - overlap)
    return sorted(hits)


def assert_report_safe(
    report_obj: Any,
    *,
    secrets: Iterable[str] = (),
) -> None:
    """Recursively verify parsed dicts/lists contain zero secrets or PII (never scans raw JSON)."""
    cleaned_secrets = _clean_secrets(secrets)
    violations: list[str] = []

    def _walk(node: Any, path: str, field_name: str) -> None:
        if node is None or isinstance(node, (bool, int, float)):
            return
        if isinstance(node, str):
            sec_hits = _scan_string_for_secrets(node, cleaned_secrets)
            if sec_hits:
                violations.append(f"{path}: secret hits {sorted(set(sec_hits))}")
            if not _is_valid_exempt_structural_value(field_name, node):
                pii_hits = _scan_text_for_pii_linear(node)
                if pii_hits:
                    violations.append(f"{path}: pii hits {pii_hits}")
            return
        if isinstance(node, dict):
            for k, v in node.items():
                key_str = str(k)
                key_path = f"{path}.{key_str}" if path else key_str
                sec_hits = _scan_string_for_secrets(key_str, cleaned_secrets)
                if sec_hits:
                    violations.append(f"{key_path} (key): secret hits {sorted(set(sec_hits))}")
                pii_hits = _scan_text_for_pii_linear(key_str)
                if pii_hits:
                    violations.append(f"{key_path} (key): pii hits {pii_hits}")
                _walk(v, key_path, key_str)
            return
        if isinstance(node, (list, tuple)):
            for idx, item in enumerate(node):
                _walk(item, f"{path}[{idx}]", field_name)
            return
        raise ReportSafetyError(f"Unsupported report value type at {path}: {type(node).__name__}")

    _walk(report_obj, "", "")
    if violations:
        sample = "; ".join(violations[:5])
        raise ReportSafetyError(
            f"Benchmark report safety check failed ({len(violations)} finding(s)): {sample}"
        )


def _check_artifact_bytes(payload_text: str, label: str) -> str:
    byte_len = len(payload_text.encode("utf-8"))
    if byte_len > MAX_ARTIFACT_BYTES:
        raise ReportSafetyError(
            f"{label} artifact exceeds MAX_ARTIFACT_BYTES ({byte_len} > {MAX_ARTIFACT_BYTES})."
        )
    return payload_text


def neutralize_csv_cell(value: Any) -> Any:
    """Neutralize spreadsheet formula injection on str values while keeping numbers raw."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    text = str(value)
    if text.startswith(("\t", "\r", "\n")) or text.lstrip().startswith(_FORMULA_PREFIXES):
        return "'" + text
    return text


def serialize_report_json(
    report: BenchmarkReport,
    *,
    secrets: Iterable[str] = (),
    indent: Optional[int] = 2,
) -> str:
    """Serialize BenchmarkReport to canonical safety-checked JSON (LF-only, <= 5 MiB)."""
    payload = report.model_dump(mode="json")
    assert_report_safe(payload, secrets=secrets)
    text = (
        json.dumps(
            payload,
            sort_keys=True,
            indent=indent,
            ensure_ascii=False,
            allow_nan=False,
        )
        + "\n"
    )
    return _check_artifact_bytes(text, "JSON")


def serialize_calls_csv(
    report: BenchmarkReport,
    *,
    secrets: Iterable[str] = (),
) -> str:
    """Export per-call results as safety-checked RFC 4180 LF-only CSV with formula neutralization."""
    assert_report_safe(report.model_dump(mode="json"), secrets=secrets)
    headers = [
        "call_index",
        "workload_item_id",
        "status",
        "attempts",
        "retries",
        "error_category",
        "error_code",
        "error_message",
        "stt_ms",
        "stt_anchor",
        "llm_classifier_ms",
        "llm_ttft_ms",
        "llm_total_ms",
        "tts_ttfa_ms",
        "tts_total_ms",
        "pipeline_ttfa_ms",
        "first_response_metric_kind",
        "end_to_end_ms",
        "scheduled_delay_ms",
        "audio_duration_seconds",
        "tts_input_chars",
    ]
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow([neutralize_csv_cell(h) for h in headers])
    for call in report.call_results:
        lat = call.latencies
        usage = call.usage
        row = [
            call.call_index,
            call.workload_item_id,
            call.status,
            call.attempts,
            call.retries,
            call.error_category,
            call.error_code,
            call.error_message,
            lat.stt_ms,
            lat.stt_anchor,
            lat.llm_classifier_ms,
            lat.llm_ttft_ms,
            lat.llm_total_ms,
            lat.tts_ttfa_ms,
            lat.tts_total_ms,
            lat.pipeline_ttfa_ms,
            lat.first_response_metric_kind,
            lat.end_to_end_ms,
            lat.scheduled_delay_ms,
            usage.audio_duration_seconds,
            usage.tts_input_chars,
        ]
        writer.writerow([neutralize_csv_cell(cell) for cell in row])
    return _check_artifact_bytes(buf.getvalue(), "Calls CSV")


def serialize_cost_comparisons_csv(
    report: BenchmarkReport,
    *,
    secrets: Iterable[str] = (),
) -> str:
    """Export provider stack cost comparisons as safety-checked RFC 4180 LF-only CSV."""
    assert_report_safe(report.model_dump(mode="json"), secrets=secrets)
    headers = [
        "stack_name",
        "estimate_completeness",
        "billed_call_count",
        "per_call_cost_usd",
        "per_50_calls_cost_usd",
        "per_100_calls_cost_usd",
        "per_1000_calls_cost_usd",
        "known_components_subtotal_usd",
        "unpriced_components",
    ]
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow([neutralize_csv_cell(h) for h in headers])
    for comp in report.cost_comparisons:
        row = [
            comp.stack_name,
            comp.estimate_completeness,
            comp.billed_call_count,
            comp.per_call_cost_usd,
            comp.per_50_calls_cost_usd,
            comp.per_100_calls_cost_usd,
            comp.per_1000_calls_cost_usd,
            comp.known_components_subtotal_usd,
            ";".join(comp.unpriced_components),
        ]
        writer.writerow([neutralize_csv_cell(cell) for cell in row])
    return _check_artifact_bytes(buf.getvalue(), "Cost comparisons CSV")


def format_console_summary(report: BenchmarkReport) -> str:
    """Format a concise human-readable benchmark summary stamped with the mandatory banner."""
    rel = report.reliability
    lines = [
        "=" * 72,
        report.label,
        "=" * 72,
        f"run_id={report.config.run_id} scenario={report.config.scenario_name} mode={report.execution_mode}",
        f"completion_status={report.completion_status} is_live={report.is_live} live_provider_calls={report.live_provider_calls}",
        (
            f"calls: planned={rel.planned_calls} executed={rel.executed_calls} "
            f"unstarted={rel.unstarted_calls} ok={rel.successful_calls} "
            f"fail={rel.failed_calls} timeout={rel.timeout_calls} "
            f"rate_limited={rel.rate_limited_calls} cancelled={rel.cancelled_calls} "
            f"retries={rel.total_retries}"
        ),
        (
            f"wall_s={rel.measured_wall_clock_seconds:.4f} "
            f"throughput_cps={f'{rel.throughput_calls_per_sec:.2f}' if rel.throughput_calls_per_sec is not None else 'N/A'} "
            f"task_leak_delta={report.resource_usage.task_leak_delta}"
        ),
    ]
    e2e = report.latencies.get("end_to_end_ms")
    if e2e is not None:
        lines.append(
            f"end_to_end_ms (n={e2e.sample_count}): "
            f"p50={e2e.p50:.3f} p95={e2e.p95:.3f} p99={e2e.p99:.3f} max={e2e.max:.3f}"
        )
    if report.cost_estimate is not None:
        ce = report.cost_estimate
        lines.append(
            f"cost: local_api_usd={ce.local_execution_api_cost_usd} "
            f"completeness={ce.estimate_completeness} billed_calls={ce.billed_call_count} "
            f"per_50_usd={ce.per_50_calls_cost_usd if ce.per_50_calls_cost_usd is not None else 'N/A'} "
            f"per_1000_usd={ce.per_1000_calls_cost_usd if ce.per_1000_calls_cost_usd is not None else 'N/A'}"
        )
    if report.cost_comparisons:
        lines.append("cost_comparisons:")
        for comp in report.cost_comparisons:
            p50 = (
                f"${comp.per_50_calls_cost_usd:.6f}"
                if comp.per_50_calls_cost_usd is not None
                else "N/A"
            )
            lines.append(
                f"  - {comp.stack_name}: {comp.estimate_completeness} per_50={p50} "
                f"unpriced={comp.unpriced_components or '[]'}"
            )
    return "\n".join(lines) + "\n"


def validate_output_path(target: Path | str) -> Path:
    """Resolve target (following symlinks) and block protected repo paths and .env files."""
    resolved = Path(target).resolve()
    for prefix in _PROTECTED_PREFIXES:
        if resolved == prefix or prefix in resolved.parents:
            raise ReportSafetyError(
                f"Refusing to write benchmark artifact into protected path: {resolved}"
            )
    if (resolved == _REPO_ROOT or _REPO_ROOT in resolved.parents) and (
        resolved.name == ".env" or resolved.name.startswith(".env.")
    ):
        raise ReportSafetyError(
            f"Refusing to write benchmark artifact into protected env file path: {resolved}"
        )
    return resolved


_assert_output_path_allowed = validate_output_path


def write_text_atomic(path: Path | str, content: str) -> Path:
    """Atomically write UTF-8 LF-only text after blocking protected paths and symlinks."""
    resolved = validate_output_path(path)
    _check_artifact_bytes(content, f"Artifact {resolved.name}")
    resolved.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Optional[Path] = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=resolved.parent,
            prefix=".m30_bench_",
            suffix=".tmp",
            delete=False,
        ) as fh:
            tmp_path = Path(fh.name)
            fh.write(content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_path, resolved)
        tmp_path = None
        return resolved
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass


__all__ = [
    "MAX_ARTIFACT_BYTES",
    "ReportSafetyError",
    "assert_report_safe",
    "format_console_summary",
    "neutralize_csv_cell",
    "sanitize_benchmark_text",
    "serialize_calls_csv",
    "serialize_cost_comparisons_csv",
    "serialize_report_json",
    "validate_output_path",
    "write_text_atomic",
]
