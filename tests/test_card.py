import pytest

from pomobell import card
from pomobell.engine import Change
from pomobell.schedule import Schedule
from pomobell.store import Timer

RUNNING = Timer(1, 2, Schedule(), started_at=0)
CROWD = frozenset(range(10**18, 10**18 + 99))  # a full voice channel, with ids of real length


@pytest.mark.parametrize(
    ("seconds", "text"),
    [(0, "0 min"), (1500, "25 min"), (3600, "1 h 00 min"), (11999, "3 h 19 min")],
)
def test_duration(seconds, text):
    assert card.duration(seconds) == text


@pytest.mark.parametrize(
    ("minutes", "text"),
    [
        ((25, 5, 15, 4), "25 min focus, 5 min break, 15 min long break after 4 rounds."),
        ((50, 10, 10, 4), "50 min focus, 10 min break."),
        ((50, 5, 10, 1), "50 min focus, 10 min break."),
    ],
)
def test_describe(minutes, text):
    *durations, rounds = minutes
    assert card.describe(Schedule(*(m * 60 for m in durations), rounds)) == text


@pytest.mark.parametrize(
    ("minute", "title", "following"),
    [
        (0, "Focus, round 1 of 4", "Break, 5 min"),
        (100, "Focus, round 4 of 4", "Long break, 15 min"),
        (120, "Long break", "Focus, 25 min"),
        (130, "Focus, round 1 of 4", "Break, 5 min"),
    ],
)
def test_the_card_tells_the_phase_and_the_next_one(minute, title, following):
    shown = card.embed(RUNNING, RUNNING.phase_at(minute * 60), {7})
    assert (shown.title, shown.fields[0].value) == (title, following)


@pytest.mark.parametrize(
    ("auto_start", "people", "how"),
    [
        (True, set(), "Join the room or press Start."),
        (True, {7}, "Press Start to begin."),
        (False, set(), "Press Start to begin."),
    ],
)
def test_the_stopped_card_tells_how_to_start(auto_start, people, how):
    stopped = Timer(1, 2, Schedule(), auto_start=auto_start)
    assert card.embed(stopped, None, people).description.endswith(f"\n{how}")


def test_a_full_room_fits_in_discord_limits():
    phase = RUNNING.phase_at(1500)
    half = frozenset(sorted(CROWD)[:50])
    text = card.mentions(Change(RUNNING, phase, CROWD, at_risk=half))
    assert len(text) <= 2000
    assert all(len(field.value) <= 1024 for field in card.embed(RUNNING, phase, CROWD).fields)


def test_everybody_shown_as_hidden_is_counted():
    assert card.names(CROWD).endswith(" and 79 more")


def test_members_who_are_removed_are_not_pinged():
    change = Change(RUNNING, RUNNING.phase_at(1500), frozenset({1, 2}), absent=frozenset({1}))
    assert card.mentions(change) == "<@2>"
