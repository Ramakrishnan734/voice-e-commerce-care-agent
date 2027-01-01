"""Incremental Unicode- and Tanglish-safe sentence/clause chunker for streaming TTS."""

import re
from typing import Optional
import unicodedata

_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
_MARKDOWN_TOKENS_RE = re.compile(r"[*_`#]+")
_ABBREVIATIONS = frozenset(
    {
        "mr",
        "mrs",
        "ms",
        "dr",
        "rs",
        "no",
        "st",
        "ltd",
        "approx",
        "e.g",
        "i.e",
    }
)
_SENTENCE_TERMINATORS = frozenset({".", "?", "!", "।", "…", "\n"})
_CLAUSE_DELIMITERS = frozenset({",", ";", ":", "—", "–"})
_NEEDS_NORM_RE = re.compile(r"[\x00-\x1f\x7f*_`#]|  ")
_SENTENCE_TERM_RE = re.compile(r"[.?!।…\n]")
_CLAUSE_DELIM_RE = re.compile(r"[,;:—–]")


def _is_combining_mark(ch: str) -> bool:
    return unicodedata.category(ch) in ("Mn", "Mc")


def _safe_unicode_cut(text: str, limit: int) -> int:
    """Return cut index <= limit that avoids splitting Unicode combining marks (Tamil/Indic)."""
    if limit >= len(text):
        return len(text)
    cut = limit
    while cut > 1 and _is_combining_mark(text[cut]):
        cut -= 1
    return cut


class SentenceClauseBuffer:
    """Incrementally buffers streamed tokens into natural TTS-ready sentences and clauses.

    Guarantees:
    - No duplicate or dropped visible characters (exact forward cursor advancement).
    - Bullet markers (`- ` / `• `) stripped ONLY at start-of-turn or immediately after `\\n`.
    - Numeric decimals (`12.50`), thousands commas (`1,299`), ellipses (`...`), and common
      abbreviations (`Mr.`, `Rs.`) never split mid-token across delta boundaries.
    - Unbroken `max_clause_chars` cuts never split Unicode `Mn`/`Mc` grapheme clusters.
    - Immediate `max_total_chars` cap on `feed(delta)` bounds transient memory (`M24-L7`).
    """

    def __init__(
        self,
        *,
        first_clause_min_chars: int = 24,
        subsequent_clause_min_chars: int = 48,
        min_sentence_chars: int = 12,
        max_clause_chars: int = 180,
        max_total_chars: int = 1500,
    ) -> None:
        self.first_clause_min_chars = first_clause_min_chars
        self.subsequent_clause_min_chars = subsequent_clause_min_chars
        self.min_sentence_chars = min_sentence_chars
        self.max_clause_chars = max_clause_chars
        self.max_total_chars = max_total_chars

        self._buffer: str = ""
        self._at_line_start: bool = True
        self._awaiting_bullet_space: Optional[str] = None
        self._prev_emitted_space: bool = False
        self._last_char_was_space: bool = False
        self.clauses_emitted: int = 0
        self.total_emitted_chars: int = 0
        self._accepted_chars: int = 0
        self.truncated: bool = False
        self._flushed_final: bool = False

    @property
    def pending_char_count(self) -> int:
        return len(self._buffer)

    @property
    def _active_clause_min_chars(self) -> int:
        return (
            self.first_clause_min_chars
            if self.clauses_emitted == 0
            else self.subsequent_clause_min_chars
        )

    def _normalize_incremental(self, raw_delta: str) -> str:
        if not raw_delta:
            return ""
        if self._awaiting_bullet_space is None and _NEEDS_NORM_RE.search(raw_delta) is None:
            if not self._at_line_start:
                if not (self._last_char_was_space and raw_delta[0] == " "):
                    self._last_char_was_space = raw_delta[-1] == " "
                    return raw_delta
            elif raw_delta[0] not in (" ", "-", "•"):
                self._at_line_start = False
                self._last_char_was_space = raw_delta[-1] == " "
                return raw_delta

        cleaned = _CONTROL_CHARS_RE.sub("", raw_delta)
        cleaned = _MARKDOWN_TOKENS_RE.sub("", cleaned)
        if not cleaned:
            return ""

        out: list[str] = []
        i = 0
        n = len(cleaned)
        while i < n:
            ch = cleaned[i]
            if self._awaiting_bullet_space is not None:
                marker = self._awaiting_bullet_space
                self._awaiting_bullet_space = None
                if ch == " " or ch == "\t":
                    # Confirm bullet prefix ("- " or "• ") at line start -> drop both.
                    self._at_line_start = False
                    self._last_char_was_space = True
                    i += 1
                    continue
                # Not a bullet prefix; emit the held marker literally.
                out.append(marker)
                self._at_line_start = False
                self._last_char_was_space = False

            if ch == "\r":
                i += 1
                continue
            if ch == "\n":
                out.append("\n")
                self._at_line_start = True
                self._last_char_was_space = False
                i += 1
                continue
            if ch in (" ", "\t"):
                if self._at_line_start:
                    # Skip leading indentation before potential bullet marker.
                    i += 1
                    continue
                if not self._last_char_was_space:
                    out.append(" ")
                    self._last_char_was_space = True
                i += 1
                continue
            if self._at_line_start and ch in ("-", "•"):
                # Wait for next char to verify whether this is a markdown bullet ("- " / "• ").
                self._awaiting_bullet_space = ch
                i += 1
                continue

            self._at_line_start = False
            self._last_char_was_space = False
            out.append(ch)
            i += 1

        return "".join(out)

    def _append_capped(self, text: str) -> None:
        if not text or self.truncated:
            return
        remaining = self.max_total_chars - self._accepted_chars
        if remaining <= 0:
            self.truncated = True
            return
        if len(text) <= remaining:
            self._buffer += text
            self._accepted_chars += len(text)
            return
        # Truncate cleanly at word boundary within remaining budget.
        slice_part = text[:remaining]
        if text[remaining : remaining + 1] not in ("", " ", "\n"):
            last_ws = max(slice_part.rfind(" "), slice_part.rfind("\n"))
            if last_ws > 0:
                slice_part = slice_part[:last_ws]
            else:
                # Single word spans budget; avoid cutting combining marks.
                cut = _safe_unicode_cut(text, remaining)
                slice_part = text[:cut]
        self._buffer += slice_part
        self._accepted_chars += len(slice_part)
        self.truncated = True

    def _is_non_splitting_period(self, text: str, idx: int, *, final: bool) -> bool:
        """Return True when period at `idx` belongs to a decimal, ellipsis, or abbreviation."""
        prev_ch = text[idx - 1] if idx > 0 else ""
        next_ch = text[idx + 1] if idx + 1 < len(text) else ""

        # Wait for 1 lookahead char during incremental feed() unless final flush.
        if not next_ch and not final:
            return True

        # Ellipsis ("..." or "..")
        if prev_ch == "." or next_ch == ".":
            return True

        # Decimal number ("12.50") or mid-token period ("e.g.", "i.e.", "amazon.in", "v2.0")
        if next_ch.isalnum():
            return True

        # Extract word immediately before period (supports "Mr.", "e.g.", "i.e.", "U.S.").
        end = idx
        start = end
        while start > 0 and (
            text[start - 1].isalpha()
            or _is_combining_mark(text[start - 1])
            or text[start - 1] == "."
        ):
            start -= 1
        token = text[start:end].lower()
        if token in _ABBREVIATIONS:
            return True
        # Dotted acronym like "U.S." / "U.S.A."
        if "." in token and all(len(part) == 1 and part.isalpha() for part in token.split(".")):
            return True
        # Single uppercase initial or dotted acronym prefix before space
        if len(token) == 1 and token.isalpha() and next_ch == " ":
            return True
        return False

    def _is_numeric_comma(self, text: str, idx: int, *, final: bool) -> bool:
        prev_ch = text[idx - 1] if idx > 0 else ""
        next_ch = text[idx + 1] if idx + 1 < len(text) else ""
        if not next_ch and not final:
            return True
        return prev_ch.isdigit() and next_ch.isdigit()

    def _emit_prefix(self, end_idx: int) -> Optional[str]:
        raw = self._buffer[:end_idx]
        self._buffer = self._buffer[end_idx:].lstrip(" ")
        clause = raw.strip()
        if not clause:
            return None
        self.clauses_emitted += 1
        self.total_emitted_chars += len(clause)
        self._prev_emitted_space = True
        return clause

    def _find_split_index(self, *, final: bool) -> Optional[int]:
        text = self._buffer
        n = len(text)
        if n == 0:
            return None

        # 1. Scan for sentence terminators first.
        if n >= self.min_sentence_chars or final:
            for match in _SENTENCE_TERM_RE.finditer(text):
                idx = match.start()
                ch = match.group(0)
                if idx + 1 < self.min_sentence_chars and not (final and ch == "\n"):
                    continue
                if ch == "." and self._is_non_splitting_period(text, idx, final=final):
                    continue
                if ch == "\n":
                    stripped_len = len(text[:idx].strip())
                    if stripped_len >= self.min_sentence_chars or (final and stripped_len > 0):
                        return idx + 1
                    continue
                # Require at least min_sentence_chars before splitting on terminator.
                stripped_len = len(text[: idx + 1].strip())
                if stripped_len >= self.min_sentence_chars:
                    # Consume immediate closing quote/paren attached to sentence end.
                    split_end = idx + 1
                    while split_end < n and text[split_end] in ('"', "'", ")", "]"):
                        split_end += 1
                    return split_end

        # 2. Scan for natural clause delimiters once active threshold is met.
        min_clause = self._active_clause_min_chars
        if n >= min_clause:
            for match in _CLAUSE_DELIM_RE.finditer(text, max(0, min_clause - 1)):
                idx = match.start()
                ch = match.group(0)
                if ch == "," and self._is_numeric_comma(text, idx, final=final):
                    continue
                if len(text[: idx + 1].strip()) >= min_clause:
                    return idx + 1

        # 3. Hard ceiling split at max_clause_chars (whitespace first, else grapheme-safe cut).
        if n >= self.max_clause_chars:
            window = text[: self.max_clause_chars + 1]
            ws_pos = max(window.rfind(" "), window.rfind("\n"))
            if ws_pos > 0:
                return ws_pos + 1
            return _safe_unicode_cut(text, self.max_clause_chars)

        return None

    def _drain_ready(self, *, final: bool) -> list[str]:
        emitted: list[str] = []
        while True:
            split_idx = self._find_split_index(final=final)
            if split_idx is None:
                break
            clause = self._emit_prefix(split_idx)
            if clause is not None:
                emitted.append(clause)
        return emitted

    def feed(self, delta: str) -> list[str]:
        """Consume one sanitized token delta and return any ready TTS clauses."""
        if not delta or self.truncated or self._flushed_final:
            return []
        # Bound incoming slice immediately to prevent transient memory spike (M24-L7).
        remaining_raw = (self.max_total_chars - self._accepted_chars) + 64
        if len(delta) > remaining_raw:
            delta = delta[:remaining_raw]
        normalized = self._normalize_incremental(delta)
        self._append_capped(normalized)
        return self._drain_ready(final=False)

    def flush_pending_on_timeout(self) -> Optional[str]:
        """Emit current pending text when `TTS_BUFFER_MAX_DELAY_MS` elapses mid-stream."""
        if self._flushed_final:
            return None
        # Wait if buffer ends strictly with an unfinished digit+period or abbreviation? On timer,
        # emit safely except hold nothing if empty.
        if not self._buffer.strip():
            return None
        # If there is a natural space near the end and trailing partial word looks incomplete,
        # emit up to the last complete word so TTS doesn't pronounce half a syllable.
        text = self._buffer
        if len(text) > 1 and not text[-1].isspace() and text[-1] not in _SENTENCE_TERMINATORS and text[-1] not in _CLAUSE_DELIMITERS:
            last_ws = text.rfind(" ")
            if last_ws > 0:
                return self._emit_prefix(last_ws + 1)
        return self._emit_prefix(len(text))

    def flush_final(self) -> list[str]:
        """Idempotently flush all remaining buffered characters at end-of-turn."""
        if self._flushed_final:
            return []
        self._flushed_final = True
        if self._awaiting_bullet_space is not None and not self.truncated:
            self._append_capped(self._awaiting_bullet_space)
            self._awaiting_bullet_space = None

        emitted = self._drain_ready(final=True)
        if self._buffer.strip():
            tail = self._emit_prefix(len(self._buffer))
            if tail is not None:
                emitted.append(tail)
        self._buffer = ""
        return emitted
