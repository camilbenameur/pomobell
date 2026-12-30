"""A local stand-in for Discord: just enough HTTP API and gateway for the real discord.py client.

It holds one server, plays events to the bot and records what the bot sends back.
Voice connections are not covered.
"""

import asyncio
import itertools
import json
from dataclasses import dataclass, field

from aiohttp import WSMsgType, web
from discord import Permissions

SERVER, BOT, OWNER = 1, 900, 901
EVERYONE_ROLE, BOT_ROLE, MANAGER_ROLE = SERVER, 11, 12
ROOM, OTHER_ROOM, TEXT = 21, 22, 23
VOICE_CHANNEL, TEXT_CHANNEL = 2, 0
APPLICATION_COMMAND, COMPONENT = 2, 3
SUBCOMMAND, STRING, INTEGER, BOOLEAN, CHANNEL = 1, 3, 4, 5, 7

EVERYONE = Permissions(view_channel=True, send_messages=True, connect=True, speak=True)
BOT_RIGHTS = Permissions(
    view_channel=True,
    send_messages=True,
    embed_links=True,
    connect=True,
    speak=True,
    set_voice_channel_status=True,
    move_members=True,
)


@dataclass
class Call:
    method: str
    path: str
    body: dict | list | None


@dataclass
class FakeDiscord:
    calls: list[Call] = field(default_factory=list)
    commands: list[dict] = field(default_factory=list)
    bot_rights: Permissions = BOT_RIGHTS
    refuse: tuple[str, str] | None = None  # (method, start of path) answered with 403
    hold: asyncio.Event | None = None  # new messages and statuses are answered once it is set
    down: bool = False  # the server is unavailable when the bot connects
    overwrites: dict[int, list[dict]] = field(default_factory=dict)  # by channel
    rooms: tuple[int, ...] = (ROOM, OTHER_ROOM)
    hidden: tuple[int, ...] = ()  # channels that exist but that the bot cannot see
    voice: dict[int, int] = field(default_factory=dict)  # member -> channel
    managers: set[int] = field(default_factory=set)
    user_limit: int = 0  # of every channel, 0 for none

    def __post_init__(self) -> None:
        self._ids = itertools.count(1000)
        self._sequence = itertools.count(1)
        self._socket: web.WebSocketResponse | None = None

    # Server

    async def __aenter__(self) -> "FakeDiscord":
        app = web.Application()
        app.router.add_get("/gateway", self._gateway)
        app.router.add_route("*", "/api/{path:.*}", self._api)
        self._runner = web.AppRunner(app)
        await self._runner.setup()
        site = web.TCPSite(self._runner, "127.0.0.1", 0)
        await site.start()
        self.address = f"127.0.0.1:{self._runner.addresses[0][1]}"
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._runner.cleanup()

    async def _api(self, request: web.Request) -> web.Response:
        path = "/" + request.match_info["path"]
        body = await request.json() if request.can_read_body else None
        call = Call(request.method, path, body)
        self.calls.append(call)
        if self.refuse and call.method == self.refuse[0] and path.startswith(self.refuse[1]):
            return reply({"code": 50013, "message": "Missing Permissions"}, status=403)
        match call.method, path.strip("/").split("/"):
            case "GET", ["users", "@me"]:
                return reply(user(BOT, bot=True))
            case "GET", ["oauth2", "applications", "@me"]:
                return reply(application())
            case "PUT", ["applications", _, "commands"]:
                self.commands = [
                    command
                    | {"id": str(next(self._ids)), "application_id": str(BOT), "version": "1"}
                    for command in body
                ]
                return reply(self.commands)
            case "GET", ["channels", channel_id]:
                if int(channel_id) in self.hidden:
                    return reply({"code": 50001, "message": "Missing Access"}, status=403)
                return reply({"code": 10003, "message": "Unknown Channel"}, status=404)
            case "POST", ["channels", channel_id, "messages"]:
                if self.hold:
                    await self.hold.wait()
                return reply(self._message(int(channel_id), body))
            case "PUT", ["channels", _, "voice-status"] if self.hold:
                await self.hold.wait()
            case "POST", ["interactions", interaction_id, _, "callback"]:
                kind = {"id": interaction_id, "type": 2, "response_message_loading": False}
                answer = {"interaction": kind}
                if body["type"] == 4:
                    message = self._message(ROOM, body["data"])
                    answer["resource"] = {"type": 4, "message": message}
                return reply(answer)
            case "PATCH", ["guilds", _, "members", user_id]:
                return reply(self._member(int(user_id)))
        return web.Response(status=204)

    async def _gateway(self, request: web.Request) -> web.WebSocketResponse:
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        await socket.send_json({"op": 10, "d": {"heartbeat_interval": 45_000}})
        async for message in socket:
            if message.type is not WSMsgType.TEXT:
                continue
            payload = json.loads(message.data)
            if payload["op"] == 1:
                await socket.send_json({"op": 11})
            if payload["op"] == 2:
                self._socket = socket
                await self._welcome()
        return socket

    async def _welcome(self) -> None:
        unavailable = [{"id": str(SERVER), "unavailable": True}]
        await self.dispatch(
            "READY",
            {
                "v": 10,
                "user": user(BOT, bot=True),
                "guilds": unavailable,
                "session_id": "session",
                "resume_gateway_url": f"ws://{self.address}/gateway",
                "application": {"id": str(BOT), "flags": 0},
            },
        )
        if not self.down:
            await self.dispatch("GUILD_CREATE", self._guild())

    async def dispatch(self, event: str, data: dict) -> None:
        await self._socket.send_json({"op": 0, "s": next(self._sequence), "t": event, "d": data})

    # Objects

    def _guild(self) -> dict:
        roles = [
            role(EVERYONE_ROLE, EVERYONE),
            role(BOT_ROLE, self.bot_rights),
            role(MANAGER_ROLE, Permissions(manage_channels=True)),
        ]
        channels = [self._channel(room, VOICE_CHANNEL) for room in self.rooms]
        return {
            "id": str(SERVER),
            "unavailable": False,
            "name": "Library",
            "owner_id": str(OWNER),
            "member_count": 5,
            "roles": roles,
            "channels": [*channels, self._channel(TEXT, TEXT_CHANNEL)],
            # As on Discord without the members intent: the bot, and the people in voice.
            "members": [self._member(user_id) for user_id in (BOT, *self.voice)],
            "voice_states": [voice_state(user, room) for user, room in self.voice.items()],
            "emojis": [],
            "stickers": [],
            "features": [],
            "threads": [],
            "presences": [],
            "stage_instances": [],
            "guild_scheduled_events": [],
            "soundboard_sounds": [],
            "verification_level": 0,
            "default_message_notifications": 0,
            "explicit_content_filter": 0,
            "mfa_level": 0,
            "nsfw_level": 0,
            "premium_tier": 0,
            "premium_progress_bar_enabled": False,
            "system_channel_flags": 0,
            "preferred_locale": "en-US",
            "afk_timeout": 300,
        }

    def _channel(self, channel_id: int, kind: int) -> dict:
        return {
            "id": str(channel_id),
            "type": kind,
            "guild_id": str(SERVER),
            "name": f"channel-{channel_id}",
            "position": 0,
            "permission_overwrites": self.overwrites.get(channel_id, []),
            "bitrate": 64_000,
            "user_limit": self.user_limit,
            "nsfw": False,
            "parent_id": None,
        }

    def _member(self, user_id: int) -> dict:
        roles = [str(BOT_ROLE)] if user_id == BOT else []
        if user_id in self.managers:
            roles.append(str(MANAGER_ROLE))
        return {
            "user": user(user_id, bot=user_id == BOT),
            "roles": roles,
            "joined_at": "2026-01-01T00:00:00+00:00",
            "deaf": False,
            "mute": False,
            "flags": 0,
        }

    def _message(self, channel_id: int, body: dict) -> dict:
        return {
            "id": str(next(self._ids)),
            "channel_id": str(channel_id),
            "author": user(BOT, bot=True),
            "content": body.get("content") or "",
            "timestamp": "2026-01-01T00:00:00+00:00",
            "edited_timestamp": None,
            "tts": False,
            "mention_everyone": False,
            "mentions": [],
            "mention_roles": [],
            "attachments": [],
            "embeds": body.get("embeds", []),
            "components": body.get("components", []),
            "pinned": False,
            "type": 0,
        }

    # What members do

    async def move(self, user_id: int, room: int | None) -> None:
        """Enter a voice channel, change room, or leave with None."""
        if room is None:
            self.voice.pop(user_id, None)
        else:
            self.voice[user_id] = room
        state = voice_state(user_id, room) | {"guild_id": str(SERVER)}
        await self.dispatch("VOICE_STATE_UPDATE", state | {"member": self._member(user_id)})

    async def command(self, user_id: int, name: str, *, typed_in: int = TEXT, **options) -> None:
        """Type a slash command such as "timer create"."""
        group, subcommand = name.split()
        channels = {
            str(value): self._channel(value, VOICE_CHANNEL) | {"permissions": "0"}
            for option, value in options.items()
            if option == "room"
        }
        arguments = [
            {"name": option, "type": option_type(option, value), "value": wire(option, value)}
            for option, value in options.items()
        ]
        (command_id,) = [c["id"] for c in self.commands if c["name"] == group]
        data = {
            "id": command_id,
            "name": group,
            "type": 1,
            "resolved": {"channels": channels},
            "options": [{"name": subcommand, "type": SUBCOMMAND, "options": arguments}],
        }
        await self._interact(user_id, APPLICATION_COMMAND, data, typed_in)

    async def click(self, user_id: int, button: str, *, card_in: int = ROOM) -> None:
        data = {"custom_id": f"pomobell:{button}", "component_type": 2}
        await self._interact(user_id, COMPONENT, data, card_in)

    async def _interact(self, user_id: int, kind: int, data: dict, channel_id: int) -> None:
        channel = self._channel(channel_id, TEXT_CHANNEL if channel_id == TEXT else VOICE_CHANNEL)
        payload = {
            "id": str(next(self._ids)),
            "application_id": str(BOT),
            "type": kind,
            "token": "interaction-token",
            "version": 1,
            "guild_id": str(SERVER),
            "guild": {"id": str(SERVER), "locale": "en-US", "features": []},
            "channel_id": str(channel_id),
            "channel": channel | {"permissions": "0"},
            "member": self._member(user_id) | {"permissions": "0"},
            "data": data,
            "locale": "en-US",
            "app_permissions": "0",
            "entitlements": [],
            "authorizing_integration_owners": {},
            "context": 0,
            "attachment_size_limit": 0,
        }
        if kind == COMPONENT:
            payload["message"] = self._message(channel_id, {})
        await self.dispatch("INTERACTION_CREATE", payload)

    # What the bot did

    def sent(self, method: str, path: str) -> list[Call]:
        return [c for c in self.calls if c.method == method and c.path.startswith(path)]

    def cards(self, room: int = ROOM) -> list[dict]:
        return [call.body for call in self.sent("POST", f"/channels/{room}/messages")]

    def answers(self) -> list[str]:
        """Texts of the private answers to commands and clicks."""
        bodies = [call.body for call in self.sent("POST", "/interactions/")]
        return [body["data"]["content"] for body in bodies if body["type"] == 4]


async def eventually(condition, timeout: float = 3) -> None:
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


def reply(data: object, status: int = 200) -> web.Response:
    # discord.py wants this exact content type, without a charset.
    body = json.dumps(data).encode()
    return web.Response(body=body, status=status, content_type="application/json")


def user(user_id: int, *, bot: bool = False) -> dict:
    name = f"user-{user_id}"
    return {"id": str(user_id), "username": name, "discriminator": "0", "avatar": None, "bot": bot}


def application() -> dict:
    return {
        "id": str(BOT),
        "name": "pomobell",
        "description": "",
        "icon": None,
        "flags": 0,
        "verify_key": "",
        "bot_public": True,
        "bot_require_code_grant": False,
        "owner": user(OWNER),
        "team": None,
        "summary": "",
    }


def role(role_id: int, rights: Permissions) -> dict:
    return {
        "id": str(role_id),
        "name": f"role-{role_id}",
        "permissions": str(rights.value),
        "position": 0 if role_id == EVERYONE_ROLE else 1,
        "color": 0,
        "colors": {"primary_color": 0, "secondary_color": None, "tertiary_color": None},
        "hoist": False,
        "managed": False,
        "mentionable": False,
        "flags": 0,
    }


def voice_state(user_id: int, room: int | None) -> dict:
    flags = ("deaf", "mute", "self_deaf", "self_mute", "self_video", "suppress")
    return {
        "user_id": str(user_id),
        "channel_id": None if room is None else str(room),
        "session_id": f"voice-{user_id}",
        "request_to_speak_timestamp": None,
    } | dict.fromkeys(flags, False)


def option_type(option: str, value: object) -> int:
    if option == "room":
        return CHANNEL
    if isinstance(value, bool):
        return BOOLEAN
    return INTEGER if isinstance(value, int) else STRING


def wire(option: str, value: object) -> object:
    return str(value) if option == "room" else value
