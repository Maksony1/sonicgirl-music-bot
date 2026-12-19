import asyncio
import logging
import re
import shutil
import subprocess
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import aiohttp
import yt_dlp

from configs.config import TMP_AUDIO_DIR, settings
from services.http_client import get_http_session

logger = logging.getLogger(__name__)

_YOUTUBE_BLOCKED_UNTIL: float = 0.0

_UNWANTED_MODIFIERS = (
    "slowed",
    "reverb",
    "sped up",
    "nightcore",
    "8d audio",
    "karaoke",
    "instrumental",
    "cover",
    "reaction",
    "1 hour",
    "loop",
    "tiktok",
)


@dataclass
class DownloadedAudio:
    """Result of downloading an MP3 audio track via yt-dlp."""

    file_path: Path
    work_dir: Path
    duration_sec: int | None
    source_url: str | None
    source_name: str


async def download_bytes(url: str, timeout_sec: int = 12) -> bytes | None:
    """Fetch remote bytes (e.g., cover image or 30s preview MP3) via aiohttp."""
    if not url:
        return None
    timeout = aiohttp.ClientTimeout(total=timeout_sec)
    try:
        http = get_http_session()
        async with http.get(url, timeout=timeout) as resp:
            if resp.status == 200:
                return await resp.read()
    except Exception as exc:
        logger.warning("Failed to download bytes from %s: %s", url, exc)
    return None


async def fetch_fresh_preview_bytes(
    stored_preview_url: str | None,
    *,
    deezer_id: int | None = None,
    artist: str = "",
    title: str = "",
) -> bytes | None:
    """Fetch 30s preview bytes, refreshing expired Deezer HMAC URLs or falling back to iTunes."""
    if stored_preview_url:
        data = await download_bytes(stored_preview_url, timeout_sec=8)
        if data and len(data) > 5_000:
            return data

    timeout = aiohttp.ClientTimeout(total=8)
    try:
        http = get_http_session()
        fresh_url: str | None = None
        if deezer_id:
            async with http.get(f"https://api.deezer.com/track/{deezer_id}", timeout=timeout) as resp:
                if resp.status == 200:
                    fresh_url = (await resp.json()).get("preview")
        if not fresh_url and artist and title:
            async with http.get(
                "https://api.deezer.com/search",
                params={"q": f"{artist} {title}", "limit": "1"},
                timeout=timeout,
            ) as resp:
                if resp.status == 200:
                    items = (await resp.json()).get("data") or []
                    if items:
                        fresh_url = items[0].get("preview")
        if fresh_url:
            async with http.get(fresh_url, timeout=timeout) as r2:
                if r2.status == 200:
                    raw = await r2.read()
                    if len(raw) > 5_000:
                        return raw

        if artist and title:
            async with http.get(
                "https://itunes.apple.com/search",
                params={"term": f"{artist} {title}", "media": "music", "entity": "song", "limit": "3"},
                timeout=timeout,
            ) as resp:
                if resp.status == 200:
                    results = (await resp.json(content_type=None)).get("results") or []
                    for item in results:
                        p_url = item.get("previewUrl")
                        if p_url:
                            async with http.get(p_url, timeout=timeout) as r3:
                                if r3.status == 200:
                                    raw = await r3.read()
                                    if len(raw) > 5_000:
                                        return raw
    except Exception as exc:
        logger.warning("Fresh preview lookup failed for '%s - %s': %s", artist, title, exc)
    return None


def cleanup_work_dir(work_dir: Path | None) -> None:
    """Safely remove temporary download directory after sending to Telegram."""
    if work_dir and work_dir.exists():
        shutil.rmtree(work_dir, ignore_errors=True)


def _score_entry(
    entry: dict,
    *,
    requested_title: str,
    expected_duration_sec: int | None,
    max_duration_sec: int,
) -> float | None:
    """Score a search result; return None to reject unsuitable uploads."""
    if not entry or entry.get("is_live"):
        return None

    dur = entry.get("duration") or 0
    if dur <= 35 or dur > max_duration_sec:
        return None

    entry_title = (entry.get("title") or "").lower()
    uploader = (entry.get("uploader") or "").lower()
    req_title_low = requested_title.lower()

    # Reject slowed/reverb/nightcore/cover uploads unless explicitly requested
    for mod in _UNWANTED_MODIFIERS:
        if mod in entry_title and mod not in req_title_low:
            return None
    if "live" in entry_title and "live" not in req_title_low:
        return None

    score = 0.0
    core_title = req_title_low.split("(")[0].strip()
    if core_title and core_title in entry_title:
        score += 25.0
    else:
        req_words = [w for w in re.findall(r"[a-zа-яіїєґ0-9]+", core_title) if len(w) >= 3]
        if req_words and any(w in entry_title for w in req_words):
            score += 12.0
        elif req_words:
            score -= 35.0

    if " - topic" in uploader:
        score += 50.0
    if "official audio" in entry_title or "[audio]" in entry_title or "(audio)" in entry_title:
        score += 30.0
    if "official video" in entry_title or "music video" in entry_title:
        score -= 10.0

    if expected_duration_sec and expected_duration_sec > 0:
        diff = abs(dur - expected_duration_sec)
        if diff <= 1.5:
            score += 70.0
        elif diff <= 3.5:
            score += 50.0
        elif diff <= 6.0:
            score += 25.0
        elif diff <= 12.0:
            score += 5.0
        else:
            score -= min(diff * 1.5, 70.0)

    if dur < 60:
        score -= 15.0
    return score


def _probe_audio_duration(mp3_path: Path) -> int | None:
    """Measure real audio file duration in seconds via ffprobe."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        str(mp3_path),
    ]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=8, check=False)
        val = (proc.stdout or "").strip()
        if val:
            return max(1, int(float(val)))
    except Exception:
        pass
    return None


def _detect_leading_silence_end(mp3_path: Path) -> float | None:
    """Return silence_end seconds if audio begins with >= 4s of silence."""
    cmd = [
        "ffmpeg",
        "-i",
        str(mp3_path),
        "-t",
        "35",
        "-af",
        "silencedetect=noise=-38dB:d=4",
        "-f",
        "null",
        "-",
    ]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        stderr = proc.stderr or ""
        start_match = re.search(r"silence_start:\s*([0-9.]+)", stderr)
        end_match = re.search(r"silence_end:\s*([0-9.]+)", stderr)
        if start_match and end_match:
            s_start = float(start_match.group(1))
            s_end = float(end_match.group(1))
            if s_start <= 1.0 and (s_end - s_start) >= 4.0:
                return s_end
    except Exception as exc:
        logger.warning("Silence detection failed: %s", exc)
    return None


def _trim_leading_silence(mp3_path: Path, cut_sec: float) -> Path:
    """Trim leading silence in-place when no cleaner alternative exists."""
    trimmed = mp3_path.with_name("trimmed.mp3")
    offset = max(0.0, cut_sec - 0.3)
    cmd = [
        "ffmpeg",
        "-y",
        "-ss",
        f"{offset:.2f}",
        "-i",
        str(mp3_path),
        "-c",
        "copy",
        str(trimmed),
    ]
    proc = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=20, check=False)
    if proc.returncode == 0 and trimmed.exists() and trimmed.stat().st_size > 10_000:
        mp3_path.unlink(missing_ok=True)
        trimmed.rename(mp3_path)
    return mp3_path


def _download_sync(
    artist: str,
    title: str,
    max_duration_sec: int,
    expected_duration_sec: int | None,
    diag_events: list[str] | None = None,
) -> DownloadedAudio | None:
    global _YOUTUBE_BLOCKED_UNTIL
    TMP_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + 50.0
    clean_title = re.sub(r"\s*[\(\[].*?[\)\]]", "", title).strip() or title.split("(")[0].strip()

    search_variants: list[tuple[str, str]] = []
    if time.monotonic() >= _YOUTUBE_BLOCKED_UNTIL:
        search_variants.append(("YouTube", f"ytsearch5:{artist} - {title}"))
    search_variants.append(("SoundCloud", f"scsearch6:{artist} - {clean_title}"))
    if len(clean_title.split()) >= 2:
        search_variants.append(("SoundCloud", f"scsearch5:{clean_title}"))

    fallback_silenced: DownloadedAudio | None = None
    fallback_silence_end: float = 0.0
    tried_urls: set[str] = set()
    youtube_blocked = False

    def _log_diag(msg: str) -> None:
        if diag_events is not None:
            diag_events.append(msg)

    for source_name, search_query in search_variants:
        if time.monotonic() >= deadline:
            _log_diag(f"{source_name}: deadline reached")
            break
        if source_name == "YouTube" and youtube_blocked:
            continue

        try:
            ydl_opts_info = {
                "quiet": True,
                "no_warnings": True,
                "noplaylist": True,
                "skip_download": True,
                "ignoreerrors": True,
                "extract_flat": "in_playlist" if source_name == "YouTube" else False,
                "socket_timeout": 10,
                "retries": 1,
            }
            scored: list[tuple[float, dict]] = []
            with yt_dlp.YoutubeDL(ydl_opts_info) as ydl:
                info = ydl.extract_info(search_query, download=False)
                for entry in (info.get("entries") or []) if isinstance(info, dict) else []:
                    sc = _score_entry(
                        entry,
                        requested_title=title,
                        expected_duration_sec=expected_duration_sec,
                        max_duration_sec=max_duration_sec,
                    )
                    if sc is not None:
                        scored.append((sc, entry))
            _log_diag(f"{source_name} search '{search_query}' -> {len(scored)} scored")
        except Exception as exc:
            logger.warning("%s search failed for '%s - %s': %s", source_name, artist, title, exc)
            _log_diag(f"{source_name} search ERROR: {str(exc)[:180]}")
            continue

        if not scored:
            continue

        scored.sort(key=lambda item: item[0], reverse=True)
        max_candidates = 2 if source_name == "YouTube" else 3
        for _, chosen_entry in scored[:max_candidates]:
            if time.monotonic() >= deadline:
                _log_diag(f"{source_name}: deadline during candidates")
                break
            target_url = chosen_entry.get("webpage_url") or chosen_entry.get("url")
            if not target_url or target_url in tried_urls:
                continue
            tried_urls.add(target_url)

            work_dir = TMP_AUDIO_DIR / uuid.uuid4().hex
            work_dir.mkdir(parents=True, exist_ok=True)
            try:
                ydl_opts_dl = {
                    "format": "bestaudio[ext=mp3]/bestaudio/best",
                    "outtmpl": str(work_dir / "track.%(ext)s"),
                    "quiet": True,
                    "no_warnings": True,
                    "noplaylist": True,
                    "max_filesize": 45 * 1024 * 1024,
                    "socket_timeout": 12,
                    "retries": 1,
                    "fragment_retries": 1,
                    "extractor_retries": 1,
                    "postprocessors": [
                        {
                            "key": "FFmpegExtractAudio",
                            "preferredcodec": "mp3",
                            "preferredquality": "192",
                        }
                    ],
                }
                with yt_dlp.YoutubeDL(ydl_opts_dl) as ydl:
                    dl_info = ydl.extract_info(target_url, download=True)

                mp3_files = list(work_dir.glob("*.mp3"))
                if not mp3_files:
                    _log_diag(f"{source_name} no mp3 file produced for {target_url}")
                    cleanup_work_dir(work_dir)
                    continue

                mp3_path = mp3_files[0]
                if mp3_path.stat().st_size < 10_000:
                    _log_diag(f"{source_name} file too small ({mp3_path.stat().st_size}B)")
                    cleanup_work_dir(work_dir)
                    continue

                real_dur = _probe_audio_duration(mp3_path)
                meta_dur = dl_info.get("duration") if isinstance(dl_info, dict) else None
                dur_sec = real_dur or (int(meta_dur) if meta_dur else None)
                if (
                    expected_duration_sec
                    and expected_duration_sec >= 90
                    and dur_sec is not None
                    and dur_sec < max(45, int(expected_duration_sec * 0.55))
                ):
                    _log_diag(
                        f"{source_name} truncated/preview ({dur_sec}s vs expected {expected_duration_sec}s) for {target_url}"
                    )
                    cleanup_work_dir(work_dir)
                    continue

                candidate = DownloadedAudio(
                    file_path=mp3_path,
                    work_dir=work_dir,
                    duration_sec=dur_sec,
                    source_url=target_url,
                    source_name=source_name,
                )

                silence_end = _detect_leading_silence_end(mp3_path)
                if silence_end is not None:
                    logger.warning(
                        "Detected %.1fs leading silence in %s result for '%s - %s'",
                        silence_end,
                        source_name,
                        artist,
                        title,
                    )
                    _log_diag(f"{source_name} leading silence {silence_end:.1f}s on {target_url}")
                    if fallback_silenced is None:
                        fallback_silenced = candidate
                        fallback_silence_end = silence_end
                    else:
                        cleanup_work_dir(work_dir)
                    continue

                if fallback_silenced is not None:
                    cleanup_work_dir(fallback_silenced.work_dir)
                _log_diag(f"{source_name} OK ({dur_sec}s) from {target_url}")
                return candidate
            except Exception as exc:
                err_low = str(exc).lower()
                logger.warning("%s download failed for '%s - %s': %s", source_name, artist, title, exc)
                _log_diag(f"{source_name} dl ERROR ({target_url}): {str(exc)[:200]}")
                cleanup_work_dir(work_dir)
                if source_name == "YouTube" and (
                    "confirm you" in err_low
                    or "not a bot" in err_low
                    or "sign in" in err_low
                    or "403" in err_low
                ):
                    youtube_blocked = True
                    _YOUTUBE_BLOCKED_UNTIL = time.monotonic() + 3600.0
                    break

    if fallback_silenced is not None:
        _trim_leading_silence(fallback_silenced.file_path, fallback_silence_end)
        if fallback_silenced.duration_sec:
            fallback_silenced.duration_sec = max(
                1, fallback_silenced.duration_sec - int(fallback_silence_end)
            )
        return fallback_silenced

    return None


async def download_track_mp3(
    artist: str,
    title: str,
    *,
    expected_duration_sec: int | None = None,
    diag_events: list[str] | None = None,
) -> DownloadedAudio | None:
    """Download a clean MP3 file in a worker thread with silence & quality checks."""
    if not expected_duration_sec:
        try:
            from services.shazam_service import fetch_lrclib_lyrics_with_duration

            _, _, lrc_dur = await fetch_lrclib_lyrics_with_duration(artist, title)
            if lrc_dur and lrc_dur >= 45:
                expected_duration_sec = int(round(lrc_dur))
        except Exception:
            pass

    return await asyncio.to_thread(
        _download_sync,
        artist,
        title,
        settings.max_audio_duration_sec,
        expected_duration_sec,
        diag_events,
    )
