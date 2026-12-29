"""Ringing in voice channels."""

import asyncio
import contextlib
import logging
from collections import defaultdict
from collections.abc import Callable
from pathlib import Path

import discord
from discord.oggparse import OggStream

from pomobell.schedule import Kind

log = logging.getLogger(__name__)

SOUNDS = Path(__file__).parent / "sounds"
CONNECT_TIMEOUT = 15
ENCRYPTION_TIMEOUT = 5
PLAY_TIMEOUT = 15


class Sound(discord.AudioSource):
    """An Ogg Opus file sent as it is, so that neither FFmpeg nor libopus is needed to run."""

    def __init__(self, path: Path) -> None:
        self._file = path.open("rb")
        packets = OggStream(self._file).iter_packets()
        self._packets = (p for p in packets if not p.startswith((b"OpusHead", b"OpusTags")))

    def read(self) -> bytes:
        return next(self._packets, b"")

    def is_opus(self) -> bool:
        return True

    def cleanup(self) -> None:
        self._file.close()


def sound_of(kind: Kind) -> Path:
    return SOUNDS / ("focus.ogg" if kind is Kind.FOCUS else "break.ogg")


class Bell:
    """Discord gives a bot one voice connection per server: rooms of a server ring in turn."""

    def __init__(self) -> None:
        self._servers: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
        # Held to set the status of a room, one change at a time, so that the last one stays.
        self.rooms: defaultdict[int, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def visit(
        self,
        channel: discord.VoiceChannel,
        sound: Path | None,
        status: str | None,
        still_wanted: Callable[[], bool],
    ) -> None:
        """Enter the room, set its status, ring, leave."""
        # The room comes second: it is not held while another room of the server rings.
        async with self._servers[channel.guild.id], self.rooms[channel.id]:
            if not still_wanted():
                return
            voice = await channel.connect(timeout=CONNECT_TIMEOUT, reconnect=False, self_deaf=True)
            try:
                # From inside the room, this does not take the Manage Channels permission.
                with contextlib.suppress(discord.Forbidden):
                    await channel.edit(status=status)
                if sound is not None:
                    await self._play(voice, sound)
            finally:
                await voice.disconnect(force=True)

    async def _play(self, voice: discord.VoiceClient, sound: Path) -> None:
        # Audio sent before the end-to-end encryption is set up is dropped by the listeners.
        try:
            async with asyncio.timeout(ENCRYPTION_TIMEOUT):
                while voice.voice_privacy_code is None:
                    await asyncio.sleep(0.05)
        except TimeoutError:
            log.warning("voice is not encrypted: the listeners will probably not hear the bell")
        loop, finished = asyncio.get_running_loop(), asyncio.Event()
        voice.play(Sound(sound), after=lambda _: loop.call_soon_threadsafe(finished.set))
        async with asyncio.timeout(PLAY_TIMEOUT):
            await finished.wait()
