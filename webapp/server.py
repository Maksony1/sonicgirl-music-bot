import asyncio
import logging
import shutil
import time
from collections import OrderedDict
from pathlib import Path

from aiogram import Bot
from aiohttp import web
from sqlalchemy import desc, select

from configs.config import IMG_DIR, TMP_AUDIO_DIR, WEBAPP_DIR
from database.engine import async_session_factory
from database.models import Track
from database.repository import (
    get_track_by_id,
    save_platform_links,
    upsert_track,
)
from services.audio_downloader import (
    cleanup_work_dir,
    download_track_mp3,
    fetch_fresh_preview_bytes,
)
from services.music_search import (
    enrich_track_meta,
    find_similar_tracks,
    resolve_platform_links,
)
from services.shazam_service import (
    fetch_lrclib_lyrics_with_duration,
    fetch_lyrics_by_shazam_key,
    fetch_lyrics_fallback,
    group_short_lrc_lines,
    parse_lrc_lines,
)

logger = logging.getLogger(__name__)

_AUDIO_CACHE_DIR = TMP_AUDIO_DIR / "webapp_cache"
_track_locks: dict[int, asyncio.Lock] = {}
_MAX_CACHED_FILES = 25

# In-memory LRU cache for /api/track/{id} (lyrics + synced LRC + similar + links)
_TRACK_DETAIL_CACHE: OrderedDict[int, tuple[float, dict]] = OrderedDict()
_TRACK_DETAIL_MAX = 100
_TRACK_DETAIL_TTL_SEC = 1800.0
_prefetch_tasks: set[asyncio.Task] = set()


def _get_cached_track_detail(track_id: int) -> dict | None:
    entry = _TRACK_DETAIL_CACHE.get(track_id)
    if entry is None:
        return None
    ts, payload = entry
    if time.monotonic() - ts > _TRACK_DETAIL_TTL_SEC:
        _TRACK_DETAIL_CACHE.pop(track_id, None)
        return None
    _TRACK_DETAIL_CACHE.move_to_end(track_id)
    return payload


def _set_cached_track_detail(track_id: int, payload: dict) -> None:
    _TRACK_DETAIL_CACHE[track_id] = (time.monotonic(), payload)
    _TRACK_DETAIL_CACHE.move_to_end(track_id)
    while len(_TRACK_DETAIL_CACHE) > _TRACK_DETAIL_MAX:
        _TRACK_DETAIL_CACHE.popitem(last=False)


def _schedule_audio_prefetch(bot: Bot | None, track: Track) -> None:
    """Warm webapp_cache in background when track already has a Telegram file_id."""
    if bot is None or not track.telegram_file_id:
        return
    cached_path = _AUDIO_CACHE_DIR / f"track_{track.id}.mp3"
    if cached_path.exists() and cached_path.stat().st_size > 10_000:
        return

    async def _warm() -> None:
        try:
            await _ensure_local_audio(bot, track)
        except Exception:
            pass

    task = asyncio.create_task(_warm())
    _prefetch_tasks.add(task)
    task.add_done_callback(_prefetch_tasks.discard)


def _get_track_lock(track_id: int) -> asyncio.Lock:
    lock = _track_locks.get(track_id)
    if lock is None:
        lock = asyncio.Lock()
        _track_locks[track_id] = lock
    return lock


def _prune_audio_cache() -> None:
    if not _AUDIO_CACHE_DIR.exists():
        return
    files = sorted(
        _AUDIO_CACHE_DIR.glob("*.mp3"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    for old_file in files[_MAX_CACHED_FILES:]:
        old_file.unlink(missing_ok=True)


async def _ensure_local_audio(bot: Bot, track: Track) -> Path | None:
    """Ensure MP3 file exists locally in webapp_cache so FileResponse supports Range seeking."""
    _AUDIO_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cached_path = _AUDIO_CACHE_DIR / f"track_{track.id}.mp3"
    preview_path = _AUDIO_CACHE_DIR / f"track_{track.id}_preview.mp3"

    lock = _get_track_lock(track.id)
    async with lock:
        if cached_path.exists() and cached_path.stat().st_size > 10_000:
            cached_path.touch()
            return cached_path

        # 1. Try fetching directly from Telegram servers using cached telegram_file_id
        if track.telegram_file_id:
            try:
                tg_file = await bot.get_file(track.telegram_file_id)
                if tg_file.file_path:
                    tmp_path = cached_path.with_suffix(".tmp.mp3")
                    await bot.download_file(tg_file.file_path, destination=tmp_path)
                    if tmp_path.exists() and tmp_path.stat().st_size > 10_000:
                        tmp_path.replace(cached_path)
                        preview_path.unlink(missing_ok=True)
                        _prune_audio_cache()
                        return cached_path
                    tmp_path.unlink(missing_ok=True)
            except Exception as exc:
                logger.warning("Failed to fetch Telegram file for track=%s: %s", track.id, exc)

        # 2. Download via yt-dlp (YouTube -> SoundCloud)
        downloaded = await download_track_mp3(
            track.artist,
            track.title,
            expected_duration_sec=track.duration_sec,
        )
        if downloaded is not None:
            try:
                shutil.copy2(downloaded.file_path, cached_path)
                preview_path.unlink(missing_ok=True)
                _prune_audio_cache()
                return cached_path
            finally:
                cleanup_work_dir(downloaded.work_dir)

        # 3. Fallback to 30s preview stored separately so it never poisons full-track cache
        if preview_path.exists() and preview_path.stat().st_size > 5_000:
            preview_path.touch()
            return preview_path

        preview_bytes = await fetch_fresh_preview_bytes(
            track.preview_url,
            deezer_id=track.deezer_id,
            artist=track.artist,
            title=track.title,
        )
        if preview_bytes:
            preview_path.write_bytes(preview_bytes)
            _prune_audio_cache()
            return preview_path

    return None


async def handle_health(_request: web.Request) -> web.Response:
    return web.json_response({"status": "ok", "service": "SonicGirl Mini App"})


async def handle_player_page(_request: web.Request) -> web.Response:
    player_html = WEBAPP_DIR / "static" / "player.html"
    if not player_html.exists():
        return web.Response(status=404, text="Player UI not found")
    return web.FileResponse(
        player_html,
        headers={"Cache-Control": "no-store"},
    )


async def handle_bot_avatar(_request: web.Request) -> web.Response:
    avatar = IMG_DIR / "bot_avatar.jpg"
    if not avatar.exists():
        return web.Response(status=404, text="Avatar not found")
    return web.FileResponse(avatar)


async def handle_tracks_list(_request: web.Request) -> web.Response:
    async with async_session_factory() as session:
        rows = (
            await session.execute(
                select(Track)
                .order_by(Track.telegram_file_id.is_not(None).desc(), desc(Track.play_count), desc(Track.id))
                .limit(20)
            )
        ).scalars().all()

    return web.json_response(
        {
            "tracks": [
                {
                    "id": t.id,
                    "title": t.title,
                    "artist": t.artist,
                    "album": t.album,
                    "genre": t.genre,
                    "duration_sec": t.duration_sec,
                    "cover_url": t.cover_url or "/static/bot_avatar.jpg",
                    "cached": bool(t.telegram_file_id),
                }
                for t in rows
            ]
        }
    )


async def handle_track_detail(request: web.Request) -> web.Response:
    try:
        track_id = int(request.match_info["track_id"])
    except ValueError:
        return web.json_response({"error": "Invalid track_id"}, status=400)

    bot: Bot | None = request.app.get("bot")
    cached_payload = _get_cached_track_detail(track_id)
    if cached_payload is not None:
        return web.json_response(cached_payload)

    async with async_session_factory() as session:
        track = await get_track_by_id(session, track_id)
        if track is None:
            return web.json_response({"error": "Track not found"}, status=404)

        _schedule_audio_prefetch(bot, track)

        plain_task = asyncio.create_task(
            fetch_lrclib_lyrics_with_duration(
                track.artist, track.title, duration_sec=track.duration_sec
            )
        )
        similar_task = asyncio.create_task(
            find_similar_tracks(
                session,
                artist=track.artist,
                title=track.title,
                deezer_id=track.deezer_id,
                limit=8,
            )
        )
        links_needed = not (track.apple_music_url and track.spotify_url and track.youtube_url)
        links_task = (
            asyncio.create_task(
                resolve_platform_links(
                    artist=track.artist,
                    title=track.title,
                    deezer_id=track.deezer_id,
                    known_youtube_url=track.youtube_url,
                )
            )
            if links_needed
            else None
        )

        (lrc_plain, synced_lrc, lrc_duration), similar = await asyncio.gather(
            plain_task, similar_task
        )

        apple_url = track.apple_music_url
        spotify_url = track.spotify_url
        youtube_url = track.youtube_url
        if links_task is not None:
            resolved = await links_task
            apple_url = apple_url or resolved.get("apple_music_url")
            spotify_url = spotify_url or resolved.get("spotify_url")
            youtube_url = youtube_url or resolved.get("youtube_url")
            if apple_url or spotify_url or youtube_url:
                await save_platform_links(
                    session,
                    track.id,
                    apple_music_url=apple_url,
                    spotify_url=spotify_url,
                    youtube_url=youtube_url,
                )

        plain = track.lyrics or lrc_plain
        if not plain and track.shazam_key:
            plain = await fetch_lyrics_by_shazam_key(track.shazam_key)
        if not plain:
            plain = await fetch_lyrics_fallback(track.artist, track.title)

        parsed_lrc = group_short_lrc_lines(parse_lrc_lines(synced_lrc or ""))
        synced_lines = [
            {"time": round(ts, 2), "text": line}
            for ts, line in parsed_lrc
        ]
        if not plain and synced_lines:
            plain = "\n".join(item["text"] for item in synced_lines)

        if plain and not track.lyrics:
            await upsert_track(
                session,
                title=track.title,
                artist=track.artist,
                lyrics=plain,
            )

    payload = {
        "id": track.id,
        "title": track.title,
        "artist": track.artist,
        "album": track.album,
        "genre": track.genre,
        "release_year": track.release_year,
        "duration_sec": track.duration_sec,
        "cover_url": track.cover_url or "/static/bot_avatar.jpg",
        "audio_url": f"/api/audio/{track.id}",
        "apple_music_url": apple_url,
        "spotify_url": spotify_url,
        "youtube_url": youtube_url,
        "lyrics": plain,
        "synced_lines": synced_lines,
        "lrc_duration": lrc_duration,
        "similar": [
            {
                "db_track_id": s.db_track_id,
                "title": s.title,
                "artist": s.artist,
                "album": s.album,
                "duration_sec": s.duration_sec,
                "cover_url": s.cover_url or "/static/bot_avatar.jpg",
                "preview_url": s.preview_url,
                "source_url": s.source_url,
                "deezer_id": s.deezer_id,
                "album_id": s.album_id,
                "cached": s.has_cached_audio,
            }
            for s in similar
        ],
    }
    _set_cached_track_detail(track.id, payload)
    return web.json_response(payload)


async def handle_open_candidate(request: web.Request) -> web.Response:
    """Upsert a similar-track candidate from Mini App and return its DB track_id."""
    try:
        cand = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON"}, status=400)

    title = (cand.get("title") or "").strip()
    artist = (cand.get("artist") or "").strip()
    if not title or not artist:
        return web.json_response({"error": "Missing title or artist"}, status=400)

    genre, release_year = await enrich_track_meta(
        artist, title, album_id=cand.get("album_id")
    )
    async with async_session_factory() as session:
        track = await upsert_track(
            session,
            title=title,
            artist=artist,
            deezer_id=cand.get("deezer_id"),
            album=cand.get("album"),
            genre=genre,
            release_year=release_year,
            duration_sec=cand.get("duration_sec"),
            cover_url=cand.get("cover_url"),
            preview_url=cand.get("preview_url"),
            source_url=cand.get("source_url"),
        )
    return web.json_response({"track_id": track.id})


async def handle_track_audio(request: web.Request) -> web.StreamResponse:
    try:
        track_id = int(request.match_info["track_id"])
    except ValueError:
        return web.Response(status=400, text="Invalid track_id")

    bot: Bot = request.app["bot"]
    async with async_session_factory() as session:
        track = await get_track_by_id(session, track_id)
    if track is None:
        return web.Response(status=404, text="Track not found")

    mp3_path = await _ensure_local_audio(bot, track)
    if mp3_path is None:
        return web.Response(status=404, text="Audio unavailable")

    return web.FileResponse(
        mp3_path,
        headers={
            "Content-Type": "audio/mpeg",
            "Accept-Ranges": "bytes",
            "Access-Control-Allow-Origin": "*",
            "Cache-Control": "public, max-age=3600",
        },
    )


async def handle_diag_audio(request: web.Request) -> web.Response:
    """Diagnostic endpoint to inspect yt-dlp / ffmpeg / SoundCloud behavior on host."""
    try:
        track_id = int(request.match_info["track_id"])
    except ValueError:
        return web.json_response({"error": "Invalid track_id"}, status=400)

    async with async_session_factory() as session:
        track = await get_track_by_id(session, track_id)
    if track is None:
        return web.json_response({"error": "Track not found"}, status=404)

    import yt_dlp

    diag: list[str] = []
    res = await download_track_mp3(
        track.artist,
        track.title,
        expected_duration_sec=track.duration_sec,
        diag_events=diag,
    )
    ok = res is not None
    dur = res.duration_sec if res else None
    src = res.source_name if res else None
    if res:
        cleanup_work_dir(res.work_dir)
    return web.json_response(
        {
            "track_id": track.id,
            "artist": track.artist,
            "title": track.title,
            "expected_dur": track.duration_sec,
            "yt_dlp": yt_dlp.version.__version__,
            "node": bool(shutil.which("node")),
            "ffmpeg": bool(shutil.which("ffmpeg")),
            "ok": ok,
            "source": src,
            "downloaded_dur": dur,
            "events": diag,
        }
    )


def create_webapp(bot: Bot) -> web.Application:
    """Build aiohttp web application serving the Telegram Mini App player and APIs."""
    app = web.Application()
    app["bot"] = bot
    app.router.add_get("/", handle_health)
    app.router.add_get("/health", handle_health)
    app.router.add_get("/player", handle_player_page)
    app.router.add_get("/static/bot_avatar.jpg", handle_bot_avatar)
    app.router.add_get("/api/tracks", handle_tracks_list)
    app.router.add_get("/api/track/{track_id}", handle_track_detail)
    app.router.add_post("/api/open_candidate", handle_open_candidate)
    app.router.add_get("/api/audio/{track_id}", handle_track_audio)
    app.router.add_get("/api/diag_audio/{track_id}", handle_diag_audio)
    return app