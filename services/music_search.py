import asyncio
import logging
from dataclasses import dataclass

import aiohttp
from sqlalchemy.ext.asyncio import AsyncSession

from database.repository import build_canonical_key, search_cached_tracks

logger = logging.getLogger(__name__)
_mb_lock: asyncio.Lock | None = None
_mb_last_call: float = 0.0


async def _wait_musicbrainz_slot() -> None:
    """Respect MusicBrainz 1 request/second rate limit."""
    import asyncio
    import time

    global _mb_lock, _mb_last_call
    if _mb_lock is None:
        _mb_lock = asyncio.Lock()
    async with _mb_lock:
        elapsed = time.monotonic() - _mb_last_call
        if elapsed < 1.1:
            await asyncio.sleep(1.1 - elapsed)
        _mb_last_call = time.monotonic()


@dataclass
class SearchCandidate:
    """Unified track search result from cache or external APIs."""

    title: str
    artist: str
    album: str | None = None
    album_id: int | None = None
    genre: str | None = None
    release_year: str | None = None
    duration_sec: int | None = None
    cover_url: str | None = None
    preview_url: str | None = None
    source_url: str | None = None
    deezer_id: int | None = None
    shazam_key: str | None = None
    db_track_id: int | None = None
    has_cached_audio: bool = False


async def enrich_track_meta(
    artist: str, title: str, *, album_id: int | None = None
) -> tuple[str | None, str | None]:
    """Fetch primary genre and release year from Deezer album, falling back to iTunes."""
    genre: str | None = None
    release_year: str | None = None
    timeout = aiohttp.ClientTimeout(total=8)

    async with aiohttp.ClientSession(timeout=timeout) as http:
        if album_id:
            try:
                async with http.get(f"https://api.deezer.com/album/{album_id}") as resp:
                    if resp.status == 200:
                        alb = await resp.json()
                        genres_list = (alb.get("genres") or {}).get("data") or []
                        if genres_list and isinstance(genres_list[0], dict):
                            genre = genres_list[0].get("name")
                        release_date = (alb.get("release_date") or "").strip()
                        if len(release_date) >= 4:
                            release_year = release_date[:4]
            except Exception as exc:
                logger.warning("Deezer album lookup failed for %s: %s", album_id, exc)

        if not genre or not release_year:
            try:
                params = {
                    "term": f"{artist} {title}",
                    "media": "music",
                    "entity": "song",
                    "limit": "1",
                }
                async with http.get("https://itunes.apple.com/search", params=params) as resp:
                    if resp.status == 200:
                        payload = await resp.json(content_type=None)
                        items = payload.get("results") or []
                        if items:
                            first = items[0]
                            genre = genre or first.get("primaryGenreName")
                            rdate = (first.get("releaseDate") or "").strip()
                            if not release_year and len(rdate) >= 4:
                                release_year = rdate[:4]
            except Exception as exc:
                logger.warning("iTunes genre lookup failed for '%s - %s': %s", artist, title, exc)

    return genre, release_year


async def _search_deezer(query: str, limit: int = 10) -> list[SearchCandidate]:
    url = "https://api.deezer.com/search"
    params = {"q": query, "limit": str(limit)}
    timeout = aiohttp.ClientTimeout(total=8)
    candidates: list[SearchCandidate] = []

    try:
        async with aiohttp.ClientSession(timeout=timeout) as http:
            async with http.get(url, params=params) as resp:
                if resp.status != 200:
                    logger.warning("Deezer search returned HTTP %s", resp.status)
                    return []
                payload = await resp.json()
    except Exception as exc:
        logger.warning("Deezer search failed: %s", exc)
        return []

    for item in payload.get("data", []):
        title = (item.get("title") or "").strip()
        artist = (item.get("artist", {}).get("name") or "").strip()
        if not title or not artist:
            continue

        album_obj = item.get("album") or {}
        cover_url = (
            album_obj.get("cover_xl")
            or album_obj.get("cover_big")
            or album_obj.get("cover_medium")
        )
        candidates.append(
            SearchCandidate(
                title=title,
                artist=artist,
                album=album_obj.get("title"),
                album_id=album_obj.get("id"),
                duration_sec=item.get("duration"),
                cover_url=cover_url,
                preview_url=item.get("preview"),
                source_url=item.get("link"),
                deezer_id=item.get("id"),
            )
        )
    return candidates


async def _search_itunes(query: str, limit: int = 10) -> list[SearchCandidate]:
    url = "https://itunes.apple.com/search"
    params = {"term": query, "media": "music", "entity": "song", "limit": str(limit)}
    timeout = aiohttp.ClientTimeout(total=8)
    candidates: list[SearchCandidate] = []

    try:
        async with aiohttp.ClientSession(timeout=timeout) as http:
            async with http.get(url, params=params) as resp:
                if resp.status != 200:
                    return []
                payload = await resp.json(content_type=None)
    except Exception as exc:
        logger.warning("iTunes search failed: %s", exc)
        return []

    for item in payload.get("results", []):
        title = (item.get("trackName") or "").strip()
        artist = (item.get("artistName") or "").strip()
        if not title or not artist:
            continue

        artwork = item.get("artworkUrl100")
        if artwork:
            artwork = artwork.replace("100x100bb", "600x600bb")
        release_date = item.get("releaseDate") or ""
        duration_ms = item.get("trackTimeMillis")
        candidates.append(
            SearchCandidate(
                title=title,
                artist=artist,
                album=item.get("collectionName"),
                genre=item.get("primaryGenreName"),
                release_year=release_date[:4] if len(release_date) >= 4 else None,
                duration_sec=int(duration_ms // 1000) if duration_ms else None,
                cover_url=artwork,
                preview_url=item.get("previewUrl"),
                source_url=item.get("trackViewUrl"),
            )
        )
    return candidates


async def search_tracks(
    session: AsyncSession, query: str, limit: int = 12
) -> list[SearchCandidate]:
    """Search local cache first, then enrich with Deezer and iTunes results."""
    cached_rows = await search_cached_tracks(session, query, limit=6)
    seen_keys: dict[str, SearchCandidate] = {}

    for track in cached_rows:
        key = build_canonical_key(track.artist, track.title)
        seen_keys[key] = SearchCandidate(
            title=track.title,
            artist=track.artist,
            album=track.album,
            genre=track.genre,
            release_year=track.release_year,
            duration_sec=track.duration_sec,
            cover_url=track.cover_url,
            preview_url=track.preview_url,
            source_url=track.source_url,
            deezer_id=track.deezer_id,
            shazam_key=track.shazam_key,
            db_track_id=track.id,
            has_cached_audio=bool(track.telegram_file_id),
        )

    external = await _search_deezer(query, limit=limit)
    if not external:
        external = await _search_itunes(query, limit=limit)

    for cand in external:
        key = build_canonical_key(cand.artist, cand.title)
        if key in seen_keys:
            existing = seen_keys[key]
            if not existing.preview_url and cand.preview_url:
                existing.preview_url = cand.preview_url
            if not existing.cover_url and cand.cover_url:
                existing.cover_url = cand.cover_url
            if not existing.deezer_id and cand.deezer_id:
                existing.deezer_id = cand.deezer_id
            if not existing.album_id and cand.album_id:
                existing.album_id = cand.album_id
            continue
        seen_keys[key] = cand
        if len(seen_keys) >= limit:
            break

    return list(seen_keys.values())[:limit]


def _parse_deezer_items(
    raw_items: list[dict],
    *,
    exclude_key: str,
    cached_by_key: dict[str, tuple[int, bool]],
    limit: int,
) -> list[SearchCandidate]:
    results: list[SearchCandidate] = []
    seen: set[str] = {exclude_key}
    for item in raw_items:
        title = (item.get("title") or "").strip()
        artist = (item.get("artist", {}).get("name") or "").strip()
        if not title or not artist:
            continue
        key = build_canonical_key(artist, title)
        if key in seen:
            continue
        seen.add(key)

        album_obj = item.get("album") or {}
        cover_url = (
            album_obj.get("cover_xl")
            or album_obj.get("cover_big")
            or album_obj.get("cover_medium")
        )
        db_id, is_cached = cached_by_key.get(key, (None, False))
        results.append(
            SearchCandidate(
                title=title,
                artist=artist,
                album=album_obj.get("title"),
                album_id=album_obj.get("id"),
                duration_sec=item.get("duration"),
                cover_url=cover_url,
                preview_url=item.get("preview"),
                source_url=item.get("link"),
                deezer_id=item.get("id"),
                db_track_id=db_id,
                has_cached_audio=is_cached,
            )
        )
        if len(results) >= limit:
            break
    return results


async def find_similar_tracks(
    session: AsyncSession,
    *,
    artist: str,
    title: str,
    deezer_id: int | None = None,
    limit: int = 10,
) -> list[SearchCandidate]:
    """Fetch vibe-matched similar tracks via Deezer Artist Radio (with top-tracks fallback)."""
    from sqlalchemy import select
    from database.models import Track

    exclude_key = build_canonical_key(artist, title)
    timeout = aiohttp.ClientTimeout(total=8)
    raw_items: list[dict] = []

    async with aiohttp.ClientSession(timeout=timeout) as http:
        artist_id: int | None = None
        if deezer_id:
            try:
                async with http.get(f"https://api.deezer.com/track/{deezer_id}") as resp:
                    if resp.status == 200:
                        tdata = await resp.json()
                        artist_id = (tdata.get("artist") or {}).get("id")
            except Exception as exc:
                logger.warning("Deezer track lookup failed for %s: %s", deezer_id, exc)

        if not artist_id:
            for query in (f"{artist} {title}", artist):
                try:
                    async with http.get(
                        "https://api.deezer.com/search",
                        params={"q": query, "limit": "1"},
                    ) as resp:
                        if resp.status == 200:
                            sdata = await resp.json()
                            first = (sdata.get("data") or [None])[0]
                            if first:
                                artist_id = (first.get("artist") or {}).get("id")
                                break
                except Exception as exc:
                    logger.warning("Deezer artist resolve failed for '%s': %s", query, exc)

        if artist_id:
            for endpoint in (
                f"https://api.deezer.com/artist/{artist_id}/radio",
                f"https://api.deezer.com/artist/{artist_id}/top",
            ):
                try:
                    async with http.get(endpoint, params={"limit": str(limit + 5)}) as resp:
                        if resp.status == 200:
                            rdata = await resp.json()
                            raw_items = rdata.get("data") or []
                            if raw_items:
                                break
                except Exception as exc:
                    logger.warning("Deezer similar fetch failed for %s: %s", endpoint, exc)

    if not raw_items:
        return []

    candidate_keys = [
        build_canonical_key(
            (it.get("artist") or {}).get("name", ""),
            it.get("title", ""),
        )
        for it in raw_items
        if it.get("title") and (it.get("artist") or {}).get("name")
    ]
    cached_by_key: dict[str, tuple[int, bool]] = {}
    if candidate_keys:
        rows = (
            await session.execute(
                select(Track.id, Track.canonical_key, Track.telegram_file_id).where(
                    Track.canonical_key.in_(candidate_keys)
                )
            )
        ).all()
        for tid, ckey, file_id in rows:
            cached_by_key[ckey] = (tid, bool(file_id))

    return _parse_deezer_items(
        raw_items,
        exclude_key=exclude_key,
        cached_by_key=cached_by_key,
        limit=limit,
    )


def _find_youtube_url_sync(artist: str, title: str) -> str | None:
    import yt_dlp

    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "extract_flat": "in_playlist",
        "socket_timeout": 6,
    }
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(f"ytsearch1:{artist} - {title}", download=False)
            entries = info.get("entries") if isinstance(info, dict) else None
            if entries and entries[0]:
                url = entries[0].get("webpage_url") or entries[0].get("url")
                if url and "youtube.com" in url:
                    return url
    except Exception as exc:
        logger.warning("YouTube link lookup failed for '%s - %s': %s", artist, title, exc)
    return None


async def resolve_platform_links(
    *,
    artist: str,
    title: str,
    deezer_id: int | None = None,
    known_youtube_url: str | None = None,
) -> dict[str, str | None]:
    """Resolve Apple Music, Spotify, and YouTube links for a track."""
    import asyncio

    headers = {"User-Agent": "SonicGirlMusicBot/1.0 (https://t.me/sonicgirl_music_bot)"}
    timeout = aiohttp.ClientTimeout(total=8)

    apple_url: str | None = None
    spotify_url: str | None = None
    youtube_url: str | None = (
        known_youtube_url
        if known_youtube_url and ("youtube.com" in known_youtube_url or "youtu.be" in known_youtube_url)
        else None
    )

    async def _fetch_apple(http: aiohttp.ClientSession) -> str | None:
        try:
            params = {
                "term": f"{artist} {title}",
                "media": "music",
                "entity": "song",
                "limit": "8",
            }
            async with http.get("https://itunes.apple.com/search", params=params) as resp:
                if resp.status != 200:
                    return None
                results = (await resp.json(content_type=None)).get("results") or []
                clean_artist = artist.lower().strip()
                clean_title = title.lower().split("(")[0].strip()
                for item in results:
                    r_artist = (item.get("artistName") or "").lower()
                    r_title = (item.get("trackName") or "").lower()
                    artist_ok = clean_artist in r_artist or r_artist in clean_artist
                    title_ok = clean_title in r_title or r_title in clean_title
                    if artist_ok and title_ok:
                        return item.get("trackViewUrl")
        except Exception as exc:
            logger.warning("Apple Music lookup failed for '%s - %s': %s", artist, title, exc)
        return None

    async def _fetch_mb(http: aiohttp.ClientSession) -> tuple[str | None, str | None, str | None]:
        isrc: str | None = None
        dz_id = deezer_id
        try:
            if not dz_id:
                async with http.get(
                    "https://api.deezer.com/search",
                    params={"q": f"{artist} {title}", "limit": "1"},
                ) as resp:
                    if resp.status == 200:
                        items = (await resp.json()).get("data") or []
                        if items:
                            dz_id = items[0].get("id")
            if dz_id:
                async with http.get(f"https://api.deezer.com/track/{dz_id}") as resp:
                    if resp.status == 200:
                        isrc = (await resp.json()).get("isrc")
            if not isrc:
                return None, None, None

            await _wait_musicbrainz_slot()
            async with http.get(
                f"https://musicbrainz.org/ws/2/isrc/{isrc}",
                params={"fmt": "json", "inc": "url-rels"},
            ) as resp:
                if resp.status != 200:
                    return None, None, None
                mb = await resp.json()
                sp: str | None = None
                ap: str | None = None
                yt: str | None = None
                for rec in mb.get("recordings", []):
                    for rel in rec.get("relations", []):
                        res = (rel.get("url") or {}).get("resource") or ""
                        if not sp and "open.spotify.com/track/" in res:
                            sp = res
                        elif not ap and "music.apple.com/" in res:
                            ap = res
                        elif not yt and ("youtube.com/watch" in res or "music.youtube.com/watch" in res):
                            yt = res
                return sp, ap, yt
        except Exception as exc:
            logger.warning("MusicBrainz lookup failed for '%s - %s': %s", artist, title, exc)
            return None, None, None

    async with aiohttp.ClientSession(timeout=timeout, headers=headers) as http:
        apple_task = _fetch_apple(http)
        mb_task = _fetch_mb(http)
        yt_task = (
            asyncio.sleep(0, result=youtube_url)
            if youtube_url
            else asyncio.to_thread(_find_youtube_url_sync, artist, title)
        )
        apple_res, (sp_res, mb_apple, mb_yt), yt_res = await asyncio.gather(
            apple_task, mb_task, yt_task
        )

    apple_url = apple_res or mb_apple
    spotify_url = sp_res
    youtube_url = youtube_url or yt_res or mb_yt

    return {
        "apple_music_url": apple_url,
        "spotify_url": spotify_url,
        "youtube_url": youtube_url,
    }
