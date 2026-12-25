"""Safe self-update checker against GitHub Releases (HTTPS + optional SHA256 verification)."""

from __future__ import annotations

import hashlib
import json
import re
import urllib.request
from dataclasses import dataclass
from pathlib import Path

CURRENT_VERSION = "0.3.0"
DEFAULT_REPO = "shivamkumarsingh98/Product-real-time-desktop-automation-tool"
_VER_RE = re.compile(r"v?(\d+)\.(\d+)\.(\d+)")


@dataclass(frozen=True)
class UpdateInfo:
    current_version: str
    latest_version: str
    update_available: bool
    release_url: str


def parse_semver(version: str) -> tuple[int, int, int]:
    m = _VER_RE.search(version.strip())
    if not m:
        return (0, 0, 0)
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)))


def is_newer_version(latest: str, current: str = CURRENT_VERSION) -> bool:
    return parse_semver(latest) > parse_semver(current)


def verify_file_sha256(file_path: Path, expected_sha256: str) -> bool:
    """Verify downloaded installer integrity before executing."""
    expected = expected_sha256.strip().lower()
    if not expected or len(expected) != 64:
        return False
    digest = hashlib.sha256()
    with file_path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest().lower() == expected


def check_latest_release(*, repo: str = DEFAULT_REPO, current_version: str = CURRENT_VERSION, timeout_s: float = 6.0) -> UpdateInfo | None:
    """Check GitHub Releases API over HTTPS for a newer DeskPilot version."""
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(
        url,
        headers={"Accept": "application/vnd.github+json", "User-Agent": f"DeskPilot/{current_version}"},
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read(200_000).decode("utf-8", errors="replace"))
    except Exception:
        return None
    tag = str(data.get("tag_name", "")).strip()
    html_url = str(data.get("html_url", f"https://github.com/{repo}/releases")).strip()
    if not tag or not html_url.startswith("https://"):
        return None
    return UpdateInfo(
        current_version=current_version,
        latest_version=tag.lstrip("v"),
        update_available=is_newer_version(tag, current_version),
        release_url=html_url,
    )
