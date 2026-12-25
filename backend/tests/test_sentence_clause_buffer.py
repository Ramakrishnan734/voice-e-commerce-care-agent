"""Unit tests for incremental SentenceClauseBuffer (Unicode/Tanglish, guards, caps)."""

import unicodedata

from app.services.streaming.tts.clause_buffer import SentenceClauseBuffer


def test_incremental_sentence_and_clause_emission_and_no_dup_or_drop() -> None:
    buf = SentenceClauseBuffer(
        first_clause_min_chars=24,
        subsequent_clause_min_chars=48,
        min_sentence_chars=12,
        max_clause_chars=180,
        max_total_chars=1500,
    )
    tokens = [
        "Your ",
        "order ORD-1001 ",
        "is shipped, ",
        "and it will ",
        "arrive tomorrow ",
        "before evening. ",
        "Thank you ",
        "for shopping!",
    ]
    out: list[str] = []
    for tok in tokens:
        out.extend(buf.feed(tok))
    out.extend(buf.flush_final())

    assert len(out) >= 2
    assert out[0] == "Your order ORD-1001 is shipped,"
    assert " ".join(out) == "Your order ORD-1001 is shipped, and it will arrive tomorrow before evening. Thank you for shopping!"
    # Flush final is idempotent
    assert buf.flush_final() == []


def test_non_splitting_guards_across_token_boundaries() -> None:
    buf = SentenceClauseBuffer(min_sentence_chars=4, first_clause_min_chars=8)
    emitted: list[str] = []
    for tok in ["Mr.", " Smith ", "paid Rs.", " 1,299 ", "total 12.", "50 today...", " Done!"]:
        emitted.extend(buf.feed(tok))
    emitted.extend(buf.flush_final())
    assert emitted == ["Mr. Smith paid Rs. 1,299 total 12.50 today... Done!"]


def test_bullet_stripping_only_at_line_start_preserves_mid_sentence_hyphens() -> None:
    buf = SentenceClauseBuffer(min_sentence_chars=8)
    emitted: list[str] = []
    for tok in ["-", " **First** item - ", "note here.\n• ", "`Second` ORD-1001", " ok"]:
        emitted.extend(buf.feed(tok))
    emitted.extend(buf.flush_final())
    assert emitted == ["First item - note here.", "Second ORD-1001 ok"]


def test_tamil_unicode_and_tanglish_combining_marks_never_split() -> None:
    # Repeat Tamil syllable with combining vowel signs (ம + ா, ண + ி, etc.) without spaces
    tamil_word = "வணக்கம்உங்கள்ஆர்டர்" * 6
    buf = SentenceClauseBuffer(max_clause_chars=40, max_total_chars=1500)
    emitted = buf.feed(tamil_word)
    emitted.extend(buf.flush_final())

    assert len(emitted) >= 2
    assert "".join(emitted) == tamil_word
    # No emitted chunk may begin with a Unicode combining mark (Mn/Mc)
    for chunk in emitted:
        assert unicodedata.category(chunk[0]) not in ("Mn", "Mc")

    # Mixed Tanglish + INR symbol
    buf2 = SentenceClauseBuffer(min_sentence_chars=10)
    parts = buf2.feed("Ungal order ORD-1002 ₹1,499 shipped! ")
    parts.extend(buf2.feed("Sari, nandri."))
    parts.extend(buf2.flush_final())
    assert parts == ["Ungal order ORD-1002 ₹1,499 shipped!", "Sari, nandri."]


def test_control_chars_stripped_and_oversized_delta_capped() -> None:
    buf = SentenceClauseBuffer(max_clause_chars=100, max_total_chars=128)
    huge = "word " * 5000
    emitted = buf.feed("\x00\x07**Hello** " + huge)
    emitted.extend(buf.flush_final())
    joined = " ".join(emitted)
    assert "\x00" not in joined
    assert "\x07" not in joined
    assert "**" not in joined
    assert buf.truncated is True
    assert len(joined) <= 128
    # Additional feeds after truncation are ignored
    assert buf.feed("extra text") == []


def test_flush_pending_on_timeout_emits_partial_without_losing_trailing_word() -> None:
    buf = SentenceClauseBuffer(first_clause_min_chars=40, min_sentence_chars=40)
    assert buf.feed("Your package is curr") == []
    partial = buf.flush_pending_on_timeout()
    assert partial == "Your package is"
    # Trailing partial word stays buffered and joins cleanly with next token
    tail = buf.feed("ently out for delivery.")
    tail.extend(buf.flush_final())
    assert " ".join(tail) == "currently out for delivery."


def test_dotted_abbreviations_acronyms_and_domains_do_not_split() -> None:
    buf = SentenceClauseBuffer(min_sentence_chars=12)
    out = buf.feed("Your order e.g. headphones is ready. ")
    out.extend(buf.flush_final())
    assert out == ["Your order e.g. headphones is ready."]

    buf2 = SentenceClauseBuffer(min_sentence_chars=12)
    out2 = buf2.feed("Please visit amazon.in for details. ")
    out2.extend(buf2.flush_final())
    assert out2 == ["Please visit amazon.in for details."]

    buf3 = SentenceClauseBuffer(min_sentence_chars=12)
    out3 = buf3.feed("Items i.e. cables ship via U.S. hub at support.voicecare.com today. Thanks!")
    out3.extend(buf3.flush_final())
    assert out3 == [
        "Items i.e. cables ship via U.S. hub at support.voicecare.com today.",
        "Thanks!",
    ]

    buf4 = SentenceClauseBuffer(min_sentence_chars=4)
    out4 = buf4.feed("அதிக. அடுத்த தகவல் வரும்.")
    out4.extend(buf4.flush_final())
    assert out4 == ["அதிக.", "அடுத்த தகவல் வரும்."]
