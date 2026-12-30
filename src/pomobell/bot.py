"""The Discord client: feeds the engine with events, shows its changes."""

import asyncio
import contextlib
import logging
from collections import defaultdict
from collections.abc import Coroutine

import discord
from discord import app_commands

from pomobell import card
from pomobell.bell import Bell, sound_of
from pomobell.commands import (
    Controls,
    FocusCommands,
    PomodoroCommands,
    TimerCommands,
    can_enter,
    on_error,
    people_in,
)
from pomobell.engine import Change, Engine

log = logging.getLogger(__name__)

TICK_SECONDS = 1


class Pomobell(discord.Client):
    def __init__(self, engine: Engine) -> None:
        super().__init__(
            intents=discord.Intents(guilds=True, voice_states=True),
            max_messages=None,
            allowed_mentions=discord.AllowedMentions.none(),
        )
        self.engine = engine
        self.bell = Bell()
        self.tree = app_commands.CommandTree(self)
        self.tree.add_command(TimerCommands())
        self.tree.add_command(PomodoroCommands())
        self.tree.add_command(FocusCommands())
        self.tree.error(on_error)
        self._cards: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        self._tasks: set[asyncio.Task] = set()
        self._ticking = False

    async def setup_hook(self) -> None:
        self.add_view(Controls())
        await self.tree.sync()

    async def close(self) -> None:
        self.engine.checkpoint()
        await super().close()

    # Events

    async def on_ready(self) -> None:
        """Runs at every new session, so also after a long disconnection."""
        for guild in self.guilds:
            if not guild.unavailable:
                await self._sync(guild)
        if not self._ticking:
            self._ticking = True
            self._spawn(self._tick())
        log.info("ready as %s in %d servers", self.user, len(self.guilds))

    async def on_guild_unavailable(self, guild: discord.Guild) -> None:
        # discord.py would keep the people who leave during the outage, and their timer would
        # never stop. Discord sends the whole list again when the server comes back.
        if guild.unavailable:  # it may already be back
            guild._voice_states.clear()

    async def on_guild_available(self, guild: discord.Guild) -> None:
        """The server comes back after an outage, in which people may have moved."""
        await self._sync(guild)

    async def _sync(self, guild: discord.Guild) -> None:
        for timer in self.engine.timers():
            channel_id = timer.channel_id
            if timer.guild_id != guild.id or self.engine.timer(channel_id) is None:
                continue
            channel = guild.get_channel(channel_id)
            if channel is not None:
                self.engine.sync(channel_id, people_in(channel))
            elif await self._is_deleted(channel_id):
                self._forget_channel(channel_id)

    async def _is_deleted(self, channel_id: int) -> bool:
        """False for a channel that the bot has only lost the right to see."""
        try:
            await self.fetch_channel(channel_id)
        except discord.NotFound:
            return True
        except discord.HTTPException as error:
            log.warning("channel %s is out of reach: %s", channel_id, error)
        return False

    async def on_voice_state_update(
        self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState
    ) -> None:
        if member.bot or before.channel == after.channel:
            return
        if before.channel is not None and self.engine.timer(before.channel.id):
            self.engine.leave(before.channel.id, member.id)
        if after.channel is not None and self.engine.timer(after.channel.id):
            self.publish(self.engine.join(after.channel.id, member.id, people_in(after.channel)))

    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel) -> None:
        self._forget_channel(channel.id)

    def _forget_channel(self, channel_id: int) -> None:
        if self.engine.timer(channel_id):
            self.engine.delete(channel_id)

    async def on_guild_remove(self, guild: discord.Guild) -> None:
        self.engine.forget_guild(guild.id)

    async def _tick(self) -> None:
        while not self.is_closed():
            try:
                for change in self.engine.tick():
                    self.publish(change)
            except Exception:
                log.exception("tick failed")
            await asyncio.sleep(TICK_SECONDS)

    # Showing changes

    def publish(self, change: Change | None) -> None:
        if change is None:
            return
        channel = self.get_channel(change.timer.channel_id)
        if not isinstance(channel, discord.VoiceChannel):
            self.engine.not_warned(change)
            return
        log.info("channel %s: %s", channel.id, change.phase or "stopped")
        self._spawn(self._post_card(channel, change, card.mentions(change)))
        self._spawn(self._ring(channel, change))
        for user_id in change.absent:
            self._spawn(self._remove(channel, user_id))

    async def show(self, channel: discord.VoiceChannel) -> None:
        """Post the card again, silently: the settings have changed, not the phase."""
        timer = self.engine.timer(channel.id)
        if timer is not None:
            phase = self.engine.phase(channel.id)
            turn = self.engine.turn(channel.id)
            change = Change(timer, phase, frozenset(people_in(channel)), turn=turn)
            await self._post_card(channel, change, None)

    async def _post_card(
        self, channel: discord.VoiceChannel, change: Change, text: str | None
    ) -> None:
        """A new message at the bottom of the chat, in place of the previous card."""
        async with self._cards[channel.id]:
            if not self.engine.is_current(change):
                self.engine.not_warned(change)  # too late to post it
                return
            buttons = Controls(change.timer)
            try:
                message = await channel.send(
                    text,
                    embed=card.embed(change.timer, change.phase, change.people - change.absent),
                    view=buttons,
                    allowed_mentions=discord.AllowedMentions(users=True),
                )
            except Exception:
                self.engine.not_warned(change)
                raise
            buttons.stop()  # the view registered at startup answers: do not keep one per card
            timer = self.engine.timer(channel.id)
            if timer is None:  # deleted while the card was on its way
                await self._delete_card(channel, message.id)
                return
            self.engine.set_card(channel.id, message.id)
            await self._delete_card(channel, timer.card_id)

    def clear_status(self, channel: discord.VoiceChannel) -> None:
        """One last visit once the bell is turned off. Without Manage Channels, the status can
        only be cleared from inside the room, where a silent timer no longer goes."""
        if channel.permissions_for(channel.guild.me).manage_channels or not people_in(channel):
            return  # the next phase updates the status, or Discord drops it with the last member
        if not can_enter(channel):  # the other rooms would wait for a connection bound to fail
            return

        def still_silent() -> bool:
            timer = self.engine.timer(channel.id)
            return timer is None or not timer.chime

        self._spawn(self.bell.visit(channel, None, None, still_silent))

    async def remove_timer(self, channel: discord.VoiceChannel) -> None:
        change = self.engine.stop(channel.id)
        timer = self.engine.timer(channel.id)
        self.engine.delete(channel.id)
        if change is not None:  # clear the status of the channel
            self._spawn(self._ring(channel, change))
        await self._delete_card(channel, timer.card_id)

    async def _delete_card(self, channel: discord.VoiceChannel, card_id: int | None) -> None:
        if card_id is None:
            return
        with contextlib.suppress(discord.NotFound):
            await channel.get_partial_message(card_id).delete()

    async def _ring(self, channel: discord.VoiceChannel, change: Change) -> None:
        def still_wanted() -> bool:
            # The last stop clears the status even if its timer is deleted meanwhile.
            return self.engine.is_last_change(change) and not self._is_gone(channel)

        timer, phase = change.timer, change.phase
        status = card.status(timer.schedule, phase) if phase else None
        if timer.chime and change.people - change.absent:
            sound = sound_of(phase.kind) if phase else None
            await self.bell.visit(channel, sound, status, still_wanted)
            return
        async with self.bell.rooms[channel.id]:  # a visit would write its own status afterwards
            if still_wanted() and channel.permissions_for(channel.guild.me).manage_channels:
                await channel.edit(status=status)

    def _is_gone(self, channel: discord.VoiceChannel) -> bool:
        """False for a server that is not back yet: its channels are unknown, not deleted."""
        guild = self.get_guild(channel.guild.id)
        return guild is None or (not guild.unavailable and guild.get_channel(channel.id) is None)

    async def _remove(self, channel: discord.VoiceChannel, user_id: int) -> None:
        member = channel.guild.get_member(user_id)
        if member is not None and member.voice and member.voice.channel == channel:
            await member.move_to(None, reason="No sign of life in the Pomodoro room")

    def _spawn(self, work: Coroutine[None, None, None]) -> None:
        task = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._finished)

    def _finished(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if task.cancelled() or task.exception() is None:
            return
        # The timer goes on: a card or a bell that fails is only missed once.
        log.error("could not show a change: %r", task.exception(), exc_info=task.exception())
