"""Egress policy guard preventing unauthorized or silent cloud data transfers."""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass
from urllib.parse import urlsplit

from ..providers.http_adapters import DEFAULT_BASE_URLS, split_provider_spec

OFFLINE_VENDORS = frozenset({"demo", "offline", "none"})
SELF_HOSTED_VENDORS = frozenset({"ollama", "lmstudio", "vllm", "openai-compatible"})


def is_loopback_host(hostname: str | None) -> bool:
    if not hostname:
        return False
    low = hostname.strip().lower()
    if low == "localhost":
        return True
    try:
        return ipaddress.ip_address(low).is_loopback
    except ValueError:
        return False


def is_local_spec(spec: str, *, base_url: str | None = None) -> bool:
    """Return True strictly when `spec` never transmits data off this device."""
    vendor, _ = split_provider_spec(spec)
    if vendor in OFFLINE_VENDORS:
        return True
    if vendor in SELF_HOSTED_VENDORS:
        url = base_url or DEFAULT_BASE_URLS.get(vendor, "")
        return bool(url) and is_loopback_host(urlsplit(url).hostname)
    return False


class EgressDeniedError(PermissionError):
    """Raised when a requested backend violates user or organization egress rules."""


@dataclass(frozen=True)
class EgressDecision:
    planner_spec: str
    verifier_spec: str
    speech_spec: str
    hosted_services: tuple[str, ...]
    isolation_notes: tuple[str, ...]


def enforce_egress_policy(
    *,
    planner_spec: str,
    verifier_spec: str = "offline:heuristic",
    speech_spec: str = "offline:none",
    allowed_vendors_or_specs: tuple[str, ...] = (),
    local_only: bool = False,
    planner_base_url: str | None = None,
    verifier_named_explicitly: bool = False,
    speech_named_explicitly: bool = False,
) -> EgressDecision:
    """Enforce allowlist and prevent silent cloud fallback when planner runs locally."""
    notes: list[str] = []
    planner_local = is_local_spec(planner_spec, base_url=planner_base_url)

    if local_only and not planner_local:
        raise EgressDeniedError(f"local_only policy blocks hosted planner '{planner_spec}'")

    if allowed_vendors_or_specs and "*" not in allowed_vendors_or_specs:
        vendor, _ = split_provider_spec(planner_spec)
        if not planner_local and planner_spec not in allowed_vendors_or_specs and vendor not in allowed_vendors_or_specs:
            raise EgressDeniedError(f"planner '{planner_spec}' is not in the configured egress allowlist")

    effective_verifier = verifier_spec
    effective_speech = speech_spec

    # Keep unspecified auxiliary jobs strictly local when the user picked a local planner.
    if planner_local:
        if not verifier_named_explicitly and not is_local_spec(effective_verifier):
            notes.append(f"verifier forced offline because planner '{planner_spec}' is local")
            effective_verifier = "offline:heuristic"
        if not speech_named_explicitly and not is_local_spec(effective_speech):
            notes.append(f"speech forced offline because planner '{planner_spec}' is local")
            effective_speech = "offline:none"

    if local_only:
        if not is_local_spec(effective_verifier):
            raise EgressDeniedError(f"local_only policy blocks hosted verifier '{effective_verifier}'")
        if not is_local_spec(effective_speech):
            raise EgressDeniedError(f"local_only policy blocks hosted speech '{effective_speech}'")

    hosted: list[str] = []
    for item in (planner_spec, effective_verifier, effective_speech):
        if not is_local_spec(item, base_url=planner_base_url if item == planner_spec else None):
            if item not in hosted:
                hosted.append(item)

    return EgressDecision(
        planner_spec=planner_spec,
        verifier_spec=effective_verifier,
        speech_spec=effective_speech,
        hosted_services=tuple(hosted),
        isolation_notes=tuple(notes),
    )
