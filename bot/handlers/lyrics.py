import html
import logging

from aiogram import F, Router
from aiogram.types import CallbackQuery

from bot.keyboards.inline import lyrics_kb
from database.engine import async_session_factory
from database.repository import get_track_by_id, upsert_track
from services.shazam_service import (
    fetch_lrclib_lyrics,
    fetch_lyrics_by_shazam_key,
    fetch_lyrics_fallback,
    parse_lrc_lines,
)

logger = logging.getLogger(__name__)
router = Router(name="lyrics")


def _lrc_to_plain(synced_lrc: str) -> str:
    return "\n".join(line for _, line in parse_lrc_lines(synced_lrc))


def _format_static_lyrics(artist: str, title: str, lyrics: str) -> str:
    header = f"📝 <b>Текст: {html.escape(artist)} — {html.escape(title)}</b>\n\n"
    body = html.escape(lyrics)
    if len(header) + len(body) > 3950:
        body = body[: 3950 - len(header)] + "\n..."
    return header + body


@router.callback_query(F.data.startswith("track_lyrics:"))
async def cb_track_lyrics(callback: CallbackQuery) -> None:
    """Show clean static lyrics with Close button (and Mini App Karaoke button if HTTPS configured)."""
    track_id = int(callback.data.split(":", 1)[1])
    async with async_session_factory() as session:
        track = await get_track_by_id(session, track_id)

    if track is None:
        await callback.answer("Трек не знайдено.", show_alert=True)
        return

    await callback.answer("Шукаю текст пісні...")
    plain = track.lyrics
    if not plain and track.shazam_key:
        plain = await fetch_lyrics_by_shazam_key(track.shazam_key)
    if not plain:
        lrc_plain, synced_lrc = await fetch_lrclib_lyrics(
            track.artist, track.title, duration_sec=track.duration_sec
        )
        plain = lrc_plain or await fetch_lyrics_fallback(track.artist, track.title)
        if not plain and synced_lrc:
            plain = _lrc_to_plain(synced_lrc)

    if plain and not track.lyrics:
        async with async_session_factory() as session:
            await upsert_track(
                session,
                title=track.title,
                artist=track.artist,
                lyrics=plain,
            )

    if not callback.message:
        return

    if not plain:
        await callback.message.answer(
            "😔 Текст цієї пісні не знайдено.",
            reply_markup=lyrics_kb(track_id),
        )
        return

    await callback.message.answer(
        _format_static_lyrics(track.artist, track.title, plain),
        parse_mode="HTML",
        reply_markup=lyrics_kb(track_id),
    )
