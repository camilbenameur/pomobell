import asyncio
import inspect
from types import SimpleNamespace

import davey
import pytest
from discord import gateway, voice_state

from pomobell import bell as bell_module
from pomobell.bell import SOUNDS, Bell, Sound, sound_of
from pomobell.schedule import Kind

FRAME_SECONDS = 0.02
CELT_20_MS = {19, 23, 27, 31}  # RFC 6716, table 2
SINGLE_FRAME = 0


@pytest.mark.parametrize("kind", Kind)
def test_the_sounds_are_cut_the_way_discord_plays_them(kind):
    sound, packets = Sound(sound_of(kind)), []
    while packet := sound.read():
        packets.append(packet)
    sound.cleanup()
    # discord.py sends one packet every 20 ms, whatever the packet holds.
    assert {packet[0] >> 3 for packet in packets} <= CELT_20_MS
    assert {packet[0] & 0b11 for packet in packets} == {SINGLE_FRAME}
    assert 2 < len(packets) * FRAME_SECONDS < 4


class Room:
    """A voice channel that writes down what is done to it."""

    def __init__(self, server: int = 1, encrypted_after: float = 0) -> None:
        self.id = id(self)
        self.guild = SimpleNamespace(id=server)
        self.log: list[str] = []
        self.encrypted_after = encrypted_after
        self.playback_error: Exception | None = None
        self.voice_privacy_code = None

    async def connect(self, **_):
        self.log.append("connect")
        asyncio.get_running_loop().call_later(self.encrypted_after, self._encrypt)
        return self

    def _encrypt(self) -> None:
        self.log.append("encrypted")
        self.voice_privacy_code = "12345"

    async def edit(self, *, status):
        self.log.append(f"status {status}")

    def play(self, sound, after):
        if self.playback_error:
            raise self.playback_error
        self.log.append("play")
        sound.cleanup()
        asyncio.get_running_loop().call_later(0.01, after, None)

    async def disconnect(self, *, force):
        await asyncio.sleep(0.01)
        self.log.append("disconnect")


def visit(bell: Bell, room: Room, still_wanted=lambda: True):
    return bell.visit(room, SOUNDS / "focus.ogg", "Focus", still_wanted)


def test_the_bell_waits_for_the_encryption_then_leaves():
    room = Room(encrypted_after=0.1)
    asyncio.run(visit(Bell(), room))
    assert room.log == ["connect", "status Focus", "encrypted", "play", "disconnect"]


def test_a_ring_that_nobody_can_decrypt_is_logged(monkeypatch, caplog):
    monkeypatch.setattr(bell_module, "ENCRYPTION_TIMEOUT", 0.05)
    room = Room(encrypted_after=60)
    asyncio.run(visit(Bell(), room))
    assert room.log == ["connect", "status Focus", "play", "disconnect"]
    assert "not encrypted" in caplog.text


def test_discord_py_and_davey_agree_on_who_derives_the_keys():
    # Since davey 0.2, the caller has to prepare each transition. A discord.py that does not know
    # it never gets a key: it sends the sound in clear, and the listeners drop it.
    davey_waits_for_the_call = hasattr(davey.DaveSession, "prepare_transition")
    source = inspect.getsource(gateway) + inspect.getsource(voice_state)
    assert davey_waits_for_the_call == ("prepare_transition" in source)


def test_the_bell_leaves_the_room_even_when_it_cannot_play():
    room = Room()
    room.playback_error = RuntimeError("no audio")
    with pytest.raises(RuntimeError):
        asyncio.run(visit(Bell(), room))
    assert room.log[-1] == "disconnect"


def test_two_rooms_of_a_server_ring_in_turn():
    rooms = [Room(), Room()]
    rooms[1].log = rooms[0].log

    async def ring_both():
        bell = Bell()
        await asyncio.gather(*(visit(bell, room) for room in rooms))

    asyncio.run(ring_both())
    log = rooms[0].log
    assert [step for step in log if step in ("connect", "disconnect")] == [
        "connect",
        "disconnect",
        "connect",
        "disconnect",
    ]


def test_a_bell_that_waited_too_long_does_not_ring():
    room = Room()
    asyncio.run(visit(Bell(), room, still_wanted=lambda: False))
    assert room.log == []
