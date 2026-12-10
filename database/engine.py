import ssl
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from configs.config import settings
from database.models import Base


def _build_async_db_config(raw_url: str) -> tuple[str, dict]:
    """Normalize PostgreSQL URL for asyncpg and configure SSL for cloud hosts."""
    parsed = urlparse(raw_url.strip())
    scheme = parsed.scheme
    if scheme in ("postgres", "postgresql"):
        scheme = "postgresql+asyncpg"

    query_params = parse_qs(parsed.query, keep_blank_values=True)
    sslmode_vals = [v.lower() for v in query_params.pop("sslmode", [])]
    query_params.pop("channel_binding", None)

    clean_query = urlencode(
        [(k, v) for k, vals in query_params.items() for v in vals]
    )
    normalized_url = urlunparse(
        (scheme, parsed.netloc, parsed.path, parsed.params, clean_query, parsed.fragment)
    )

    connect_args: dict = {}
    is_local = parsed.hostname in ("localhost", "127.0.0.1", None)
    requires_ssl = any(val in ("require", "verify-ca", "verify-full") for val in sslmode_vals)
    if requires_ssl or not is_local:
        connect_args["ssl"] = ssl.create_default_context()

    return normalized_url, connect_args


_db_url, _connect_args = _build_async_db_config(settings.database_url)

engine: AsyncEngine = create_async_engine(
    _db_url,
    echo=False,
    pool_pre_ping=True,
    pool_recycle=300,
    pool_size=5,
    max_overflow=10,
    connect_args=_connect_args,
)

async_session_factory: async_sessionmaker[AsyncSession] = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def init_db() -> None:
    """Create all PostgreSQL tables and apply lightweight column migrations."""
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await conn.execute(
            text(
                "ALTER TABLE tracks "
                "ADD COLUMN IF NOT EXISTS apple_music_url TEXT, "
                "ADD COLUMN IF NOT EXISTS spotify_url TEXT, "
                "ADD COLUMN IF NOT EXISTS youtube_url TEXT;"
            )
        )


async def close_db() -> None:
    """Dispose database connection pool on shutdown."""
    await engine.dispose()
