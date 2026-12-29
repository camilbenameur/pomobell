"""The text that members read: the card of a timer, the channel status, durations."""

from collections.abc import Collection

import discord

from pomobell.engine import Change
from pomobell.schedule import MINUTE, Kind, Phase, Schedule
from pomobell.store import Timer

HOUR = 60 * MINUTE
MAX_MENTIONS = 40  # per line: two lines of mentions must fit in 2000 characters
MAX_NAMES = 20
COLOURS = {
    Kind.FOCUS: discord.Colour.from_rgb(214, 69, 65),
    Kind.BREAK: discord.Colour.from_rgb(46, 139, 87),
    Kind.LONG_BREAK: discord.Colour.from_rgb(52, 116, 186),
}


def duration(seconds: int) -> str:
    hours, minutes = seconds // HOUR, seconds % HOUR // MINUTE
    if hours == 0:
        return f"{minutes} min"
    return f"{hours} h {minutes:02} min"


def describe(schedule: Schedule) -> str:
    pattern = f"{duration(schedule.focus)} focus, {duration(schedule.short_break)} break"
    if schedule.short_break == schedule.long_break:
        return f"{pattern}."
    if schedule.rounds == 1:
        return f"{duration(schedule.focus)} focus, {duration(schedule.long_break)} break."
    return f"{pattern}, {duration(schedule.long_break)} long break after {schedule.rounds} rounds."


def headline(schedule: Schedule, phase: Phase) -> str:
    if phase.kind is not Kind.FOCUS:
        return phase.kind.value
    return f"{phase.kind}, round {phase.round % schedule.rounds + 1} of {schedule.rounds}"


def status(schedule: Schedule, phase: Phase) -> str:
    """Channel status. Plain text only: Discord does not render timestamps there."""
    return f"{headline(schedule, phase)} ({duration(phase.ends_at - phase.starts_at)})"


def embed(timer: Timer, phase: Phase | None, people: Collection[int]) -> discord.Embed:
    if phase is None:
        # Only somebody who enters an empty room starts the timer.
        starts_by_itself = timer.auto_start and not people
        how = "Join the room or press Start." if starts_by_itself else "Press Start to begin."
        return discord.Embed(
            title="Timer stopped", description=f"{describe(timer.schedule)}\n{how}"
        )
    following = timer.phase_at(phase.ends_at)
    card = discord.Embed(
        title=headline(timer.schedule, phase),
        # Discord counts down by itself: no edit is needed until the next phase.
        description=f"Ends <t:{phase.ends_at}:R>, at <t:{phase.ends_at}:t>.",
        colour=COLOURS[phase.kind],
    )
    card.add_field(
        name="Next",
        value=f"{following.kind}, {duration(following.ends_at - following.starts_at)}",
    )
    if people:
        card.add_field(name="In the room", value=names(people))
    return card


def names(people: Collection[int]) -> str:
    shown = " ".join(f"<@{user_id}>" for user_id in sorted(people)[:MAX_NAMES])
    hidden = len(people) - MAX_NAMES
    return f"{shown} and {hidden} more" if hidden > 0 else shown


def mentions(change: Change) -> str | None:
    """Text above the card. It is what makes Discord notify people: an embed never does."""
    if change.phase is None:
        return None
    lines = []
    if change.timer.ping and change.phase.number > 0:
        lines.append(ping(change.people - change.absent - change.at_risk))
    if change.at_risk:
        lines.append(f"{ping(change.at_risk)} Still there? Press **I'm here** to keep your seat.")
    return "\n".join(line for line in lines if line) or None


def ping(people: Collection[int]) -> str:
    return " ".join(f"<@{user_id}>" for user_id in sorted(people)[:MAX_MENTIONS])
