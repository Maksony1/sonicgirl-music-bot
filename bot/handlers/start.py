import html
import logging

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, FSInputFile, Message

from bot.handlers.common import (
    ensure_db_user,
    restore_main_menu,
    safe_delete_message,
)
from bot.keyboards.reply import BTN_CANCEL, BTN_READY, main_menu_kb
from configs.config import IMG_DIR

logger = logging.getLogger(__name__)
router = Router(name="start")


@router.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext) -> None:
    """Handle /start: register user and show welcome banner + menu."""
    await state.clear()
    if message.from_user:
        await ensure_db_user(message.from_user)

    user_name = html.escape(message.from_user.first_name if message.from_user else "друже")
    welcome_text = (
        f"🎧 <b>Привіт, {user_name}! Я — SonicGirl.</b>\n\n"
        "ось що я вмію🥹\n\n"
        "🩷Розпізнаю музику по 🎤 голосовому повідомленню\n"
        "❤️шукаю треки за назвою\n"
        "🧡надсилаю тобі музику яку ти знайшов у чат, щоб разом з тобою її слухати ❤️‍🔥🔊\n"
        "💛знаходжу тексти пісень і веду твої плейлисти\n\n"
        "Просто напиши назву пісні, кинь голосове або користуйся меню знизу 👇\n"
        "<i>Підказка: будь-яку дію можна перервати командою /cancel.</i>"
    )

    avatar_path = IMG_DIR / "bot_avatar.jpg"
    if avatar_path.exists():
        await message.answer_photo(
            photo=FSInputFile(avatar_path),
            caption=welcome_text,
            parse_mode="HTML",
            reply_markup=main_menu_kb(),
        )
    else:
        await message.answer(
            welcome_text,
            parse_mode="HTML",
            reply_markup=main_menu_kb(),
        )


@router.message(Command("menu"))
async def cmd_menu(message: Message, state: FSMContext) -> None:
    """Restore the bottom main menu keyboard and clean up /menu command."""
    bot = message.bot
    chat_id = message.chat.id
    await safe_delete_message(bot, chat_id, message.message_id)
    await state.set_state(None)
    await restore_main_menu(state, bot, chat_id)


@router.message(Command("help"))
async def cmd_help(message: Message) -> None:
    """Show concise usage instructions."""
    help_text = (
        "ℹ️ <b>Довідка SonicGirl • Music</b>\n\n"
        "1️⃣ <b>Розпізнати пісню:</b> надішли голосове, аудіо або кружечок прямо в чат.\n"
        "2️⃣ <b>Знайти по назві:</b> просто напиши текст (напр. <code>Stefania</code> або <code>The Weeknd Blinding Lights</code>).\n"
        "3️⃣ <b>Плейлисти та Голосування:</b> натискай кнопки під карткою треку або користуйся меню знизу.\n"
        "4️⃣ <b>Команди:</b> /start — головне меню, /cancel — скасувати крок, /help — довідка."
    )
    await message.answer(help_text, parse_mode="HTML", reply_markup=main_menu_kb())


@router.message(F.text == BTN_READY)
async def handle_ready_btn(message: Message, state: FSMContext) -> None:
    """Reply 'Готово' when the menu button is pressed."""
    await state.set_state(None)
    await message.answer("Готово", reply_markup=main_menu_kb())


@router.message(Command("cancel"))
@router.message(F.text.casefold() == "cancel")
@router.message(F.text == BTN_CANCEL)
async def cmd_cancel(message: Message, state: FSMContext) -> None:
    """Cancel any active FSM/prompt and clean up temporary prompt messages."""
    bot = message.bot
    chat_id = message.chat.id
    await safe_delete_message(bot, chat_id, message.message_id)

    data = await state.get_data()
    for key in (
        "last_shazam_prompt_msg_id",
        "search_prompt_msg_id",
        "vote_prompt_msg_id",
    ):
        await safe_delete_message(bot, chat_id, data.get(key))
    for mid in data.get("pl_fsm_msg_ids") or []:
        await safe_delete_message(bot, chat_id, mid)

    await state.update_data(
        last_shazam_prompt_msg_id=None,
        search_prompt_msg_id=None,
        vote_prompt_msg_id=None,
        pl_fsm_msg_ids=None,
    )

    current_state = await state.get_state()
    if current_state is not None:
        logger.info(
            "User %s cancelled FSM state %r",
            message.from_user.id if message.from_user else "?",
            current_state,
        )
        await state.set_state(None)
        await restore_main_menu(state, bot, chat_id)


@router.callback_query(F.data.startswith("msg_close"))
async def cb_close_message(callback: CallbackQuery, state: FSMContext) -> None:
    """Delete a bot card/chart/lyrics message."""
    await callback.answer()
    if callback.message:
        chat_id = callback.message.chat.id
        bot = callback.message.bot
        await safe_delete_message(bot, chat_id, callback.message.message_id)
        if callback.data == "msg_close:admin":
            data = await state.get_data()
            for mid in data.get("admin_trigger_msg_ids") or []:
                await safe_delete_message(bot, chat_id, mid)
            await state.update_data(
                admin_trigger_msg_ids=[],
                last_admin_stats_msg_id=None,
            )
