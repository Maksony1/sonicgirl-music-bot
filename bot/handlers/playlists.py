import html
import logging

from aiogram import Bot, F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.handlers.common import (
    ensure_db_user,
    replace_tracked_message,
    safe_delete_message,
)
from bot.keyboards.inline import (
    choose_playlist_for_track_kb,
    playlist_detail_kb,
    playlists_list_kb,
)
from bot.keyboards.reply import BTN_PLAYLISTS, MENU_BUTTONS, cancel_kb, main_menu_kb
from bot.states.fsm import CreatePlaylistFSM
from database.engine import async_session_factory
from database.repository import (
    add_track_to_playlist,
    create_playlist,
    delete_playlist,
    get_playlist_with_tracks,
    get_user_playlists,
)

logger = logging.getLogger(__name__)
router = Router(name="playlists")


@router.message(F.text == BTN_PLAYLISTS)
async def show_playlists(message: Message, state: FSMContext, bot: Bot) -> None:
    """List the user's playlists."""
    await state.set_state(None)
    await safe_delete_message(bot, message.chat.id, message.message_id)
    if not message.from_user:
        return
    user = await ensure_db_user(message.from_user)

    async with async_session_factory() as session:
        playlists = await get_user_playlists(session, user.id)

    text = (
        "🎵 <b>Твої плейлисти:</b>"
        if playlists
        else "🎵 У тебе ще немає плейлистів. Створи перший!"
    )
    sent = await message.answer(
        text, parse_mode="HTML", reply_markup=playlists_list_kb(playlists)
    )
    await replace_tracked_message(
        state, bot, message.chat.id, "last_playlists_msg_id", sent
    )


@router.callback_query(F.data == "pl_back")
async def cb_playlists_back(callback: CallbackQuery) -> None:
    user = await ensure_db_user(callback.from_user)
    async with async_session_factory() as session:
        playlists = await get_user_playlists(session, user.id)

    if callback.message:
        await callback.message.edit_text(
            "🎵 <b>Твої плейлисти:</b>",
            parse_mode="HTML",
            reply_markup=playlists_list_kb(playlists),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("pl_open:"))
async def cb_open_playlist(callback: CallbackQuery) -> None:
    playlist_id = int(callback.data.split(":", 1)[1])
    user = await ensure_db_user(callback.from_user)

    async with async_session_factory() as session:
        playlist, tracks = await get_playlist_with_tracks(session, playlist_id, user.id)

    if playlist is None:
        await callback.answer("Плейлист не знайдено.", show_alert=True)
        return

    lines = [f"🎵 <b>{html.escape(playlist.name)}</b>"]
    if playlist.mood:
        lines.append(f"✨ Настрій: {html.escape(playlist.mood)}")
    if playlist.description:
        lines.append(f"📝 {html.escape(playlist.description)}")
    lines.append(
        f"\nТреків у плейлисті: <b>{len(tracks)}</b>"
        + ("" if tracks else "\n<i>Додавай треки кнопкою «➕ В плейлист» під карткою пісні.</i>")
    )

    if callback.message:
        await callback.message.edit_text(
            "\n".join(lines),
            parse_mode="HTML",
            reply_markup=playlist_detail_kb(playlist.id, tracks),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("pl_del:"))
async def cb_delete_playlist(callback: CallbackQuery) -> None:
    playlist_id = int(callback.data.split(":", 1)[1])
    user = await ensure_db_user(callback.from_user)

    async with async_session_factory() as session:
        deleted = await delete_playlist(session, playlist_id, user.id)
        playlists = await get_user_playlists(session, user.id)

    if not deleted:
        await callback.answer("Не вдалося видалити плейлист.", show_alert=True)
        return

    if callback.message:
        await callback.message.edit_text(
            "🗑️ Плейлист видалено.\n\n🎵 <b>Твої плейлисти:</b>",
            parse_mode="HTML",
            reply_markup=playlists_list_kb(playlists),
        )
    await callback.answer("Видалено")


@router.callback_query(F.data.startswith("track_to_pl:"))
async def cb_track_to_playlist(callback: CallbackQuery) -> None:
    track_id = int(callback.data.split(":", 1)[1])
    user = await ensure_db_user(callback.from_user)

    async with async_session_factory() as session:
        playlists = await get_user_playlists(session, user.id)

    if callback.message:
        await callback.message.answer(
            "🎵 Обери плейлист, куди додати трек:",
            reply_markup=choose_playlist_for_track_kb(playlists, track_id),
        )
    await callback.answer()


@router.callback_query(F.data.startswith("pl_add:"))
async def cb_add_track_to_playlist(callback: CallbackQuery) -> None:
    _, pl_id_str, track_id_str = callback.data.split(":")
    playlist_id = int(pl_id_str)
    track_id = int(track_id_str)

    async with async_session_factory() as session:
        added = await add_track_to_playlist(session, playlist_id, track_id)

    if added:
        await callback.answer("✅ Трек додано до плейлиста!", show_alert=True)
        if callback.message:
            await safe_delete_message(
                callback.message.bot, callback.message.chat.id, callback.message.message_id
            )
    else:
        await callback.answer("Цей трек уже є в цьому плейлисті.", show_alert=True)


@router.callback_query(F.data == "pl_create")
@router.callback_query(F.data.startswith("pl_create_for:"))
async def cb_start_create_playlist(
    callback: CallbackQuery, state: FSMContext
) -> None:
    """Step 1 of CreatePlaylistFSM: ask for playlist name."""
    pending_track_id: int | None = None
    if callback.data and callback.data.startswith("pl_create_for:"):
        pending_track_id = int(callback.data.split(":", 1)[1])

    await state.set_state(CreatePlaylistFSM.name)
    await callback.answer()
    if callback.message:
        prompt_msg = await callback.message.answer(
            "🆕 <b>Створення плейлиста (крок 1/3)</b>\n"
            "Введи назву плейлиста (наприклад: <i>Нічний драйв</i>):",
            parse_mode="HTML",
            reply_markup=cancel_kb(),
        )
        await state.update_data(
            pending_track_id=pending_track_id,
            pl_fsm_msg_ids=[prompt_msg.message_id],
        )


@router.message(CreatePlaylistFSM.name, F.text)
async def fsm_playlist_name(message: Message, state: FSMContext) -> None:
    """Step 2 of CreatePlaylistFSM: save name and ask for mood/genre."""
    name = (message.text or "").strip()
    if name in MENU_BUTTONS or len(name) < 2:
        await message.answer("Назва має містити щонайменше 2 символи. Спробуй ще раз:")
        return

    data = await state.get_data()
    msg_ids = list(data.get("pl_fsm_msg_ids") or [])
    msg_ids.append(message.message_id)

    prompt_msg = await message.answer(
        "✨ <b>Крок 2/3:</b> Який настрій або жанр цього плейлиста?\n"
        "<i>Наприклад: Lo-Fi, Тренування, Рок, Чіл (або напиши «-» щоб пропустити)</i>",
        parse_mode="HTML",
        reply_markup=cancel_kb(),
    )
    msg_ids.append(prompt_msg.message_id)
    await state.update_data(pl_name=name[:100], pl_fsm_msg_ids=msg_ids)
    await state.set_state(CreatePlaylistFSM.mood)


@router.message(CreatePlaylistFSM.mood, F.text)
async def fsm_playlist_mood(message: Message, state: FSMContext) -> None:
    """Step 3 of CreatePlaylistFSM: save mood and ask for short description."""
    mood_raw = (message.text or "").strip()
    if mood_raw in MENU_BUTTONS:
        await message.answer("Введи настрій плейлиста або «-», або натисни «❌ Скасувати».")
        return

    data = await state.get_data()
    msg_ids = list(data.get("pl_fsm_msg_ids") or [])
    msg_ids.append(message.message_id)

    mood = None if mood_raw == "-" else mood_raw[:100]
    prompt_msg = await message.answer(
        "📝 <b>Крок 3/3:</b> Додай короткий опис плейлиста\n"
        "<i>(або напиши «-» щоб зберегти без опису)</i>",
        parse_mode="HTML",
        reply_markup=cancel_kb(),
    )
    msg_ids.append(prompt_msg.message_id)
    await state.update_data(pl_mood=mood, pl_fsm_msg_ids=msg_ids)
    await state.set_state(CreatePlaylistFSM.description)


@router.message(CreatePlaylistFSM.description, F.text)
async def fsm_playlist_description(
    message: Message, state: FSMContext, bot: Bot
) -> None:
    """Finish CreatePlaylistFSM: persist playlist and clean up intermediate step messages."""
    desc_raw = (message.text or "").strip()
    if desc_raw in MENU_BUTTONS:
        await message.answer("Введи опис або «-», або натисни «❌ Скасувати».")
        return

    description = None if desc_raw == "-" else desc_raw[:255]
    data = await state.get_data()
    msg_ids = list(data.get("pl_fsm_msg_ids") or [])
    msg_ids.append(message.message_id)
    await state.set_state(None)

    if not message.from_user:
        return
    user = await ensure_db_user(message.from_user)

    async with async_session_factory() as session:
        playlist = await create_playlist(
            session,
            user_id=user.id,
            name=data["pl_name"],
            mood=data.get("pl_mood"),
            description=description,
        )
        pending_track_id = data.get("pending_track_id")
        added_pending = False
        if pending_track_id:
            added_pending = await add_track_to_playlist(
                session, playlist.id, int(pending_track_id)
            )
        playlists = await get_user_playlists(session, user.id)

    for mid in msg_ids:
        await safe_delete_message(bot, message.chat.id, mid)

    extra = "\n➕ Обраний трек одразу додано!" if added_pending else ""
    await message.answer(
        f"✅ Плейлист <b>«{html.escape(playlist.name)}»</b> збережено!{extra}",
        parse_mode="HTML",
        reply_markup=main_menu_kb(),
    )
    sent = await message.answer(
        "🎵 <b>Твої плейлисти:</b>",
        parse_mode="HTML",
        reply_markup=playlists_list_kb(playlists),
    )
    await replace_tracked_message(
        state, bot, message.chat.id, "last_playlists_msg_id", sent
    )
