"""Unit tests for M29 normalization, schema invariants, manifest validation, and loader."""

import json
import unicodedata
from pathlib import Path

import pytest
from app.eval.loader import (
    DEFAULT_DATASET_DIR,
    DatasetLoadError,
    compute_file_sha256,
    load_dataset,
    load_manifest,
)
from app.eval.normalization import (
    TANGLISH_VARIANT_MAP,
    detect_script_bucket,
    extract_critical_tokens,
    has_non_id_latin_prose,
    normalize_text_basic,
    normalize_text_tanglish,
    skeletonize_for_leakage,
    tokenize_multilingual,
)
from app.eval.schema import DatasetExample, DatasetManifest
from pydantic import ValidationError


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("₹1,00,000", "inr 100000"),
        ("₹12,34,567.89", "inr 1234567.89"),
        ("₹1,499.50", "inr 1499.50"),
        ("2,000,000", "2000000"),
        ("10,20,30", "10 20 30"),
        ("1,23", "1 23"),
        ("Rs.foo", "rs foo"),
        ("rs. end", "rs end"),
        ("Rs.500", "inr 500"),
        ("Rs. 500 and Rs 200", "inr 500 and inr 200"),
        ("rsvp rst rs232", "rsvp rst rs232"),
        ("ரூபாய்கள் 899", "ரூபாய்கள் 899"),
        ("ரூபாய் 899", "inr 899"),
        ("2990 rooba", "2990 inr"),
        ("ORD-9001க்கு", "ord-9001 க்கு"),
        ("ORD-9001-ku", "ord-9001 ku"),
        ("CMP_9002க்கு", "cmp-9002 க்கு"),
        ("REF 9005க்கு", "ref-9005 க்கு"),
        ("2027-01-04", "2027 01 04"),
    ],
)
def test_normalize_text_basic_rules(raw: str, expected: str) -> None:
    assert normalize_text_basic(raw) == expected


def test_bounded_synthetic_id_and_script_bucket() -> None:
    assert not has_non_id_latin_prose("ஆர்டர் ORD-9001")
    assert has_non_id_latin_prose("ஆர்டர் ORD-90010")
    assert detect_script_bucket("ORD-9001க்கு நிலை") == "tamil_script"
    assert detect_script_bucket("ஆர்டர் ORD-90010") == "mixed_script"
    assert detect_script_bucket("En order status") == "latin_only"
    assert detect_script_bucket("பொருள் 5550100011") == "tamil_script"


def test_tamil_combining_marks_and_nfc_equivalence() -> None:
    nfc = unicodedata.normalize("NFC", "பண்ணுங்க ஆர்டர்")
    nfd = unicodedata.normalize("NFD", "பண்ணுங்க ஆர்டர்")
    assert tokenize_multilingual(nfc) == tokenize_multilingual(nfd)
    assert len(tokenize_multilingual(nfc)) == 2


def test_tanglish_variant_map_invariants() -> None:
    assert len(TANGLISH_VARIANT_MAP) == 49
    for key, target in TANGLISH_VARIANT_MAP.items():
        assert key != target
        assert normalize_text_basic(key) == key
        assert target not in TANGLISH_VARIANT_MAP
        assert key.isascii()
    for excluded in (
        "yen",
        "irukka",
        "irukaa",
        "vandhuru",
        "sollu",
        "rs",
        "inr",
        "roobai",
        "rupee",
        "rupees",
    ):
        assert excluded not in TANGLISH_VARIANT_MAP
    assert normalize_text_tanglish("Order varla, romba late") == "order varala romba late"


def test_extract_critical_tokens_and_skeleton() -> None:
    text = "ORD-9007 amount ₹1,499.50 call five five five zero one zero zero zero two two"
    crit = extract_critical_tokens(text)
    assert crit["order_ids"] == ["ORD-9007"]
    assert crit["mobile_numbers"] == ["5550100022"]
    assert "1499.50" in crit["numbers"]
    skel = skeletonize_for_leakage("ORD-9007 price 1499.50 5550100022")
    assert "<ORD>" in skel
    assert "<NUM>" in skel
    assert "<MOB>" in skel


def test_dataset_and_manifest_load_cleanly() -> None:
    manifest = load_manifest(DEFAULT_DATASET_DIR)
    all_rows = load_dataset(DEFAULT_DATASET_DIR, verify_checksum=True)
    dev_rows = load_dataset(DEFAULT_DATASET_DIR, split="dev", verify_checksum=True)
    test_rows = load_dataset(DEFAULT_DATASET_DIR, split="test", verify_checksum=True)
    assert manifest.total_examples == 96
    assert len(all_rows) == 96
    assert len(dev_rows) == 32
    assert len(test_rows) == 64


@pytest.mark.parametrize(
    "field",
    [
        "split_counts",
        "scenario_counts",
        "script_counts",
        "intent_counts",
        "difficulty_counts",
        "language_pattern_counts",
    ],
)
@pytest.mark.parametrize("bad_bool", [True, False])
def test_manifest_rejects_bool_in_all_count_dicts(field: str, bad_bool: bool) -> None:
    manifest_dict = load_manifest(DEFAULT_DATASET_DIR).model_dump()
    keys = list(manifest_dict[field].keys())
    manifest_dict[field][keys[0]] = bad_bool
    if bad_bool:
        manifest_dict[field][keys[1]] -= 1
    with pytest.raises((ValidationError, TypeError), match="not bool"):
        DatasetManifest.model_validate(manifest_dict)


def test_schema_rejects_unsorted_spans_nfd_bool_and_nan() -> None:
    examples = load_dataset(DEFAULT_DATASET_DIR)
    multi = next(e for e in examples if len(e.entities.entity_spans) >= 2)

    unsorted = multi.model_dump()
    unsorted["entities"]["entity_spans"] = list(reversed(unsorted["entities"]["entity_spans"]))
    with pytest.raises(ValidationError, match="ascending"):
        DatasetExample.model_validate(unsorted)

    nfd_notes = multi.model_dump()
    nfd_notes["notes"] = unicodedata.normalize("NFD", "பொருள்")
    with pytest.raises(ValidationError, match="NFC"):
        DatasetExample.model_validate(nfd_notes)

    bad_bool_amt = multi.model_dump()
    bad_bool_amt["entities"]["amount_inr"] = True
    with pytest.raises((ValidationError, TypeError), match="not bool"):
        DatasetExample.model_validate(bad_bool_amt)

    bad_nan_amt = multi.model_dump()
    bad_nan_amt["entities"]["amount_inr"] = float("nan")
    with pytest.raises(ValidationError):
        DatasetExample.model_validate(bad_nan_amt)

    extra_field = multi.model_dump()
    extra_field["unexpected"] = 1
    with pytest.raises(ValidationError):
        DatasetExample.model_validate(extra_field)


def test_schema_policy_invariants() -> None:
    examples = load_dataset(DEFAULT_DATASET_DIR)

    # Unauth zero-ID order.track (TG-0076) must route to auth_required and deterministic mode.
    ex_track = next(e for e in examples if e.example_id == "TG-0076").model_dump()
    ex_track["expected_route"] = "order"
    with pytest.raises(ValidationError, match="auth_required"):
        DatasetExample.model_validate(ex_track)

    # otp_pending without new mobile (TG-0065) must require verify_otp.
    ex_otp = next(e for e in examples if e.example_id == "TG-0065").model_dump()
    ex_otp["expected_orchestrator_sub_action"] = None
    with pytest.raises(ValidationError, match="verify_otp"):
        DatasetExample.model_validate(ex_otp)

    # Mutating order.cancel must remain deterministic and require OTP.
    ex_cancel = next(e for e in examples if e.intent_label == "order" and e.sub_action == "cancel")
    bad_cancel = ex_cancel.model_dump()
    bad_cancel["expected_response_constraints"]["expected_response_mode"] = "llm_stream"
    with pytest.raises(ValidationError, match="deterministic"):
        DatasetExample.model_validate(bad_cancel)


def _copy_dataset(tmp_path: Path) -> tuple[Path, dict]:
    jsonl_src = DEFAULT_DATASET_DIR / "dataset.jsonl"
    manifest_src = DEFAULT_DATASET_DIR / "manifest.json"
    (tmp_path / "dataset.jsonl").write_bytes(jsonl_src.read_bytes())
    manifest_obj = json.loads(manifest_src.read_text(encoding="utf-8"))
    (tmp_path / "manifest.json").write_text(json.dumps(manifest_obj), encoding="utf-8")
    return tmp_path, manifest_obj


def test_loader_rejects_crlf_newlines_checksum_sequence_and_counts(tmp_path: Path) -> None:
    # CRLF even with matching SHA-256
    tdir = tmp_path / "crlf"
    tdir.mkdir()
    _, manifest_obj = _copy_dataset(tdir)
    crlf = (DEFAULT_DATASET_DIR / "dataset.jsonl").read_bytes().replace(b"\n", b"\r\n")
    (tdir / "dataset.jsonl").write_bytes(crlf)
    m_crlf = dict(manifest_obj)
    m_crlf["sha256_jsonl"] = compute_file_sha256(tdir / "dataset.jsonl")
    (tdir / "manifest.json").write_text(json.dumps(m_crlf), encoding="utf-8")
    with pytest.raises(DatasetLoadError, match="LF-only"):
        load_dataset(tdir, verify_checksum=True)
    with pytest.raises(DatasetLoadError, match="LF-only"):
        load_dataset(tdir, verify_checksum=False)

    # Double trailing newline
    d2 = tmp_path / "double_nl"
    d2.mkdir()
    _copy_dataset(d2)
    (d2 / "dataset.jsonl").write_bytes((DEFAULT_DATASET_DIR / "dataset.jsonl").read_bytes() + b"\n")
    with pytest.raises(DatasetLoadError, match="exactly one trailing newline"):
        load_dataset(d2, verify_checksum=False)

    # Checksum mismatch
    d3 = tmp_path / "bad_sha"
    d3.mkdir()
    _, m3 = _copy_dataset(d3)
    m3["sha256_jsonl"] = "0" * 64
    (d3 / "manifest.json").write_text(json.dumps(m3), encoding="utf-8")
    with pytest.raises(DatasetLoadError, match="SHA-256 mismatch"):
        load_dataset(d3, verify_checksum=True)

    # Non-sequential example ID
    d4 = tmp_path / "bad_seq"
    d4.mkdir()
    _, m4 = _copy_dataset(d4)
    lines = (d4 / "dataset.jsonl").read_text(encoding="utf-8").splitlines()
    first = json.loads(lines[0])
    first["example_id"] = "TG-0099"
    lines[0] = json.dumps(first, ensure_ascii=False)
    (d4 / "dataset.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    m4["sha256_jsonl"] = compute_file_sha256(d4 / "dataset.jsonl")
    (d4 / "manifest.json").write_text(json.dumps(m4), encoding="utf-8")
    with pytest.raises(DatasetLoadError, match="sequential"):
        load_dataset(d4, verify_checksum=True)

    # Manifest count mismatch
    d5 = tmp_path / "bad_count"
    d5.mkdir()
    _, m5 = _copy_dataset(d5)
    m5["split_counts"] = {"dev": 31, "test": 65}
    (d5 / "manifest.json").write_text(json.dumps(m5), encoding="utf-8")
    with pytest.raises(DatasetLoadError, match="split_counts mismatch"):
        load_dataset(d5, verify_checksum=True)
