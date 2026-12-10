import re
from typing import Any

from sqlalchemy import desc, func, or_, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from database.models import (
    Playlist,
    PlaylistTrack,
    SearchHistory,
    Track,
    TrackVote,
    User,
)


def build_canonical_key(artist: str, title: str) -> str:
    """Create a normalized lookup key so voice and text searches hit the same track."""
    clean_artist = re.sub(r"\s+", " ", artist.strip().lower())
    clean_title = re.sub(r"\s+", " ", title.strip().lower())
    raw = f"{clean_artist}::{clean_title}"
    return raw[:255]


async def upsert_user(
    session: AsyncSession,
    telegram_id: int,
    username: str | None,
    full_name: str,
) -> User:
    """Insert or update a Telegram user in PostgreSQL."""
    stmt = (
        pg_insert(User)
        .values(
            telegram_id=telegram_id,
            username=username,
            full_name=full_name,
        )
        .on_conflict_do_update(
            index_elements=[User.telegram_id],
            set_={
                "username": username,
                "full_name": full_name,
            },
        )
        .returning(User)
    )
    result = await session.execute(stmt)
    await session.commit()
    return result.scalar_one()


async def upsert_track(
    session: AsyncSession,
    *,
    title: str,
    artist: str,
    shazam_key: str | None = None,
    deezer_id: int | None = None,
    album: str | None = None,
    genre: str | None = None,
    release_year: str | None = None,
    duration_sec: int | None = None,
    cover_url: str | None = None,
    preview_url: str | None = None,
    source_url: str | None = None,
    lyrics: str | None = None,
) -> Track:
    """Find an existing track by external ID or canonical key, or create a new row."""
    canonical_key = build_canonical_key(artist, title)
    conditions = [Track.canonical_key == canonical_key]
    if shazam_key:
        conditions.append(Track.shazam_key == shazam_key)
    if deezer_id:
        conditions.append(Track.deezer_id == deezer_id)

    existing_stmt = select(Track).where(or_(*conditions)).limit(1)
    track = (await session.execute(existing_stmt)).scalar_one_or_none()

    if track is None:
        track = Track(
            canonical_key=canonical_key,
            shazam_key=shazam_key,
            deezer_id=deezer_id,
            title=title[:255],
            artist=artist[:255],
            album=album[:255] if album else None,
            genre=genre[:100] if genre else None,
            release_year=release_year[:16] if release_year else None,
            duration_sec=duration_sec,
            cover_url=cover_url,
            preview_url=preview_url,
            source_url=source_url,
            lyrics=lyrics,
        )
        session.add(track)
    else:
        if shazam_key and not track.shazam_key:
            track.shazam_key = shazam_key
        if deezer_id and not track.deezer_id:
            track.deezer_id = deezer_id
        if album and not track.album:
            track.album = album[:255]
        if genre and not track.genre:
            track.genre = genre[:100]
        if release_year and not track.release_year:
            track.release_year = release_year[:16]
        if duration_sec and not track.duration_sec:
            track.duration_sec = duration_sec
        if cover_url and not track.cover_url:
            track.cover_url = cover_url
        if preview_url and not track.preview_url:
            track.preview_url = preview_url
        if source_url and not track.source_url:
            track.source_url = source_url
        if lyrics and not track.lyrics:
            track.lyrics = lyrics

    await session.commit()
    await session.refresh(track)
    return track


async def get_track_by_id(session: AsyncSession, track_id: int) -> Track | None:
    """Fetch a track by primary key."""
    return await session.get(Track, track_id)


async def search_cached_tracks(
    session: AsyncSession, query: str, limit: int = 8
) -> list[Track]:
    """Search existing tracks in PostgreSQL by artist or title."""
    pattern = f"%{query.strip()}%"
    stmt = (
        select(Track)
        .where(or_(Track.title.ilike(pattern), Track.artist.ilike(pattern)))
        .order_by(Track.telegram_file_id.is_not(None).desc(), desc(Track.play_count))
        .limit(limit)
    )
    return list((await session.execute(stmt)).scalars().all())


async def save_telegram_file_id(
    session: AsyncSession,
    track_id: int,
    file_id: str,
    file_unique_id: str | None = None,
) -> None:
    """Persist Telegram's file_id so future requests from any user skip downloading."""
    track = await session.get(Track, track_id)
    if track is not None:
        track.telegram_file_id = file_id
        track.telegram_file_unique_id = file_unique_id
        track.play_count += 1
        await session.commit()


async def clear_telegram_file_id(session: AsyncSession, track_id: int) -> None:
    """Invalidate a stale Telegram file_id if Telegram ever rejects it."""
    track = await session.get(Track, track_id)
    if track is not None:
        track.telegram_file_id = None
        track.telegram_file_unique_id = None
        await session.commit()


async def save_platform_links(
    session: AsyncSession,
    track_id: int,
    *,
    apple_music_url: str | None = None,
    spotify_url: str | None = None,
    youtube_url: str | None = None,
) -> None:
    """Save resolved streaming links on an existing Track row."""
    track = await session.get(Track, track_id)
    if track is None:
        return
    if apple_music_url and not track.apple_music_url:
        track.apple_music_url = apple_music_url
    if spotify_url and not track.spotify_url:
        track.spotify_url = spotify_url
    if youtube_url and not track.youtube_url:
        track.youtube_url = youtube_url
    await session.commit()


async def record_play(
    session: AsyncSession, track_id: int, *, from_cache: bool
) -> None:
    """Increment play and cache-hit counters for analytics."""
    track = await session.get(Track, track_id)
    if track is not None:
        track.play_count += 1
        if from_cache:
            track.cache_hits += 1
        await session.commit()


async def add_search_history(
    session: AsyncSession,
    *,
    user_id: int,
    track_id: int | None,
    query_type: str,
    query_text: str | None = None,
) -> SearchHistory:
    """Log a user search or voice recognition event."""
    item = SearchHistory(
        user_id=user_id,
        track_id=track_id,
        query_type=query_type,
        query_text=query_text[:255] if query_text else None,
    )
    session.add(item)
    await session.commit()
    await session.refresh(item)
    return item


async def get_user_search_history(
    session: AsyncSession, user_id: int, limit: int = 12
) -> list[tuple[SearchHistory, Track]]:
    """Fetch recent unique recognized/selected tracks from user search history."""
    stmt = (
        select(SearchHistory, Track)
        .join(Track, SearchHistory.track_id == Track.id)
        .where(SearchHistory.user_id == user_id)
        .order_by(desc(SearchHistory.created_at))
        .limit(limit * 3)
    )
    rows = (await session.execute(stmt)).all()
    unique_rows: list[tuple[SearchHistory, Track]] = []
    seen_track_ids: set[int] = set()
    for hist, track in rows:
        if track.id in seen_track_ids:
            continue
        seen_track_ids.add(track.id)
        unique_rows.append((hist, track))
        if len(unique_rows) >= limit:
            break
    return unique_rows


async def get_user_stats(session: AsyncSession, user_id: int) -> dict[str, Any]:
    """Collect personal listening and search stats for a single user."""
    total_searches = (
        await session.execute(
            select(func.count(SearchHistory.id)).where(
                SearchHistory.user_id == user_id,
                SearchHistory.track_id.is_not(None),
            )
        )
    ).scalar_one()

    playlists_count = (
        await session.execute(
            select(func.count(Playlist.id)).where(Playlist.user_id == user_id)
        )
    ).scalar_one()

    votes_count = (
        await session.execute(
            select(func.count(TrackVote.id)).where(TrackVote.user_id == user_id)
        )
    ).scalar_one()

    qtype_rows = (
        await session.execute(
            select(SearchHistory.query_type, func.count(SearchHistory.id))
            .where(
                SearchHistory.user_id == user_id,
                SearchHistory.track_id.is_not(None),
            )
            .group_by(SearchHistory.query_type)
            .order_by(desc(func.count(SearchHistory.id)))
        )
    ).all()

    genre_rows = (
        await session.execute(
            select(
                func.coalesce(Track.genre, "Різне").label("genre"),
                func.count(func.distinct(Track.id)).label("cnt"),
            )
            .join(SearchHistory, SearchHistory.track_id == Track.id)
            .where(SearchHistory.user_id == user_id)
            .group_by("genre")
            .order_by(desc("cnt"))
            .limit(6)
        )
    ).all()

    return {
        "total_searches": int(total_searches),
        "playlists_count": int(playlists_count),
        "votes_count": int(votes_count),
        "query_types": [(str(r[0]), int(r[1])) for r in qtype_rows],
        "top_genres": [(str(r[0]), int(r[1])) for r in genre_rows],
    }


async def create_playlist(
    session: AsyncSession,
    *,
    user_id: int,
    name: str,
    mood: str | None = None,
    description: str | None = None,
) -> Playlist:
    """Create a user playlist."""
    playlist = Playlist(
        user_id=user_id,
        name=name[:100],
        mood=mood[:100] if mood else None,
        description=description[:255] if description else None,
    )
    session.add(playlist)
    await session.commit()
    await session.refresh(playlist)
    return playlist


async def get_user_playlists(
    session: AsyncSession, user_id: int
) -> list[tuple[Playlist, int]]:
    """Return user playlists with track counts."""
    stmt = (
        select(Playlist, func.count(PlaylistTrack.id).label("track_count"))
        .outerjoin(PlaylistTrack, Playlist.id == PlaylistTrack.playlist_id)
        .where(Playlist.user_id == user_id)
        .group_by(Playlist.id)
        .order_by(desc(Playlist.created_at))
    )
    rows = (await session.execute(stmt)).all()
    return [(row[0], int(row[1])) for row in rows]


async def get_playlist_with_tracks(
    session: AsyncSession, playlist_id: int, user_id: int
) -> tuple[Playlist | None, list[Track]]:
    """Fetch a playlist owned by the user along with its tracks."""
    playlist = await session.get(Playlist, playlist_id)
    if playlist is None or playlist.user_id != user_id:
        return None, []

    stmt = (
        select(Track)
        .join(PlaylistTrack, Track.id == PlaylistTrack.track_id)
        .where(PlaylistTrack.playlist_id == playlist_id)
        .order_by(desc(PlaylistTrack.added_at))
    )
    tracks = list((await session.execute(stmt)).scalars().all())
    return playlist, tracks


async def add_track_to_playlist(
    session: AsyncSession, playlist_id: int, track_id: int
) -> bool:
    """Add a track to a playlist; return False if already present."""
    exists_stmt = select(PlaylistTrack.id).where(
        PlaylistTrack.playlist_id == playlist_id,
        PlaylistTrack.track_id == track_id,
    )
    if (await session.execute(exists_stmt)).scalar_one_or_none() is not None:
        return False

    session.add(PlaylistTrack(playlist_id=playlist_id, track_id=track_id))
    await session.commit()
    return True


async def delete_playlist(
    session: AsyncSession, playlist_id: int, user_id: int
) -> bool:
    """Delete a playlist if owned by the user."""
    playlist = await session.get(Playlist, playlist_id)
    if playlist is None or playlist.user_id != user_id:
        return False
    await session.delete(playlist)
    await session.commit()
    return True


async def get_user_vote(
    session: AsyncSession, user_id: int, track_id: int
) -> TrackVote | None:
    """Check if the user has already voted for a given track."""
    stmt = select(TrackVote).where(
        TrackVote.user_id == user_id,
        TrackVote.track_id == track_id,
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def add_track_vote(
    session: AsyncSession,
    *,
    user_id: int,
    track_id: int,
    rating: int,
    comment: str | None = None,
) -> TrackVote:
    """Persist a user's vote and rating for a track in the hit-parade."""
    vote = TrackVote(
        user_id=user_id,
        track_id=track_id,
        rating=rating,
        comment=comment[:300] if comment else None,
    )
    session.add(vote)
    await session.commit()
    await session.refresh(vote)
    return vote


async def get_hit_parade(session: AsyncSession, limit: int = 25) -> list[dict[str, Any]]:
    """Aggregate top tracks by votes, average rating, and plays."""
    stmt = (
        select(
            Track,
            func.count(TrackVote.id).label("votes_count"),
            func.coalesce(func.avg(TrackVote.rating), 0).label("avg_rating"),
        )
        .outerjoin(TrackVote, Track.id == TrackVote.track_id)
        .group_by(Track.id)
        .order_by(
            desc("votes_count"),
            desc("avg_rating"),
            desc(Track.play_count),
        )
        .limit(limit)
    )
    rows = (await session.execute(stmt)).all()
    results: list[dict[str, Any]] = []
    for track, votes_count, avg_rating in rows:
        results.append(
            {
                "track": track,
                "votes_count": int(votes_count),
                "avg_rating": float(avg_rating or 0),
            }
        )
    return results


async def get_db_stats(session: AsyncSession) -> dict[str, Any]:
    """Collect global PostgreSQL analytics for the stats command and charts."""
    users_count = (await session.execute(select(func.count(User.id)))).scalar_one()
    tracks_count = (await session.execute(select(func.count(Track.id)))).scalar_one()
    cached_count = (
        await session.execute(
            select(func.count(Track.id)).where(Track.telegram_file_id.is_not(None))
        )
    ).scalar_one()
    plays_sum = (
        await session.execute(select(func.coalesce(func.sum(Track.play_count), 0)))
    ).scalar_one()
    cache_hits_sum = (
        await session.execute(select(func.coalesce(func.sum(Track.cache_hits), 0)))
    ).scalar_one()
    searches_count = (
        await session.execute(select(func.count(SearchHistory.id)))
    ).scalar_one()
    votes_count = (
        await session.execute(select(func.count(TrackVote.id)))
    ).scalar_one()
    playlists_count = (
        await session.execute(select(func.count(Playlist.id)))
    ).scalar_one()

    genre_rows = (
        await session.execute(
            select(
                func.coalesce(Track.genre, "Інше").label("genre"),
                func.count(Track.id).label("cnt"),
            )
            .group_by("genre")
            .order_by(desc("cnt"))
            .limit(6)
        )
    ).all()

    query_type_rows = (
        await session.execute(
            select(SearchHistory.query_type, func.count(SearchHistory.id))
            .group_by(SearchHistory.query_type)
            .order_by(desc(func.count(SearchHistory.id)))
        )
    ).all()

    return {
        "users_count": int(users_count),
        "tracks_count": int(tracks_count),
        "cached_count": int(cached_count),
        "plays_sum": int(plays_sum),
        "cache_hits_sum": int(cache_hits_sum),
        "searches_count": int(searches_count),
        "votes_count": int(votes_count),
        "playlists_count": int(playlists_count),
        "top_genres": [(str(r[0]), int(r[1])) for r in genre_rows],
        "query_types": [(str(r[0]), int(r[1])) for r in query_type_rows],
    }
