"""
yt_stream.py — iSai YouTube/Internet Stream Search
===================================================
Provides asynchronous search and link resolution using yt-dlp and
public Spotify metadata endpoints (for YouTube, YouTube Music, and Spotify).
"""

import asyncio
import json
import logging
import re
from typing import Optional, Dict, Any, Tuple
from urllib.parse import urlparse, parse_qs

import aiohttp
import yt_dlp

log = logging.getLogger("iSai.yt_stream")

YDL_OPTIONS = {
    "format": "bestaudio/best",
    "noplaylist": True,
    "default_search": "auto",
    "quiet": True,
    "no_warnings": True,
    "source_address": "0.0.0.0",  # bind to ipv4 to prevent issues
    "extractor_args": {
        "youtube": {
            "player_client": ["web_embedded", "default"]
        }
    },
}

_YOUTUBE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "music.youtube.com",
    "youtu.be",
    "www.youtu.be",
}

_SPOTIFY_URL_RE = re.compile(
    r"^https?://open\.spotify\.com/(?:intl-[^/]+/)?(track|album|playlist)/([A-Za-z0-9]+)"
)
_SPOTIFY_URI_RE = re.compile(r"^spotify:(track|album|playlist):([A-Za-z0-9]+)$")
_SPOTIFY_SHORT_HOSTS = {"spotify.link", "spoti.fi", "spotify.app.link"}
_NEXT_DATA_RE = re.compile(
    r'<script[^>]*id=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>', re.DOTALL
)


def is_youtube_url(text: str) -> bool:
    """Return True if text is a YouTube or YouTube Music URL."""
    try:
        parsed = urlparse(text.strip())
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = parsed.netloc.lower().split(":")[0]
    return host in _YOUTUBE_HOSTS or host.endswith(".youtube.com")


def is_youtube_playlist_url(text: str) -> bool:
    """Return True if text is a YouTube or YouTube Music playlist URL (not a single video)."""
    if not is_youtube_url(text):
        return False
    parsed = urlparse(text.strip())
    host = parsed.netloc.lower().split(":")[0]
    qs = parse_qs(parsed.query)
    path = parsed.path.rstrip("/")
    if path == "/playlist" and "list" in qs:
        return True
    if "list" in qs and "v" not in qs and host not in ("youtu.be", "www.youtu.be"):
        return True
    return False


def is_spotify_input(text: str) -> bool:
    """Return True if text looks like a Spotify URL or URI."""
    s = text.strip()
    if _SPOTIFY_URI_RE.match(s) or _SPOTIFY_URL_RE.match(s):
        return True
    try:
        parsed = urlparse(s)
        host = parsed.netloc.lower().split(":")[0]
        return parsed.scheme in ("http", "https") and (
            host == "open.spotify.com" or host in _SPOTIFY_SHORT_HOSTS
        )
    except Exception:
        return False


def _parse_spotify_target(text: str) -> Optional[Tuple[str, str]]:
    """Extract (kind, spotify_id) from a Spotify URL or URI."""
    s = text.strip()
    m = _SPOTIFY_URI_RE.match(s) or _SPOTIFY_URL_RE.match(s)
    if m:
        return m.group(1), m.group(2)
    return None


async def _resolve_short_url(session: aiohttp.ClientSession, url: str) -> str:
    """Follow redirects on short links (e.g. spotify.link) to get the canonical URL."""
    try:
        async with session.get(
            url,
            allow_redirects=True,
            timeout=aiohttp.ClientTimeout(total=10),
            headers={"User-Agent": "Mozilla/5.0"},
        ) as resp:
            return str(resp.url)
    except Exception as exc:
        log.warning("Failed to resolve short URL '%s': %s", url, exc)
        return url


async def fetch_spotify_metadata(url_or_uri: str) -> Optional[Dict[str, Any]]:
    """
    Fetch metadata for a Spotify track, album, or playlist using Spotify's
    public embed page (no API key required).

    Returns:
      - {"kind": "track", "title": str, "artist": str, "duration": Optional[float]}
      - {"kind": "album"|"playlist", "name": str, "tracks": list[dict]}
      - None if extraction failed or link type is unsupported.
    """
    s = url_or_uri.strip()
    timeout = aiohttp.ClientTimeout(total=15)
    headers = {"User-Agent": "Mozilla/5.0"}

    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as session:
        target = _parse_spotify_target(s)
        if not target:
            parsed = urlparse(s)
            host = parsed.netloc.lower().split(":")[0]
            if host in _SPOTIFY_SHORT_HOSTS:
                resolved = await _resolve_short_url(session, s)
                target = _parse_spotify_target(resolved)

        if not target:
            return None

        kind, spotify_id = target
        embed_url = f"https://open.spotify.com/embed/{kind}/{spotify_id}"
        try:
            async with session.get(embed_url) as resp:
                if resp.status != 200:
                    log.error("Spotify embed returned HTTP %s for %s", resp.status, embed_url)
                    return None
                html = await resp.text()
        except Exception as exc:
            log.error("Failed to fetch Spotify embed '%s': %s", embed_url, exc)
            return None

        match = _NEXT_DATA_RE.search(html)
        if not match:
            # Fallback to oEmbed for single tracks if __NEXT_DATA__ is absent
            if kind == "track":
                oembed_url = f"https://open.spotify.com/oembed?url=https://open.spotify.com/track/{spotify_id}"
                try:
                    async with session.get(oembed_url) as resp:
                        if resp.status == 200:
                            odata = await resp.json()
                            title = odata.get("title")
                            if title:
                                return {
                                    "kind": "track",
                                    "title": title,
                                    "artist": "Unknown Artist",
                                    "duration": None,
                                }
                except Exception as exc:
                    log.error("Spotify oEmbed fallback failed: %s", exc)
            return None

        try:
            data = json.loads(match.group(1))
            entity = (
                data.get("props", {})
                .get("pageProps", {})
                .get("state", {})
                .get("data", {})
                .get("entity", {})
            )
        except Exception as exc:
            log.error("Failed to parse Spotify __NEXT_DATA__ JSON: %s", exc)
            return None

        if not entity:
            return None

        if kind == "track":
            title = entity.get("title") or entity.get("name")
            if not title:
                return None
            artists = ", ".join(
                a.get("name", "") for a in entity.get("artists", []) if a.get("name")
            )
            duration_ms = entity.get("duration")
            duration = (duration_ms / 1000.0) if isinstance(duration_ms, (int, float)) else None
            return {
                "kind": "track",
                "title": title,
                "artist": artists or "Unknown Artist",
                "duration": duration,
            }

        # album or playlist
        name = entity.get("title") or entity.get("name") or f"Spotify {kind.title()}"
        tracks = []
        for item in entity.get("trackList", []):
            if not item:
                continue
            t_title = item.get("title")
            if not t_title:
                continue
            t_artist = item.get("subtitle") or "Unknown Artist"
            t_dur_ms = item.get("duration")
            t_dur = (t_dur_ms / 1000.0) if isinstance(t_dur_ms, (int, float)) else None
            tracks.append({
                "title": t_title,
                "artist": t_artist,
                "duration": t_dur,
            })

        if not tracks:
            return None

        return {
            "kind": kind,
            "name": name,
            "tracks": tracks,
        }


def _extract_info_sync(query: str) -> Optional[Dict[str, Any]]:
    target = query.strip() if is_youtube_url(query) else f"ytsearch:{query}"
    with yt_dlp.YoutubeDL(YDL_OPTIONS) as ydl:
        try:
            info = ydl.extract_info(target, download=False)
            if info and "entries" in info:
                entries = [e for e in info["entries"] if e]
                return entries[0] if entries else None
            return info
        except Exception as exc:
            log.error("yt-dlp extraction failed for query '%s': %s", query, exc)
            return None


async def search_song(query: str) -> Optional[Dict[str, Any]]:
    """
    Search for a song or resolve a direct YouTube / YouTube Music URL using yt-dlp.
    Returns the extracted result's metadata, or None if failed.
    """
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _extract_info_sync, query)


def _extract_playlist_sync(url: str) -> Optional[list[Dict[str, Any]]]:
    options = dict(YDL_OPTIONS)
    options["extract_flat"] = "in_playlist"
    options["noplaylist"] = False
    with yt_dlp.YoutubeDL(options) as ydl:
        try:
            info = ydl.extract_info(url, download=False)
            if info and "entries" in info:
                return [e for e in info["entries"] if e]
            return None
        except Exception as exc:
            log.error("yt-dlp extraction failed for playlist '%s': %s", url, exc)
            return None


async def search_playlist(url: str) -> Optional[list[Dict[str, Any]]]:
    """
    Search for a playlist using yt-dlp asynchronously.
    Returns the playlist entries, or None if failed.
    """
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _extract_playlist_sync, url)
