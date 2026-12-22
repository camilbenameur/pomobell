import pytest

from pomobell.schedule import Kind, Phase, Schedule

SCHEDULES = [
    Schedule(focus=5, short_break=2, long_break=3, rounds=3),
    Schedule(focus=1, short_break=1, long_break=1, rounds=1),
    Schedule(focus=2, short_break=4, long_break=1, rounds=2),  # long break shorter than the others
    Schedule(focus=3, short_break=1, long_break=9, rounds=4),
]


def played(schedule: Schedule, started_at: int, seconds: int) -> list[Phase]:
    """The phase of every second, obtained by playing the timer instead of computing it."""
    phases, number, begin = [], 0, started_at
    while len(phases) < seconds:
        for round_ in range(1, schedule.rounds + 1):
            last = round_ == schedule.rounds
            rest = (
                (Kind.LONG_BREAK, schedule.long_break)
                if last
                else (Kind.BREAK, schedule.short_break)
            )
            for kind, length in ((Kind.FOCUS, schedule.focus), rest):
                phases += [Phase(kind, number, begin, begin + length)] * length
                number, begin = number + 1, begin + length
    return phases[:seconds]


@pytest.mark.parametrize("schedule", SCHEDULES)
def test_phase_at_agrees_with_a_timer_played_second_by_second(schedule):
    expected = played(schedule, 1000, 5 * schedule.cycle)
    assert [schedule.phase_at(1000, 1000 + i) for i in range(len(expected))] == expected


@pytest.mark.parametrize("schedule", SCHEDULES)
def test_focused_counts_the_focus_seconds_of_any_interval(schedule):
    phases = played(schedule, 0, 3 * schedule.cycle)
    for since in range(len(phases)):
        for until in range(since, len(phases)):
            expected = sum(phase.kind is Kind.FOCUS for phase in phases[since:until])
            assert schedule.focused(0, since, until) == expected


def test_default_schedule_is_the_classic_pomodoro():
    kinds = [Schedule().phase_at(0, minute * 60).kind for minute in (0, 25, 30, 115, 129, 130)]
    assert kinds == [
        Kind.FOCUS,
        Kind.BREAK,
        Kind.FOCUS,
        Kind.LONG_BREAK,
        Kind.LONG_BREAK,
        Kind.FOCUS,
    ]


def test_a_clock_set_back_before_the_start_stays_in_the_first_phase():
    assert Schedule().phase_at(1000, 990) == Schedule().phase_at(1000, 1000)
    assert Schedule().focused(1000, 1000, 990) == 0


@pytest.mark.parametrize("field", ["focus", "short_break", "long_break", "rounds"])
def test_zero_is_refused(field):
    with pytest.raises(ValueError):
        Schedule(**{field: 0})
