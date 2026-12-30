"""What happens to the timers, without any Discord call.

Every method is synchronous, so two events can never interleave. Methods that change what the
members should see return a `Change`, which the bot then shows in Discord.
"""

import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace

from pomobell.schedule import Kind, Phase
from pomobell.store import DAY, Store, Timer

MAX_MENTIONS = 40  # per line: two lines of mentions must fit in 2000 characters


@dataclass(frozen=True, slots=True)
class Change:
    timer: Timer
    phase: Phase | None  # None when the timer has stopped
    people: frozenset[int] = frozenset()  # in the room
    at_risk: frozenset[int] = frozenset()  # leave at the next focus phase without a sign of life
    absent: frozenset[int] = frozenset()  # to be removed from the room now
    turn: int = 0  # rank among the changes of this room


@dataclass(slots=True)
class Occupancy:
    """Who is in the room of a running timer. Kept in memory and rebuilt after a restart."""

    credited_at: dict[int, int] = field(default_factory=dict)  # focus time is stored up to there
    seen_in: dict[int, int] = field(default_factory=dict)  # round of the last sign of life
    warned: frozenset[int] = frozenset()  # told at a focus phase that they may leave
    warned_by: int = 0  # number of that phase
    known: bool = True  # False from the start of the bot until Discord tells who is there


class Engine:
    def __init__(self, store: Store, clock: Callable[[], float] = time.time) -> None:
        self._store = store
        self._clock = clock
        self._timers = {timer.channel_id: timer for timer in store.timers()}
        self._rooms = {channel_id: Occupancy(known=False) for channel_id in self._timers}
        # By room, and kept when a timer is deleted: the rank never goes back.
        self._turns: dict[int, int] = {}  # of the last change or new timer, for the cards
        self._changes: dict[int, int] = {}  # of the last change, for the channel status

    def now(self) -> int:
        return int(self._clock())

    def timer(self, channel_id: int) -> Timer | None:
        return self._timers.get(channel_id)

    def timers(self) -> list[Timer]:
        return list(self._timers.values())

    def is_current(self, change: Change) -> bool:
        """False once a later change or timer has replaced it, or while the room has no timer."""
        channel_id = change.timer.channel_id
        return channel_id in self._timers and self.turn(channel_id) == change.turn

    def is_last_change(self, change: Change) -> bool:
        """True until a stop, a start or a phase replaces it, even once its timer is deleted."""
        return self._changes.get(change.timer.channel_id, 0) == change.turn

    def turn(self, channel_id: int) -> int:
        """The rank of the last change or new timer of this room."""
        return self._turns.get(channel_id, 0)

    def _next_turn(self, channel_id: int) -> int:
        self._turns[channel_id] = self._changes[channel_id] = self.turn(channel_id) + 1
        return self._turns[channel_id]

    def phase(self, channel_id: int) -> Phase | None:
        timer = self._timers.get(channel_id)
        return timer.phase_at(self.now()) if timer else None

    # Statistics

    def focus_of(self, guild_id: int, user_id: int, days: int | None = None) -> int:
        self.checkpoint()
        return self._store.focus_of(guild_id, user_id, self._since(days))

    def leaderboard(self, guild_id: int, days: int | None = None) -> list[tuple[int, int]]:
        self.checkpoint()
        return self._store.leaderboard(guild_id, self._since(days))

    def forget_member(self, guild_id: int, user_id: int) -> None:
        self.checkpoint()  # so that the time of the current phase is forgotten too
        self._store.forget_member(guild_id, user_id)

    def _since(self, days: int | None) -> int:
        """`days` UTC days, today included. None for all of them."""
        return 0 if days is None else self.now() - (days - 1) * DAY

    # Settings

    def create(self, timer: Timer) -> None:
        if timer.channel_id in self._timers:
            raise ValueError("this channel already has a timer")
        self._save(timer)
        self._rooms[timer.channel_id] = Occupancy()
        # No card of an earlier timer comes back. Its last stop still clears the status.
        self._turns[timer.channel_id] = self.turn(timer.channel_id) + 1

    def edit(self, channel_id: int, **settings: object) -> Change | None:
        """Change the settings. New durations restart a running timer at its first focus phase."""
        before = self._timers[channel_id]
        after = replace(before, **settings)
        if not before.running or after.schedule == before.schedule:
            self._save(after)
            for user_id in self._rooms[channel_id].seen_in:
                self.here(channel_id, user_id)  # a new presence rule counts from now
            return None
        people = set(self._rooms[channel_id].credited_at)
        self._credit(before, self.now())
        self._save(after)
        return self._begin(after, people)

    def delete(self, channel_id: int) -> None:
        self._credit(self._timers[channel_id], self.now())
        self._store.delete_timer(channel_id)
        del self._timers[channel_id], self._rooms[channel_id]

    def forget_guild(self, guild_id: int) -> None:
        for timer in self.timers():
            if timer.guild_id == guild_id:
                del self._timers[timer.channel_id], self._rooms[timer.channel_id]
        self._store.forget_guild(guild_id)

    def set_card(self, channel_id: int, card_id: int | None) -> None:
        if channel_id in self._timers:
            self._save(replace(self._timers[channel_id], card_id=card_id))

    # Running

    def start(self, channel_id: int, people: Collection[int]) -> Change | None:
        timer = self._timers[channel_id]
        return None if timer.running else self._begin(timer, people)

    def stop(self, channel_id: int) -> Change | None:
        timer = self._timers[channel_id]
        return self._end(timer, frozenset()) if timer.running else None

    def tick(self) -> list[Change]:
        """Move every timer whose phase has changed. Phases missed while asleep are skipped."""
        now = self.now()
        changes = []
        for timer in self.timers():
            phase = timer.phase_at(now)
            if not self._rooms[timer.channel_id].known:
                continue
            if phase is not None and phase.number > timer.announced:
                changes.append(self._advance(timer, phase, now))
        return changes

    def checkpoint(self) -> None:
        """Store the focus time earned so far."""
        for timer in self.timers():
            self._credit(timer, self.now())

    # People

    def sync(self, channel_id: int, people: Collection[int]) -> None:
        """Take the real content of the room, after a connection to Discord."""
        timer, room = self._timers[channel_id], self._rooms[channel_id]
        room.known = True
        if not timer.running:
            return
        for user_id in set(room.credited_at) - set(people):
            self.leave(channel_id, user_id)
        for user_id in set(people) - set(room.credited_at):
            self._enter(timer, user_id)

    def join(self, channel_id: int, user_id: int, people: Collection[int]) -> Change | None:
        """`people` is the content of the room, `user_id` included."""
        timer = self._timers[channel_id]
        if timer.running:
            self._enter(timer, user_id)
            return None
        if timer.auto_start and set(people) == {user_id}:
            return self._begin(timer, people)
        return None

    def leave(self, channel_id: int, user_id: int) -> None:
        room = self._rooms[channel_id]
        self._credit(self._timers[channel_id], self.now(), user_id)
        room.credited_at.pop(user_id, None)
        room.seen_in.pop(user_id, None)
        room.warned -= {user_id}

    def here(self, channel_id: int, user_id: int) -> bool:
        """Record a sign of life. False if there is nothing to record."""
        phase, room = self.phase(channel_id), self._rooms[channel_id]
        if phase is None or user_id not in room.seen_in:
            return False
        room.seen_in[user_id] = phase.round
        room.warned -= {user_id}  # a new warning is due before any removal
        return True

    def not_warned(self, change: Change) -> None:
        """The announcement did not reach the room: nobody may be removed because of it."""
        timer = self._timers.get(change.timer.channel_id)
        if timer is None or timer.started_at != change.timer.started_at:
            return
        room = self._rooms[timer.channel_id]
        # A lost reminder takes nothing back, a lost warning does even after the break began.
        if room.warned_by == change.timer.announced:
            room.warned -= change.at_risk

    # Internals

    def _save(self, timer: Timer) -> None:
        self._store.save_timer(timer)
        self._timers[timer.channel_id] = timer

    def _begin(self, timer: Timer, people: Collection[int]) -> Change:
        timer = replace(timer, started_at=self.now(), announced=0)
        self._save(timer)
        self._rooms[timer.channel_id] = Occupancy()
        for user_id in people:
            self._enter(timer, user_id)
        turn = self._next_turn(timer.channel_id)
        return Change(timer, timer.phase_at(self.now()), frozenset(people), turn=turn)

    def _end(self, timer: Timer, absent: frozenset[int]) -> Change:
        self._credit(timer, self.now())
        people = frozenset(self._rooms[timer.channel_id].credited_at)
        self._rooms[timer.channel_id] = Occupancy()
        timer = replace(timer, started_at=None)
        self._save(timer)
        turn = self._next_turn(timer.channel_id)
        return Change(timer, None, people, absent=absent, turn=turn)

    def _advance(self, timer: Timer, phase: Phase, now: int) -> Change:
        room = self._rooms[timer.channel_id]
        absent = at_risk = frozenset()
        if timer.presence_rounds > 0:
            limit = phase.round - timer.presence_rounds
            silent = {u for u, seen_in in room.seen_in.items() if seen_in <= limit}
            if phase.kind is Kind.FOCUS:
                absent = frozenset(u for u in room.warned if room.seen_in.get(u, limit) < limit)
                # Only those the announcement can mention are warned, the longest silent first.
                waiting = sorted(silent - absent, key=lambda u: (room.seen_in[u], u))
                at_risk = frozenset(waiting[:MAX_MENTIONS])
            else:  # a reminder: a first warning here would leave them the break only
                at_risk = room.warned & silent
        room.warned = at_risk
        if phase.kind is Kind.FOCUS:
            room.warned_by = phase.number
        people = frozenset(room.credited_at)
        if people == absent:  # nobody left, or nobody at all
            return self._end(timer, absent)
        self._credit(timer, now)
        timer = replace(timer, announced=phase.number)
        self._save(timer)
        turn = self._next_turn(timer.channel_id)
        return Change(timer, phase, people, at_risk, absent, turn)

    def _enter(self, timer: Timer, user_id: int) -> None:
        room, now = self._rooms[timer.channel_id], self.now()
        room.credited_at.setdefault(user_id, now)
        room.seen_in.setdefault(user_id, timer.phase_at(now).round)

    def _credit(self, timer: Timer, now: int, only: int | None = None) -> None:
        if timer.started_at is None:
            return
        credited_at = self._rooms[timer.channel_id].credited_at
        for user_id, since in credited_at.items():
            if only is not None and user_id != only:
                continue
            seconds = timer.schedule.focused(timer.started_at, since, now)
            if seconds > 0:
                self._store.add_focus(timer.guild_id, user_id, now, seconds)
            credited_at[user_id] = now
