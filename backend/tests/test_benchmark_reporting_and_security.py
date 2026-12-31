"""Security, redaction, CSV/JSON serialization, and CLI hygiene tests for M30."""

from __future__ import annotations

import asyncio
import csv
import io
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from app.benchmark.reporting import (
    MAX_ARTIFACT_BYTES,
    ReportSafetyError,
    assert_report_safe,
    neutralize_csv_cell,
    sanitize_benchmark_text,
    serialize_calls_csv,
    serialize_cost_comparisons_csv,
    serialize_report_json,
    write_text_atomic,
)
from app.benchmark.scenarios import run_named_scenario


def test_sanitize_benchmark_text_redacts_secrets_and_preserves_harmless_words() -> None:
    samples = [
        'Authorization: Bearer my_secret_tok_9876543210',
        'Authorization: "Bearer quoted_secret_9876543210"',
        "Proxy-Authorization: Basic dXNlcjpwYXNzMTIzNDU=",
        "x-api-key: abcdef1234567890",
        "xi-api-key=eleventest123456",
        "token gsk_realkey1234567890",
        "sk_live_abcdefgh1234",
        "ghp_1234567890abcdef",
        "AIzaSyAbCdEfGhIjKlMnOpQr",
        "xi-1234567890abcdef",
        "otp is 482913 please verify",
        "otp 482913 please verify",
    ]
    for sample in samples:
        out = sanitize_benchmark_text(sample)
        assert "[REDACTED" in out, (sample, out)
        assert "9876543210" not in out
        assert "dXNlcjpwYXNz" not in out
        assert "482913" not in out
        assert "realkey1234567890" not in out

    # Exact caller secret + ANSI/control strip + harmless short words preserved.
    custom = sanitize_benchmark_text(
        "\x1b[31merror on task_1 disk-12 secret=myCustomVal99\x1b[0m",
        secrets=("myCustomVal99",),
    )
    assert "task_1" in custom and "disk-12" in custom
    assert "myCustomVal99" not in custom
    assert "\x1b" not in custom

    # max_chars honors custom bounds and None without breaking [REDACTED].
    long_msg = ("x" * 20) + " gsk_1234567890abcdef " + ("y" * 300)
    untruncated = sanitize_benchmark_text(long_msg, max_chars=None)
    assert len(untruncated) > 240 and "1234567890abcdef" not in untruncated

    capped = sanitize_benchmark_text("a" * 16 + " gsk_1234567890abcdef", max_chars=24)
    assert len(capped) <= 24
    assert not capped.endswith("[RED...")


def test_assert_report_safe_checks_keys_values_and_structural_exemptions() -> None:
    # Real structural values (run_id, git_revision, SHA-256, timestamp, long float) MUST pass!
    safe_doc = {
        "run_id": "bench-2026-12-31-r-01234567",
        "git_revision": "006fa072676533e14e438a81f279773e353f50b6",
        "config_sha256": "9876543210123456" * 4,
        "workload_sha256": "1234567890123456" * 4,
        "timestamp_utc": "2026-12-31T05:12:34.123456Z",
        "cost_usd": 0.0008687943262411347,
        "note": "Authorization: [REDACTED] clean message",
    }
    assert_report_safe(safe_doc)

    # Secret or PII in dict VALUE or dict KEY must raise!
    for bad in (
        {"error_message": "Authorization: Bearer supersecret999"},
        {"error_message": "otp 482913"},
        {"error_message": "call me on 9876543210"},
        {"Authorization: Bearer leaked123456": "ok"},
        {"9876543210": "phone in key"},
        {"run_id": "9876543210"},  # invalid run_id regex -> NOT exempted!
    ):
        with pytest.raises(ReportSafetyError):
            assert_report_safe(bad)


def test_csv_formula_neutralization_lf_only_and_byte_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    for payload in ("=1+1", "+cmd", "-2+3", "@SUM(A1)", "|calc", "\t=1", "\r=1", "\n=1", "  =1"):
        res = neutralize_csv_cell(payload)
        assert isinstance(res, str) and res.startswith("'")
    assert neutralize_csv_cell(-1) == -1
    assert neutralize_csv_cell(0.005) == 0.005
    assert neutralize_csv_cell(None) is None

    report = asyncio.run(run_named_scenario("cost_comparison_suite", seed=42, total_calls=5))
    json_text = serialize_report_json(report)
    assert "\r" not in json_text and json_text.endswith("\n") and not json_text.endswith("\n\n")
    parsed = json.loads(json_text)
    assert parsed["live_provider_calls"] == 0

    calls_csv = serialize_calls_csv(report)
    assert "\r" not in calls_csv
    rows = list(csv.reader(io.StringIO(calls_csv)))
    assert len(rows) == 6  # header + 5 calls

    cost_csv = serialize_cost_comparisons_csv(report)
    assert "\r" not in cost_csv
    assert "groq_legacy_llama_elevenlabs_flash" in cost_csv

    # 5 MiB UTF-8 byte cap enforced on multi-byte payloads too.
    import app.benchmark.reporting as rep_mod

    monkeypatch.setattr(rep_mod, "MAX_ARTIFACT_BYTES", 50)
    with pytest.raises(ReportSafetyError, match="MAX_ARTIFACT_BYTES"):
        serialize_report_json(report)
    with pytest.raises(ReportSafetyError, match="MAX_ARTIFACT_BYTES"):
        serialize_calls_csv(report)
    assert MAX_ARTIFACT_BYTES == 5 * 1024 * 1024


def test_cli_zero_warnings_live_opt_in_guards_and_atomic_write(tmp_path: Path) -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(backend_dir)
    env["ENABLE_LIVE_PROVIDER_TESTS"] = "false"

    help_proc = subprocess.run(
        [sys.executable, "-W", "error::RuntimeWarning", "-m", "app.benchmark.cli", "--help"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert help_proc.returncode == 0, help_proc.stderr

    # --live-opt-in forbidden with offline modes.
    bad_opt = subprocess.run(
        [
            sys.executable,
            "-W",
            "error::RuntimeWarning",
            "-m",
            "app.benchmark.cli",
            "--execution-mode",
            "offline_mock",
            "--live-opt-in",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert bad_opt.returncode == 2
    assert "forbidden" in bad_opt.stderr.lower()

    # Contradictory --execution-mode vs declared scenario mode rejected.
    bad_mode = subprocess.run(
        [
            sys.executable,
            "-W",
            "error::RuntimeWarning",
            "-m",
            "app.benchmark.cli",
            "--scenario",
            "fault_injection_resilience",
            "--execution-mode",
            "offline_mock",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert bad_mode.returncode == 2
    assert "conflicts" in bad_mode.stderr.lower()

    # Protected paths (app, tests, requirements.txt) and symlink traversal rejected.
    for protected_target in (
        backend_dir / "app" / "benchmark" / "should_not_exist.json",
        backend_dir / "tests" / "evil.json",
        backend_dir / "requirements.txt",
    ):
        with pytest.raises(ReportSafetyError, match="protected path"):
            write_text_atomic(protected_target, "{}\n")

    sym_dir = tmp_path / "sym_protected"
    sym_dir.symlink_to(backend_dir / "eval_data")
    with pytest.raises(ReportSafetyError, match="protected path"):
        write_text_atomic(sym_dir / "evil.json", "{}\n")

    out_json = tmp_path / "report.json"
    out_csv = tmp_path / "calls.csv"
    out_cost = tmp_path / "costs.csv"
    run_proc = subprocess.run(
        [
            sys.executable,
            "-W",
            "error::RuntimeWarning",
            "-m",
            "app.benchmark.cli",
            "--scenario",
            "cost_comparison_suite",
            "--total-calls",
            "5",
            "--output-json",
            str(out_json),
            "--output-calls-csv",
            str(out_csv),
            "--output-cost-csv",
            str(out_cost),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert run_proc.returncode == 0, run_proc.stderr
    assert "OFFLINE MOCK BENCHMARK" in run_proc.stdout
    assert out_json.is_file() and out_csv.is_file() and out_cost.is_file()
    assert "\r" not in out_json.read_text(encoding="utf-8")


def test_wave6_redaction_bypasses_and_otp_groups() -> None:
    # M30-P9-H1: quoted value after scheme, bare schemes at max_chars=None, JSON/colon secrets.
    bypass_samples = [
        ('Authorization: Bearer "mysecret999"', "mysecret999"),
        ("Authorization: Basic 'user:pass123'", "user:pass123"),
        ("Bearer mybaresecret987654", "mybaresecret987654"),
        ("Basic dXNlcjpwYXNzMTIzNDU=", "dXNlcjpwYXNz12345"[:12]),
        ("ApiKey custombarekey1234", "custombarekey1234"),
        ("Token AbCdEf123456", "AbCdEf123456"),
        ('{"api_key": "supersecretvalue123"}', "supersecretvalue123"),
        ('{"token": "supersecretvalue123"}', "supersecretvalue123"),
        ("password: my_secret_pass_99", "my_secret_pass_99"),
    ]
    for raw, leaked in bypass_samples:
        red = sanitize_benchmark_text(raw, max_chars=None)
        assert leaked not in red, (raw, red)
        assert "[REDACTED" in red, (raw, red)
        with pytest.raises(ReportSafetyError):
            assert_report_safe({"error_message": raw})

    # Strict [REDACTED] lookahead must reject suffix leaks and truncated markers.
    for tricky in (
        "Authorization: [REDACTED]leaked",
        "Authorization: [REDACTED] secret123",
        "Authorization: [REDACTED] AbCdEf9",
        "x-api-key: [REDACTED]leaked",
        "key=[REDACTED]leaked",
        "Authorization: [REDACTED",
    ):
        with pytest.raises(ReportSafetyError):
            assert_report_safe({"error_message": tricky})

    # Legitimate redacted message and harmless words must pass cleanly!
    assert_report_safe({"error_message": "HTTP 401 Authorization: [REDACTED] failed"})
    harmless = "token counts and token growth on basic tier with digest summary"
    assert sanitize_benchmark_text(harmless, max_chars=None) == harmless
    assert_report_safe({"note": harmless})

    # M30-P9-M5: space- and hyphen-separated OTP digit groups.
    for otp_sample, frag in (
        ("otp 482 913", "482"),
        ("otp is 4 8 2 9 1 3", "9 1 3"),
        ("Your verification code: 123 456", "456"),
        ("passcode=48-29-13", "29"),
    ):
        red_otp = sanitize_benchmark_text(otp_sample, max_chars=None)
        assert "[REDACTED_OTP]" in red_otp, (otp_sample, red_otp)
        assert frag not in red_otp, (otp_sample, red_otp)
        with pytest.raises(ReportSafetyError):
            assert_report_safe({"error_message": otp_sample})


def test_wave6_cli_hardening_and_env_blocks(tmp_path: Path) -> None:
    backend_dir = Path(__file__).resolve().parents[1]
    repo_root = backend_dir.parent
    env = dict(os.environ)
    env["PYTHONPATH"] = str(backend_dir)
    env["ENABLE_LIVE_PROVIDER_TESTS"] = "false"

    # --execution-mode live_provider --live-opt-in still exits 2 (not wired for automatic CLI).
    live_proc = subprocess.run(
        [
            sys.executable,
            "-W",
            "error::RuntimeWarning",
            "-m",
            "app.benchmark.cli",
            "--execution-mode",
            "live_provider",
            "--live-opt-in",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert live_proc.returncode == 2
    assert "not wired" in live_proc.stderr.lower()

    # Invalid --pricing-as-of-date and --total-calls rejected with exit 2.
    for bad_args in (
        ["--pricing-as-of-date", "2026-13-45"],
        ["--total-calls", "0"],
        ["--total-calls", "51"],
    ):
        proc = subprocess.run(
            [sys.executable, "-W", "error::RuntimeWarning", "-m", "app.benchmark.cli", *bad_args],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert proc.returncode == 2, (bad_args, proc.returncode, proc.stderr)

    # Blocked CSV path must NOT leave a partially written JSON file behind!
    json_out = tmp_path / "should_not_exist.json"
    partial_proc = subprocess.run(
        [
            sys.executable,
            "-W",
            "error::RuntimeWarning",
            "-m",
            "app.benchmark.cli",
            "--total-calls",
            "2",
            "--output-json",
            str(json_out),
            "--output-calls-csv",
            str(backend_dir / "tests" / "blocked.csv"),
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert partial_proc.returncode == 2
    assert not json_out.exists()

    # Direct blocks on .env, backend/.env, eval_data, frontend, STREAMING_PROTOCOL.md, .git.
    for protected_target in (
        repo_root / ".env",
        repo_root / ".env.local",
        backend_dir / ".env",
        backend_dir / ".env.production",
        backend_dir / "eval_data" / "x.json",
        repo_root / "frontend" / "x.json",
        repo_root / "docs" / "STREAMING_PROTOCOL.md",
        repo_root / ".git" / "config",
    ):
        with pytest.raises(ReportSafetyError, match="protected"):
            write_text_atomic(protected_target, "{}\n")


def test_wave7_redos_redacted_corruption_bypasses_and_false_positives() -> None:
    import time

    # M30-P9R2-H1: end-to-end strictly linear runtime (< 0.25s) on 50k inputs (incl. '@bad').
    upper_50k = "A" * 50_000
    lower_50k = "a" * 50_000
    for fn in (
        lambda: sanitize_benchmark_text("Basic " + upper_50k, max_chars=None),
        lambda: assert_report_safe({"m": "Basic " + upper_50k}),
        lambda: assert_report_safe({"m": "Basic " + lower_50k}),
        lambda: assert_report_safe({"m": "Authorization: [REDACTED] " + upper_50k}),
        lambda: assert_report_safe({"m": upper_50k + "@bad"}),
    ):
        t0 = time.perf_counter()
        fn()
        elapsed = time.perf_counter() - t0
        assert elapsed < 0.35, f"ReDoS regression: took {elapsed:.3f}s"

    # Windowed linear PII scan must still detect PII at the tail of a 50k string.
    with pytest.raises(ReportSafetyError):
        assert_report_safe({"m": upper_50k + " user@example.com"})
    with pytest.raises(ReportSafetyError):
        assert_report_safe({"m": upper_50k + " 9876543210"})

    # Self-contained phone masking preserved at max_chars=240.
    assert sanitize_benchmark_text("call 9876543210 now", max_chars=240) == "call ******3210 now"

    # M30-P9R2-H2: never emit [REDACTED]], sanitize dirty suffixes cleanly at max_chars=None and 240.
    clean_redacted = (
        "Authorization: [REDACTED] clean message",
        "HTTP 401 Authorization: [REDACTED] failed",
    )
    for msg in clean_redacted:
        for cap in (None, 240):
            out = sanitize_benchmark_text(msg, max_chars=cap)
            assert out == msg, (msg, cap, out)
            assert "[REDACTED]]" not in out
            assert_report_safe({"error_message": out})

    dirty_redacted = (
        ("Authorization: [REDACTED]leaked", "leaked"),
        ("Authorization: [REDACTED] secret123", "secret123"),
        ("password: [REDACTED]leaked", "leaked"),
        ("key=[REDACTED]leaked", "leaked"),
        ("x-api-key: [REDACTED]leaked", "leaked"),
    )
    for raw, frag in dirty_redacted:
        with pytest.raises(ReportSafetyError):
            assert_report_safe({"error_message": raw})
        for cap in (None, 240):
            out = sanitize_benchmark_text(raw, max_chars=cap)
            assert "[REDACTED]]" not in out, (raw, cap, out)
            assert frag not in out, (raw, cap, out)
            assert_report_safe({"error_message": out})

    with pytest.raises(ReportSafetyError):
        assert_report_safe({"error_message": "Authorization: [REDACTED]]"})

    # M30-P9R2-M2: quoted values after [REDACTED], unmatched/unclosed quotes, post-quote suffixes, multi-token.
    edge_bypasses = (
        ('Authorization: [REDACTED] "secret"', "secret"),
        ('x-api-key: [REDACTED]"leaked', "leaked"),
        ('Authorization: Bearer "mysecret999', "mysecret999"),
        ('Authorization: Bearer "foo"bar123', "bar123"),
        ("Authorization: Bearer token_part1 token_part2", "token_part2"),
    )
    for raw, frag in edge_bypasses:
        with pytest.raises(ReportSafetyError):
            assert_report_safe({"error_message": raw})
        for cap in (None, 240):
            out = sanitize_benchmark_text(raw, max_chars=cap)
            assert frag not in out, (raw, cap, out)
            assert "[REDACTED]]" not in out, (raw, cap, out)
            assert_report_safe({"error_message": out})

    # M30-P9R2-L1 & L3: TitleCase prose, clean [REDACTED] punctuation, and ISO-date OTP must pass untouched.
    uncorrupted = (
        "Token Budget exceeded",
        "Token Streaming enabled",
        "Digest Header missing",
        "Authorization: Bearer [REDACTED]",
        "Authorization: [REDACTED].",
        "Authorization: [REDACTED])",
        "Authorization: [REDACTED]: extra",
        "otp 2026-12-31",
    )
    for text in uncorrupted:
        assert_report_safe({"note": text})
        for cap in (None, 240):
            assert sanitize_benchmark_text(text, max_chars=cap) == text, (text, cap)

    for raw, frag in (
        ("Basic abc12", "abc12"),
        ("Token a1b2c", "a1b2c"),
        ("secret: mysecret123", "mysecret123"),
    ):
        with pytest.raises(ReportSafetyError):
            assert_report_safe({"error_message": raw})
        out = sanitize_benchmark_text(raw, max_chars=None)
        assert frag not in out, (raw, out)
        assert "[REDACTED]" in out, (raw, out)
        assert_report_safe({"error_message": out})

    assert (
        sanitize_benchmark_text("Basic abcdef,token=123", max_chars=None)
        == "Basic abcdef,token=[REDACTED]"
    )


def test_wave7b_round3_audit_closures() -> None:
    # M30-P9R3-M1: quoted scheme+[REDACTED] auth headers must reject raw and redact cleanly at both caps.
    quoted_scheme_cases = (
        ('Authorization: "Basic [REDACTED]" secret123', "secret123"),
        ("Authorization: 'Basic [REDACTED]' secret123", "secret123"),
        ('Authorization: "Token [REDACTED]" secret123', "secret123"),
        ('Authorization: "Bearer [REDACTED]" secret123', "secret123"),
        ('Authorization: "Bearer [REDACTED]" "secret"', "secret"),
        ("Authorization: 'Bearer [REDACTED]' secret123", "secret123"),
        ('Authorization: "Bearer [REDACTED]"', '"'),
    )
    for raw, forbidden in quoted_scheme_cases:
        with pytest.raises(ReportSafetyError):
            assert_report_safe({"error_message": raw})
        for cap in (None, 240):
            out = sanitize_benchmark_text(raw, max_chars=cap)
            assert forbidden not in out, (raw, cap, out)
            assert out.count('"') % 2 == 0 and out.count("'") % 2 == 0, (raw, cap, out)
            assert_report_safe({"error_message": out})

    for cap in (None, 240):
        clean_out = sanitize_benchmark_text(
            'Authorization: "Bearer [REDACTED]" clean message', max_chars=cap
        )
        assert clean_out == "Authorization: [REDACTED] clean message"
        assert_report_safe({"error_message": clean_out})

    # M30-P9R3-L1: bare Basic/Token/Digest [REDACTED] suffixes.
    bare_suffix_cases = (
        ("Basic [REDACTED]]", "Basic [REDACTED]"),
        ("Token [REDACTED]]", "Token [REDACTED]"),
        ("Digest [REDACTED]]", "Digest [REDACTED]"),
        ("Basic [REDACTED]leaked", "Basic [REDACTED]"),
        ('Basic [REDACTED]"leaked', "Basic [REDACTED]"),
    )
    for raw, expected in bare_suffix_cases:
        with pytest.raises(ReportSafetyError):
            assert_report_safe({"error_message": raw})
        for cap in (None, 240):
            out = sanitize_benchmark_text(raw, max_chars=cap)
            assert out == expected, (raw, cap, out)
            assert_report_safe({"error_message": out})

    assert_report_safe({"note": "Basic [REDACTED] clean"})
    assert sanitize_benchmark_text("Basic [REDACTED] clean", max_chars=None) == "Basic [REDACTED] clean"

    # M30-P9R3-L2: punctuation-glued suffixes after [REDACTED] + closing JSON '}' preservation.
    glued_cases = (
        "Authorization: [REDACTED]:secret123",
        "Authorization: [REDACTED].secret123",
        "Authorization: [REDACTED])secret123",
        "Authorization: [REDACTED]}secret123",
        "Authorization: Bearer [REDACTED]:secret123",
        "x-api-key: [REDACTED]:secret123",
        "x-api-key: [REDACTED].secret123",
        "key=[REDACTED]:secret123",
        "key=[REDACTED].secret123",
        "password: [REDACTED]:secret123",
    )
    for raw in glued_cases:
        with pytest.raises(ReportSafetyError):
            assert_report_safe({"error_message": raw})
        for cap in (None, 240):
            out = sanitize_benchmark_text(raw, max_chars=cap)
            assert "secret123" not in out, (raw, cap, out)
            assert_report_safe({"error_message": out})

    assert_report_safe({"note": '{"api_key": [REDACTED]}'})
    assert sanitize_benchmark_text('{"api_key": [REDACTED]}', max_chars=None) == '{"api_key": [REDACTED]}'
    assert sanitize_benchmark_text('{"api_key": [REDACTED]leaked}', max_chars=None) == '{"api_key": [REDACTED]}'

    # M30-P9R3-L3: RFC 5321 long emails (132-char and 254-char) straddling 768-char window boundaries.
    email_132 = "a@" + ("b" * 126) + ".com"
    email_254 = ("a" * 64) + "@" + ("b" * 185) + ".com"
    assert len(email_132) == 132
    assert len(email_254) == 254
    for payload in (
        ("x" * 650) + " " + email_132 + " " + ("z" * 600),
        ("x" * 650) + email_132 + ("z" * 600),
        ("x" * 600) + " " + email_254 + " " + ("z" * 600),
        ("x" * 600) + email_254 + ("z" * 600),
    ):
        with pytest.raises(ReportSafetyError):
            assert_report_safe({"note": payload})


def test_wave7c_round4_low_closures() -> None:
    import time

    # M30-P9R4-L1: multi-char closing-punctuation runs after [REDACTED] / "[REDACTED]" must reject & redact.
    multi_punct_cases = (
        ("Authorization: [REDACTED]}}secret123", "secret123"),
        ("Authorization: [REDACTED]})secret123", "secret123"),
        ("Authorization: [REDACTED]))secret123", "secret123"),
        ('{"api_key": [REDACTED]}}secret123', "secret123"),
        ("x-api-key: [REDACTED]}}secret123", "secret123"),
        ("key=[REDACTED]}}secret123", "secret123"),
        ("password: [REDACTED]})secret123", "secret123"),
        ("Basic [REDACTED]}}secret123", "secret123"),
        ("Basic [REDACTED]})secret123", "secret123"),
        ('Authorization: "[REDACTED]"}]secret123', "secret123"),
        ("Authorization: '[REDACTED]'}}secret123", "secret123"),
        ('x-api-key: "[REDACTED]"}}secret123', "secret123"),
        ('key="[REDACTED]"}}secret123', "secret123"),
    )
    for raw, frag in multi_punct_cases:
        with pytest.raises(ReportSafetyError):
            assert_report_safe({"error_message": raw})
        for cap in (None, 240):
            out = sanitize_benchmark_text(raw, max_chars=cap)
            assert frag not in out, (raw, cap, out)
            assert_report_safe({"error_message": out})

    big_brace = "Authorization: [REDACTED]" + ("}" * 50_000) + "x"
    t0 = time.perf_counter()
    with pytest.raises(ReportSafetyError):
        assert_report_safe({"error_message": big_brace})
    big_out = sanitize_benchmark_text(big_brace, max_chars=None)
    assert time.perf_counter() - t0 < 0.35
    assert big_out == "Authorization: [REDACTED]"
    assert_report_safe({"error_message": big_out})

    # Closing JSON braces/brackets preserved on clean payloads.
    assert_report_safe({"note": '{"api_key": [REDACTED]}}'})
    assert sanitize_benchmark_text('{"api_key": [REDACTED]}}', max_chars=None) == '{"api_key": [REDACTED]}}'
    assert sanitize_benchmark_text('[{"api_key": "foo"}]', max_chars=None) == '[{"api_key": [REDACTED]}]'
    assert_report_safe({"note": '[{"api_key": "[REDACTED]"}]'})
    assert sanitize_benchmark_text('[{"api_key": "[REDACTED]"}]', max_chars=None) == '[{"api_key": "[REDACTED]"}]'

    # M30-P9R4-L2: adjacent quote or '}' immediately after closing quote.
    adj_quote_cases = (
        ('Authorization: "Bearer [REDACTED]"\'leaked123', "leaked123"),
        ('Authorization: "Bearer [REDACTED]""leaked123', "leaked123"),
        ("Authorization: 'Bearer [REDACTED]'\"leaked123", "leaked123"),
        ('Authorization: "Bearer foo"\'leaked123', "leaked123"),
        ('Authorization: "Bearer foo""leaked123', "leaked123"),
        ('Authorization: "Bearer foo"}leaked123', "leaked123"),
        ('key="foo"\'leaked123', "leaked123"),
        ('x-api-key: "foo"\'leaked123', "leaked123"),
        ('x-api-key: "foo""leaked123', "leaked123"),
    )
    for raw, frag in adj_quote_cases:
        with pytest.raises(ReportSafetyError):
            assert_report_safe({"error_message": raw})
        for cap in (None, 240):
            out = sanitize_benchmark_text(raw, max_chars=cap)
            assert frag not in out, (raw, cap, out)
            assert out.count('"') % 2 == 0 and out.count("'") % 2 == 0, (raw, cap, out)
            assert_report_safe({"error_message": out})

    # M30-P9R4-L3: bare Basic/Token/Digest with unclosed [REDACTED.
    for raw, expected in (
        ("Basic [REDACTED", "Basic [REDACTED]"),
        ("Token [REDACTED", "Token [REDACTED]"),
        ("Digest [REDACTED", "Digest [REDACTED]"),
    ):
        with pytest.raises(ReportSafetyError):
            assert_report_safe({"error_message": raw})
        out = sanitize_benchmark_text(raw, max_chars=None)
        assert out == expected, (raw, out)
        assert_report_safe({"error_message": out})
