"""Explicit fail-safe two-level kill-switch for live external provider tests."""

from dataclasses import dataclass
import os
from typing import Any, Optional

_UNSET = object()

_PLACEHOLDER_API_KEYS: frozenset[str] = frozenset(
    {
        "your_groq_api_key_here",
        "your_elevenlabs_api_key_here",
        "your_sarvam_api_key_here",
        "your_smallest_api_key_here",
        "your_openai_api_key_here",
        "your_gemini_api_key_here",
        "your_openai_compat_api_key_here",
        "changeme",
        "change_me",
    }
)


@dataclass(frozen=True)
class LiveProviderGateResult:
    """Result of evaluating the two-level live external provider verification gate."""

    allowed: bool
    reason: str
    invalid_switch: bool = False


def parse_strict_bool_switch(
    raw: Any,
    *,
    var_name: str = "ENABLE_LIVE_PROVIDER_TESTS",
) -> bool:
    """Strictly parse a boolean kill-switch value ('true' or 'false').

    None or empty string defaults to False. Any other value raises ValueError.
    """
    if isinstance(raw, bool):
        return raw
    if raw is None:
        return False
    if isinstance(raw, str):
        normalized = raw.strip().lower()
        if normalized == "" or normalized == "false":
            return False
        if normalized == "true":
            return True
    raise ValueError(f"{var_name} must be strictly 'true' or 'false'.")


def is_valid_api_key(value: Optional[str]) -> bool:
    """Return True only when value is a non-empty, non-placeholder credential string."""
    if not isinstance(value, str):
        return False
    cleaned = value.strip()
    if not cleaned:
        return False
    return cleaned.lower() not in _PLACEHOLDER_API_KEYS


def evaluate_live_provider_gate(
    *,
    provider_name: str,
    api_key_env_var: str,
    api_key: Optional[str] = None,
    raw_switch: Any = _UNSET,
) -> LiveProviderGateResult:
    """Evaluate Gate 1 (master switch) and Gate 2 (provider API key) safely."""
    switch_val = os.getenv("ENABLE_LIVE_PROVIDER_TESTS") if raw_switch is _UNSET else raw_switch

    try:
        switch_enabled = parse_strict_bool_switch(
            switch_val,
            var_name="ENABLE_LIVE_PROVIDER_TESTS",
        )
    except ValueError:
        return LiveProviderGateResult(
            allowed=False,
            reason=(
                "Live provider verification disabled: invalid ENABLE_LIVE_PROVIDER_TESTS "
                "value (expected 'true' or 'false')"
            ),
            invalid_switch=True,
        )

    if not switch_enabled:
        return LiveProviderGateResult(
            allowed=False,
            reason="Live provider verification disabled by ENABLE_LIVE_PROVIDER_TESTS",
        )

    resolved_key = os.getenv(api_key_env_var) if api_key is None else api_key
    if not is_valid_api_key(resolved_key):
        return LiveProviderGateResult(
            allowed=False,
            reason=f"Skipped: {api_key_env_var} not configured",
        )

    return LiveProviderGateResult(
        allowed=True,
        reason=f"enabled:{provider_name}",
    )


def require_live_provider(
    *,
    provider_name: str,
    api_key_env_var: str,
    api_key: Optional[str] = None,
) -> None:
    """Skip the current pytest test immediately unless both live-test gates pass."""
    result = evaluate_live_provider_gate(
        provider_name=provider_name,
        api_key_env_var=api_key_env_var,
        api_key=api_key,
    )
    if not result.allowed:
        import pytest

        pytest.skip(result.reason)
