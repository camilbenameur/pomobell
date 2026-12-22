import pytest

from pomobell.schedule import Schedule
from pomobell.store import DAY, Store, Timer

FULL = Timer(
    channel_id=1_402_233_445_566_778_899,  # Discord ids take 64 bits
    guild_id=2,
    schedule=Schedule(3, 4, 5, 6),
    auto_start=False,
    chime=False,
    ping=False,
    presence_rounds=7,
    started_at=8,
    announced=9,
    card_id=10,
)


@pytest.mark.parametrize("timer", [FULL, Timer(1, 2)])
def test_a_timer_comes_back_unchanged(database, timer):
    Store(database).save_timer(timer)
    assert Store(database).timers() == [timer]


def test_saving_again_replaces(database):
    store = Store(database)
    store.save_timer(Timer(1, 2))
    store.save_timer(Timer(1, 2, card_id=3))
    assert store.timers() == [Timer(1, 2, card_id=3)]


def test_focus_is_added_up_by_day(database):
    store = Store(database)
    for at, seconds in [(DAY - 1, 5), (DAY, 10), (DAY + 60, 20), (3 * DAY, 40)]:
        store.add_focus(1, 7, at, seconds)
    assert store.focus_of(1, 7) == 75
    assert store.focus_of(1, 7, since=DAY + 500) == 70
    assert store.focus_of(1, 8) == store.focus_of(2, 7) == 0


def test_the_leaderboard_is_sorted_limited_and_per_server(database):
    store = Store(database)
    for user_id, seconds in [(9, 20), (2, 30), (3, 20), (1, 10)]:
        store.add_focus(1, user_id, 0, seconds)
    store.add_focus(2, 4, 0, 99)
    assert store.leaderboard(1, limit=3) == [(2, 30), (3, 20), (9, 20)]


def test_forgetting_is_limited_to_its_target(database):
    store = Store(database)
    for guild_id in (1, 2):
        store.save_timer(Timer(guild_id * 10, guild_id))
        for user_id in (7, 8):
            store.add_focus(guild_id, user_id, 0, 5)
    store.forget_member(1, 7)
    assert store.leaderboard(1) == [(8, 5)]
    store.forget_guild(1)
    assert store.leaderboard(1) == []
    assert store.leaderboard(2) == [(7, 5), (8, 5)]
    assert [timer.guild_id for timer in store.timers()] == [2]
