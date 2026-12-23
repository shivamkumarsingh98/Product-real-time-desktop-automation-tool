"""Deterministic YouTube watch-URL resolver using optional yt-dlp CLI (strict HTTPS validation)."""

from __future__ import annotations

import shutil
import subprocess
from urllib.parse import urlsplit


class YouTubeResolveError(RuntimeError):
    """Raised when yt-dlp is unavailable or returns no valid HTTPS YouTube URL."""


def validate_youtube_watch_url(url: str) -> str:
    """Allow only literal HTTPS youtube.com / youtu.be URLs."""
    raw = url.strip()
    parsed = urlsplit(raw)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in {"www.youtube.com", "youtube.com", "youtu.be", "m.youtube.com"}:
        raise YouTubeResolveError(f"rejected non-YouTube URL: {raw!r}")
    return raw


def resolve_youtube_url(query: str, *, timeout_s: float = 12.0) -> str:
    """Resolve a song/video search query to the top YouTube watch URL via yt-dlp."""
    q = query.strip()
    if not q:
        raise YouTubeResolveError("empty YouTube search query")
    exe = shutil.which("yt-dlp")
    if not exe:
        raise YouTubeResolveError("yt-dlp is not installed (install yt-dlp for direct YouTube playback)")
    proc = subprocess.run(
        [exe, "--no-warnings", "--get-id", "--no-playlist", f"ytsearch1:{q}"],
        capture_output=True,
        text=True,
        timeout=timeout_s,
        check=False,
    )
    if proc.returncode != 0:
        raise YouTubeResolveError(f"yt-dlp failed: {(proc.stderr or 'unknown error').strip()[:160]}")
    vid = (proc.stdout or "").strip().splitlines()
    if not vid or not vid[0].strip():
        raise YouTubeResolveError(f"no YouTube result found for {q!r}")
    video_id = vid[0].strip()
    return validate_youtube_watch_url(f"https://www.youtube.com/watch?v={video_id}")
