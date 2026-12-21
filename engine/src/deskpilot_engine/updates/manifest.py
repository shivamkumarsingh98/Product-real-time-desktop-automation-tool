"""Signed release update manifest verifier (fail-closed, SHA-256 + Ed25519 hook)."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

_SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)$")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

SignatureVerifier = Callable[[bytes, str, str], bool]  # (canonical_payload, sig_hex, pubkey_id) -> bool


class UpdateValidationError(ValueError):
    """Raised when an update manifest or artifact fails integrity verification."""


@dataclass(frozen=True)
class UpdateManifest:
    version: str
    platform: str
    url: str
    sha256: str
    key_id: str
    signature: str


def _parse_semver(version: str) -> tuple[int, int, int]:
    m = _SEMVER_RE.match(version.strip())
    if not m:
        raise UpdateValidationError(f"invalid semver version: {version!r}")
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def verify_manifest(
    raw_json: str,
    *,
    current_version: str,
    platform: str,
    trusted_key_ids: frozenset[str],
    signature_verifier: SignatureVerifier,
) -> UpdateManifest:
    """Strictly verify update metadata and cryptographic signature before downloading."""
    try:
        data = json.loads(raw_json)
    except json.JSONDecodeError as exc:
        raise UpdateValidationError("malformed update manifest JSON") from exc

    required = {"version", "platform", "url", "sha256", "key_id", "signature"}
    if not isinstance(data, dict) or not required.issubset(data.keys()):
        raise UpdateValidationError("manifest missing required fields")

    ver = str(data["version"])
    if _parse_semver(ver) <= _parse_semver(current_version):
        raise UpdateValidationError(f"manifest version {ver} is not newer than {current_version}")
    if str(data["platform"]).lower() != platform.lower():
        raise UpdateValidationError("manifest platform mismatch")

    url = str(data["url"])
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.netloc:
        raise UpdateValidationError("update artifact URL must use https://")

    sha = str(data["sha256"]).lower()
    if not _SHA256_RE.match(sha):
        raise UpdateValidationError("manifest sha256 must be 64 lowercase hex characters")

    key_id = str(data["key_id"])
    if key_id not in trusted_key_ids:
        raise UpdateValidationError(f"untrusted signing key_id: {key_id}")

    sig = str(data["signature"]).lower()
    signed_fields = {k: data[k] for k in ("version", "platform", "url", "sha256", "key_id")}
    canonical = json.dumps(signed_fields, sort_keys=True, separators=(",", ":")).encode("utf-8")
    if not signature_verifier(canonical, sig, key_id):
        raise UpdateValidationError("manifest signature verification failed")

    return UpdateManifest(version=ver, platform=platform.lower(), url=url, sha256=sha, key_id=key_id, signature=sig)


def verify_artifact_sha256(artifact_bytes: bytes, expected_sha256: str) -> bool:
    return hashlib.sha256(artifact_bytes).hexdigest() == expected_sha256.lower()


def make_ed25519_verifier(trusted_public_keys_raw: dict[str, bytes]) -> SignatureVerifier:
    """Create a real Ed25519 signature verifier backed by `cryptography`."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    def _verify(canonical_payload: bytes, sig_hex: str, key_id: str) -> bool:
        raw_pub = trusted_public_keys_raw.get(key_id)
        if raw_pub is None:
            return False
        try:
            pub = Ed25519PublicKey.from_public_bytes(raw_pub)
            sig = bytes.fromhex(sig_hex)
            pub.verify(sig, canonical_payload)
            return True
        except (InvalidSignature, ValueError):
            return False

    return _verify
