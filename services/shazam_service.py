import asyncio
import logging
import subprocess
from dataclasses import dataclass
from pathlib import Path

from shazamio import Shazam

logger = logging.getLogger(__name__)


@dataclass
class ShazamMatch:
    """Normalized track metadata extracted from a Shazam recognition response."""

    shazam_key: str
    title: str
    artist: str
    album: str | None = None
    genre: str | None = None
    release_year: str | None = None
    cover_url: str | None = None
    preview_url: str | None = None
    source_url: str | None = None
    lyrics: str | None = None


def _extract_lyrics_from_sections(sections: list[dict]) -> str | None:
    for section in sections:
        if section.get("type") == "LYRICS":
            lines = section.get("text")
            if isinstance(lines, list) and lines:
                return "\n".join(str(line) for line in lines)
    return None


def _extract_song_metadata(sections: list[dict]) -> tuple[str | None, str | None]:
    album: str | None = None
    release_year: str | None = None
    for section in sections:
        if section.get("type") == "SONG":
            for meta in section.get("metadata", []):
                meta_title = (meta.get("title") or "").lower()
                meta_text = (meta.get("text") or "").strip()
                if not meta_text:
                    continue
                if "album" in meta_title and not album:
                    album = meta_text
                elif "released" in meta_title and not release_year:
                    release_year = meta_text[:16]
    return album, release_year


def _extract_preview_url(track_data: dict) -> str | None:
    hub = track_data.get("hub") or {}
    for action in hub.get("actions", []):
        if action.get("type") == "uri" and action.get("uri"):
            return action["uri"]
    return None


def _parse_shazam_track(track_data: dict) -> ShazamMatch | None:
    title = (track_data.get("title") or "").strip()
    artist = (track_data.get("subtitle") or "").strip()
    shazam_key = str(track_data.get("key") or "").strip()
    if not title or not artist or not shazam_key:
        return None

    images = track_data.get("images") or {}
    cover_url = images.get("coverarthq") or images.get("coverart")
    genres = track_data.get("genres") or {}
    genre = genres.get("primary")

    sections = track_data.get("sections") or []
    album, release_year = _extract_song_metadata(sections)
    lyrics = _extract_lyrics_from_sections(sections)
    preview_url = _extract_preview_url(track_data)

    return ShazamMatch(
        shazam_key=shazam_key,
        title=title,
        artist=artist,
        album=album,
        genre=genre,
        release_year=release_year,
        cover_url=cover_url,
        preview_url=preview_url,
        source_url=track_data.get("url"),
        lyrics=lyrics,
    )


def _convert_to_wav_sync(input_path: Path, output_path: Path) -> bool:
    """Convert any audio/video_note container into a clean mono 44.1kHz WAV for Shazam."""
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(input_path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        "44100",
        "-t",
        "25",
        str(output_path),
    ]
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=25,
            check=False,
        )
        return proc.returncode == 0 and output_path.exists() and output_path.stat().st_size > 1000
    except Exception as exc:
        logger.warning("ffmpeg conversion failed: %s", exc)
        return False


async def recognize_media_file(file_path: Path) -> ShazamMatch | None:
    """Recognize a Telegram voice, audio, or video_note file via shazamio."""
    target_path = file_path
    converted_wav: Path | None = None

    if file_path.suffix.lower() not in (".ogg", ".mp3", ".wav", ".m4a"):
        candidate_wav = file_path.with_suffix(".wav")
        ok = await asyncio.to_thread(_convert_to_wav_sync, file_path, candidate_wav)
        if ok:
            converted_wav = candidate_wav
            target_path = candidate_wav

    shazam = Shazam()
    try:
        raw = await shazam.recognize(str(target_path))
        track_data = raw.get("track") if isinstance(raw, dict) else None
        if not track_data and target_path != converted_wav:
            # Retry once with normalized WAV in case the Telegram container had unusual codecs
            candidate_wav = file_path.with_suffix(".wav")
            if await asyncio.to_thread(_convert_to_wav_sync, file_path, candidate_wav):
                converted_wav = candidate_wav
                raw = await shazam.recognize(str(candidate_wav))
                track_data = raw.get("track") if isinstance(raw, dict) else None

        if not track_data:
            return None
        return _parse_shazam_track(track_data)
    except Exception as exc:
        logger.exception("Shazam recognition failed: %s", exc)
        return None
    finally:
        await shazam.close()
        if converted_wav and converted_wav.exists():
            converted_wav.unlink(missing_ok=True)


async def fetch_lyrics_by_shazam_key(shazam_key: str) -> str | None:
    """Fetch full lyrics for a known Shazam track ID."""
    if not shazam_key.isdigit():
        return None
    shazam = Shazam()
    try:
        raw = await shazam.track_about(int(shazam_key))
        if not isinstance(raw, dict):
            return None
        return _extract_lyrics_from_sections(raw.get("sections") or [])
    except Exception as exc:
        logger.warning("Shazam track_about failed for key=%s: %s", shazam_key, exc)
        return None
    finally:
        await shazam.close()


async def fetch_lrclib_lyrics(
    artist: str, title: str, *, duration_sec: int | None = None
) -> tuple[str | None, str | None]:
    """Fetch (plain_lyrics, synced_lrc) from LRCLIB, preferring closest duration match."""
    import aiohttp

    clean_title = title.split("(")[0].strip()
    timeout = aiohttp.ClientTimeout(total=8)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as http:
            async with http.get(
                "https://lrclib.net/api/search",
                params={"artist_name": artist.strip(), "track_name": clean_title},
            ) as resp:
                if resp.status != 200:
                    return None, None
                items = await resp.json()
                if not isinstance(items, list) or not items:
                    return None, None

                synced_items = [x for x in items if x.get("syncedLyrics")]
                if synced_items:
                    if duration_sec and duration_sec > 0:
                        synced_items.sort(
                            key=lambda x: abs((x.get("duration") or duration_sec) - duration_sec)
                        )
                    best = synced_items[0]
                    return best.get("plainLyrics") or None, best.get("syncedLyrics")

                for item in items:
                    if item.get("plainLyrics"):
                        return item.get("plainLyrics"), None
    except Exception as exc:
        logger.warning("LRCLIB lookup failed for '%s - %s': %s", artist, title, exc)
    return None, None


def parse_lrc_lines(synced_lrc: str) -> list[tuple[float, str]]:
    """Parse LRC timestamps like [01:23.45] into sorted (seconds, line) pairs."""
    import re

    pattern = re.compile(r"\[(\d{1,2}):(\d{2})(?:\.(\d{1,3}))?\]")
    parsed: list[tuple[float, str]] = []
    for raw_line in synced_lrc.splitlines():
        matches = list(pattern.finditer(raw_line))
        if not matches:
            continue
        text = pattern.sub("", raw_line).strip()
        if not text:
            text = "🎵 •••"
        for m in matches:
            mins = int(m.group(1))
            secs = int(m.group(2))
            frac = m.group(3) or "0"
            ms_val = int(frac.ljust(3, "0")[:3]) / 1000.0
            parsed.append((mins * 60.0 + secs + ms_val, text))
    parsed.sort(key=lambda pair: pair[0])
    return parsed


async def fetch_lyrics_fallback(artist: str, title: str) -> str | None:
    """Fetch lyrics via LRCLIB first, then lyrics.ovh public API."""
    from urllib.parse import quote

    import aiohttp

    plain, _ = await fetch_lrclib_lyrics(artist, title)
    if plain:
        return plain

    clean_title = title.split("(")[0].strip()
    url = f"https://api.lyrics.ovh/v1/{quote(artist.strip())}/{quote(clean_title)}"
    timeout = aiohttp.ClientTimeout(total=8)
    try:
        async with aiohttp.ClientSession(timeout=timeout) as http:
            async with http.get(url) as resp:
                if resp.status == 200:
                    data = await resp.json()
                    lyrics = (data.get("lyrics") or "").strip()
                    return lyrics or None
    except Exception as exc:
        logger.warning("Lyrics fallback failed for '%s - %s': %s", artist, title, exc)
    return None
