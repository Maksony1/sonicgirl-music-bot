from aiogram.types import KeyboardButton, ReplyKeyboardMarkup

BTN_SEARCH = "🔍 Знайти трек"
BTN_SHAZAM = "🎙️ Shazam (Голос)"
BTN_CHARTS = "🏆 Хіт-парад"
BTN_PLAYLISTS = "🎵 Мої плейлисти"
BTN_HISTORY = "🕒 Історія пошуку"
BTN_STATS = "📈 Моя статистика"
BTN_READY = "✅ Готово"
BTN_CANCEL = "❌ Скасувати"

MENU_BUTTONS = {
    BTN_SEARCH,
    BTN_SHAZAM,
    BTN_CHARTS,
    BTN_PLAYLISTS,
    BTN_HISTORY,
    BTN_STATS,
    BTN_READY,
    BTN_CANCEL,
}


def main_menu_kb() -> ReplyKeyboardMarkup:
    """Build the persistent main ReplyKeyboardMarkup."""
    return ReplyKeyboardMarkup(
        resize_keyboard=True,
        is_persistent=True,
        input_field_placeholder="Напиши назву треку або кинь голосове 🎧",
        keyboard=[
            [KeyboardButton(text=BTN_SEARCH), KeyboardButton(text=BTN_SHAZAM)],
            [KeyboardButton(text=BTN_CHARTS), KeyboardButton(text=BTN_PLAYLISTS)],
            [KeyboardButton(text=BTN_HISTORY), KeyboardButton(text=BTN_STATS)],
            [KeyboardButton(text=BTN_READY)],
        ],
    )


def cancel_kb() -> ReplyKeyboardMarkup:
    """Build a reply keyboard with a single cancel button for FSM flows."""
    return ReplyKeyboardMarkup(
        resize_keyboard=True,
        one_time_keyboard=True,
        keyboard=[[KeyboardButton(text=BTN_CANCEL)]],
    )
