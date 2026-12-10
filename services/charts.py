import asyncio
import io
from typing import Any

import matplotlib

matplotlib.use("Agg")
import matplotlib.patheffects as path_effects
import matplotlib.pyplot as plt
from matplotlib.ticker import MaxNLocator


def format_rating_value(avg_rating: float) -> str:
    """Format rating cleanly: 5.0 -> '5', 4.5 -> '4.5'."""
    rounded = round(float(avg_rating), 1)
    if rounded.is_integer():
        return str(int(rounded))
    return f"{rounded:.1f}"


def _render_hit_parade_sync(items: list[dict[str, Any]]) -> bytes:
    plt.rcParams["font.family"] = "DejaVu Sans"
    fig, ax = plt.subplots(figsize=(9.5, 5.2), dpi=150)

    bg_color = "#0d1117"
    panel_color = "#161b22"
    fig.patch.set_facecolor(bg_color)
    ax.set_facecolor(panel_color)

    if not items:
        ax.text(
            0.5,
            0.5,
            "Хіт-парад ще порожній.\nЗнайди треки та проголосуй!",
            color="#e6edf3",
            fontsize=14,
            ha="center",
            va="center",
        )
        ax.axis("off")
    else:
        top = list(reversed(items[:8]))
        labels = []
        scores = []
        annotations = []
        palette = [
            "#00e5ff",
            "#29b6f6",
            "#536dfe",
            "#7c4dff",
            "#ab47bc",
            "#e040fb",
            "#ec407a",
            "#00bfa5",
        ]

        for row in top:
            track = row["track"]
            votes = row["votes_count"]
            avg_r = row["avg_rating"]
            plays = track.play_count
            name = f"{track.artist} — {track.title}"
            if len(name) > 34:
                name = name[:31] + "..."
            labels.append(name)
            score = votes * 3 + plays
            scores.append(score if score > 0 else 0.2)
            rating_part = f" | {format_rating_value(avg_r)}/5" if votes > 0 else ""
            annotations.append(f"  {votes} гол.{rating_part} | {plays} просл.")

        y_pos = range(len(top))
        colors = [palette[i % len(palette)] for i in range(len(top))]
        bars = ax.barh(y_pos, scores, color=colors, height=0.62, edgecolor="none")

        ax.set_yticks(list(y_pos))
        ax.set_yticklabels(labels, color="#e6edf3", fontsize=9.5, fontweight="bold")
        ax.xaxis.set_major_locator(MaxNLocator(integer=True))
        ax.tick_params(axis="x", colors="#8b949e", labelsize=8.5)
        ax.grid(axis="x", color="#30363d", linestyle="--", alpha=0.5)
        ax.set_axisbelow(True)

        max_val = max(scores) if scores else 1
        ax.set_xlim(0, max_val * 1.52)

        for bar, note in zip(bars, annotations):
            w = bar.get_width()
            ax.text(
                w,
                bar.get_y() + bar.get_height() / 2,
                note,
                va="center",
                ha="left",
                color="#c9d1d9",
                fontsize=8.5,
            )

        for spine in ("top", "right"):
            ax.spines[spine].set_visible(False)
        ax.spines["bottom"].set_color("#30363d")
        ax.spines["left"].set_color("#30363d")
        ax.set_xlabel("Індекс популярності", color="#8b949e", fontsize=9)
        ax.set_title(
            "SonicGirl • Хіт-парад треків",
            color="#00e5ff",
            fontsize=13,
            fontweight="bold",
            pad=14,
        )

    plt.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return buf.getvalue()


def _render_user_analytics_sync(user_stats: dict[str, Any]) -> bytes:
    """Warm pink/violet/cyan personal music profile style."""
    plt.rcParams["font.family"] = "DejaVu Sans"
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(10.5, 4.8), dpi=150)

    bg_color = "#130f26"
    panel_color = "#1d1738"
    fig.patch.set_facecolor(bg_color)
    for ax in (ax1, ax2):
        ax.set_facecolor(panel_color)

    # Panel 1: Vertical bars for personal favorite genres
    genres = user_stats.get("top_genres") or []
    if genres:
        g_labels = [g[0][:14] for g in genres]
        g_vals = [g[1] for g in genres]
        bar_palette = ["#ff6ec7", "#a855f7", "#38bdf8", "#fb7185", "#c084fc", "#22d3ee"]
        bars = ax1.bar(
            g_labels,
            g_vals,
            color=[bar_palette[i % len(bar_palette)] for i in range(len(g_labels))],
            width=0.52,
        )
        ax1.yaxis.set_major_locator(MaxNLocator(integer=True))
        ax1.tick_params(axis="x", colors="#f3e8ff", labelsize=9)
        ax1.tick_params(axis="y", colors="#a78bfa", labelsize=8.5)
        ax1.grid(axis="y", color="#3b2f63", linestyle="--", alpha=0.5)
        ax1.set_axisbelow(True)
        for bar in bars:
            h = bar.get_height()
            ax1.text(
                bar.get_x() + bar.get_width() / 2,
                h + 0.05,
                f"{int(h)}",
                ha="center",
                va="bottom",
                color="#f3e8ff",
                fontsize=9.5,
                fontweight="bold",
            )
        ax1.set_ylim(0, max(g_vals) + 0.6)
    else:
        ax1.text(0.5, 0.5, "Ще немає треків", color="#c4b5fd", ha="center", va="center")
    for spine in ("top", "right"):
        ax1.spines[spine].set_visible(False)
    ax1.spines["bottom"].set_color("#4c3b7a")
    ax1.spines["left"].set_color("#4c3b7a")
    ax1.set_title("Твої улюблені жанри", color="#f5d0fe", fontsize=11.5, fontweight="bold", pad=10)

    # Panel 2: How this user discovers music
    qtypes = user_stats.get("query_types") or []
    type_names = {
        "text": "Пошук за назвою",
        "voice": "Голосом (Shazam)",
        "audio": "Аудіофайл",
        "video_note": "Відеокружечок",
    }
    if qtypes:
        q_labels = [type_names.get(q[0], q[0]) for q in qtypes]
        q_vals = [q[1] for q in qtypes]
        colors = ["#ff6ec7", "#38bdf8", "#fbbf24", "#a855f7"]
        _, _, autotexts = ax2.pie(
            q_vals,
            labels=q_labels,
            autopct="%1.0f%%",
            pctdistance=0.775,
            startangle=120,
            colors=colors[: len(q_vals)],
            wedgeprops={"width": 0.45, "edgecolor": bg_color, "linewidth": 2.5},
            textprops={"color": "#f3e8ff", "fontsize": 9},
        )
        for at in autotexts:
            at.set_color("#ffffff")
            at.set_fontsize(10.5)
            at.set_fontweight("bold")
            at.set_path_effects(
                [path_effects.withStroke(linewidth=2.5, foreground="#130f26")]
            )
    else:
        ax2.text(0.5, 0.5, "Ще немає пошуків", color="#c4b5fd", ha="center", va="center")
        ax2.axis("off")
    ax2.set_title("Як ти знаходиш треки", color="#f5d0fe", fontsize=11.5, fontweight="bold", pad=10)

    fig.suptitle(
        f"SonicGirl Vibe  •  Твоїх треків: {user_stats.get('total_searches', 0)}",
        color="#ff6ec7",
        fontsize=13,
        fontweight="bold",
        y=0.98,
    )
    plt.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return buf.getvalue()


def _render_admin_analytics_sync(stats: dict[str, Any]) -> bytes:
    """Emerald & amber DevOps PostgreSQL telemetry dashboard (3 distinct panels)."""
    plt.rcParams["font.family"] = "DejaVu Sans"
    fig, (ax1, ax2, ax3) = plt.subplots(1, 3, figsize=(12.2, 4.6), dpi=150)

    bg_color = "#080c10"
    panel_color = "#0f1720"
    fig.patch.set_facecolor(bg_color)
    for ax in (ax1, ax2, ax3):
        ax.set_facecolor(panel_color)

    # Panel 1: DB Tracks by Genre
    genres = stats.get("top_genres") or []
    if genres:
        g_labels = [g[0][:15] for g in reversed(genres)]
        g_vals = [g[1] for g in reversed(genres)]
        ax1.barh(g_labels, g_vals, color="#10b981", height=0.55)
        ax1.xaxis.set_major_locator(MaxNLocator(integer=True))
        ax1.tick_params(axis="y", colors="#d1fae5", labelsize=9)
        ax1.tick_params(axis="x", colors="#6ee7b7", labelsize=8.5)
        ax1.grid(axis="x", color="#1e293b", linestyle="--", alpha=0.6)
        ax1.set_axisbelow(True)
    else:
        ax1.text(0.5, 0.5, "Порожньо", color="#64748b", ha="center", va="center")
    for spine in ("top", "right"):
        ax1.spines[spine].set_visible(False)
    ax1.spines["bottom"].set_color("#334155")
    ax1.spines["left"].set_color("#334155")
    ax1.set_title("Жанри у таблиці tracks", color="#a7f3d0", fontsize=10.5, fontweight="bold", pad=10)

    # Panel 2: MP3 Cache Health (file_id cached vs uncached)
    cached_cnt = int(stats.get("cached_count", 0))
    uncached_cnt = max(0, int(stats.get("tracks_count", 0)) - cached_cnt)
    if cached_cnt + uncached_cnt > 0:
        _, _, autotexts = ax2.pie(
            [cached_cnt, uncached_cnt] if uncached_cnt > 0 else [cached_cnt],
            labels=(
                ["Кеш file_id", "Без MP3"]
                if uncached_cnt > 0
                else ["Кеш file_id"]
            ),
            autopct="%1.0f%%",
            pctdistance=0.775,
            startangle=90,
            colors=["#10b981", "#334155"] if uncached_cnt > 0 else ["#10b981"],
            wedgeprops={"width": 0.45, "edgecolor": bg_color, "linewidth": 2},
            textprops={"color": "#e2e8f0", "fontsize": 9},
        )
        for at in autotexts:
            at.set_color("#ffffff")
            at.set_fontsize(10.5)
            at.set_fontweight("bold")
            at.set_path_effects(
                [path_effects.withStroke(linewidth=2.5, foreground="#080c10")]
            )
    else:
        ax2.text(0.5, 0.5, "Немає треків", color="#64748b", ha="center", va="center")
        ax2.axis("off")
    ax2.set_title("Стан кешу MP3 (file_id)", color="#a7f3d0", fontsize=10.5, fontweight="bold", pad=10)

    # Panel 3: Global query types across ALL users
    qtypes = stats.get("query_types") or []
    type_names = {
        "text": "Текст",
        "voice": "Голос",
        "audio": "Аудіо",
        "video_note": "Відео",
    }
    if qtypes:
        q_labels = [type_names.get(q[0], q[0]) for q in qtypes]
        q_vals = [q[1] for q in qtypes]
        ax3.bar(q_labels, q_vals, color="#f59e0b", width=0.5)
        ax3.yaxis.set_major_locator(MaxNLocator(integer=True))
        ax3.tick_params(axis="x", colors="#fef3c7", labelsize=9)
        ax3.tick_params(axis="y", colors="#fcd34d", labelsize=8.5)
        ax3.grid(axis="y", color="#1e293b", linestyle="--", alpha=0.6)
        ax3.set_axisbelow(True)
    else:
        ax3.text(0.5, 0.5, "Немає логів", color="#64748b", ha="center", va="center")
    for spine in ("top", "right"):
        ax3.spines[spine].set_visible(False)
    ax3.spines["bottom"].set_color("#334155")
    ax3.spines["left"].set_color("#334155")
    ax3.set_title("Усі запити користувачів", color="#fde68a", fontsize=10.5, fontweight="bold", pad=10)

    fig.suptitle(
        f"ADMIN TELEMETRY (PostgreSQL Neon)  |  Users: {stats.get('users_count', 0)}  |  "
        f"Tracks: {stats.get('tracks_count', 0)}  |  Cache Hits: {stats.get('cache_hits_sum', 0)}",
        color="#34d399",
        fontsize=12,
        fontweight="bold",
        y=0.98,
    )
    plt.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", facecolor=fig.get_facecolor())
    plt.close(fig)
    buf.seek(0)
    return buf.getvalue()


async def render_hit_parade_chart(items: list[dict[str, Any]]) -> bytes:
    """Render hit-parade chart PNG bytes without blocking the event loop."""
    return await asyncio.to_thread(_render_hit_parade_sync, items)


async def render_user_analytics_chart(user_stats: dict[str, Any]) -> bytes:
    """Render personal user listening/search analytics PNG bytes."""
    return await asyncio.to_thread(_render_user_analytics_sync, user_stats)


async def render_admin_analytics_chart(stats: dict[str, Any]) -> bytes:
    """Render full PostgreSQL admin analytics PNG bytes."""
    return await asyncio.to_thread(_render_admin_analytics_sync, stats)
