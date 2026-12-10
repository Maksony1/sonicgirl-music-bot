from aiogram.fsm.state import State, StatesGroup


class SearchTrackFSM(StatesGroup):
    """FSM state for explicit text search triggered from the menu."""

    waiting_query = State()


class ShazamFSM(StatesGroup):
    """FSM state while waiting for a voice/audio/video_note clip for Shazam."""

    waiting_audio = State()


class CreatePlaylistFSM(StatesGroup):
    """Multi-step FSM for creating a personal playlist in PostgreSQL."""

    name = State()
    mood = State()
    description = State()


class VoteTrackFSM(StatesGroup):
    """3-step FSM for voting and leaving a review in the hit-parade."""

    choose_rating = State()
    enter_comment = State()
    confirm = State()
