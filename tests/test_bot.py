"""The real discord.py client, against a local stand-in for Discord."""

import asyncio
from contextlib import asynccontextmanager
from functools import wraps

import pytest
import yarl
from discord import Permissions
from discord.gateway import DiscordWebSocket
from discord.http import Route

from conftest import Clock
from fake_discord import (
    BOT,
    BOT_RIGHTS,
    OTHER_ROOM,
    ROOM,
    SERVER,
    FakeDiscord,
    eventually,
)
from pomobell import bot as bot_module
from pomobell.bot import Pomobell
from pomobell.engine import Engine
from pomobell.store import Store, Timer

ANA, BEN, MANAGER = 101, 102, 103
MINUTE = 60


def asynchronous(test):
    @wraps(test)
    def run(**fixtures):
        asyncio.run(test(**fixtures))

    return run


@pytest.fixture
def discord_at(monkeypatch):
    def patch(address: str) -> None:
        monkeypatch.setattr(Route, "BASE", f"http://{address}/api")
        monkeypatch.setattr(
            DiscordWebSocket, "DEFAULT_GATEWAY", yarl.URL(f"ws://{address}/gateway")
        )

    monkeypatch.setattr(bot_module, "TICK_SECONDS", 0.01)
    return patch


@pytest.fixture
def online(discord_at, database, clock):
    """Run the bot against a fake Discord. Called again, it restarts on the same database."""

    @asynccontextmanager
    async def connect(discord: FakeDiscord):
        async with discord:
            discord_at(discord.address)
            bot = Pomobell(Engine(Store(database), clock))
            bot._connection.guild_ready_timeout = 0.05  # 2 s by default, at every start
            async with bot:
                running = asyncio.create_task(bot.start("token"))
                await eventually(lambda: bot.is_ready() and bot._ticking)
                yield bot
            await running

    return connect


async def create_timer(discord: FakeDiscord, **options) -> None:
    """A silent timer, since voice connections are out of reach here."""
    count = len(discord.cards())
    options = {"chime": False, "room": ROOM} | options
    await discord.command(MANAGER, "timer create", **options)
    await eventually(lambda: len(discord.cards()) > count)


def library(**settings) -> FakeDiscord:
    return FakeDiscord(managers={MANAGER}, **settings)


def buttons(message: dict) -> list[str]:
    return [button["label"] for row in message["components"] for button in row["components"]]


@asynchronous
async def test_a_study_session_from_the_first_member_to_the_last(online, clock: Clock):
    discord = library()
    async with online(discord) as bot:
        await create_timer(discord)
        assert discord.cards()[-1]["embeds"][0]["title"] == "Timer stopped"
        assert buttons(discord.cards()[-1]) == ["Start"]

        await discord.move(ANA, ROOM)
        await eventually(lambda: len(discord.cards()) == 2)
        card = discord.cards()[-1]
        assert card["embeds"][0]["title"] == "Focus, round 1 of 4"
        assert f"<t:{clock.now + 25 * MINUTE}:R>" in card["embeds"][0]["description"]
        assert buttons(card) == ["Stop"]
        assert not card.get("content")  # no notification for what the member just did

        await discord.move(BEN, ROOM)
        await eventually(lambda: BEN in bot.engine._rooms[ROOM].credited_at)
        clock.now += 25 * MINUTE
        await eventually(lambda: len(discord.cards()) == 3)
        card = discord.cards()[-1]
        assert card["embeds"][0]["title"] == "Break"
        assert card["content"] == f"<@{ANA}> <@{BEN}>"
        assert card["allowed_mentions"]["parse"] == ["users"]

        await discord.move(ANA, None)
        await discord.move(BEN, None)
        await eventually(lambda: not bot.engine._rooms[ROOM].credited_at)
        clock.now += 5 * MINUTE
        await eventually(lambda: len(discord.cards()) == 4)
        assert discord.cards()[-1]["embeds"][0]["title"] == "Timer stopped"

        # One card at a time: each new one replaced the previous one.
        await eventually(lambda: len(discord.sent("DELETE", f"/channels/{ROOM}/messages/")) == 3)

        await discord.command(ANA, "focus stats")
        await eventually(lambda: len(discord.answers()) == 2)
        assert "25 min in the last 7 days, 25 min in total" in discord.answers()[-1]


@asynchronous
async def test_the_buttons_of_an_old_card_work_after_a_restart(online, clock: Clock):
    async with online(library()) as bot:
        discord = library(voice={ANA: ROOM})
        bot.engine.create(Timer(ROOM, SERVER, chime=False))
        bot.engine.start(ROOM, {ANA})
        bot.engine.set_card(ROOM, 555)
    async with online(discord) as bot:
        assert discord.cards() == []  # same phase: nothing to announce
        await discord.click(ANA, "stop")
        await eventually(lambda: discord.cards())
        assert not bot.engine.timer(ROOM).running
        await eventually(lambda: discord.sent("DELETE", f"/channels/{ROOM}/messages/555"))


@asynchronous
async def test_a_silent_member_is_warned_then_removed(online, clock: Clock):
    discord = library(voice={ANA: ROOM, BEN: ROOM})
    async with online(discord) as bot:
        await create_timer(discord, presence_rounds=1, ping=False)
        await discord.click(ANA, "start")
        await eventually(lambda: len(discord.cards()) == 2)
        assert buttons(discord.cards()[-1]) == ["I'm here", "Stop"]

        for minutes, count in [(25, 3), (5, 4), (25, 5)]:
            clock.now += minutes * MINUTE
            await eventually(lambda count=count: len(discord.cards()) == count)
        assert discord.cards()[-1]["content"].startswith(f"<@{ANA}> <@{BEN}> Still there?")
        await discord.click(BEN, "here")
        await eventually(lambda: discord.answers()[-1:] == ["Noted, you keep your seat."])

        clock.now += 5 * MINUTE
        await eventually(lambda: discord.sent("PATCH", f"/guilds/{SERVER}/members/"))
        (removal,) = discord.sent("PATCH", f"/guilds/{SERVER}/members/")
        assert removal.path.endswith(f"/{ANA}")
        assert removal.body == {"channel_id": None}
        assert bot.engine.timer(ROOM).running


@asynchronous
async def test_nobody_is_removed_when_the_warning_was_not_posted(online, clock: Clock):
    discord = library(voice={ANA: ROOM, BEN: ROOM})
    async with online(discord) as bot:
        await create_timer(discord, presence_rounds=1)
        await discord.click(ANA, "start")
        await eventually(lambda: len(discord.cards()) == 2)
        discord.refuse = ("POST", f"/channels/{ROOM}/messages")
        for minutes, count in [(25, 3), (5, 4), (25, 5)]:
            clock.now += minutes * MINUTE
            await eventually(lambda count=count: len(discord.cards()) == count)
            await eventually(lambda: not bot._cards[ROOM].locked())  # the refusal has come back
        discord.refuse = None
        clock.now += 5 * MINUTE
        await eventually(lambda: len(discord.cards()) == 6)
        assert "Still there?" in discord.cards()[-1]["content"]
        assert discord.sent("PATCH", f"/guilds/{SERVER}/members/") == []


async def next_card(bot, discord: FakeDiscord, clock, minutes: int, *, refused=False) -> str:
    """Move to the next phase and return the text above its card."""
    count = len(discord.cards())
    discord.refuse = ("POST", f"/channels/{ROOM}/messages") if refused else None
    clock.now += minutes * MINUTE
    await eventually(lambda: len(discord.cards()) > count)
    await eventually(lambda: not bot._cards[ROOM].locked())  # the answer has come back
    return discord.cards()[-1]["content"]


@asynchronous
async def test_a_refused_warning_gives_a_whole_round_from_the_next_one(online, clock: Clock):
    discord = library(voice={ANA: ROOM, BEN: ROOM})
    async with online(discord) as bot:
        await create_timer(discord, presence_rounds=1)
        await discord.click(ANA, "start")
        await eventually(lambda: len(discord.cards()) == 2)
        await next_card(bot, discord, clock, 25)
        await next_card(bot, discord, clock, 5, refused=True)  # the first warning
        assert "Still there?" not in await next_card(bot, discord, clock, 25)
        assert "Still there?" in await next_card(bot, discord, clock, 5)
        assert discord.sent("PATCH", f"/guilds/{SERVER}/members/") == []


@asynchronous
async def test_a_refused_reminder_keeps_the_warning(online, clock: Clock):
    discord = library(voice={ANA: ROOM, BEN: ROOM})
    async with online(discord) as bot:
        await create_timer(discord, presence_rounds=1)
        await discord.click(ANA, "start")
        await eventually(lambda: len(discord.cards()) == 2)
        await next_card(bot, discord, clock, 25)
        assert "Still there?" in await next_card(bot, discord, clock, 5)
        await next_card(bot, discord, clock, 25, refused=True)  # the reminder
        discord.refuse = None
        clock.now += 5 * MINUTE
        await eventually(lambda: len(discord.sent("PATCH", f"/guilds/{SERVER}/members/")) == 2)


@asynchronous
async def test_a_warning_dropped_behind_a_slow_card_removes_nobody(online, clock: Clock):
    discord = library(voice={ANA: ROOM, BEN: ROOM})
    async with online(discord) as bot:
        await create_timer(discord, presence_rounds=1)
        await discord.click(ANA, "start")
        await eventually(lambda: len(discord.cards()) == 2)
        discord.hold = asyncio.Event()
        clock.now += 25 * MINUTE  # the card of this break is slow to be answered
        await eventually(lambda: len(discord.cards()) == 3)
        for minutes, number in [(5, 2), (25, 3)]:  # the warning waits, then it is too late
            clock.now += minutes * MINUTE
            await eventually(lambda number=number: bot.engine.timer(ROOM).announced == number)
        discord.hold.set()
        await eventually(lambda: len(discord.cards()) == 4)
        await eventually(lambda: not bot._cards[ROOM].locked())
        text = await next_card(bot, discord, clock, 5)
        assert bot.engine.timer(ROOM).running  # a removal of everybody would have stopped it
        assert "Still there?" in text
        assert discord.sent("PATCH", f"/guilds/{SERVER}/members/") == []


@asynchronous
async def test_a_warning_for_a_room_out_of_the_cache_removes_nobody(
    online, clock: Clock, monkeypatch
):
    discord = library(voice={ANA: ROOM, BEN: ROOM})
    async with online(discord) as bot:
        await create_timer(discord, presence_rounds=1)
        await discord.click(ANA, "start")
        await eventually(lambda: len(discord.cards()) == 2)
        await next_card(bot, discord, clock, 25)
        with monkeypatch.context() as patch:
            patch.setattr(bot, "get_channel", lambda _: None)
            clock.now += 5 * MINUTE  # the warning
            await eventually(lambda: bot.engine.timer(ROOM).announced == 2)
        await next_card(bot, discord, clock, 25)
        text = await next_card(bot, discord, clock, 5)
        assert bot.engine.timer(ROOM).running
        assert "Still there?" in text
        assert discord.sent("PATCH", f"/guilds/{SERVER}/members/") == []


# Rights


@asynchronous
async def test_a_member_without_the_permission_cannot_set_up_a_timer(online):
    discord = library(voice={ANA: ROOM})
    async with online(discord) as bot:
        for command in ("create", "edit", "delete"):
            await discord.command(ANA, f"timer {command}", room=ROOM)
        await eventually(lambda: len(discord.answers()) == 3)
        assert all("You need the Manage Channels permission" in text for text in discord.answers())
        assert bot.engine.timers() == []


@asynchronous
async def test_managing_one_channel_gives_no_right_on_another(online):
    allow = Permissions(manage_channels=True)
    own = {"id": str(ANA), "type": 1, "allow": str(allow.value), "deny": "0"}
    discord = library(overwrites={ROOM: [own]})
    async with online(discord) as bot:
        await discord.command(ANA, "timer create", typed_in=ROOM, room=OTHER_ROOM)
        await eventually(lambda: discord.answers())
        assert "You need the Manage Channels permission" in discord.answers()[-1]
        assert bot.engine.timers() == []
        await discord.command(ANA, "timer create", chime=False, room=ROOM)
        await eventually(lambda: bot.engine.timer(ROOM))


@asynchronous
async def test_the_timer_belongs_to_the_people_in_the_room(online):
    discord = library(voice={ANA: ROOM, BEN: OTHER_ROOM})
    async with online(discord) as bot:
        await create_timer(discord)
        await discord.click(BEN, "start")
        await eventually(lambda: len(discord.answers()) == 2)
        assert discord.answers()[-1] == f"Join <#{ROOM}> first."
        await discord.click(ANA, "start")
        await eventually(lambda: bot.engine.timer(ROOM).running)
        await discord.click(BEN, "stop")
        await eventually(lambda: len(discord.answers()) == 3)
        assert bot.engine.timer(ROOM).running


@asynchronous
async def test_a_manager_runs_a_timer_from_outside_the_room(online):
    discord = library(voice={ANA: ROOM, MANAGER: OTHER_ROOM})
    async with online(discord) as bot:
        await create_timer(discord)
        await discord.command(BEN, "pomodoro start", room=ROOM)
        await eventually(lambda: len(discord.answers()) == 2)
        assert discord.answers()[-1] == f"Join <#{ROOM}> first."
        await discord.command(MANAGER, "pomodoro start", room=ROOM)
        await eventually(lambda: len(discord.answers()) == 3)
        assert discord.answers()[-1] == f"Timer started in <#{ROOM}>."
        assert bot.engine.timer(ROOM).running
        await discord.command(MANAGER, "pomodoro stop", room=ROOM)
        await eventually(lambda: len(discord.answers()) == 4)
        assert discord.answers()[-1] == f"Timer stopped in <#{ROOM}>."
        assert not bot.engine.timer(ROOM).running


@asynchronous
async def test_a_silent_timer_needs_connect_for_its_card(online):
    deny = str(Permissions(connect=True).value)
    the_bot = {"id": str(BOT), "type": 1, "allow": "0", "deny": deny}
    discord = library(overwrites={ROOM: [the_bot]})
    async with online(discord) as bot:
        await discord.command(MANAGER, "timer create", chime=False, room=ROOM)
        await eventually(discord.answers)
        assert discord.answers()[-1].endswith(": Connect.")
        assert bot.engine.timers() == []


@asynchronous
async def test_the_permissions_the_bot_lacks_are_named(online):
    rights = Permissions(BOT_RIGHTS.value & ~Permissions(speak=True, move_members=True).value)
    everyone_speaks = [{"id": str(SERVER), "type": 0, "allow": "0", "deny": str(1 << 21)}]
    discord = library(bot_rights=rights, overwrites={ROOM: everyone_speaks})
    async with online(discord) as bot:
        await discord.command(MANAGER, "timer create", room=ROOM, presence_rounds=2)
        await eventually(lambda: discord.answers())
        assert discord.answers()[-1].endswith(": Speak, Move Members.")
        assert bot.engine.timers() == []


@asynchronous
async def test_a_bell_in_a_room_with_a_user_limit_needs_move_members(online):
    rights = Permissions(BOT_RIGHTS.value & ~Permissions(move_members=True).value)
    discord = library(bot_rights=rights, user_limit=5)
    async with online(discord) as bot:
        for options in ({}, {"presence_rounds": 1}):
            await discord.command(MANAGER, "timer create", room=ROOM, **options)
        await eventually(lambda: len(discord.answers()) == 2)
        assert all(text.endswith(": Move Members.") for text in discord.answers())
        assert bot.engine.timers() == []
        await discord.command(MANAGER, "timer create", room=ROOM, chime=False)
        await eventually(lambda: bot.engine.timer(ROOM))


@asynchronous
async def test_a_bell_alone_does_not_need_move_members(online):
    rights = Permissions(BOT_RIGHTS.value & ~Permissions(move_members=True).value)
    discord = library(bot_rights=rights)
    async with online(discord) as bot:
        await discord.command(MANAGER, "timer create", room=ROOM)
        await eventually(lambda: bot.engine.timer(ROOM))


@asynchronous
@pytest.mark.parametrize("new_durations", [{}, {"focus": 50}])
async def test_turning_the_bell_off_clears_the_channel_status(online, new_durations):
    discord = library(voice={ANA: ROOM})
    async with online(discord) as bot:
        visits = []

        async def visit(channel, *details):
            visits.append((channel.id, *details))

        bot.bell.visit = visit  # voice connections are out of reach here
        bot.engine.create(Timer(ROOM, SERVER))
        bot.engine.start(ROOM, {ANA})
        await discord.command(MANAGER, "timer edit", room=ROOM, chime=False, **new_durations)
        await eventually(lambda: discord.cards())
        ((room, sound, status, still_wanted),) = visits
        assert (room, sound, status, still_wanted()) == (ROOM, None, None, True)
        bot.engine.edit(ROOM, chime=True)  # while the visit waits for its turn
        assert not still_wanted()


@asynchronous
@pytest.mark.parametrize("case", ["the bot manages channels", "stopped", "already silent", "empty"])
async def test_a_bell_turned_off_makes_no_visit_without_a_status_to_clear(online, case):
    manages = Permissions(manage_channels=case == "the bot manages channels")
    rights = Permissions(BOT_RIGHTS.value | manages.value)
    discord = library(voice={} if case == "empty" else {ANA: ROOM}, bot_rights=rights)
    async with online(discord) as bot:
        visits = []

        async def visit(channel, *_):
            visits.append(channel.id)

        bot.bell.visit = visit
        bot.engine.create(Timer(ROOM, SERVER, chime=case != "already silent"))
        if case != "stopped":
            bot.engine.start(ROOM, {ANA})
        await discord.command(MANAGER, "timer edit", room=ROOM, chime=False)
        await eventually(lambda: discord.cards())  # sent after the visit, if there was one
        assert visits == []


@asynchronous
@pytest.mark.parametrize(
    ("lost", "user_limit", "visited"),
    [
        ("connect", 0, False),
        ("move_members", 1, False),  # full
        ("move_members", 2, True),
        ("speak", 1, True),  # full, but the bot can move members
    ],
)
async def test_the_last_visit_is_only_made_to_a_room_the_bot_can_enter(
    online, lost, user_limit, visited
):
    deny = str(Permissions(**{lost: True}).value)
    the_bot = {"id": str(BOT), "type": 1, "allow": "0", "deny": deny}
    voice = {ANA: ROOM, BOT: ROOM}  # the bot still rings: it leaves before the last visit
    discord = library(voice=voice, overwrites={ROOM: [the_bot]}, user_limit=user_limit)
    async with online(discord) as bot:
        visits = []

        async def visit(channel, *_):
            visits.append(channel.id)

        bot.bell.visit = visit
        bot.engine.create(Timer(ROOM, SERVER))
        bot.engine.start(ROOM, {ANA})
        bot.engine.edit(ROOM, chime=False)
        bot.clear_status(bot.get_channel(ROOM))
        await asyncio.sleep(0)  # the visit starts, if there is one
        assert visits == [ROOM] * visited


@asynchronous
async def test_the_status_is_cleared_even_when_the_command_cannot_be_answered(online):
    discord = library(voice={ANA: ROOM})
    async with online(discord) as bot:
        visits = []

        async def visit(channel, *_):
            visits.append(channel.id)

        bot.bell.visit = visit
        bot.engine.create(Timer(ROOM, SERVER))
        bot.engine.start(ROOM, {ANA})
        discord.refuse = ("POST", "/interactions/")
        await discord.command(MANAGER, "timer edit", room=ROOM, chime=False)
        await eventually(lambda: not bot.engine.timer(ROOM).chime)
        await eventually(lambda: discord.sent("POST", "/interactions/"))
        await eventually(lambda: visits == [ROOM])


# Trouble


@asynchronous
async def test_a_card_that_cannot_be_posted_does_not_stop_the_timer(online, clock: Clock):
    discord = library(voice={ANA: ROOM})
    async with online(discord) as bot:
        await create_timer(discord)
        discord.refuse = ("POST", f"/channels/{ROOM}/messages")
        await discord.click(ANA, "start")
        await eventually(lambda: len(discord.cards()) == 2)
        discord.refuse = None
        clock.now += 25 * MINUTE
        await eventually(lambda: len(discord.cards()) == 3)
        assert bot.engine.timer(ROOM).card_id is not None


@asynchronous
async def test_a_timer_goes_away_with_its_channel(online):
    discord = library()
    async with online(discord) as bot:
        await create_timer(discord)
        await discord.dispatch("CHANNEL_DELETE", discord._channel(ROOM, 2))
        await eventually(lambda: bot.engine.timer(ROOM) is None)


@asynchronous
async def test_a_channel_deleted_while_the_bot_was_down(online):
    async with online(library()) as bot:
        bot.engine.create(Timer(ROOM, SERVER))
    async with online(library(rooms=(OTHER_ROOM,))) as bot:
        assert bot.engine.timers() == []


@asynchronous
async def test_leaving_a_server_erases_its_data(online, database):
    discord = library()
    async with online(discord) as bot:
        await create_timer(discord)
        await discord.dispatch("GUILD_DELETE", {"id": str(SERVER)})
        await eventually(lambda: bot.engine.timers() == [])
    assert Store(database).timers() == []


@asynchronous
async def test_a_discord_outage_erases_nothing(online):
    discord = library()
    async with online(discord) as bot:
        await create_timer(discord)
        await discord.dispatch("GUILD_DELETE", {"id": str(SERVER), "unavailable": True})
        await discord.dispatch("GUILD_CREATE", discord._guild())
        await discord.move(ANA, ROOM)
        await eventually(lambda: bot.engine.timer(ROOM).running)


@asynchronous
async def test_the_bot_does_not_count_as_somebody_in_the_room(online):
    discord = library()
    async with online(discord) as bot:
        await create_timer(discord)
        await discord.move(BOT, ROOM)
        await discord.move(ANA, OTHER_ROOM)
        await discord.command(MANAGER, "pomodoro show", room=ROOM)
        await eventually(lambda: len(discord.sent("POST", "/interactions/")) == 2)
        assert not bot.engine.timer(ROOM).running


@asynchronous
async def test_an_empty_week_is_not_an_empty_history(online, clock: Clock):
    discord = library()
    async with online(discord) as bot:
        bot.engine._store.add_focus(SERVER, ANA, clock.now, 60)
        clock.now += 7 * 24 * 60 * MINUTE
        await discord.command(BEN, "focus leaderboard")
        await eventually(discord.answers)
        assert discord.answers()[-1] == "Nobody has focused in the last 7 days. Try `all_time`."
        bot.engine.forget_member(SERVER, ANA)
        await discord.command(BEN, "focus leaderboard", all_time=True)
        await eventually(lambda: len(discord.answers()) == 2)
        assert discord.answers()[-1] == "Nobody has focused yet."


# Outages, races and hidden rooms


@asynchronous
async def test_a_server_that_comes_back_after_the_start_keeps_its_timer(online, clock: Clock):
    async with online(library()) as bot:
        bot.engine.create(Timer(ROOM, SERVER, chime=False))
        bot.engine.start(ROOM, {ANA})
    discord = library(voice={ANA: ROOM}, down=True)
    async with online(discord) as bot:
        clock.now += 25 * MINUTE
        await asyncio.sleep(0.1)
        assert bot.engine.timer(ROOM).running
        await discord.dispatch("GUILD_CREATE", discord._guild())
        await eventually(discord.cards)
        assert discord.cards()[-1]["embeds"][0]["title"] == "Break"


@asynchronous
async def test_people_who_moved_during_an_outage_are_counted_right(online):
    discord = library(voice={ANA: ROOM})
    async with online(discord) as bot:
        await create_timer(discord)
        await discord.click(ANA, "start")
        await eventually(lambda: bot.engine.timer(ROOM).running)
        await discord.dispatch("GUILD_DELETE", {"id": str(SERVER), "unavailable": True})
        await eventually(lambda: not bot.get_channel(ROOM).voice_states)
        discord.voice = {BEN: ROOM}
        await discord.dispatch("GUILD_CREATE", discord._guild())
        await eventually(lambda: set(bot.engine._rooms[ROOM].credited_at) == {BEN})


@asynchronous
async def test_a_channel_the_bot_can_no_longer_see_keeps_its_timer(online):
    async with online(library()) as bot:
        bot.engine.create(Timer(ROOM, SERVER))
    async with online(library(rooms=(OTHER_ROOM,), hidden=(ROOM,))) as bot:
        assert [timer.channel_id for timer in bot.engine.timers()] == [ROOM]


@asynchronous
async def test_a_timer_deleted_while_its_card_is_posted_leaves_no_card(online):
    discord = library(voice={ANA: ROOM})
    async with online(discord) as bot:
        await create_timer(discord)
        discord.hold = asyncio.Event()
        await discord.click(ANA, "start")
        await eventually(lambda: len(discord.cards()) == 2)
        await discord.command(MANAGER, "timer delete", room=ROOM)
        await eventually(lambda: bot.engine.timer(ROOM) is None)
        discord.hold.set()
        await eventually(lambda: len(discord.sent("DELETE", f"/channels/{ROOM}/messages/")) == 2)
        deleted = {call.path for call in discord.sent("DELETE", f"/channels/{ROOM}/messages/")}
        assert len(deleted) == 2


@asynchronous
async def test_deleting_a_running_timer_clears_the_channel_status(online):
    rights = Permissions(BOT_RIGHTS.value | Permissions(manage_channels=True).value)
    discord = library(voice={ANA: ROOM}, bot_rights=rights)
    async with online(discord):
        await create_timer(discord)
        await discord.click(ANA, "start")
        status = f"/channels/{ROOM}/voice-status"
        await eventually(lambda: discord.sent("PUT", status))
        assert discord.sent("PUT", status)[0].body == {"status": "Focus, round 1 of 4 (25 min)"}
        await discord.command(MANAGER, "timer delete", room=ROOM)
        await eventually(lambda: len(discord.sent("PUT", status)) == 2)
        assert discord.sent("PUT", status)[1].body == {"status": None}


@asynchronous
async def test_a_hidden_room_tells_nothing(online):
    deny = str(Permissions(view_channel=True).value)
    everyone = {"id": str(SERVER), "type": 0, "allow": "0", "deny": deny}
    the_bot = {"id": str(BOT), "type": 1, "allow": deny, "deny": "0"}
    ben = {"id": str(BEN), "type": 1, "allow": deny, "deny": "0"}
    discord = library(voice={BEN: ROOM}, overwrites={ROOM: [everyone, the_bot, ben]})
    async with online(discord) as bot:
        bot.engine.create(Timer(ROOM, SERVER))
        await discord.command(ANA, "pomodoro show", room=ROOM)
        await eventually(discord.answers)
        assert discord.answers() == ["You cannot see that channel."]


@asynchronous
async def test_the_cards_of_the_past_are_not_kept_in_memory(online, clock: Clock):
    discord = library(voice={ANA: ROOM})
    async with online(discord) as bot:
        await create_timer(discord)
        await discord.click(ANA, "start")
        for count in range(2, 6):
            await eventually(lambda count=count: len(discord.cards()) == count)
            clock.now = bot.engine.phase(ROOM).ends_at
        await eventually(lambda: len(discord.cards()) == 6)
        await eventually(lambda: len(bot.persistent_views) == 1)
