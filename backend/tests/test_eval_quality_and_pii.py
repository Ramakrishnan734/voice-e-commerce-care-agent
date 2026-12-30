"""Unit tests for M29 quality gates, recursive PII scanner, and leakage detection."""

import os
import subprocess
import sys
from pathlib import Path

import pytest
from app.eval.loader import DEFAULT_DATASET_DIR, load_dataset, load_manifest
from app.eval.normalization import normalize_text_basic
from app.eval.quality import run_quality_checks, scan_text_for_pii


@pytest.mark.parametrize(
    "sample",
    [
        "call 98765 43210",
        "98765-43210",
        "98765_43210",
        "+91 98765 43210",
        "+91 (98765) 43210",
        "+91 98 76 54 32 10",
        "987 654 3210",
        "(987) 654-3210",
        "9876-543-210",
        "9876 54 32 10",
        "98765 432 10",
        "9 8 7 6 5 4 3 2 1 0",
        "12345 67890",
        "044-23456789",
        "(044) 23456789",
        "8123456789",
        "09876543210",
        "nine eight seven six five four three two one zero",
        "nine eight 7 6 five four three two one zero",
        "1234.5678.9012",
        "1234 5678 9012",
        "1234_5678_9012",
        "abcde1234f",
        "abcde1234fக்கு",
        "HDFC0001234",
        "sbin0001234",
        "SBIN0001234க்கு",
        "user.name@okaxis",
        "user@okaxisக்கு",
        "shop123@ybl",
        "user@icici",
        "user@sbi",
        "user@hdfcbank",
        "user@axisbank",
        "customer@example.org",
        "4111_1111_1111_1111",
        "gsk_abcd-1234_efgh5678ijkl9012",
        "sk-proj_1234567890abcdef123456",
        "sk_live_abcdefghijklmnop",
        "ghp_abcdefghijklmnopqrstuv",
    ],
)
def test_pii_scanner_catches_attacks(sample: str) -> None:
    assert scan_text_for_pii(sample), f"Expected PII hit for {sample!r}"


@pytest.mark.parametrize(
    "sample",
    [
        "5550101234",
        "55501-00011",
        "55501 00011",
        "55501 00011க்கு",
        "5550100033-க்கு",
        "five five five zero one zero one two three four",
        "ORD-9001 status please",
        "ORD-9001க்கு",
        "MX-500 mixer price ₹2,499.50",
        "600001",
        "2027-01-04 500",
    ],
)
def test_pii_scanner_allows_benign_synthetic_inputs(sample: str) -> None:
    assert scan_text_for_pii(sample) == []


def test_real_dataset_passes_quality_gate_cleanly() -> None:
    manifest = load_manifest(DEFAULT_DATASET_DIR)
    examples = load_dataset(DEFAULT_DATASET_DIR, verify_checksum=True)
    report = run_quality_checks(examples, manifest=manifest)
    assert report.passed is True
    assert report.total_examples == 96
    assert report.exact_duplicates == []
    assert report.near_duplicates == []
    assert report.leakage_findings == []
    assert report.pii_findings == []
    assert report.balance_errors == []
    assert report.manifest_errors == []
    assert report.max_cross_split_jaccard < 0.75
    assert report.max_intra_split_jaccard < 0.85


def test_recursive_pii_scan_checks_notes_and_dict_keys() -> None:
    examples = load_dataset(DEFAULT_DATASET_DIR)
    bad_note = examples[0].model_copy(update={"notes": "debug sbin0001234க்கு"})
    report = run_quality_checks([bad_note])
    assert any(h.pattern == "ifsc_like" and h.field == "notes" for h in report.pii_findings)

    bad_key_gr = examples[0].grounding_requirements.model_copy(
        update={"verified_facts_fixture": {"user@okaxis": "x"}}
    )
    bad_key = examples[0].model_copy(update={"grounding_requirements": bad_key_gr})
    report_key = run_quality_checks([bad_key])
    assert any(h.pattern == "upi_handle" and "__key__" in h.field for h in report_key.pii_findings)


def test_reverse_order_variant_cross_split_leakage_and_token_drift() -> None:
    examples = load_dataset(DEFAULT_DATASET_DIR)
    ex_dev = next(e for e in examples if e.split == "dev" and e.acceptable_transcript_variants)
    ex_test = next(e for e in examples if e.split == "test" and e.example_id != ex_dev.example_id)

    coll_text = ex_dev.acceptable_transcript_variants[0]
    ex_test_coll = ex_test.model_copy(
        update={
            "input_text": coll_text,
            "reference_transcript": coll_text,
            "normalized_text": normalize_text_basic(coll_text),
            "acceptable_transcript_variants": [],
            "entities": ex_dev.entities.model_copy(update={"entity_spans": []}),
            "script_type": ex_dev.script_type,
            "language_pattern": ex_dev.language_pattern,
        }
    )
    rep = run_quality_checks([ex_dev, ex_test_coll])
    assert not rep.passed
    assert any(
        f.kind == "variant_exact_cross_split"
        and f.example_a == ex_dev.example_id
        and f.example_b == ex_test_coll.example_id
        for f in rep.leakage_findings
    )

    # Variant changing an order ID must trigger variant_critical_token_drift.
    ex_ord = next(e for e in examples if e.entities.order_id is not None)
    drifted = ex_ord.model_copy(
        update={"acceptable_transcript_variants": [ex_ord.input_text.replace(ex_ord.entities.order_id, "ORD-9099")]}
    )
    rep_drift = run_quality_checks([drifted])
    assert any(f.kind == "variant_critical_token_drift" for f in rep_drift.leakage_findings)


def test_quality_cli_emits_zero_runtime_warnings() -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    env = {**os.environ, "ENABLE_LIVE_PROVIDER_TESTS": "false"}
    proc = subprocess.run(
        [sys.executable, "-W", "error::RuntimeWarning", "-m", "app.eval.quality"],
        cwd=backend_dir,
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    assert "QUALITY_GATE=PASS total_examples=96" in proc.stdout
    assert proc.stderr == ""
