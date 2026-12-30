"""SQLite storage: the timers, and the focus time of each member per day."""

import sqlite3
from dataclasses import astuple, dataclass, field
from pathlib import Path

from pomobell.schedule import Phase, Schedule

DAY = 24 * 60 * 60

# Enterprise Linux 9 has SQLite 3.34: no STRICT tables (3.37), and an upsert must name the columns
# in conflict (3.35).
SCHEMA = """
CREATE TABLE IF NOT EXISTS timers (
    channel_id      INTEGER PRIMARY KEY,
    guild_id        INTEGER NOT NULL,
    focus           INTEGER NOT NULL CHECK (focus > 0),
    short_break     INTEGER NOT NULL CHECK (short_break > 0),
    long_break      INTEGER NOT NULL CHECK (long_break > 0),
    rounds          INTEGER NOT NULL CHECK (rounds > 0),
    auto_start      INTEGER NOT NULL CHECK (auto_start IN (0, 1)),
    chime           INTEGER NOT NULL CHECK (chime IN (0, 1)),
    ping            INTEGER NOT NULL CHECK (ping IN (0, 1)),
    presence_rounds INTEGER NOT NULL CHECK (presence_rounds >= 0),
    started_at      INTEGER,
    announced       INTEGER NOT NULL,
    card_id         INTEGER
);

CREATE TABLE IF NOT EXISTS focus (
    guild_id INTEGER NOT NULL,
    user_id  INTEGER NOT NULL,
    day      INTEGER NOT NULL,
    seconds  INTEGER NOT NULL CHECK (seconds > 0),
    PRIMARY KEY (guild_id, user_id, day)
) WITHOUT ROWID;
"""

# In the order of the fields of Timer.
TIMER_COLUMNS = (
    "channel_id, guild_id, focus, short_break, long_break, rounds,"
    " auto_start, chime, ping, presence_rounds, started_at, announced, card_id"
)


@dataclass(frozen=True, slots=True)
class Timer:
    """One timer per voice channel."""

    channel_id: int
    guild_id: int
    schedule: Schedule = field(default_factory=Schedule)
    auto_start: bool = True  # start when somebody enters the empty room
    chime: bool = True  # join the room and ring at every phase change
    ping: bool = True  # mention the people in the room at every phase change
    presence_rounds: int = 0  # full silent rounds before removal (warned one earlier), 0: never
    started_at: int | None = None  # None while the timer is stopped
    announced: int = 0  # number of the last phase announced in the channel
    card_id: int | None = None  # message showing the state of the timer

    @property
    def running(self) -> bool:
        return self.started_at is not None

    def phase_at(self, now: int) -> Phase | None:
        if self.started_at is None:
            return None
        return self.schedule.phase_at(self.started_at, now)


class Store:
    def __init__(self, path: str | Path) -> None:
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, autocommit=True)
        self._db.execute("PRAGMA journal_mode = WAL")
        self._db.execute("PRAGMA synchronous = NORMAL")
        self._db.executescript(SCHEMA)

    def close(self) -> None:
        self._db.close()

    def timers(self) -> list[Timer]:
        return [
            Timer(
                channel_id,
                guild_id,
                Schedule(focus, short_break, long_break, rounds),
                bool(auto_start),
                bool(chime),
                bool(ping),
                *rest,
            )
            for (
                channel_id,
                guild_id,
                focus,
                short_break,
                long_break,
                rounds,
                auto_start,
                chime,
                ping,
                *rest,
            ) in self._db.execute(f"SELECT {TIMER_COLUMNS} FROM timers")
        ]

    def save_timer(self, timer: Timer) -> None:
        self._db.execute(
            f"INSERT OR REPLACE INTO timers ({TIMER_COLUMNS})"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                timer.channel_id,
                timer.guild_id,
                *astuple(timer.schedule),
                timer.auto_start,
                timer.chime,
                timer.ping,
                timer.presence_rounds,
                timer.started_at,
                timer.announced,
                timer.card_id,
            ),
        )

    def delete_timer(self, channel_id: int) -> None:
        self._db.execute("DELETE FROM timers WHERE channel_id = ?", (channel_id,))

    def add_focus(self, guild_id: int, user_id: int, at: int, seconds: int) -> None:
        self._db.execute(
            "INSERT INTO focus (guild_id, user_id, day, seconds) VALUES (?, ?, ?, ?)"
            " ON CONFLICT (guild_id, user_id, day)"
            " DO UPDATE SET seconds = seconds + excluded.seconds",
            (guild_id, user_id, at // DAY, seconds),
        )

    def focus_of(self, guild_id: int, user_id: int, since: int = 0) -> int:
        """Seconds of focus of a member since the UTC day that contains `since`."""
        (seconds,) = self._db.execute(
            "SELECT coalesce(sum(seconds), 0) FROM focus"
            " WHERE guild_id = ? AND user_id = ? AND day >= ?",
            (guild_id, user_id, since // DAY),
        ).fetchone()
        return seconds

    def leaderboard(self, guild_id: int, since: int = 0, limit: int = 10) -> list[tuple[int, int]]:
        """(member, seconds of focus) pairs, the longest first."""
        return self._db.execute(
            "SELECT user_id, sum(seconds) AS total FROM focus WHERE guild_id = ? AND day >= ?"
            " GROUP BY user_id ORDER BY total DESC, user_id LIMIT ?",
            (guild_id, since // DAY, limit),
        ).fetchall()

    def forget_member(self, guild_id: int, user_id: int) -> None:
        self._db.execute(
            "DELETE FROM focus WHERE guild_id = ? AND user_id = ?", (guild_id, user_id)
        )

    def forget_guild(self, guild_id: int) -> None:
        self._db.execute("DELETE FROM timers WHERE guild_id = ?", (guild_id,))
        self._db.execute("DELETE FROM focus WHERE guild_id = ?", (guild_id,))
