"""The arithmetic of a Pomodoro timer.

A running timer is stored as one number, the second it started. Its phase at any moment is
computed from that number, so nothing drifts and a restarted bot lands in the right phase.
"""

from dataclasses import dataclass
from enum import StrEnum

MINUTE = 60


class Kind(StrEnum):
    FOCUS = "Focus"
    BREAK = "Break"
    LONG_BREAK = "Long break"


@dataclass(frozen=True, slots=True)
class Phase:
    kind: Kind
    number: int  # 0 for the first phase after the start, then 1, 2, 3...
    starts_at: int
    ends_at: int

    @property
    def round(self) -> int:
        """Rounds completed since the start. A round is a focus phase and the break after it."""
        return self.number // 2


@dataclass(frozen=True, slots=True)
class Schedule:
    """Durations in seconds. Every `rounds` focus phases, the break is the long one."""

    focus: int = 25 * MINUTE
    short_break: int = 5 * MINUTE
    long_break: int = 15 * MINUTE
    rounds: int = 4

    def __post_init__(self) -> None:
        if min(self.focus, self.short_break, self.long_break, self.rounds) < 1:
            raise ValueError("durations and rounds must be positive")

    @property
    def cycle(self) -> int:
        return self.rounds * self.focus + (self.rounds - 1) * self.short_break + self.long_break

    def phase_at(self, started_at: int, now: int) -> Phase:
        now = max(now, started_at)  # the system clock may be set back
        cycles, position = divmod(now - started_at, self.cycle)
        # The long break only comes last, so short rounds are enough to find the position.
        rounds = min(position // (self.focus + self.short_break), self.rounds - 1)
        number = 2 * (cycles * self.rounds + rounds)
        focus_start = started_at + cycles * self.cycle + rounds * (self.focus + self.short_break)
        focus_end = focus_start + self.focus
        if now < focus_end:
            return Phase(Kind.FOCUS, number, focus_start, focus_end)
        if rounds == self.rounds - 1:
            return Phase(Kind.LONG_BREAK, number + 1, focus_end, focus_end + self.long_break)
        return Phase(Kind.BREAK, number + 1, focus_end, focus_end + self.short_break)

    def focused(self, started_at: int, since: int, until: int) -> int:
        """Seconds of focus between two moments."""
        return self._focus_until(started_at, until) - self._focus_until(started_at, since)

    def _focus_until(self, started_at: int, now: int) -> int:
        phase = self.phase_at(started_at, now)
        in_progress = max(0, now - phase.starts_at) if phase.kind is Kind.FOCUS else self.focus
        return phase.round * self.focus + in_progress
