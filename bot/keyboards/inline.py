from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, WebAppInfo
from aiogram.utils.keyboard import InlineKeyboardBuilder

from configs.config import settings
from database.models import Playlist, Track


def get_player_webapp_url(track_id: int) -> str | None:
    """Return HTTPS Mini App URL for a track when WEBAPP_URL is configured."""
    base = settings.webapp_url
    if base.startswith("https://"):
        return f"{base}/player?track_id={track_id}"
    return None


def _paginated_candidates_kb(
    candidates: list[dict],
    *,
    page: int,
    per_page: int,
    pick_prefix: str,
    page_prefix: str,
) -> InlineKeyboardMarkup:
    """Build a paginated inline track-candidate keyboard with a Close button."""
    builder = InlineKeyboardBuilder()
    total = len(candidates)
    start = page * per_page
    end = min(start + per_page, total)

    for idx in range(start, end):
        item = candidates[idx]
        prefix = "⚡ " if item.get("has_cached_audio") else "🎵 "
        label = f"{prefix}{item['artist']} — {item['title']}"
        if len(label) > 55:
            label = label[:52] + "..."
        builder.add(
            InlineKeyboardButton(text=label, callback_data=f"{pick_prefix}:{idx}")
        )
    builder.adjust(1)

    nav_buttons: list[InlineKeyboardButton] = []
    if page > 0:
        nav_buttons.append(
            InlineKeyboardButton(text="⬅️ Назад", callback_data=f"{page_prefix}:{page - 1}")
        )
    total_pages = max(1, (total + per_page - 1) // per_page)
    if total_pages > 1:
        nav_buttons.append(
            InlineKeyboardButton(
                text=f"{page + 1}/{total_pages}", callback_data="noop"
            )
        )
    if end < total:
        nav_buttons.append(
            InlineKeyboardButton(text="Далі ➡️", callback_data=f"{page_prefix}:{page + 1}")
        )
    if nav_buttons:
        builder.row(*nav_buttons)

    builder.row(InlineKeyboardButton(text="✖️ Закрити", callback_data="msg_close"))
    return builder.as_markup()


def search_results_kb(
    candidates: list[dict], page: int = 0, per_page: int = 5
) -> InlineKeyboardMarkup:
    """Build paginated inline search results using InlineKeyboardBuilder."""
    return _paginated_candidates_kb(
        candidates,
        page=page,
        per_page=per_page,
        pick_prefix="pick_cand",
        page_prefix="search_page",
    )


def similar_results_kb(
    candidates: list[dict], page: int = 0, per_page: int = 5
) -> InlineKeyboardMarkup:
    """Build paginated inline similar-tracks radio results."""
    return _paginated_candidates_kb(
        candidates,
        page=page,
        per_page=per_page,
        pick_prefix="pick_sim",
        page_prefix="sim_page",
    )


def track_card_kb(
    track_id: int,
    *,
    has_cached_audio: bool,
    source_url: str | None = None,
) -> InlineKeyboardMarkup:
    """Build action buttons under a track card."""
    builder = InlineKeyboardBuilder()
    audio_text = "⚡ Слухати MP3" if has_cached_audio else "🎧 Завантажити MP3"
    builder.row(
        InlineKeyboardButton(text=audio_text, callback_data=f"track_audio:{track_id}"),
        InlineKeyboardButton(text="📝 Текст пісні", callback_data=f"track_lyrics:{track_id}"),
    )
    builder.row(
        InlineKeyboardButton(text="➕ В плейлист", callback_data=f"track_to_pl:{track_id}"),
        InlineKeyboardButton(text="⭐ Голос у чарт", callback_data=f"track_vote:{track_id}"),
    )
    middle_row: list[InlineKeyboardButton] = [
        InlineKeyboardButton(text="📻 Схожі треки", callback_data=f"track_similar:{track_id}"),
    ]
    if source_url and source_url.startswith(("http://", "https://")):
        middle_row.append(InlineKeyboardButton(text="🌐 Джерело", url=source_url))
    builder.row(*middle_row)
    webapp_url = get_player_webapp_url(track_id)
    if webapp_url:
        builder.row(
            InlineKeyboardButton(
                text="🎧 Відкрити плеєр & Караоке",
                web_app=WebAppInfo(url=webapp_url),
            )
        )
    builder.row(InlineKeyboardButton(text="✖️ Закрити", callback_data="msg_close"))
    return builder.as_markup()


def playlists_list_kb(playlists: list[tuple[Playlist, int]]) -> InlineKeyboardMarkup:
    """Build inline list of user playlists plus a create button."""
    builder = InlineKeyboardBuilder()
    for playlist, count in playlists:
        mood_tag = f" • {playlist.mood}" if playlist.mood else ""
        text = f"🎵 {playlist.name}{mood_tag} ({count})"
        if len(text) > 58:
            text = text[:55] + "..."
        builder.add(
            InlineKeyboardButton(text=text, callback_data=f"pl_open:{playlist.id}")
        )
    builder.adjust(1)
    builder.row(
        InlineKeyboardButton(text="➕ Створити плейлист", callback_data="pl_create"),
        InlineKeyboardButton(text="✖️ Закрити", callback_data="msg_close"),
    )
    return builder.as_markup()


def playlist_detail_kb(
    playlist_id: int, tracks: list[Track]
) -> InlineKeyboardMarkup:
    """Build inline tracks inside a playlist + delete/back controls."""
    builder = InlineKeyboardBuilder()
    for track in tracks[:15]:
        prefix = "⚡ " if track.telegram_file_id else "🎵 "
        label = f"{prefix}{track.artist} — {track.title}"
        if len(label) > 56:
            label = label[:53] + "..."
        builder.add(
            InlineKeyboardButton(text=label, callback_data=f"track_open:{track.id}")
        )
    builder.adjust(1)
    builder.row(
        InlineKeyboardButton(text="🗑️ Видалити плейлист", callback_data=f"pl_del:{playlist_id}"),
        InlineKeyboardButton(text="⬅️ Назад", callback_data="pl_back"),
    )
    return builder.as_markup()


def choose_playlist_for_track_kb(
    playlists: list[tuple[Playlist, int]], track_id: int
) -> InlineKeyboardMarkup:
    """Build inline list of playlists to add a specific track into."""
    builder = InlineKeyboardBuilder()
    for playlist, count in playlists:
        builder.add(
            InlineKeyboardButton(
                text=f"➕ {playlist.name} ({count})",
                callback_data=f"pl_add:{playlist.id}:{track_id}",
            )
        )
    builder.adjust(1)
    builder.row(
        InlineKeyboardButton(
            text="🆕 Новий плейлист", callback_data=f"pl_create_for:{track_id}"
        ),
        InlineKeyboardButton(text="✖️ Закрити", callback_data="msg_close"),
    )
    return builder.as_markup()


def vote_rating_kb() -> InlineKeyboardMarkup:
    """Build 1..5 star rating buttons for VoteTrackFSM step 1."""
    builder = InlineKeyboardBuilder()
    for score in range(1, 6):
        builder.add(
            InlineKeyboardButton(text=f"{score} ⭐", callback_data=f"vote_rate:{score}")
        )
    builder.adjust(5)
    builder.row(InlineKeyboardButton(text="❌ Скасувати", callback_data="vote_cancel"))
    return builder.as_markup()


def vote_skip_comment_kb() -> InlineKeyboardMarkup:
    """Build skip/cancel inline keyboard for VoteTrackFSM step 2."""
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="⏭️ Без коментаря", callback_data="vote_skip_comment"),
        InlineKeyboardButton(text="❌ Скасувати", callback_data="vote_cancel"),
    )
    return builder.as_markup()


def vote_confirm_kb() -> InlineKeyboardMarkup:
    """Build confirmation keyboard for VoteTrackFSM step 3."""
    builder = InlineKeyboardBuilder()
    builder.row(
        InlineKeyboardButton(text="✅ Підтвердити голос", callback_data="vote_confirm_yes"),
        InlineKeyboardButton(text="❌ Скасувати", callback_data="vote_cancel"),
    )
    return builder.as_markup()


def hit_parade_kb(
    items: list[dict], page: int = 0, per_page: int = 5
) -> InlineKeyboardMarkup:
    """Build paginated clickable track buttons under the hit-parade chart."""
    builder = InlineKeyboardBuilder()
    total = len(items)
    start = page * per_page
    end = min(start + per_page, total)

    for idx in range(start, end):
        row = items[idx]
        track: Track = row["track"]
        prefix = "⚡" if track.telegram_file_id else "🎵"
        label = f"{idx + 1}. {prefix} {track.artist} — {track.title} ({row['votes_count']}⭐)"
        if len(label) > 58:
            label = label[:55] + "..."
        builder.add(
            InlineKeyboardButton(text=label, callback_data=f"track_open:{track.id}")
        )
    builder.adjust(1)

    nav_buttons: list[InlineKeyboardButton] = []
    if page > 0:
        nav_buttons.append(
            InlineKeyboardButton(text="⬅️ Назад", callback_data=f"hit_page:{page - 1}")
        )
    total_pages = max(1, (total + per_page - 1) // per_page)
    if total_pages > 1:
        nav_buttons.append(
            InlineKeyboardButton(text=f"{page + 1}/{total_pages}", callback_data="noop")
        )
    if end < total:
        nav_buttons.append(
            InlineKeyboardButton(text="Далі ➡️", callback_data=f"hit_page:{page + 1}")
        )
    if nav_buttons:
        builder.row(*nav_buttons)

    builder.row(
        InlineKeyboardButton(text="🔄 Оновити графік", callback_data="chart_refresh"),
        InlineKeyboardButton(text="✖️ Закрити", callback_data="msg_close"),
    )
    return builder.as_markup()


def history_kb(tracks: list[Track]) -> InlineKeyboardMarkup:
    """Build quick-open buttons for tracks from user search history."""
    builder = InlineKeyboardBuilder()
    seen: set[int] = set()
    for track in tracks:
        if track.id in seen:
            continue
        seen.add(track.id)
        prefix = "⚡ " if track.telegram_file_id else "🎵 "
        label = f"{prefix}{track.artist} — {track.title}"
        if len(label) > 56:
            label = label[:53] + "..."
        builder.add(
            InlineKeyboardButton(text=label, callback_data=f"track_open:{track.id}")
        )
        if len(seen) >= 8:
            break
    builder.adjust(1)
    builder.row(InlineKeyboardButton(text="✖️ Закрити", callback_data="msg_close"))
    return builder.as_markup()


def close_msg_kb(callback_data: str = "msg_close") -> InlineKeyboardMarkup:
    """Single close button for info/stats panels."""
    builder = InlineKeyboardBuilder()
    builder.row(InlineKeyboardButton(text="✖️ Закрити", callback_data=callback_data))
    return builder.as_markup()


def lyrics_kb(track_id: int) -> InlineKeyboardMarkup:
    """Build buttons under static lyrics (Mini App Karaoke if HTTPS + Close)."""
    builder = InlineKeyboardBuilder()
    buttons: list[InlineKeyboardButton] = []
    webapp_url = get_player_webapp_url(track_id)
    if webapp_url:
        buttons.append(
            InlineKeyboardButton(
                text="🎤 Караоке в плеєрі",
                web_app=WebAppInfo(url=webapp_url),
            )
        )
    buttons.append(InlineKeyboardButton(text="✖️ Закрити", callback_data="msg_close"))
    builder.row(*buttons)
    return builder.as_markup()
