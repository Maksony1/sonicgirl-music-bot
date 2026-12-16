import asyncio
import contextlib
import logging
from logging.handlers import RotatingFileHandler

import aiohttp
from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import (
    BotCommand,
    BotCommandScopeChat,
    BotCommandScopeDefault,
    MenuButtonCommands,
)
from aiohttp import web

from bot.handlers import charts, lyrics, playlists, search, shazam, start
from configs.config import LOGS_DIR, TMP_AUDIO_DIR, settings
from database.engine import close_db, init_db
from services.http_client import close_http_session
from webapp.server import create_webapp


def setup_logging() -> None:
    """Configure console and rotating file logging in logs/bot.log."""
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_level = getattr(logging, settings.log_level.upper(), logging.INFO)

    formatter = logging.Formatter(
        "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s"
    )
    file_handler = RotatingFileHandler(
        LOGS_DIR / "bot.log",
        maxBytes=2 * 1024 * 1024,
        backupCount=3,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)

    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)

    logging.basicConfig(
        level=log_level,
        handlers=[file_handler, stream_handler],
        force=True,
    )


async def configure_bot_profile(bot: Bot) -> None:
    """Set Telegram empty-chat description and slash command menu."""
    await bot.set_my_description(
        "🎧 Привіт! Я — SonicGirl, твій музичний бот.\n\n"
        "👇 Натисни «Розпочати» або надішли /start, щоб дізнатися, що я вмію 😉"
    )
    await bot.set_my_short_description(
        "🎧 Розпізнаю музику по 🎤 голосу, шукаю треки за назвою, надсилаю в чат, знаходжу тексти й веду твої плейлисти ❤️"
    )

    public_commands = [
        BotCommand(command="start", description="🎧 Запустити бота / Привітання"),
        BotCommand(command="menu", description="📱 Показати головне меню"),
        BotCommand(command="help", description="ℹ️ Довідка"),
        BotCommand(command="cancel", description="❌ Скасувати поточну дію"),
    ]
    await bot.set_my_commands(public_commands, scope=BotCommandScopeDefault())

    admin_commands = public_commands + [
        BotCommand(command="admin", description="🛠️ Адмін-статистика БД"),
    ]
    for admin_id in settings.admin_ids:
        try:
            await bot.set_my_commands(
                admin_commands, scope=BotCommandScopeChat(chat_id=admin_id)
            )
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "Could not set admin commands for chat %s: %s", admin_id, exc
            )

    await bot.set_chat_menu_button(menu_button=MenuButtonCommands())


async def _keep_alive_loop(health_url: str, interval_sec: float = 600.0) -> None:
    """Periodically ping the public /health URL to prevent idle spin-down."""
    log = logging.getLogger("keep_alive")
    timeout = aiohttp.ClientTimeout(total=15)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        while True:
            await asyncio.sleep(interval_sec)
            try:
                async with session.get(health_url) as resp:
                    log.debug("Keep-alive ping %s -> %s", health_url, resp.status)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.warning("Keep-alive ping failed: %s", exc)


async def main() -> None:
    """Initialize PostgreSQL, Mini App web server, routers, and Telegram polling."""
    setup_logging()
    logger = logging.getLogger(__name__)
    TMP_AUDIO_DIR.mkdir(parents=True, exist_ok=True)

    logger.info("Initializing PostgreSQL tables...")
    await init_db()

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = Dispatcher(storage=MemoryStorage())

    # Register routers (start first for /cancel, search last for plain-text fallback)
    dp.include_router(start.router)
    dp.include_router(playlists.router)
    dp.include_router(charts.router)
    dp.include_router(lyrics.router)
    dp.include_router(shazam.router)
    dp.include_router(search.router)

    webapp = create_webapp(bot)
    runner = web.AppRunner(webapp)
    await runner.setup()
    site = web.TCPSite(runner, host="0.0.0.0", port=settings.webapp_port)
    await site.start()
    logger.info("Mini App server listening on http://0.0.0.0:%s/player", settings.webapp_port)

    keep_alive_task: asyncio.Task | None = None
    if settings.webapp_url.startswith(("https://", "http://")):
        health_url = f"{settings.webapp_url}/health"
        keep_alive_task = asyncio.create_task(_keep_alive_loop(health_url))
        logger.info("Keep-alive self-ping active: %s (every 10m)", health_url)

    await configure_bot_profile(bot)
    me = await bot.get_me()
    logger.info("Starting polling for @%s (id=%s)...", me.username, me.id)

    try:
        await bot.delete_webhook(drop_pending_updates=True)
        await dp.start_polling(bot)
    finally:
        logger.info("Shutting down web server, bot, and DB pool...")
        if keep_alive_task is not None:
            keep_alive_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await keep_alive_task
        await runner.cleanup()
        await bot.session.close()
        await close_http_session()
        await close_db()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except (KeyboardInterrupt, SystemExit):
        pass
