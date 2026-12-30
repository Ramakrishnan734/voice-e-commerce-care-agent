"""Offline tests for the deterministic adapter benchmark harness and triple-gated live mode."""

import pytest

from app.core.config import Settings
from app.services.streaming.providers.benchmark import (
    BenchmarkConfig,
    LIVE_BENCHMARK_LABEL,
    MAX_LIVE_BENCHMARK_SAMPLES,
    MetricStats,
    OFFLINE_BENCHMARK_LABEL,
    compute_nearest_rank_percentile,
    run_offline_adapter_benchmark,
    run_opt_in_live_benchmark,
)


def test_nearest_rank_percentile_and_metric_stats() -> None:
    values = [10.0, 2.0, 4.0, 8.0, 6.0]
    assert compute_nearest_rank_percentile(values, 0.0) == 2.0
    assert compute_nearest_rank_percentile(values, 50.0) == 6.0
    assert compute_nearest_rank_percentile(values, 95.0) == 10.0
    assert compute_nearest_rank_percentile(values, 100.0) == 10.0

    stats = MetricStats.from_samples(values)
    assert stats.sample_count == 5
    assert stats.min == 2.0
    assert stats.max == 10.0
    assert stats.mean == 6.0
    assert stats.to_dict()["p50"] == 6.0

    with pytest.raises(ValueError):
        compute_nearest_rank_percentile([], 50.0)
    with pytest.raises(ValueError):
        compute_nearest_rank_percentile([1.0], 101.0)
    with pytest.raises(ValueError):
        MetricStats.from_samples([])


def test_benchmark_config_rejects_bool_and_out_of_bounds() -> None:
    cfg = BenchmarkConfig(warmup_iterations=2, iterations=10)
    assert cfg.warmup_iterations == 2
    assert cfg.iterations == 10

    for bad_kwargs in (
        {"warmup_iterations": True},
        {"warmup_iterations": -1},
        {"warmup_iterations": 51},
        {"iterations": False},
        {"iterations": 0},
        {"iterations": 501},
    ):
        with pytest.raises(ValueError):
            BenchmarkConfig(**bad_kwargs)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_offline_adapter_benchmark_emits_required_label_metrics_and_tracemalloc() -> None:
    result = await run_offline_adapter_benchmark(
        BenchmarkConfig(warmup_iterations=1, iterations=5)
    )
    assert result["label"] == OFFLINE_BENCHMARK_LABEL
    assert "NOT LIVE PROVIDER LATENCY" in result["label"]
    assert result["is_live"] is False
    assert result["warmup_iterations"] == 1
    assert result["iterations"] == 5

    expected_metrics = {
        "adapter_init_ms",
        "route_and_registry_lookup_ms",
        "dispatch_first_event_ms",
        "event_creation_ms",
        "error_normalization_ms",
        "cancel_propagation_ms",
        "timeout_detection_ms",
    }
    assert set(result["metrics_ms"].keys()) == expected_metrics
    for name in expected_metrics:
        stat = result["metrics_ms"][name]
        assert stat["sample_count"] == 5
        assert stat["min"] <= stat["p50"] <= stat["p95"] <= stat["p99"] <= stat["max"]
        assert stat["min"] >= 0.0

    mem = result["memory_delta_bytes"]
    assert set(mem.keys()) == {"net_current_bytes", "peak_bytes"}
    assert mem["net_current_bytes"] >= 0
    assert mem["peak_bytes"] >= 0


@pytest.mark.asyncio
async def test_opt_in_live_benchmark_enforces_triple_gate(monkeypatch) -> None:
    called = 0

    async def _op(_budget) -> str:
        nonlocal called
        called += 1
        return "should-not-run"

    monkeypatch.setenv("ENABLE_LIVE_PROVIDER_TESTS", "false")
    test_settings = Settings(app_env="test", enable_live_provider_tests=False)

    # Gate 1: explicit_opt_in=False blocks.
    with pytest.raises(PermissionError, match="explicit_opt_in"):
        await run_opt_in_live_benchmark(
            _op,
            settings=test_settings,
            provider_name="openai_compatible",
            api_key_env_var="OPENAI_COMPAT_API_KEY",
            api_key="sk-fake-present",
            explicit_opt_in=False,
        )

    # Gate 2: production blocks even with explicit_opt_in=True.
    prod_settings = Settings(app_env="production", enable_live_provider_tests=False)
    with pytest.raises(PermissionError, match="production"):
        await run_opt_in_live_benchmark(
            _op,
            settings=prod_settings,
            provider_name="openai_compatible",
            api_key_env_var="OPENAI_COMPAT_API_KEY",
            api_key="sk-fake-present",
            explicit_opt_in=True,
        )

    live_enabled_settings = Settings(app_env="test", enable_live_provider_tests=True)

    # Sample bound check.
    with pytest.raises(ValueError):
        await run_opt_in_live_benchmark(
            _op,
            settings=live_enabled_settings,
            provider_name="openai_compatible",
            api_key_env_var="OPENAI_COMPAT_API_KEY",
            api_key="sk-fake-present",
            samples=MAX_LIVE_BENCHMARK_SAMPLES + 1,
            explicit_opt_in=True,
        )

    # Gate 3: ENABLE_LIVE_PROVIDER_TESTS=false blocks cleanly without executing operation.
    with pytest.raises(PermissionError, match="ENABLE_LIVE_PROVIDER_TESTS"):
        await run_opt_in_live_benchmark(
            _op,
            settings=live_enabled_settings,
            provider_name="openai_compatible",
            api_key_env_var="OPENAI_COMPAT_API_KEY",
            api_key="sk-fake-present",
            explicit_opt_in=True,
        )
    # M28-IMPL-L6: settings.enable_live_provider_tests=False blocks even if env var is true.
    monkeypatch.setenv("ENABLE_LIVE_PROVIDER_TESTS", "true")
    with pytest.raises(PermissionError, match="settings.enable_live_provider_tests"):
        await run_opt_in_live_benchmark(
            _op,
            settings=test_settings,
            provider_name="openai_compatible",
            api_key_env_var="OPENAI_COMPAT_API_KEY",
            api_key="sk-fake-present",
            explicit_opt_in=True,
        )
    assert called == 0
