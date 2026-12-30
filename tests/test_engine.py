from dataclasses import replace

import pytest

from conftest import ROOM, SCHEDULE, SERVER
from pomobell import card
from pomobell.engine import Engine
from pomobell.schedule import Kind
from pomobell.store import DAY, Store, Timer

ANA, BEN, CAT = 101, 102, 103


def focus_of(engine, user_id):
    return engine.focus_of(SERVER, user_id)


def test_each_phase_is_announced_once(engine, clock, make_timer):
    make_timer()
    assert engine.start(ROOM, {ANA}).phase.kind is Kind.FOCUS
    announced = []
    for _ in range(SCHEDULE.cycle):
        clock.now += 1
        announced += [(clock.now, change.phase.kind) for change in engine.tick()]
    assert [(at - 1_000_000, kind) for at, kind in announced] == [
        (100, Kind.BREAK),
        (120, Kind.FOCUS),
        (220, Kind.LONG_BREAK),
        (270, Kind.FOCUS),
    ]


def test_phases_missed_while_asleep_give_one_announcement(engine, clock, make_timer):
    make_timer()
    engine.start(ROOM, {ANA})
    clock.now += 225
    assert [change.phase.kind for change in engine.tick()] == [Kind.LONG_BREAK]


def test_starting_twice_does_nothing(engine, clock, make_timer):
    make_timer()
    engine.start(ROOM, {ANA})
    clock.now += 10
    assert engine.start(ROOM, {ANA, BEN}) is None


def test_a_room_left_empty_stops_at_the_next_phase(engine, clock, make_timer):
    make_timer()
    engine.start(ROOM, {ANA})
    engine.leave(ROOM, ANA)
    clock.now += 99
    assert engine.tick() == []
    clock.now += 1
    (change,) = engine.tick()
    assert change.phase is None
    assert not engine.timer(ROOM).running


def test_coming_back_before_the_next_phase_keeps_the_timer(engine, clock, make_timer):
    make_timer()
    engine.start(ROOM, {ANA})
    engine.leave(ROOM, ANA)
    clock.now += 50
    engine.join(ROOM, ANA, {ANA})
    clock.now += 50
    assert engine.tick()[0].phase.kind is Kind.BREAK
    assert focus_of(engine, ANA) == 50


# Automatic start


def test_the_first_person_in_the_room_starts_the_timer(engine, make_timer):
    make_timer()
    assert engine.join(ROOM, ANA, {ANA}).phase.kind is Kind.FOCUS


def test_joining_people_who_stopped_the_timer_does_not_start_it(engine, make_timer):
    make_timer()
    assert engine.join(ROOM, BEN, {ANA, BEN}) is None
    assert not engine.timer(ROOM).running


def test_automatic_start_can_be_off(engine, make_timer):
    make_timer(auto_start=False)
    assert engine.join(ROOM, ANA, {ANA}) is None


# Focus time


def test_only_focus_phases_count_and_only_while_in_the_room(engine, clock, make_timer):
    make_timer()
    engine.start(ROOM, {ANA})
    clock.now += 60
    engine.join(ROOM, BEN, {ANA, BEN})
    clock.now += 50  # 40 s of focus, then 10 s of break
    engine.leave(ROOM, BEN)
    clock.now += 100
    engine.stop(ROOM)
    assert focus_of(engine, ANA) == 190
    assert focus_of(engine, BEN) == 40


def test_time_is_not_counted_twice(engine, clock, make_timer):
    make_timer()
    engine.start(ROOM, {ANA})
    for _ in range(100):
        clock.now += 1
        engine.tick()
        engine.checkpoint()
    assert focus_of(engine, ANA) == 100


def test_the_phase_in_progress_shows_in_the_statistics(engine, clock, make_timer):
    make_timer()
    engine.start(ROOM, {ANA, BEN})
    clock.now += 30
    engine.leave(ROOM, BEN)
    clock.now += 12
    assert engine.leaderboard(SERVER) == [(ANA, 42), (BEN, 30)]


def test_forgetting_a_member_also_forgets_the_phase_in_progress(engine, clock, make_timer):
    make_timer()
    engine.start(ROOM, {ANA, BEN})
    clock.now += 30
    engine.forget_member(SERVER, ANA)
    assert focus_of(engine, ANA) == 0
    assert focus_of(engine, BEN) == 30


# Restart


def test_a_restart_in_the_same_phase_is_silent(engine, clock, database, make_timer):
    make_timer()
    engine.start(ROOM, {ANA})
    clock.now += 40
    engine.checkpoint()
    clock.now += 20
    restarted = Engine(Store(database), clock)
    restarted.sync(ROOM, {ANA})
    assert restarted.tick() == []
    clock.now += 40
    assert restarted.tick()[0].phase.kind is Kind.BREAK
    assert focus_of(restarted, ANA) == 80  # the 20 s without the bot are not counted


def test_a_restart_in_a_later_phase_announces_it(engine, clock, database, make_timer):
    make_timer()
    engine.start(ROOM, {ANA})
    clock.now += 130
    restarted = Engine(Store(database), clock)
    restarted.sync(ROOM, {ANA})
    (change,) = restarted.tick()
    assert (change.phase.number, change.people) == (2, {ANA})


def test_sync_replaces_the_people_known_before_a_disconnection(engine, clock, make_timer):
    make_timer()
    engine.start(ROOM, {ANA, BEN})
    clock.now += 40
    engine.sync(ROOM, {BEN, CAT})
    clock.now += 60
    assert engine.tick()[0].people == {BEN, CAT}
    assert [focus_of(engine, user) for user in (ANA, BEN, CAT)] == [40, 100, 60]


# Presence


def next_change(engine, clock):
    """What the next phase announces."""
    clock.now = engine.phase(ROOM).ends_at
    (change,) = engine.tick()
    return change


def rounds_until_removed(engine, clock, user_id, limit=10):
    for round_ in range(1, limit):
        clock.now = engine.phase(ROOM).ends_at
        engine.tick()
        clock.now = engine.phase(ROOM).ends_at
        (change,) = engine.tick()
        if user_id in change.absent:
            return round_
    return None


@pytest.mark.parametrize("presence_rounds", [1, 2, 3])
def test_a_silent_member_leaves_after_that_many_full_rounds(
    engine, clock, make_timer, presence_rounds
):
    make_timer(presence_rounds=presence_rounds)
    engine.start(ROOM, {ANA})
    # The round in which a member arrives does not count.
    assert rounds_until_removed(engine, clock, ANA) == presence_rounds + 1


def test_nobody_leaves_without_a_warning_first(engine, clock, make_timer):
    make_timer(presence_rounds=1)
    engine.start(ROOM, {ANA, BEN})
    warned = set()
    for _ in range(6):
        clock.now = engine.phase(ROOM).ends_at
        (change,) = engine.tick()
        assert change.absent <= warned
        warned = change.at_risk
        engine.here(ROOM, BEN)
        if change.absent:
            assert change.absent == {ANA}
            return
    pytest.fail("nobody was removed")


def test_a_crowd_is_warned_in_turns_one_round_before_leaving(engine, clock, make_timer):
    make_timer(presence_rounds=1)
    crowd = set(range(1000, 1060))  # more than one announcement can mention
    change = engine.start(ROOM, crowd)
    told_at, removed = {}, set()
    for _ in range(12):  # twice what it takes
        if change.phase is None:
            break
        clock.now = change.phase.ends_at
        (change,) = engine.tick()
        for user_id in change.absent:
            assert clock.now - told_at[user_id] >= SCHEDULE.focus + SCHEDULE.short_break
            engine.leave(ROOM, user_id)
        removed |= change.absent
        for line in (card.mentions(change) or "").splitlines():
            if "Still there?" in line:
                for user_id in crowd:
                    if f"<@{user_id}>" in line:
                        told_at.setdefault(user_id, clock.now)
    assert removed == crowd


def test_people_who_answer_do_not_hide_a_silent_member(engine, clock, make_timer):
    make_timer(presence_rounds=1)
    present, silent = set(range(1000, 1040)), {2000}
    change = engine.start(ROOM, present | silent)
    for _ in range(8):
        clock.now = change.phase.ends_at
        (change,) = engine.tick()
        if change.absent:
            assert change.absent == silent
            return
        if change.phase.kind is not Kind.FOCUS:
            for user_id in present:
                engine.here(ROOM, user_id)
    pytest.fail("the silent member was never removed")


def test_a_sign_of_life_in_every_round_is_enough(engine, clock, make_timer):
    make_timer(presence_rounds=1)
    engine.start(ROOM, {ANA})
    for _ in range(12):
        clock.now = engine.phase(ROOM).ends_at
        (change,) = engine.tick()
        assert change.absent == set()
        if change.phase.kind is not Kind.FOCUS:
            assert engine.here(ROOM, ANA)


def test_turning_the_rule_on_counts_from_that_moment(engine, clock, make_timer):
    make_timer()
    engine.start(ROOM, {ANA})
    clock.now += 5 * SCHEDULE.cycle
    engine.tick()
    assert engine.edit(ROOM, presence_rounds=1) is None
    assert rounds_until_removed(engine, clock, ANA) == 2


def test_a_room_where_everybody_is_absent_stops(engine, clock, make_timer):
    make_timer(presence_rounds=1)
    engine.start(ROOM, {ANA})
    assert rounds_until_removed(engine, clock, ANA) == 2
    assert not engine.timer(ROOM).running


def test_a_sign_of_life_from_outside_the_room_is_refused(engine, make_timer):
    make_timer(presence_rounds=1)
    assert not engine.here(ROOM, ANA)
    engine.start(ROOM, {ANA})
    assert engine.here(ROOM, ANA)
    assert not engine.here(ROOM, BEN)


def test_a_late_failure_does_not_undo_the_next_warning(engine, clock, make_timer):
    make_timer(presence_rounds=1)
    engine.start(ROOM, {ANA, BEN})
    next_change(engine, clock)
    first = next_change(engine, clock)
    engine.here(ROOM, ANA)
    engine.here(ROOM, BEN)
    next_change(engine, clock)
    assert next_change(engine, clock).at_risk == {ANA, BEN}  # a new warning
    engine.not_warned(first)
    engine.here(ROOM, BEN)
    next_change(engine, clock)
    assert next_change(engine, clock).absent == {ANA}


def test_a_refused_warning_is_given_again_at_the_next_focus_phase(engine, clock, make_timer):
    make_timer(presence_rounds=1)
    engine.start(ROOM, {ANA, BEN})
    next_change(engine, clock)
    engine.not_warned(next_change(engine, clock))  # the first warning
    # A first warning during a break would leave them the break only.
    assert next_change(engine, clock).at_risk == set()
    change = next_change(engine, clock)
    assert (change.absent, change.at_risk) == (set(), {ANA, BEN})


def test_a_refused_reminder_keeps_the_warning(engine, clock, make_timer):
    make_timer(presence_rounds=1)
    engine.start(ROOM, {ANA, BEN})
    next_change(engine, clock)
    next_change(engine, clock)  # both are warned
    engine.not_warned(next_change(engine, clock))  # the reminder
    engine.here(ROOM, BEN)
    assert next_change(engine, clock).absent == {ANA}


def test_a_warning_refused_after_the_break_began_is_taken_back(engine, clock, make_timer):
    make_timer(presence_rounds=1)
    engine.start(ROOM, {ANA, BEN})
    next_change(engine, clock)
    warning = next_change(engine, clock)
    next_change(engine, clock)
    engine.not_warned(warning)
    change = next_change(engine, clock)
    assert (change.absent, change.at_risk) == (set(), {ANA, BEN})


def test_nobody_is_removed_during_a_break(engine, clock, make_timer):
    make_timer(presence_rounds=1)
    engine.start(ROOM, {ANA})
    next_change(engine, clock)
    next_change(engine, clock)  # warned
    # The bot sleeps through a long break and a focus phase, and wakes in a break.
    clock.now += SCHEDULE.long_break + 2 * SCHEDULE.focus
    (change,) = engine.tick()
    assert (change.phase.kind, change.absent) == (Kind.BREAK, set())
    assert next_change(engine, clock).absent == {ANA}


# Settings


def test_new_durations_restart_the_timer_and_keep_the_time_earned(engine, clock, make_timer):
    make_timer()
    engine.start(ROOM, {ANA})
    clock.now += 70
    change = engine.edit(ROOM, schedule=replace(SCHEDULE, focus=30))
    assert (change.phase.number, change.phase.ends_at) == (0, clock.now + 30)
    clock.now += 30
    assert engine.tick()[0].phase.kind is Kind.BREAK
    assert focus_of(engine, ANA) == 100


def test_other_settings_leave_the_phase_alone(engine, clock, make_timer):
    make_timer()
    started = engine.start(ROOM, {ANA}).phase
    clock.now += 70
    assert engine.edit(ROOM, chime=False) is None
    assert engine.phase(ROOM) == started
    assert engine.timer(ROOM).chime is False


def test_deleting_a_running_timer_keeps_the_time_earned(engine, clock, database, make_timer):
    make_timer()
    engine.start(ROOM, {ANA})
    clock.now += 70
    engine.delete(ROOM)
    assert engine.timer(ROOM) is None
    assert focus_of(engine, ANA) == 70
    assert Store(database).timers() == []


def test_a_channel_has_one_timer(engine, make_timer):
    make_timer()
    with pytest.raises(ValueError):
        engine.create(Timer(ROOM, SERVER))


def test_a_change_is_outdated_once_the_timer_moves_on(engine, clock, make_timer):
    make_timer()
    first = engine.start(ROOM, {ANA})
    assert engine.is_current(first)
    engine.set_card(ROOM, 5)
    assert engine.is_current(first)
    clock.now += 100
    (second,) = engine.tick()
    assert (engine.is_current(first), engine.is_current(second)) == (False, True)
    engine.delete(ROOM)
    assert not engine.is_current(second)


def test_only_the_last_of_quick_stops_and_starts_is_current(engine, make_timer):
    make_timer()
    changes = []
    for _ in range(3):  # all within the same second
        changes += [engine.start(ROOM, {ANA}), engine.stop(ROOM)]
    assert [engine.is_current(change) for change in changes] == [False] * 5 + [True]


def test_the_last_stop_of_a_deleted_timer_counts_for_the_status_only(engine, make_timer):
    changes = []
    for _ in range(2):
        make_timer()
        changes += [engine.start(ROOM, {ANA}), engine.stop(ROOM)]
        engine.delete(ROOM)
    make_timer()
    assert not any(engine.is_current(change) for change in changes)  # no card comes back
    assert [engine.is_last_change(change) for change in changes] == [False] * 3 + [True]


# Freezes, restarts and repeated events


def test_nobody_leaves_without_a_warning_even_after_a_freeze(engine, clock, make_timer):
    make_timer(presence_rounds=1)
    engine.start(ROOM, {ANA})
    clock.now += SCHEDULE.cycle  # the focus phase of the third round, all others missed
    (change,) = engine.tick()
    assert (change.absent, change.at_risk) == (set(), {ANA})
    clock.now = change.phase.ends_at
    (change,) = engine.tick()
    assert ANA in change.absent | change.at_risk


def answer(engine, user_id):
    engine.here(ROOM, user_id)


def leave_and_come_back(engine, user_id):
    engine.leave(ROOM, user_id)
    engine.join(ROOM, user_id, {ANA, BEN})


@pytest.mark.parametrize("sign_of_life", [answer, leave_and_come_back])
def test_a_sign_of_life_cancels_the_warning_even_before_a_freeze(
    engine, clock, make_timer, sign_of_life
):
    make_timer(presence_rounds=1)
    engine.start(ROOM, {ANA, BEN})
    clock.now += SCHEDULE.focus + SCHEDULE.short_break
    assert engine.tick()[0].at_risk == {ANA, BEN}
    sign_of_life(engine, ANA)
    clock.now += SCHEDULE.cycle  # two rounds later, the announcements between them missed
    (change,) = engine.tick()
    assert (change.absent, change.at_risk) == ({BEN}, {ANA})


def test_a_room_whose_content_is_unknown_is_not_taken_for_empty(
    engine, clock, database, make_timer
):
    make_timer()
    engine.start(ROOM, {ANA})
    restarted = Engine(Store(database), clock)
    clock.now += 100
    assert restarted.tick() == []
    assert restarted.timer(ROOM).running
    restarted.sync(ROOM, {ANA})
    assert restarted.tick()[0].phase.kind is Kind.BREAK


def test_a_new_start_forgets_the_phases_of_the_previous_one(engine, clock, make_timer):
    make_timer()
    engine.start(ROOM, {ANA})
    clock.now += 225
    engine.tick()
    assert engine.stop(ROOM).people == {ANA}
    engine.start(ROOM, {ANA})
    clock.now += 100
    assert engine.tick()[0].phase.number == 1


def test_coming_back_is_a_sign_of_life(engine, clock, make_timer):
    make_timer(presence_rounds=1)
    engine.start(ROOM, {ANA, BEN})
    engine.leave(ROOM, ANA)
    for _ in range(3):
        clock.now = engine.phase(ROOM).ends_at
        engine.tick()
        engine.here(ROOM, BEN)
    engine.join(ROOM, ANA, {ANA, BEN})
    clock.now = engine.phase(ROOM).ends_at
    (change,) = engine.tick()
    assert ANA not in change.absent


def test_a_member_announced_twice_keeps_the_time_and_the_round_of_arrival(
    engine, clock, make_timer
):
    make_timer(presence_rounds=1)
    engine.start(ROOM, {ANA})
    clock.now += 30
    engine.join(ROOM, ANA, {ANA})
    clock.now += 70
    engine.tick()
    assert focus_of(engine, ANA) == 100
    clock.now += 20
    engine.tick()
    engine.join(ROOM, ANA, {ANA})
    clock.now += 100
    assert engine.tick()[0].at_risk == {ANA}


def test_focus_is_booked_on_the_day_of_its_phase(engine, clock, make_timer):
    make_timer()
    clock.now = 20 * DAY - 105
    engine.start(ROOM, {ANA})
    clock.now += 100
    engine.tick()
    clock.now += 60  # past midnight: 40 s of the second focus phase
    engine.tick()
    assert engine.focus_of(SERVER, ANA, days=1) == 40
    assert engine.focus_of(SERVER, ANA, days=2) == 140


def test_a_week_is_seven_days_today_included(engine, clock):
    today = clock.now // DAY
    for age in range(10):
        engine._store.add_focus(SERVER, ANA, (today - age) * DAY, 1)
    assert engine.focus_of(SERVER, ANA, days=7) == 7
    assert engine.leaderboard(SERVER, days=7) == [(ANA, 7)]
    assert engine.focus_of(SERVER, ANA) == 10
