"""Warning-free module CLI for VoiceCare v2 Milestone 30 benchmark runner & cost model."""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from pathlib import Path
import sys
from typing import Optional

from app.benchmark.cost_model import PRICING_RETRIEVED_DATE
from app.benchmark.reporting import (
    ReportSafetyError,
    format_console_summary,
    serialize_calls_csv,
    serialize_cost_comparisons_csv,
    serialize_report_json,
    validate_output_path,
    write_text_atomic,
)
from app.benchmark.runner import LiveGateDeniedError
from app.benchmark.scenarios import SCENARIO_REGISTRY, run_named_scenario

SCENARIO_MODES: dict[str, str] = {
    "sequential_50_mock_baseline": "offline_mock",
    "concurrent_50_mock_c5": "offline_mock",
    "simulated_realistic_50_c4": "offline_simulated",
    "fault_injection_resilience": "offline_simulated",
    "partial_cancellation_mid_run": "offline_simulated",
    "cost_comparison_suite": "offline_mock",
}


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.benchmark.cli",
        description=(
            "Run VoiceCare v2 M30 offline benchmarks and transparent cost comparisons. "
            "Defaults to the scenario's declared offline mode (zero external API calls). "
            "Never accepts API keys as CLI flags."
        ),
    )
    parser.add_argument(
        "--scenario",
        default="sequential_50_mock_baseline",
        choices=sorted(SCENARIO_REGISTRY.keys()),
        help="Canonical benchmark scenario to run.",
    )
    parser.add_argument(
        "--execution-mode",
        default=None,
        choices=("offline_mock", "offline_simulated", "live_provider"),
        help=(
            "Execution provenance mode (defaults to the selected scenario's declared mode). "
            "Live execution requires --live-opt-in."
        ),
    )
    parser.add_argument(
        "--live-opt-in",
        action="store_true",
        default=False,
        help="Explicit opt-in flag required ONLY with --execution-mode live_provider (rejected on offline modes).",
    )
    parser.add_argument(
        "--total-calls",
        type=int,
        default=50,
        help="Measured call count (1..50, default: 50).",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Deterministic RNG seed (default: 42).",
    )
    parser.add_argument(
        "--pricing-as-of-date",
        default=PRICING_RETRIEVED_DATE,
        help=f"ISO date YYYY-MM-DD for pricing effective-date selection (default: {PRICING_RETRIEVED_DATE}).",
    )
    parser.add_argument(
        "--output-json",
        default=None,
        help="Optional path to write canonical JSON report atomically (protected repo paths blocked).",
    )
    parser.add_argument(
        "--output-calls-csv",
        default=None,
        help="Optional path to write per-call RFC 4180 LF-only CSV atomically.",
    )
    parser.add_argument(
        "--output-cost-csv",
        default=None,
        help="Optional path to write provider stack cost comparison CSV atomically.",
    )
    parser.add_argument(
        "--list-scenarios",
        action="store_true",
        default=False,
        help="List available canonical offline scenarios and exit.",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    """CLI entry point returning 0 on success and 2 on validation, gate, or safety errors."""
    parser = _build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.list_scenarios:
        for name in sorted(SCENARIO_REGISTRY.keys()):
            print(name)
        return 0

    declared_mode = SCENARIO_MODES.get(args.scenario, "offline_mock")
    effective_mode = args.execution_mode if args.execution_mode is not None else declared_mode

    if effective_mode != "live_provider" and args.live_opt_in:
        print(
            "ERROR: --live-opt-in is forbidden with offline execution modes.",
            file=sys.stderr,
        )
        return 2

    if effective_mode == "live_provider":
        if not args.live_opt_in:
            print(
                "ERROR: --execution-mode live_provider requires explicit --live-opt-in.",
                file=sys.stderr,
            )
            return 2
        print(
            "ERROR: Live provider CLI benchmark adapters are not wired for automatic CLI invocation; "
            "pass an explicit live BenchmarkProviderBundle programmatically after quadruple-gate approval.",
            file=sys.stderr,
        )
        return 2

    if args.execution_mode is not None and args.execution_mode != declared_mode:
        print(
            f"ERROR: --execution-mode {args.execution_mode!r} conflicts with scenario "
            f"{args.scenario!r} declared mode {declared_mode!r}.",
            file=sys.stderr,
        )
        return 2

    if args.total_calls < 1 or args.total_calls > 50:
        print("ERROR: --total-calls must be in [1, 50].", file=sys.stderr)
        return 2

    try:
        output_targets: list[tuple[Path, str]] = []
        if args.output_json:
            validate_output_path(args.output_json)
        if args.output_calls_csv:
            validate_output_path(args.output_calls_csv)
        if args.output_cost_csv:
            validate_output_path(args.output_cost_csv)
        report = asyncio.run(
            run_named_scenario(
                args.scenario,
                seed=args.seed,
                total_calls=args.total_calls,
                pricing_as_of_date=args.pricing_as_of_date,
            )
        )
        if args.output_json:
            output_targets.append((Path(args.output_json), serialize_report_json(report)))
        if args.output_calls_csv:
            output_targets.append((Path(args.output_calls_csv), serialize_calls_csv(report)))
        if args.output_cost_csv:
            output_targets.append((Path(args.output_cost_csv), serialize_cost_comparisons_csv(report)))
        for out_path, payload in output_targets:
            write_text_atomic(out_path, payload)
        print(format_console_summary(report), end="")
        return 0
    except (ValueError, ReportSafetyError, LiveGateDeniedError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
