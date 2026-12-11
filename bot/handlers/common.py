import asyncio
import contextlib
import html
import logging
import time

from aiogram import Bot
from aiogram.enums import ChatAction
from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, FSInputFile, Message, User as TgUser

from bot.keyboards.inline import track_card_kb
from bot.keyboards.reply import main_menu_kb
from configs.config import IMG_DIR
from database.engine import async_session_factory
from database.models import Track, User
from database.repository import (
    clear_telegram_file_id,
    record_play,
    save_platform_links,
    save_telegram_file_id,
    upsert_user,
)
from services.audio_downloader import (
    cleanup_work_dir,
    download_bytes,
    download_track_mp3,
    fetch_fresh_preview_bytes,
)
from services.music_search import resolve_platform_links

logger = logging.getLogger(__name__)


async def ensure_db_user(tg_user: TgUser) -> User:
    """Register or update a Telegram user."""
    full_name = tg_user.full_name or tg_user.username or str(tg_user.id)
    async with async_session_factory() as session:
        return await upsert_user(
            session,
            telegram_id=tg_user.id,
            username=tg_user.username,
            full_name=full_name,
        )


async def safe_delete_message(bot: Bot, chat_id: int, message_id: int | None) -> None:
    """Delete a message ignoring errors if it was already removed."""
    if not message_id:
        return
    with contextlib.suppress(Exception):
        await bot.delete_message(chat_id=chat_id, message_id=message_id)


async def restore_main_menu(
    state: FSMContext, bot: Bot, chat_id: int, text: str = "📱 Головне меню"
) -> None:
    """Send/replace a single persistent carrier message so Telegram keeps the bottom menu."""
    sent = await bot.send_message(
        chat_id=chat_id,
        text=text,
        disable_notification=True,
        reply_markup=main_menu_kb(),
    )
    await replace_tracked_message(state, bot, chat_id, "last_menu_carrier_id", sent)


async def replace_tracked_message(
    state: FSMContext, bot: Bot, chat_id: int, key: str, new_msg: Message
) -> None:
    """Delete the previously tracked message for a UI slot and save the new one."""
    data = await state.get_data()
    old_id = data.get(key)
    if old_id and old_id != new_msg.message_id:
        await safe_delete_message(bot, chat_id, old_id)
    await state.update_data(**{key: new_msg.message_id})


async def _animate_loading_dots(
    msg: Message,
    base_text: str,
    *,
    parse_mode: str | None = "HTML",
    eta_sec: int | None = None,
) -> None:
    """Animate trailing dots ('...' -> '..' -> '.') with optional live ETA countdown."""
    frames = ("..", ".", "..", "...")
    idx = 0
    started = time.monotonic()
    while True:
        await asyncio.sleep(1.15)
        dots = frames[idx % len(frames)]
        idx += 1
        if eta_sec is not None:
            rem = max(0, int(eta_sec - (time.monotonic() - started)))
            if rem > 2:
                text = f"{base_text} (≈{rem} с){dots}"
            else:
                text = f"🎧 Майже готово, обробляю аудіо{dots}"
        else:
            text = f"{base_text}{dots}"
        try:
            await msg.edit_text(text, parse_mode=parse_mode)
        except TelegramRetryAfter as exc:
            await asyncio.sleep(float(exc.retry_after) + 0.5)
        except TelegramBadRequest:
            pass
        except Exception:
            break


def format_duration(seconds: int | None) -> str:
    """Format duration in seconds as M:SS."""
    if not seconds or seconds <= 0:
        return "—"
    mins, secs = divmod(int(seconds), 60)
    return f"{mins}:{secs:02d}"


def build_track_caption(track: Track, header: str = "") -> str:
    """Build a clean, user-friendly HTML caption for a track card."""
    parts: list[str] = []
    if header:
        parts.append(header)
    parts.append(
        f"🎵 <b>{html.escape(track.title)}</b>\n"
        f"👤 Виконавець: <b>{html.escape(track.artist)}</b>"
    )
    if track.album:
        parts.append(f"💿 Альбом: {html.escape(track.album)}")
    if track.genre:
        parts.append(f"🏷️ Жанр: {html.escape(track.genre)}")
    if track.release_year:
        parts.append(f"📅 Рік: {html.escape(track.release_year)}")
    if track.duration_sec:
        parts.append(f"⏱️ Тривалість: {format_duration(track.duration_sec)}")

    status_line = (
        "⚡ <b>Готовий до миттєвої відправки</b>"
        if track.telegram_file_id
        else "☁️ Доступний для завантаження"
    )
    parts.append(f"🎧 Статус: {status_line}")
    return "\n".join(parts)[:1000]


async def send_track_card(
    bot: Bot, chat_id: int, track: Track, header: str = ""
) -> Message:
    """Send a track card with cover art and inline action buttons."""
    caption = build_track_caption(track, header=header)
    markup = track_card_kb(
        track.id,
        has_cached_audio=bool(track.telegram_file_id),
        source_url=track.source_url,
    )

    photo_input: BufferedInputFile | FSInputFile | None = None
    if track.cover_url:
        cover_bytes = await download_bytes(track.cover_url, timeout_sec=8)
        if cover_bytes:
            photo_input = BufferedInputFile(cover_bytes, filename=f"cover_{track.id}.jpg")

    if photo_input is None:
        fallback_avatar = IMG_DIR / "bot_avatar.jpg"
        if fallback_avatar.exists():
            photo_input = FSInputFile(fallback_avatar)

    if photo_input is not None:
        return await bot.send_photo(
            chat_id=chat_id,
            photo=photo_input,
            caption=caption,
            parse_mode="HTML",
            reply_markup=markup,
        )
    return await bot.send_message(
        chat_id=chat_id,
        text=caption,
        parse_mode="HTML",
        reply_markup=markup,
    )


def build_audio_caption(
    track: Track,
    *,
    cached: bool,
    apple_music_url: str | None = None,
    spotify_url: str | None = None,
    youtube_url: str | None = None,
    extra_note: str = "",
) -> str:
    """Format the audio caption with Apple Music, Spotify, and YouTube links."""
    icon = "⚡" if cached else "🎵"
    header = f"{icon} <b>{html.escape(track.artist)} — {html.escape(track.title)}</b>"

    def _fmt_link(label: str, url: str | None, verb: str) -> str:
        if url:
            safe_url = html.escape(url, quote=True)
            return f'{label}: <a href="{safe_url}">{verb}</a>'
        return f"{label}: <i>на жаль, я його не знайшла там</i>"

    lines = [
        header,
        "",
        _fmt_link("🍎 Apple Music", apple_music_url, "Слухати"),
        _fmt_link("💚 Spotify", spotify_url, "Слухати"),
        _fmt_link("▶️ YouTube", youtube_url, "Дивитися / Слухати"),
    ]
    if extra_note:
        lines.extend(["", extra_note])
    return "\n".join(lines)[:1000]


async def _ensure_track_platform_links(
    track: Track, *, known_youtube_url: str | None = None
) -> dict[str, str | None]:
    """Return cached platform links or resolve and persist missing ones."""
    apple_url = track.apple_music_url
    spotify_url = track.spotify_url
    youtube_url = track.youtube_url or (
        known_youtube_url
        if known_youtube_url and ("youtube.com" in known_youtube_url or "youtu.be" in known_youtube_url)
        else None
    )

    if not apple_url or not spotify_url or not youtube_url:
        resolved = await resolve_platform_links(
            artist=track.artist,
            title=track.title,
            deezer_id=track.deezer_id,
            known_youtube_url=youtube_url,
        )
        apple_url = apple_url or resolved.get("apple_music_url")
        spotify_url = spotify_url or resolved.get("spotify_url")
        youtube_url = youtube_url or resolved.get("youtube_url")

        if apple_url or spotify_url or youtube_url:
            async with async_session_factory() as session:
                await save_platform_links(
                    session,
                    track.id,
                    apple_music_url=apple_url,
                    spotify_url=spotify_url,
                    youtube_url=youtube_url,
                )

    return {
        "apple_music_url": apple_url,
        "spotify_url": spotify_url,
        "youtube_url": youtube_url,
    }


async def send_track_audio_to_chat(bot: Bot, chat_id: int, track: Track) -> None:
    """Send MP3 instantaneously from cache, or download once with animated loading."""
    if track.telegram_file_id:
        try:
            caption = build_audio_caption(
                track,
                cached=True,
                apple_music_url=track.apple_music_url,
                spotify_url=track.spotify_url,
                youtube_url=track.youtube_url,
            )
            await bot.send_audio(
                chat_id=chat_id,
                audio=track.telegram_file_id,
                caption=caption,
                parse_mode="HTML",
            )
            async with async_session_factory() as session:
                await record_play(session, track.id, from_cache=True)
            return
        except TelegramBadRequest as exc:
            logger.warning("Cached file_id failed for track=%s: %s", track.id, exc)
            async with async_session_factory() as session:
                await clear_telegram_file_id(session, track.id)

    base_loading_text = "🎧 Завантажую MP3"
    status_msg = await bot.send_message(
        chat_id=chat_id,
        text=f"{base_loading_text} (≈35 с)...",
    )
    await bot.send_chat_action(chat_id=chat_id, action=ChatAction.UPLOAD_VOICE)
    anim_task = asyncio.create_task(
        _animate_loading_dots(status_msg, base_loading_text, eta_sec=35)
    )

    downloaded = None
    try:
        downloaded = await download_track_mp3(
            track.artist,
            track.title,
            expected_duration_sec=track.duration_sec,
        )
        if downloaded is not None:
            known_yt = (
                downloaded.source_url
                if downloaded.source_url
                and ("youtube.com" in downloaded.source_url or "youtu.be" in downloaded.source_url)
                else None
            )
            try:
                links = await asyncio.wait_for(
                    _ensure_track_platform_links(track, known_youtube_url=downloaded.source_url),
                    timeout=5.0,
                )
            except asyncio.TimeoutError:
                links = {
                    "apple_music_url": track.apple_music_url,
                    "spotify_url": track.spotify_url,
                    "youtube_url": track.youtube_url or known_yt,
                }
            caption = build_audio_caption(
                track,
                cached=False,
                apple_music_url=links["apple_music_url"],
                spotify_url=links["spotify_url"],
                youtube_url=links["youtube_url"],
            )
            thumb_file: BufferedInputFile | None = None
            if track.cover_url:
                cover_bytes = await download_bytes(track.cover_url, timeout_sec=6)
                if cover_bytes:
                    thumb_file = BufferedInputFile(cover_bytes, filename="thumb.jpg")

            sent = await bot.send_audio(
                chat_id=chat_id,
                audio=FSInputFile(downloaded.file_path),
                performer=track.artist,
                title=track.title,
                duration=downloaded.duration_sec or track.duration_sec,
                thumbnail=thumb_file,
                caption=caption,
                parse_mode="HTML",
            )
            if sent.audio:
                async with async_session_factory() as session:
                    await save_telegram_file_id(
                        session,
                        track_id=track.id,
                        file_id=sent.audio.file_id,
                        file_unique_id=sent.audio.file_unique_id,
                    )
            return

        # Fallback: 30s preview (refreshing expired Deezer URLs or falling back to iTunes)
        preview_bytes = await fetch_fresh_preview_bytes(
            track.preview_url,
            deezer_id=track.deezer_id,
            artist=track.artist,
            title=track.title,
        )
        if preview_bytes:
            try:
                links = await asyncio.wait_for(
                    _ensure_track_platform_links(track),
                    timeout=4.0,
                )
            except asyncio.TimeoutError:
                links = {
                    "apple_music_url": track.apple_music_url,
                    "spotify_url": track.spotify_url,
                    "youtube_url": track.youtube_url,
                }
            caption = build_audio_caption(
                track,
                cached=False,
                apple_music_url=links["apple_music_url"],
                spotify_url=links["spotify_url"],
                youtube_url=links["youtube_url"],
                extra_note="<i>30-секундне прев’ю треку</i>",
            )
            safe_name = f"{track.artist} - {track.title} (preview).mp3"[:64]
            await bot.send_audio(
                chat_id=chat_id,
                audio=BufferedInputFile(preview_bytes, filename=safe_name),
                performer=track.artist,
                title=f"{track.title} (30s preview)",
                duration=30,
                caption=caption,
                parse_mode="HTML",
            )
            async with async_session_factory() as session:
                await record_play(session, track.id, from_cache=False)
            return

        await bot.send_message(
            chat_id=chat_id,
            text="😔 На жаль, не вдалося завантажити аудіо для цього треку. Спробуй інший варіант із пошуку.",
        )
    finally:
        anim_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await anim_task
        with contextlib.suppress(Exception):
            await status_msg.delete()
        if downloaded is not None:
            cleanup_work_dir(downloaded.work_dir)
