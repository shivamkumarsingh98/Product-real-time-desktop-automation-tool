"""Deterministic YouTube watch-URL resolver (yt-dlp first, pure-stdlib HTTPS fallback)."""

from __future__ import annotations

import re
import shutil
import subprocess
import urllib.parse
import urllib.request
from urllib.parse import urlsplit

_VIDEO_ID_RE = re.compile(r'"videoId"\s*:\s*"([A-Za-z0-9_-]{11})"')


class YouTubeResolveError(RuntimeError):
    """Raised when no valid HTTPS YouTube watch URL can be resolved."""


def validate_youtube_watch_url(url: str) -> str:
    """Allow only literal HTTPS youtube.com / youtu.be URLs."""
    raw = url.strip()
    parsed = urlsplit(raw)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in {"www.youtube.com", "youtube.com", "youtu.be", "m.youtube.com"}:
        raise YouTubeResolveError(f"rejected non-YouTube URL: {raw!r}")
    return raw


def extract_first_video_id(html: str) -> str | None:
    """Extract the first valid 11-char YouTube videoId from search results HTML."""
    m = _VIDEO_ID_RE.search(html)
    return m.group(1) if m else None


def resolve_youtube_url(query: str, *, timeout_s: float = 8.0) -> str:
    """Resolve a song/video search query to a direct HTTPS YouTube watch URL (auto-plays in browser)."""
    q = query.strip()
    if not q:
        raise YouTubeResolveError("empty YouTube search query")

    exe = shutil.which("yt-dlp")
    if exe:
        proc = subprocess.run(
            [exe, "--no-warnings", "--get-id", "--no-playlist", f"ytsearch1:{q}"],
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if proc.returncode == 0:
            lines = (proc.stdout or "").strip().splitlines()
            if lines and lines[0].strip():
                return validate_youtube_watch_url(f"https://www.youtube.com/watch?v={lines[0].strip()}")

    # Zero-dependency fallback: works on every Windows laptop without installing yt-dlp.
    search_url = "https://www.youtube.com/results?search_query=" + urllib.parse.quote_plus(q)
    req = urllib.request.Request(
        search_url,
        headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) DeskPilot/0.2",
            "Accept-Language": "en-US,en;q=0.9",
        },
        method="GET",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            html = resp.read(2_500_000).decode("utf-8", errors="replace")
    except Exception as exc:
        raise YouTubeResolveError(f"YouTube search failed: {exc}") from exc

    vid = extract_first_video_id(html)
    if not vid:
        raise YouTubeResolveError(f"no YouTube video found for {q!r}")
    return validate_youtube_watch_url(f"https://www.youtube.com/watch?v={vid}")
