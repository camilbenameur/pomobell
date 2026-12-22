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
        for timer in self.engine.timers():
            guild = self.get_guild(timer.guild_id)
            if guild is None or guild.unavailable:
                log.warning("server %s of timer %s is out of reach", timer.guild_id, timer)
                continue
            channel = guild.get_channel(timer.channel_id)
            if channel is None:
                self.engine.delete(timer.channel_id)
                continue
            self.engine.sync(timer.channel_id, people_in(channel))
        if not self._ticking:
            self._ticking = True
            self._spawn(self._tick())
        log.info("ready as %s in %d servers", self.user, len(self.guilds))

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
        if self.engine.timer(channel.id):
            self.engine.delete(channel.id)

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
            await self._post_card(
                channel, Change(timer, phase, frozenset(people_in(channel))), None
            )

    async def _post_card(
        self, channel: discord.VoiceChannel, change: Change, text: str | None
    ) -> None:
        """A new message at the bottom of the chat, in place of the previous card."""
        async with self._cards[channel.id]:
            if not self.engine.is_current(change):
                return
            timer = change.timer
            message = await channel.send(
                text,
                embed=card.embed(timer, change.phase, change.people - change.absent),
                view=Controls(timer),
                allowed_mentions=discord.AllowedMentions(users=True),
            )
            previous = self.engine.timer(channel.id)
            self.engine.set_card(channel.id, message.id)
            if previous is not None:
                await self.delete_card(channel, previous.card_id)

    async def delete_card(self, channel: discord.VoiceChannel, card_id: int | None) -> None:
        if card_id is None:
            return
        with contextlib.suppress(discord.NotFound):
            await channel.get_partial_message(card_id).delete()

    async def _ring(self, channel: discord.VoiceChannel, change: Change) -> None:
        timer, phase = change.timer, change.phase
        status = card.status(timer.schedule, phase) if phase else None
        if timer.chime and change.people - change.absent:
            sound = sound_of(phase.kind) if phase else None
            await self.bell.visit(channel, sound, status, lambda: self.engine.is_current(change))
        elif channel.permissions_for(channel.guild.me).manage_channels:
            await channel.edit(status=status)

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
