"""Mutual HMAC-SHA256 handshake for local loopback session authentication."""

from __future__ import annotations

import hashlib
import hmac
import secrets

DOMAIN_CLIENT = b"deskpilot-runtime-proof-v1\n"
DOMAIN_ENGINE = b"deskpilot-engine-proof-v1\n"
MIN_TOKEN_BYTES = 16
MIN_NONCE_CHARS = 16


def generate_owner_token() -> str:
    """Create a cryptographically strong 32-byte hex owner secret."""
    return secrets.token_hex(32)


def generate_nonce() -> str:
    """Create a fresh 16-byte hex challenge nonce."""
    return secrets.token_hex(16)


def _compute_digest(token: str, domain: bytes, nonce: str) -> str:
    if len(token.encode("utf-8")) < MIN_TOKEN_BYTES:
        raise ValueError("owner token is too short")
    if len(nonce) < MIN_NONCE_CHARS:
        raise ValueError("nonce must be at least 16 characters")
    mac = hmac.new(token.encode("utf-8"), domain + nonce.encode("utf-8"), hashlib.sha256)
    return mac.hexdigest()


def client_proof(token: str, nonce: str) -> str:
    return _compute_digest(token, DOMAIN_CLIENT, nonce)


def engine_proof(token: str, nonce: str) -> str:
    return _compute_digest(token, DOMAIN_ENGINE, nonce)


def verify_client_proof(token: str, nonce: str, candidate: str) -> bool:
    if not isinstance(candidate, str) or len(candidate) != 64:
        return False
    expected = client_proof(token, nonce)
    return hmac.compare_digest(expected, candidate.lower())


def verify_engine_proof(token: str, nonce: str, candidate: str) -> bool:
    if not isinstance(candidate, str) or len(candidate) != 64:
        return False
    expected = engine_proof(token, nonce)
    return hmac.compare_digest(expected, candidate.lower())
