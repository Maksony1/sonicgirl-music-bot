import asyncio
import contextlib
import logging
import uuid

from aiogram import Bot, F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from bot.handlers.common import (
    _animate_loading_dots,
    ensure_db_user,
    replace_tracked_message,
    restore_main_menu,
    safe_delete_message,
    send_track_card,
)
from bot.keyboards.reply import BTN_SHAZAM, MENU_BUTTONS, cancel_kb
from bot.states.fsm import SearchTrackFSM, ShazamFSM
from configs.config import TMP_AUDIO_DIR
from database.engine import async_session_factory
from database.repository import add_search_history, upsert_track
from services.shazam_service import recognize_media_file

logger = logging.getLogger(__name__)
router = Router(name="shazam")


@router.message(F.text == BTN_SHAZAM)
async def prompt_shazam(message: Message, bot: Bot, state: FSMContext) -> None:
    """Enter ShazamFSM and replace the bottom menu with the Cancel button."""
    await safe_delete_message(bot, message.chat.id, message.message_id)
    await state.set_state(ShazamFSM.waiting_audio)
    sent = await message.answer(
        "🎙️ <b>Режим Shazam</b>\n\n"
        "Просто запиши <b>голосове повідомлення</b> (5–15 секунд музики поруч) "
        "або перешли мені <b>аудіофайл / відеокружечок</b> — я автоматично розпізнаю трек!",
        parse_mode="HTML",
        reply_markup=cancel_kb(),
    )
    await replace_tracked_message(
        state, bot, message.chat.id, "last_shazam_prompt_msg_id", sent
    )


@router.message(
    StateFilter(None, SearchTrackFSM.waiting_query, ShazamFSM.waiting_audio),
    F.voice | F.audio | F.video_note,
)
async def handle_shazam_media(
    message: Message, bot: Bot, state: FSMContext
) -> None:
    """Download Telegram voice/audio/video_note and recognize it with Shazam."""
    if not message.from_user:
        return

    current_state = await state.get_state()
    was_in_fsm = current_state is not None

    data = await state.get_data()
    await safe_delete_message(bot, message.chat.id, data.get("last_shazam_prompt_msg_id"))
    await state.update_data(last_shazam_prompt_msg_id=None)

    user = await ensure_db_user(message.from_user)

    if message.voice:
        file_id = message.voice.file_id
        ext = ".ogg"
        query_type = "voice"
    elif message.audio:
        file_id = message.audio.file_id
        orig_name = message.audio.file_name or ""
        ext = f".{orig_name.rsplit('.', 1)[-1]}" if "." in orig_name else ".mp3"
        query_type = "audio"
    elif message.video_note:
        file_id = message.video_note.file_id
        ext = ".mp4"
        query_type = "video_note"
    else:
        return

    base_text = "🎙️ Слухаю фрагмент через Shazam"
    status_msg = await message.answer(f"{base_text}...")
    anim_task = asyncio.create_task(_animate_loading_dots(status_msg, base_text))

    TMP_AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    local_path = TMP_AUDIO_DIR / f"shazam_{uuid.uuid4().hex}{ext}"

    try:
        tg_file = await bot.get_file(file_id)
        if not tg_file.file_path:
            anim_task.cancel()
            await status_msg.edit_text("😔 Не вдалося отримати файл із Telegram.")
            return

        await bot.download_file(tg_file.file_path, destination=local_path)
        match = await recognize_media_file(local_path)

        anim_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await anim_task

        if match is None:
            await status_msg.edit_text(
                "😔 Не вдалося впізнати трек.\n"
                "Спробуй записати довший уривок (7–15 с) без сильного шуму або натисни «❌ Скасувати»."
            )
            return

        async with async_session_factory() as session:
            track = await upsert_track(
                session,
                title=match.title,
                artist=match.artist,
                shazam_key=match.shazam_key,
                album=match.album,
                genre=match.genre,
                release_year=match.release_year,
                cover_url=match.cover_url,
                preview_url=match.preview_url,
                source_url=match.source_url,
                lyrics=match.lyrics,
            )
            await add_search_history(
                session,
                user_id=user.id,
                track_id=track.id,
                query_type=query_type,
                query_text=f"{match.artist} - {match.title}",
            )

        with contextlib.suppress(Exception):
            await status_msg.delete()

        if was_in_fsm:
            await state.set_state(None)
            await restore_main_menu(state, bot, message.chat.id)

        await send_track_card(
            bot,
            message.chat.id,
            track,
            header="✨ <b>Розпізнано через Shazam!</b>\n",
        )
    except Exception as exc:
        logger.exception("Error while recognizing media: %s", exc)
        with contextlib.suppress(Exception):
            await status_msg.edit_text("⚠️ Сталася помилка при розпізнаванні аудіо. Спробуй ще раз.")
    finally:
        anim_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await anim_task
        if local_path.exists():
            local_path.unlink(missing_ok=True)


@router.message(ShazamFSM.waiting_audio, F.text)
async def shazam_waiting_text_hint(message: Message) -> None:
    """Remind user that Shazam mode expects audio/voice unless cancelled."""
    if message.text in MENU_BUTTONS:
        return
    await message.answer(
        "🎙️ Зараз активний режим Shazam — надішли <b>голосове, аудіо або відеокружечок</b>.\n"
        "Щоб шукати за назвою, спочатку натисни <b>«❌ Скасувати»</b>.",
        parse_mode="HTML",
        reply_markup=cancel_kb(),
    )
