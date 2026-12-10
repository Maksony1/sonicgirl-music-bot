# SonicGirl • Music — Проєктна документація та ТЗ (РР Telegram Bot)

> **Статус:** активна розробка. Обрано фінальну тему **SonicGirl • Music** (`@sonicgirl_music_bot`) — інтелектуальний музичний бот на **Python 3.12 + `aiogram 3.x` + PostgreSQL (Neon)**.

---

## 1. Відповідність вимогам методички (`методичка_для_рр/14-bot-aiogram.pdf`)

1. **Стек і конфігурація:** Python 3.12, `aiogram 3.x`, `.env` + `configs/config.py` (`environs`).
2. **Структура проєкту:** `configs/`, `database/`, `services/`, `bot/` (`keyboards/`, `states/`, `handlers/`), `img/`, `logs/`, `venv/`, `main.py`, `requirements.txt`.
3. **Елементи `aiogram 3.x`:**
   - `Dispatcher` + модульні `Router` (`dp.include_router(...)`);
   - команди (`/start`, `/help`, `/cancel`) та магічний фільтр `F`;
   - `ReplyKeyboardMarkup` (головне меню + скасування) та `InlineKeyboardBuilder` (пагінація, картки треків, callback-кнопки);
   - **FSM** (`StatesGroup`, `State`, `FSMContext`, `StateFilter`) для пошуку, створення плейлистів і голосування в хіт-параді;
   - надсилання зображень і аудіо (`BufferedInputFile`, `FSInputFile`, `send_audio`).
4. **Робота з реальною SQL-БД:** хмарний **PostgreSQL 18 (Neon)** через `SQLAlchemy 2.0 (async)` + `asyncpg`.

---

## 2. Ключовий функціонал

1. **Розпізнавання музики по голосовому / аудіо / відеокружечку (Shazam):**
   - `shazamio` + системний `ffmpeg` визначають трек, виконавця, обкладинку, жанр, рік і текст пісні.
2. **Пошук музики за назвою:**
   - миттєвий пошук у локальному кеші PostgreSQL + Deezer / iTunes API (без капч), пагінація результатів через `InlineKeyboardBuilder`.
3. **Глобальний кеш `telegram_file_id` у PostgreSQL:**
   - при першому запиті MP3 завантажується через `yt-dlp` (SoundCloud → YouTube, з fallback на 30-сек прев’ю), надсилається в Telegram, а отриманий `file_id` зберігається у таблиці `tracks`;
   - усі наступні запити будь-якого користувача віддають аудіо за ~0.1 с без повторного скачування; тимчасові файли одразу видаляються.
4. **Персональні плейлисти та «Хіт-парад» (FSM + PostgreSQL):**
   - покрокове створення плейлистів через FSM і додавання треків;
   - голосування за треки з оцінкою 1–5 і відгуком (1 голос на трек від користувача);
   - генерація PNG-графіків топ-треків та аналітики жанрів/типів пошуку (`matplotlib` + `BufferedInputFile`).

---

## 3. Схема бази даних (PostgreSQL / Neon — 6 таблиць)

1. **`users`** — профілі користувачів (`telegram_id`, `username`, `full_name`, `created_at`).
2. **`tracks`** — глобальний каталог треків + `telegram_file_id` кеш, `canonical_key`, `shazam_key`, `deezer_id`, метадані, `lyrics`, `play_count`, `cache_hits`.
3. **`search_history`** — лог пошуків («хто, що, як [voice/audio/video_note/text] і коли шукав»).
4. **`playlists`** — користувацькі плейлисти (`name`, `mood`, `description`).
5. **`playlist_tracks`** — зв’язок `M:N` між плейлистами та треками.
6. **`track_votes`** — голоси й відгуки користувачів у хіт-параді (унікальність `(user_id, track_id)`).
