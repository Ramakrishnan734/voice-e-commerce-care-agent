"""Cryptographic primitives for CSPRNG OTP generation, keyed HMAC hashing, and verification."""

import hashlib
import hmac
import secrets
from typing import Optional


def generate_otp(length: int = 6) -> str:
    """Generate a cryptographically secure numeric OTP preserving leading zeros."""
    if length < 4 or length > 8:
        raise ValueError("OTP length must be between 4 and 8 digits.")
    return f"{secrets.randbelow(10**length):0{length}d}"


def generate_salt(nbytes: int = 16) -> str:
    """Generate a cryptographically random hex salt for a single OTP challenge."""
    return secrets.token_hex(nbytes)


def is_valid_otp_format(raw: Optional[str], length: int = 6) -> bool:
    """Return True strictly if `raw` is a string of exactly `length` ASCII digits."""
    if not isinstance(raw, str):
        return False
    return len(raw) == length and raw.isascii() and raw.isdigit()


def hash_otp(
    otp: str,
    *,
    secret_key: str,
    session_id: str,
    customer_id: int,
    salt: str,
) -> str:
    """Compute a domain-separated HMAC-SHA256 digest of an OTP challenge."""
    message = f"otp:{session_id}:{customer_id}:{salt}:{otp}".encode("utf-8")
    return hmac.new(secret_key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def verify_otp_hash(
    candidate_otp: str,
    *,
    expected_hash: str,
    secret_key: str,
    session_id: str,
    customer_id: int,
    salt: str,
    length: int = 6,
) -> bool:
    """Verify a candidate OTP against its stored HMAC-SHA256 digest in constant time."""
    if not is_valid_otp_format(candidate_otp, length=length):
        return False
    if not expected_hash or not salt:
        return False
    computed = hash_otp(
        candidate_otp,
        secret_key=secret_key,
        session_id=session_id,
        customer_id=customer_id,
        salt=salt,
    )
    return hmac.compare_digest(computed, expected_hash)


def hash_mobile_for_rate_limit(normalized_mobile: str, secret_key: str) -> str:
    """Compute a stable HMAC-SHA256 identifier for Redis rate-limit keys (no raw phone in keys)."""
    message = f"rl_mobile:{normalized_mobile}".encode("utf-8")
    return hmac.new(secret_key.encode("utf-8"), message, hashlib.sha256).hexdigest()


def generate_decoy_challenge_hash(secret_key: str) -> tuple[str, str]:
    """Generate a random salt and unmatchable HMAC digest for anti-enumeration decoy challenges."""
    salt = generate_salt()
    random_material = secrets.token_hex(32)
    digest = hmac.new(
        secret_key.encode("utf-8"),
        f"decoy:{salt}:{random_material}".encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()
    return salt, digest
