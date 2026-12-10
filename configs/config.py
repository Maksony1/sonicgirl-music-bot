from dataclasses import dataclass
from pathlib import Path

from environs import Env

BASE_DIR = Path(__file__).resolve().parent.parent
IMG_DIR = BASE_DIR / "img"
LOGS_DIR = BASE_DIR / "logs"
TMP_AUDIO_DIR = BASE_DIR / "tmp_audio"
WEBAPP_DIR = BASE_DIR / "webapp"


@dataclass(frozen=True)
class Settings:
    """Application settings loaded from the .env file via environs."""

    bot_token: str
    database_url: str
    admin_ids: tuple[int, ...]
    webapp_url: str
    webapp_port: int
    log_level: str
    max_audio_duration_sec: int


def load_settings() -> Settings:
    """Read configuration variables from .env and environment."""
    env = Env()
    env.read_env(path=str(BASE_DIR / ".env"))

    raw_admins = env.list("ADMIN_IDS", subcast=int, default=[])
    raw_webapp_url = env.str("WEBAPP_URL", default="").strip().rstrip("/")
    raw_port = env.int("PORT", default=env.int("WEBAPP_PORT", default=8080))
    return Settings(
        bot_token=env.str("BOT_TOKEN"),
        database_url=env.str("DATABASE_URL"),
        admin_ids=tuple(raw_admins),
        webapp_url=raw_webapp_url,
        webapp_port=raw_port,
        log_level=env.str("LOG_LEVEL", default="INFO"),
        max_audio_duration_sec=env.int("MAX_AUDIO_DURATION_SEC", default=720),
    )


settings = load_settings()
