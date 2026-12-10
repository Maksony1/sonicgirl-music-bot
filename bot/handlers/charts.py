import contextlib
import html
import logging

from aiogram import Bot, F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from bot.handlers.common import (
    ensure_db_user,
    replace_tracked_message,
    safe_delete_message,
)
from bot.keyboards.inline import (
    close_msg_kb,
    hit_parade_kb,
    vote_confirm_kb,
    vote_rating_kb,
    vote_skip_comment_kb,
)
from bot.keyboards.reply import BTN_CHARTS, BTN_STATS, MENU_BUTTONS, cancel_kb, main_menu_kb
from bot.states.fsm import VoteTrackFSM
from configs.config import settings
from database.engine import async_session_factory
from database.repository import (
    add_track_vote,
    get_db_stats,
    get_hit_parade,
    get_track_by_id,
    get_user_stats,
    get_user_vote,
)
from services.charts import (
    format_rating_value,
    render_admin_analytics_chart,
    render_hit_parade_chart,
    render_user_analytics_chart,
)

logger = logging.getLogger(__name__)
router = Router(name="charts")


def _build_hit_parade_caption(
    items: list[dict], page: int = 0, per_page: int = 5
) -> str:
    total = len(items)
    start = page * per_page
    end = min(start + per_page, total)
    total_pages = max(1, (total + per_page - 1) // per_page)

    lines = [f"🏆 <b>Хіт-парад треків (стор. {page + 1}/{total_pages}):</b>\n"]
    for idx in range(start, end):
        row = items[idx]
        track = row["track"]
        votes = row["votes_count"]
        if votes > 0:
            rating_str = f"⭐ {votes} гол. ({format_rating_value(row['avg_rating'])}/5)"
        else:
            rating_str = "⭐ ще без голосів"
        lines.append(
            f"{idx + 1}. <b>{html.escape(track.artist)} — {html.escape(track.title)}</b> — "
            f"{rating_str}, 🎧 {track.play_count} просл."
        )
    lines.append("\n<i>⚡ — миттєво | 🎵 — завантажиться при виборі</i>")
    return "\n".join(lines)[:1000]


async def _send_hit_parade(
    bot: Bot, chat_id: int, state: FSMContext | None = None, page: int = 0
) -> None:
    async with async_session_factory() as session:
        items = await get_hit_parade(session, limit=25)

    chart_bytes = await render_hit_parade_chart(items)
    photo = BufferedInputFile(chart_bytes, filename="hit_parade.png")

    if not items:
        sent = await bot.send_photo(
            chat_id=chat_id,
            photo=photo,
            caption=(
                "🏆 <b>Хіт-парад SonicGirl</b>\n\n"
                "У чарті ще немає треків із голосами. Знайди пісню й натисни <b>«⭐ Голос у чарт»</b>!"
            ),
            parse_mode="HTML",
            reply_markup=close_msg_kb(),
        )
    else:
        per_page = 5
        total_pages = max(1, (len(items) + per_page - 1) // per_page)
        safe_page = max(0, min(page, total_pages - 1))
        sent = await bot.send_photo(
            chat_id=chat_id,
            photo=photo,
            caption=_build_hit_parade_caption(items, page=safe_page, per_page=per_page),
            parse_mode="HTML",
            reply_markup=hit_parade_kb(items, page=safe_page, per_page=per_page),
        )

    if state is not None:
        await replace_tracked_message(state, bot, chat_id, "last_chart_msg_id", sent)


@router.message(F.text == BTN_CHARTS)
async def show_hit_parade(message: Message, bot: Bot, state: FSMContext) -> None:
    """Render and send the hit-parade PNG chart, cleaning up the button tap."""
    await state.set_state(None)
    await safe_delete_message(bot, message.chat.id, message.message_id)
    await _send_hit_parade(bot, message.chat.id, state=state, page=0)


@router.callback_query(F.data.startswith("hit_page:"))
async def cb_hit_parade_page(callback: CallbackQuery) -> None:
    """Paginate hit-parade tracks in-place under the chart."""
    page = int(callback.data.split(":", 1)[1])
    async with async_session_factory() as session:
        items = await get_hit_parade(session, limit=25)

    if not items:
        await callback.answer("Хіт-парад порожній.")
        return

    per_page = 5
    total_pages = max(1, (len(items) + per_page - 1) // per_page)
    safe_page = max(0, min(page, total_pages - 1))
    if callback.message:
        await callback.message.edit_caption(
            caption=_build_hit_parade_caption(items, page=safe_page, per_page=per_page),
            parse_mode="HTML",
            reply_markup=hit_parade_kb(items, page=safe_page, per_page=per_page),
        )
    await callback.answer()


@router.callback_query(F.data == "chart_refresh")
async def cb_refresh_chart(
    callback: CallbackQuery, bot: Bot, state: FSMContext
) -> None:
    """Delete the old chart message and send an updated one."""
    await callback.answer("Оновлюю графік...")
    chat_id = callback.message.chat.id if callback.message else callback.from_user.id
    if callback.message:
        await safe_delete_message(bot, chat_id, callback.message.message_id)
    await _send_hit_parade(bot, chat_id, state=state, page=0)


@router.message(F.text == BTN_STATS)
async def show_user_stats(message: Message, state: FSMContext, bot: Bot) -> None:
    """Display personal music statistics for the regular user."""
    await state.set_state(None)
    await safe_delete_message(bot, message.chat.id, message.message_id)
    if not message.from_user:
        return
    user = await ensure_db_user(message.from_user)

    async with async_session_factory() as session:
        stats = await get_user_stats(session, user.id)

    chart_bytes = await render_user_analytics_chart(stats)
    photo = BufferedInputFile(chart_bytes, filename="my_stats.png")

    top_genre = stats["top_genres"][0][0] if stats["top_genres"] else "ще визначається"
    caption = (
        "📈 <b>Твоя статистика в SonicGirl</b>\n\n"
        f"🎵 Знайдено та розпізнано треків: <b>{stats['total_searches']}</b>\n"
        f"📁 Створено плейлистів: <b>{stats['playlists_count']}</b>\n"
        f"⭐ Оцінено треків у чарті: <b>{stats['votes_count']}</b>\n"
        f"🏷️ Улюблений жанр: <b>{html.escape(top_genre)}</b>"
    )
    sent = await message.answer_photo(
        photo=photo,
        caption=caption,
        parse_mode="HTML",
        reply_markup=close_msg_kb(),
    )
    await replace_tracked_message(
        state, bot, message.chat.id, "last_stats_msg_id", sent
    )


@router.message(Command("admin", "dbstats"))
async def cmd_admin_db_stats(message: Message, state: FSMContext, bot: Bot) -> None:
    """Developer/Admin-only command showing full PostgreSQL Neon database analytics."""
    if not message.from_user or message.from_user.id not in settings.admin_ids:
        await message.answer("⛔ Ця команда доступна лише адміністратору бота.")
        return

    async with async_session_factory() as session:
        stats = await get_db_stats(session)

    chart_bytes = await render_admin_analytics_chart(stats)
    photo = BufferedInputFile(chart_bytes, filename="admin_db_stats.png")

    caption = (
        "🛠️ <b>Admin: Аналітика бази даних (PostgreSQL Neon)</b>\n\n"
        f"👥 Користувачів у БД: <b>{stats['users_count']}</b>\n"
        f"🎵 Унікальних треків: <b>{stats['tracks_count']}</b>\n"
        f"⚡ Закешовано MP3 (file_id): <b>{stats['cached_count']}</b>\n"
        f"🚀 Віддано миттєво з кешу: <b>{stats['cache_hits_sum']}</b> разів\n"
        f"🎧 Загалом прослуховувань: <b>{stats['plays_sum']}</b>\n"
        f"🔍 Записів історії: <b>{stats['searches_count']}</b>\n"
        f"📁 Плейлистів: <b>{stats['playlists_count']}</b> | ⭐ Голосів: <b>{stats['votes_count']}</b>"
    )
    data = await state.get_data()
    admin_msgs = list(data.get("admin_trigger_msg_ids") or [])
    admin_msgs.append(message.message_id)
    await state.update_data(admin_trigger_msg_ids=admin_msgs)

    sent = await message.answer_photo(
        photo=photo,
        caption=caption,
        parse_mode="HTML",
        reply_markup=close_msg_kb("msg_close:admin"),
    )
    await replace_tracked_message(
        state, bot, message.chat.id, "last_admin_stats_msg_id", sent
    )


# --- 3-step VoteTrackFSM (matches the methodology voting workflow) ---


@router.callback_query(F.data.startswith("track_vote:"))
async def cb_start_vote(callback: CallbackQuery, state: FSMContext) -> None:
    """Step 1 of VoteTrackFSM: verify user hasn't voted for this track and ask rating."""
    track_id = int(callback.data.split(":", 1)[1])
    user = await ensure_db_user(callback.from_user)

    async with async_session_factory() as session:
        track = await get_track_by_id(session, track_id)
        existing_vote = await get_user_vote(session, user.id, track_id)

    if track is None:
        await callback.answer("Трек не знайдено.", show_alert=True)
        return

    if existing_vote is not None:
        await callback.answer(
            f"Ти вже оцінив цей трек! Твоя оцінка: {existing_vote.rating} ⭐",
            show_alert=True,
        )
        return

    await state.set_state(VoteTrackFSM.choose_rating)
    await state.update_data(
        vote_track_id=track.id,
        vote_track_label=f"{track.artist} — {track.title}",
    )
    await callback.answer()
    if callback.message:
        await callback.message.answer(
            f"⭐ <b>Голосування за трек (крок 1/3)</b>\n"
            f"🎵 <b>{html.escape(track.artist)} — {html.escape(track.title)}</b>\n\n"
            "Оціни трек від 1 до 5 зірок:",
            parse_mode="HTML",
            reply_markup=vote_rating_kb(),
        )


@router.callback_query(VoteTrackFSM.choose_rating, F.data.startswith("vote_rate:"))
async def fsm_vote_rating(callback: CallbackQuery, state: FSMContext) -> None:
    """Step 2 of VoteTrackFSM: save rating and ask for an optional review comment."""
    rating = int(callback.data.split(":", 1)[1])
    await state.update_data(vote_rating=rating)
    await state.set_state(VoteTrackFSM.enter_comment)
    await callback.answer(f"Обрано {rating} ⭐")

    if callback.message:
        await callback.message.edit_text(
            f"💬 <b>Крок 2/3:</b> Обрано оцінку <b>{rating} ⭐</b>.\n"
            "Напиши короткий відгук про трек або натисни «Пропустити»:",
            parse_mode="HTML",
            reply_markup=vote_skip_comment_kb(),
        )
        await state.update_data(vote_prompt_msg_id=callback.message.message_id)


@router.callback_query(VoteTrackFSM.enter_comment, F.data == "vote_skip_comment")
async def fsm_vote_skip_comment(callback: CallbackQuery, state: FSMContext) -> None:
    """Skip review comment and move to confirmation step 3."""
    await state.update_data(vote_comment=None)
    await state.set_state(VoteTrackFSM.confirm)
    data = await state.get_data()
    await callback.answer()

    if callback.message:
        await callback.message.edit_text(
            f"✅ <b>Підтвердження голосу (крок 3/3)</b>\n\n"
            f"🎵 Трек: <b>{html.escape(data['vote_track_label'])}</b>\n"
            f"⭐ Оцінка: <b>{data['vote_rating']}/5</b>\n"
            "💬 Коментар: <i>без коментаря</i>\n\n"
            "Зарахувати голос у хіт-парад?",
            parse_mode="HTML",
            reply_markup=vote_confirm_kb(),
        )


@router.message(VoteTrackFSM.enter_comment, F.text)
async def fsm_vote_comment_text(
    message: Message, state: FSMContext, bot: Bot
) -> None:
    """Accept text review comment and move to confirmation step 3."""
    comment = (message.text or "").strip()
    if comment in MENU_BUTTONS:
        await message.answer(
            "Напиши відгук текстом або натисни кнопку вище.", reply_markup=cancel_kb()
        )
        return

    data = await state.get_data()
    await safe_delete_message(bot, message.chat.id, data.get("vote_prompt_msg_id"))
    with contextlib.suppress(Exception):
        await message.delete()

    await state.update_data(vote_comment=comment[:300])
    await state.set_state(VoteTrackFSM.confirm)

    await message.answer(
        f"✅ <b>Підтвердження голосу (крок 3/3)</b>\n\n"
        f"🎵 Трек: <b>{html.escape(data['vote_track_label'])}</b>\n"
        f"⭐ Оцінка: <b>{data['vote_rating']}/5</b>\n"
        f"💬 Коментар: <i>{html.escape(comment[:300])}</i>\n\n"
        "Зарахувати голос у хіт-парад?",
        parse_mode="HTML",
        reply_markup=vote_confirm_kb(),
    )


@router.callback_query(VoteTrackFSM.confirm, F.data == "vote_confirm_yes")
async def fsm_vote_confirm(callback: CallbackQuery, state: FSMContext) -> None:
    """Persist vote into the database."""
    data = await state.get_data()
    await state.set_state(None)

    user = await ensure_db_user(callback.from_user)
    track_id = int(data["vote_track_id"])

    async with async_session_factory() as session:
        existing = await get_user_vote(session, user.id, track_id)
        if existing is None:
            await add_track_vote(
                session,
                user_id=user.id,
                track_id=track_id,
                rating=int(data["vote_rating"]),
                comment=data.get("vote_comment"),
            )

    await callback.answer("Голос зараховано! 🏆")
    if callback.message:
        await callback.message.edit_text(
            f"🏆 <b>Голос зараховано!</b>\n"
            f"🎵 {html.escape(data['vote_track_label'])} — <b>{data['vote_rating']} ⭐</b>\n"
            "Переглянути рейтинг можна через кнопку <b>«🏆 Хіт-парад»</b>.",
            parse_mode="HTML",
        )


@router.callback_query(F.data.in_({"vote_cancel", "vote_confirm_no"}))
async def cb_vote_cancel(callback: CallbackQuery, state: FSMContext) -> None:
    await state.set_state(None)
    await callback.answer("Голосування скасовано.")
    if callback.message:
        await safe_delete_message(
            callback.message.bot, callback.message.chat.id, callback.message.message_id
        )
