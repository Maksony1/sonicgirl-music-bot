import asyncio
import contextlib
import html
import logging
from dataclasses import asdict

from aiogram import Bot, F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.handlers.common import (
    _animate_loading_dots,
    ensure_db_user,
    replace_tracked_message,
    restore_main_menu,
    safe_delete_message,
    send_track_audio_to_chat,
    send_track_card,
)
from bot.keyboards.inline import history_kb, search_results_kb, similar_results_kb
from bot.keyboards.reply import (
    BTN_HISTORY,
    BTN_SEARCH,
    MENU_BUTTONS,
    cancel_kb,
    main_menu_kb,
)
from bot.states.fsm import SearchTrackFSM
from database.engine import async_session_factory
from database.repository import (
    add_search_history,
    get_track_by_id,
    get_user_search_history,
    upsert_track,
)
from services.music_search import enrich_track_meta, find_similar_tracks, search_tracks

logger = logging.getLogger(__name__)
router = Router(name="search")


async def _run_text_search(
    message: Message,
    state: FSMContext,
    bot: Bot,
    query: str,
    *,
    restore_menu: bool = False,
) -> None:
    if not message.from_user:
        return
    clean_query = query.strip()
    if len(clean_query) < 2:
        await message.answer("Введи хоча б 2 символи для пошуку треку.")
        return

    await ensure_db_user(message.from_user)
    base_text = f"🔍 Шукаю <b>{html.escape(clean_query)}</b>"
    status_msg = await message.answer(f"{base_text}...", parse_mode="HTML")
    anim_task = asyncio.create_task(_animate_loading_dots(status_msg, base_text))

    try:
        async with async_session_factory() as session:
            candidates = await search_tracks(session, clean_query, limit=12)
    finally:
        anim_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await anim_task

    if not candidates:
        if restore_menu:
            await safe_delete_message(bot, message.chat.id, status_msg.message_id)
            await message.answer(
                "😔 Нічого не знайшлося за цим запитом. Спробуй іншу назву або виконавця.",
                reply_markup=main_menu_kb(),
            )
        else:
            await status_msg.edit_text(
                "😔 Нічого не знайшлося за цим запитом. Спробуй іншу назву або виконавця."
            )
        return

    serialized = [asdict(c) for c in candidates]
    await state.update_data(search_results=serialized)
    await state.set_state(None)

    result_text = (
        f"🎶 <b>Результати пошуку:</b> <code>{html.escape(clean_query)}</code>\n"
        "<i>⚡ — трек готовий до миттєвої відправки</i>"
    )
    if restore_menu:
        await safe_delete_message(bot, message.chat.id, status_msg.message_id)
        await restore_main_menu(state, bot, message.chat.id)
        result_msg = await message.answer(
            result_text,
            parse_mode="HTML",
            reply_markup=search_results_kb(serialized, page=0),
        )
    else:
        result_msg = await status_msg.edit_text(
            result_text,
            parse_mode="HTML",
            reply_markup=search_results_kb(serialized, page=0),
        )
    await replace_tracked_message(
        state, bot, message.chat.id, "last_search_msg_id", result_msg
    )


@router.message(F.text == BTN_SEARCH)
async def btn_search_prompt(message: Message, state: FSMContext, bot: Bot) -> None:
    """Enter explicit search FSM state."""
    await safe_delete_message(bot, message.chat.id, message.message_id)
    await state.set_state(SearchTrackFSM.waiting_query)
    prompt_msg = await message.answer(
        "🔍 <b>Введи назву пісні або виконавця</b>\n"
        "Наприклад: <code>Kalush Stefania</code> або <code>The Weeknd Blinding Lights</code>",
        parse_mode="HTML",
        reply_markup=cancel_kb(),
    )
    await state.update_data(search_prompt_msg_id=prompt_msg.message_id)


@router.message(SearchTrackFSM.waiting_query, F.text)
async def fsm_search_query(message: Message, state: FSMContext, bot: Bot) -> None:
    """Process search text inside SearchTrackFSM."""
    if message.text in MENU_BUTTONS:
        return
    data = await state.get_data()
    await safe_delete_message(bot, message.chat.id, data.get("search_prompt_msg_id"))
    await state.update_data(search_prompt_msg_id=None)
    await _run_text_search(
        message, state, bot, message.text or "", restore_menu=True
    )


@router.message(F.text == BTN_HISTORY)
async def show_search_history(message: Message, state: FSMContext, bot: Bot) -> None:
    """Display the user's recent unique found/recognized tracks."""
    await state.set_state(None)
    await safe_delete_message(bot, message.chat.id, message.message_id)
    if not message.from_user:
        return
    user = await ensure_db_user(message.from_user)

    async with async_session_factory() as session:
        rows = await get_user_search_history(session, user.id, limit=10)

    if not rows:
        await message.answer(
            "🕒 Твоя історія пошуку ще порожня. Надішли назву треку або голосове!"
        )
        return

    type_icons = {
        "voice": "🎙️",
        "audio": "🎧",
        "video_note": "🎥",
        "text": "🔍",
    }
    lines = ["🕒 <b>Твоя остання історія пошуку:</b>\n"]
    tracks_to_link = []
    for history_item, track in rows:
        icon = type_icons.get(history_item.query_type, "🎵")
        ts = history_item.created_at.strftime("%d.%m %H:%M")
        lines.append(
            f"{icon} <b>{html.escape(track.artist)} — {html.escape(track.title)}</b> <i>({ts})</i>"
        )
        tracks_to_link.append(track)

    sent = await message.answer(
        "\n".join(lines),
        parse_mode="HTML",
        reply_markup=history_kb(tracks_to_link),
    )
    await replace_tracked_message(
        state, bot, message.chat.id, "last_history_msg_id", sent
    )


@router.callback_query(F.data == "noop")
async def cb_noop(callback: CallbackQuery) -> None:
    await callback.answer()


@router.callback_query(F.data.startswith("search_page:"))
async def cb_search_page(callback: CallbackQuery, state: FSMContext) -> None:
    """Paginate inline search results."""
    page = int(callback.data.split(":", 1)[1])
    data = await state.get_data()
    candidates = data.get("search_results") or []
    if not candidates:
        await callback.answer("Список пошуку застарів — введи запит знову.", show_alert=True)
        return
    if callback.message:
        await callback.message.edit_reply_markup(
            reply_markup=search_results_kb(candidates, page=page)
        )
    await callback.answer()


async def _open_candidate_card(
    callback: CallbackQuery, bot: Bot, cand: dict
) -> None:
    """Persist candidate, enrich genre/year, log to history, and show card."""
    genre = cand.get("genre")
    release_year = cand.get("release_year")
    if not genre or not release_year:
        fetched_genre, fetched_year = await enrich_track_meta(
            cand["artist"],
            cand["title"],
            album_id=cand.get("album_id"),
        )
        genre = genre or fetched_genre
        release_year = release_year or fetched_year

    user = await ensure_db_user(callback.from_user)
    async with async_session_factory() as session:
        track = await upsert_track(
            session,
            title=cand["title"],
            artist=cand["artist"],
            shazam_key=cand.get("shazam_key"),
            deezer_id=cand.get("deezer_id"),
            album=cand.get("album"),
            genre=genre,
            release_year=release_year,
            duration_sec=cand.get("duration_sec"),
            cover_url=cand.get("cover_url"),
            preview_url=cand.get("preview_url"),
            source_url=cand.get("source_url"),
        )
        await add_search_history(
            session,
            user_id=user.id,
            track_id=track.id,
            query_type="text",
            query_text=f"{track.artist} - {track.title}",
        )

    chat_id = callback.message.chat.id if callback.message else callback.from_user.id
    await send_track_card(bot, chat_id, track)


@router.callback_query(F.data.startswith("pick_cand:"))
async def cb_pick_candidate(
    callback: CallbackQuery, state: FSMContext, bot: Bot
) -> None:
    """Open track card for a selected search result."""
    idx = int(callback.data.split(":", 1)[1])
    data = await state.get_data()
    candidates = data.get("search_results") or []
    if idx < 0 or idx >= len(candidates):
        await callback.answer("Результат застарів — повтори пошук.", show_alert=True)
        return

    await callback.answer("Відкриваю картку треку...")
    await _open_candidate_card(callback, bot, candidates[idx])


@router.callback_query(F.data.startswith("track_similar:"))
async def cb_track_similar(
    callback: CallbackQuery, state: FSMContext, bot: Bot
) -> None:
    """Find and show paginated vibe-matched similar tracks for a track card."""
    track_id = int(callback.data.split(":", 1)[1])
    async with async_session_factory() as session:
        track = await get_track_by_id(session, track_id)

    if track is None:
        await callback.answer("Трек не знайдено.", show_alert=True)
        return

    await callback.answer("Підбираю схожі треки...")
    chat_id = callback.message.chat.id if callback.message else callback.from_user.id
    base_text = f"📻 Підбираю схожі треки для <b>{html.escape(track.artist)}</b>"
    status_msg = await bot.send_message(
        chat_id=chat_id,
        text=f"{base_text}...",
        parse_mode="HTML",
    )
    anim_task = asyncio.create_task(_animate_loading_dots(status_msg, base_text))

    try:
        async with async_session_factory() as session:
            similar = await find_similar_tracks(
                session,
                artist=track.artist,
                title=track.title,
                deezer_id=track.deezer_id,
                limit=10,
            )
    finally:
        anim_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await anim_task

    if not similar:
        await status_msg.edit_text(
            "😔 Не вдалося підібрати схожі треки для цієї композиції."
        )
        return

    serialized = [asdict(c) for c in similar]
    await state.update_data(similar_results=serialized)

    result_msg = await status_msg.edit_text(
        f"📻 <b>Схожі треки до «{html.escape(track.artist)} — {html.escape(track.title)}»:</b>\n"
        "<i>⚡ — трек готовий до миттєвої відправки</i>",
        parse_mode="HTML",
        reply_markup=similar_results_kb(serialized, page=0),
    )
    await replace_tracked_message(
        state, bot, chat_id, "last_similar_msg_id", result_msg
    )


@router.callback_query(F.data.startswith("sim_page:"))
async def cb_similar_page(callback: CallbackQuery, state: FSMContext) -> None:
    """Paginate inline similar-tracks results."""
    page = int(callback.data.split(":", 1)[1])
    data = await state.get_data()
    candidates = data.get("similar_results") or []
    if not candidates:
        await callback.answer("Добірка застаріла — натисни «📻 Схожі треки» ще раз.", show_alert=True)
        return
    if callback.message:
        await callback.message.edit_reply_markup(
            reply_markup=similar_results_kb(candidates, page=page)
        )
    await callback.answer()


@router.callback_query(F.data.startswith("pick_sim:"))
async def cb_pick_similar(
    callback: CallbackQuery, state: FSMContext, bot: Bot
) -> None:
    """Open track card for a selected similar track."""
    idx = int(callback.data.split(":", 1)[1])
    data = await state.get_data()
    candidates = data.get("similar_results") or []
    if idx < 0 or idx >= len(candidates):
        await callback.answer("Добірка застаріла — натисни «📻 Схожі треки» ще раз.", show_alert=True)
        return

    await callback.answer("Відкриваю картку треку...")
    await _open_candidate_card(callback, bot, candidates[idx])


@router.callback_query(F.data.startswith("track_open:"))
async def cb_track_open(callback: CallbackQuery, bot: Bot) -> None:
    """Open an existing track card directly by track_id."""
    track_id = int(callback.data.split(":", 1)[1])
    async with async_session_factory() as session:
        track = await get_track_by_id(session, track_id)

    if track is None:
        await callback.answer("Трек не знайдено.", show_alert=True)
        return

    await callback.answer()
    chat_id = callback.message.chat.id if callback.message else callback.from_user.id
    await send_track_card(bot, chat_id, track)


@router.callback_query(F.data.startswith("track_audio:"))
async def cb_track_audio(callback: CallbackQuery, bot: Bot) -> None:
    """Send MP3 from cache or download once with animated loading."""
    track_id = int(callback.data.split(":", 1)[1])
    async with async_session_factory() as session:
        track = await get_track_by_id(session, track_id)

    if track is None:
        await callback.answer("Трек не знайдено.", show_alert=True)
        return

    await callback.answer(
        "⚡ Надсилаю MP3..." if track.telegram_file_id else "🎧 Готую MP3..."
    )
    chat_id = callback.message.chat.id if callback.message else callback.from_user.id
    await send_track_audio_to_chat(bot, chat_id, track)


@router.message(StateFilter(None), F.text, ~F.text.startswith("/"))
async def handle_instant_text_search(
    message: Message, state: FSMContext, bot: Bot
) -> None:
    """Treat any plain text outside FSM/menu buttons as an instant music search."""
    if message.text in MENU_BUTTONS:
        return
    await _run_text_search(message, state, bot, message.text or "")
