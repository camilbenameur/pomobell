"""Slash commands and the buttons of the card."""

from __future__ import annotations

import logging
from dataclasses import replace
from typing import TYPE_CHECKING

import discord
from discord import app_commands

from pomobell import card
from pomobell.schedule import MINUTE, Schedule
from pomobell.store import Timer

if TYPE_CHECKING:
    from pomobell.bot import Pomobell

    Interaction = discord.Interaction[Pomobell]
else:
    Interaction = discord.Interaction

log = logging.getLogger(__name__)

WEEK_DAYS = 7
FocusMinutes = app_commands.Range[int, 1, 240]
BreakMinutes = app_commands.Range[int, 1, 120]
Rounds = app_commands.Range[int, 1, 12]
PresenceRounds = app_commands.Range[int, 0, 12]

SETTINGS = {
    "focus": "Focus time, in minutes",
    "short_break": "Break after each focus phase, in minutes",
    "long_break": "Break at the end of a cycle, in minutes",
    "rounds": "Focus phases before the long break",
    "auto_start": "Start when somebody enters the empty room",
    "chime": "Join the room and ring at every phase change",
    "ping": "Mention the people in the room at every phase change",
    "presence_rounds": "Full silent rounds before removal, warned one round earlier (0: never)",
    "room": "Voice channel (default: the one you are in)",
}


class Refusal(app_commands.AppCommandError):
    """A request that cannot be served. The message is shown to the member."""


async def on_error(interaction: Interaction, error: app_commands.AppCommandError) -> None:
    if isinstance(error, Refusal):
        await answer(interaction, str(error))
        return
    log.error("command failed", exc_info=error)
    await answer(interaction, "Something went wrong. The error is in the logs of the bot.")


async def answer(interaction: Interaction, text: str) -> None:
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True)
    else:
        await interaction.response.send_message(text, ephemeral=True)


# Rooms and rights


def people_in(room: discord.VoiceChannel) -> set[int]:
    return {member.id for member in room.members if not member.bot}


def can_enter(room: discord.VoiceChannel) -> bool:
    """False if Discord would refuse the bot: no Connect, or a full room without Move Members."""
    me = room.guild.me
    granted = room.permissions_for(me)
    full = 0 < room.user_limit <= sum(member != me for member in room.members)
    return granted.connect and (granted.move_members or not full)


def pick_room(interaction: Interaction, room: discord.VoiceChannel | None) -> discord.VoiceChannel:
    """The room given, else the one the member is in, else the one whose chat is used."""
    if room is not None and not room.permissions_for(interaction.user).view_channel:
        raise Refusal("You cannot see that channel.")
    voice = interaction.user.voice
    for candidate in (room, voice and voice.channel, interaction.channel):
        if isinstance(candidate, discord.VoiceChannel):
            return candidate
    raise Refusal("Join a voice channel, or pick one with the `room` option.")


def timer_in(interaction: Interaction, room: discord.VoiceChannel) -> Timer:
    timer = interaction.client.engine.timer(room.id)
    if timer is None:
        raise Refusal(f"{room.mention} has no timer. Create one with `/timer create`.")
    return timer


def require_manager(interaction: Interaction, room: discord.VoiceChannel) -> None:
    # Discord checks the permission where the command is typed, not in the room it targets.
    if not room.permissions_for(interaction.user).manage_channels:
        raise Refusal(f"You need the Manage Channels permission in {room.mention}.")


def require_occupant(interaction: Interaction, room: discord.VoiceChannel) -> None:
    voice = interaction.user.voice
    if voice is not None and voice.channel == room:
        return
    if not room.permissions_for(interaction.user).manage_channels:
        raise Refusal(f"Join {room.mention} first.")


def require_bot_rights(
    room: discord.VoiceChannel, timer: Timer, bell_turned_off: bool = False
) -> None:
    needed = ["view_channel", "connect", "send_messages", "embed_links"]
    if bell_turned_off:  # the way out when the bot can no longer enter the room
        needed.remove("connect")
    if timer.chime:
        needed += ["speak", "set_voice_channel_status"]
    # For the presence check, and for the bell to get into a room that is full.
    if timer.presence_rounds > 0 or (timer.chime and room.user_limit):
        needed.append("move_members")
    granted = room.permissions_for(room.guild.me)
    missing = [name for name in needed if not getattr(granted, name)]
    if missing:
        names = ", ".join(name.replace("_", " ").title() for name in missing)
        raise Refusal(f"I am missing permissions in {room.mention}: {names}.")


# Actions shared by the commands and the buttons


def start(interaction: Interaction, room: discord.VoiceChannel) -> None:
    timer_in(interaction, room)
    require_occupant(interaction, room)
    bot = interaction.client
    people = people_in(room)
    if not people:
        raise Refusal(f"{room.mention} is empty: the timer needs somebody in the room.")
    change = bot.engine.start(room.id, people)
    if change is None:
        raise Refusal("The timer is already running.")
    bot.publish(change)


def stop(interaction: Interaction, room: discord.VoiceChannel) -> None:
    timer_in(interaction, room)
    require_occupant(interaction, room)
    change = interaction.client.engine.stop(room.id)
    if change is None:
        raise Refusal("The timer is not running.")
    interaction.client.publish(change)


class Controls(discord.ui.View):
    """Buttons under the card. The card lives in the chat of its room, so the channel of the
    interaction tells which timer is meant, even for a card sent before a restart."""

    def __init__(self, timer: Timer | None = None) -> None:
        super().__init__(timeout=None)
        if timer is None:  # registered once at startup, to receive the clicks on every card
            return
        if timer.running:
            self.remove_item(self.start_button)
        else:
            self.remove_item(self.stop_button)
        if not timer.running or timer.presence_rounds == 0:
            self.remove_item(self.here_button)

    @discord.ui.button(
        label="I'm here", style=discord.ButtonStyle.primary, custom_id="pomobell:here"
    )
    async def here_button(self, interaction: Interaction, _: discord.ui.Button) -> None:
        if not interaction.client.engine.timer(interaction.channel_id):
            raise Refusal("This timer no longer exists.")
        if not interaction.client.engine.here(interaction.channel_id, interaction.user.id):
            raise Refusal("You are not in the room, or the timer is stopped.")
        await answer(interaction, "Noted, you keep your seat.")

    @discord.ui.button(label="Start", style=discord.ButtonStyle.success, custom_id="pomobell:start")
    async def start_button(self, interaction: Interaction, _: discord.ui.Button) -> None:
        start(interaction, pick_room(interaction, interaction.channel))
        await interaction.response.defer()

    @discord.ui.button(label="Stop", style=discord.ButtonStyle.secondary, custom_id="pomobell:stop")
    async def stop_button(self, interaction: Interaction, _: discord.ui.Button) -> None:
        stop(interaction, pick_room(interaction, interaction.channel))
        await interaction.response.defer()

    async def on_error(self, interaction: Interaction, error: Exception, _: object) -> None:
        await on_error(interaction, error)


# Commands


@app_commands.guild_only()
@app_commands.default_permissions(manage_channels=True)
class TimerCommands(app_commands.Group):
    def __init__(self) -> None:
        super().__init__(name="timer", description="Set up the Pomodoro timer of a voice channel")

    @app_commands.command(description="Give a voice channel its Pomodoro timer")
    @app_commands.describe(**SETTINGS)
    async def create(
        self,
        interaction: Interaction,
        focus: FocusMinutes = 25,
        short_break: BreakMinutes = 5,
        long_break: BreakMinutes = 15,
        rounds: Rounds = 4,
        auto_start: bool = True,
        chime: bool = True,
        ping: bool = True,
        presence_rounds: PresenceRounds = 0,
        room: discord.VoiceChannel | None = None,
    ) -> None:
        room, bot = pick_room(interaction, room), interaction.client
        require_manager(interaction, room)
        if bot.engine.timer(room.id):
            raise Refusal(f"{room.mention} already has a timer. Change it with `/timer edit`.")
        timer = Timer(
            channel_id=room.id,
            guild_id=room.guild.id,
            schedule=Schedule(focus * MINUTE, short_break * MINUTE, long_break * MINUTE, rounds),
            auto_start=auto_start,
            chime=chime,
            ping=ping,
            presence_rounds=presence_rounds,
        )
        require_bot_rights(room, timer)
        bot.engine.create(timer)
        await answer(
            interaction, f"Timer created in {room.mention}: {card.describe(timer.schedule)}"
        )
        await bot.show(room)

    @app_commands.command(description="Change the timer of a voice channel")
    @app_commands.describe(**SETTINGS)
    async def edit(
        self,
        interaction: Interaction,
        focus: FocusMinutes | None = None,
        short_break: BreakMinutes | None = None,
        long_break: BreakMinutes | None = None,
        rounds: Rounds | None = None,
        auto_start: bool | None = None,
        chime: bool | None = None,
        ping: bool | None = None,
        presence_rounds: PresenceRounds | None = None,
        room: discord.VoiceChannel | None = None,
    ) -> None:
        room, bot = pick_room(interaction, room), interaction.client
        require_manager(interaction, room)
        timer = timer_in(interaction, room)
        durations = {
            "focus": focus and focus * MINUTE,
            "short_break": short_break and short_break * MINUTE,
            "long_break": long_break and long_break * MINUTE,
            "rounds": rounds,
        }
        switches = {
            "auto_start": auto_start,
            "chime": chime,
            "ping": ping,
            "presence_rounds": presence_rounds,
        }
        settings = given(switches) | {"schedule": replace(timer.schedule, **given(durations))}
        bell_turned_off = timer.chime and chime is False
        require_bot_rights(room, replace(timer, **settings), bell_turned_off)
        silenced = timer.running and bell_turned_off
        change = bot.engine.edit(room.id, **settings)
        if silenced:  # before the answer, which can fail: the same edit again would not clear it
            bot.clear_status(room)
        restarted = " It starts again from the first round." if change else ""
        schedule = bot.engine.timer(room.id).schedule
        await answer(
            interaction, f"Timer changed in {room.mention}: {card.describe(schedule)}{restarted}"
        )
        if change:
            bot.publish(change)
        else:
            await bot.show(room)

    @app_commands.command(description="Remove the timer of a voice channel")
    @app_commands.describe(room=SETTINGS["room"])
    async def delete(
        self, interaction: Interaction, room: discord.VoiceChannel | None = None
    ) -> None:
        room = pick_room(interaction, room)
        require_manager(interaction, room)
        timer_in(interaction, room)
        await answer(interaction, f"Timer removed from {room.mention}.")
        await interaction.client.remove_timer(room)


@app_commands.guild_only()
class PomodoroCommands(app_commands.Group):
    def __init__(self) -> None:
        super().__init__(name="pomodoro", description="Use the timer of the room you are in")

    @app_commands.command(name="start", description="Start the timer of a room")
    @app_commands.describe(room=SETTINGS["room"])
    async def start_(
        self, interaction: Interaction, room: discord.VoiceChannel | None = None
    ) -> None:
        room = pick_room(interaction, room)
        start(interaction, room)
        await answer(interaction, f"Timer started in {room.mention}.")

    @app_commands.command(name="stop", description="Stop the timer of a room")
    @app_commands.describe(room=SETTINGS["room"])
    async def stop_(
        self, interaction: Interaction, room: discord.VoiceChannel | None = None
    ) -> None:
        room = pick_room(interaction, room)
        stop(interaction, room)
        await answer(interaction, f"Timer stopped in {room.mention}.")

    @app_commands.command(description="Show the timer of a room")
    @app_commands.describe(room=SETTINGS["room"])
    async def show(
        self, interaction: Interaction, room: discord.VoiceChannel | None = None
    ) -> None:
        room = pick_room(interaction, room)
        timer = timer_in(interaction, room)
        phase = interaction.client.engine.phase(room.id)
        await interaction.response.send_message(
            embed=card.embed(timer, phase, people_in(room)), ephemeral=True
        )


@app_commands.guild_only()
class FocusCommands(app_commands.Group):
    def __init__(self) -> None:
        super().__init__(name="focus", description="Time spent in focus phases")

    @app_commands.command(description="Focus time of a member")
    @app_commands.describe(member="Default: you")
    async def stats(self, interaction: Interaction, member: discord.Member | None = None) -> None:
        member, engine = member or interaction.user, interaction.client.engine
        week = engine.focus_of(interaction.guild_id, member.id, WEEK_DAYS)
        total = engine.focus_of(interaction.guild_id, member.id)
        await answer(
            interaction,
            f"{member.mention} focused {card.duration(week)} in the last {WEEK_DAYS} days,"
            f" {card.duration(total)} in total.",
        )

    @app_commands.command(description="Members who focused the most")
    @app_commands.describe(all_time="Count everything instead of the last 7 days")
    async def leaderboard(self, interaction: Interaction, all_time: bool = False) -> None:
        days = None if all_time else WEEK_DAYS
        ranking = interaction.client.engine.leaderboard(interaction.guild_id, days)
        if not ranking:
            if all_time:
                raise Refusal("Nobody has focused yet.")
            raise Refusal(f"Nobody has focused in the last {WEEK_DAYS} days. Try `all_time`.")
        lines = [
            f"{rank}. <@{user_id}> {card.duration(seconds)}"
            for rank, (user_id, seconds) in enumerate(ranking, start=1)
        ]
        period = "All time" if all_time else f"Last {WEEK_DAYS} days"
        await interaction.response.send_message(
            embed=discord.Embed(title=f"Focus time, {period.lower()}", description="\n".join(lines))
        )

    @app_commands.command(description="Erase your focus time in this server")
    async def forget(self, interaction: Interaction) -> None:
        interaction.client.engine.forget_member(interaction.guild_id, interaction.user.id)
        await answer(interaction, "Your focus time in this server is erased.")


def given(options: dict[str, object | None]) -> dict[str, object]:
    return {name: value for name, value in options.items() if value is not None}
