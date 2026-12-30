# pomobell

[![ci](https://github.com/camilbenameur/pomobell/actions/workflows/ci.yml/badge.svg)](https://github.com/camilbenameur/pomobell/actions/workflows/ci.yml)

**Pomodoro timers for Discord voice channels.** Give a voice channel a timer: it starts when somebody walks in, rings at every phase change, and stops at the next one once the room is empty.

- **A bell in the room.** The bot joins the voice channel, rings, sets the channel status ("Focus, round 2 of 4 (25 min)") and leaves.
- **A live card.** One message in the chat of the voice channel shows the phase, the countdown and who was there when it was posted, with Start and Stop buttons. Members are mentioned when the phase changes.
- **Several rooms per server**, each with its own durations.
- **Focus statistics.** Only the time spent in the room during focus phases counts. Totals per member and a leaderboard.
- **Presence check**, off by default: members who give no sign of life are warned, then removed from the room. Entering the room and pressing **I'm here** on the card are the only signs of life: talking or writing is not one.
- **Few permissions.** No Administrator, no privileged intent: the bot cannot read messages.

## Run it

You need a Discord application and [uv](https://docs.astral.sh/uv/), which downloads Python 3.14 if it is missing (if yours may not, add `--python 3.12` or `--python 3.13`, whichever you have, after each `uv run`). FFmpeg is not needed.

1. In the [developer portal](https://discord.com/developers/applications), create an application, then copy the token from **Bot > Reset Token**.
2. Get the code:

   ```bash
   git clone https://github.com/camilbenameur/pomobell && cd pomobell
   cp .env.example .env
   ```

   Open `.env` and write the token after `DISCORD_TOKEN=`.

3. Start the bot, with uv:

   ```bash
   uv run --env-file .env pomobell
   ```

   or with Docker:

   ```bash
   docker compose up -d
   ```

   On Windows on ARM64, use Docker or an x86-64 Python, because the version of davey that the bot needs has no package for that system:

   ```bash
   uv run --python cpython-3.14-windows-x86_64 --env-file .env pomobell
   ```

4. Invite it with this link, after replacing `APPLICATION_ID`:

   ```
   https://discord.com/oauth2/authorize?client_id=APPLICATION_ID&scope=bot+applications.commands&permissions=281474996653056
   ```

5. In your server, join a voice channel, type `/timer create`, then press **Start** on the card that appears in its chat.

## Commands

| Command | Who | What it does |
|---|---|---|
| `/timer create` | Manage Channels | Give a voice channel its timer |
| `/timer edit` | Manage Channels | Change the settings; new durations restart the cycle |
| `/timer delete` | Manage Channels | Remove the timer; focus statistics are kept |
| `/pomodoro start`, `stop` | People in the room, Manage Channels | Same as the buttons of the card |
| `/pomodoro show` | Everyone | Show a timer, to you only |
| `/focus stats` | Everyone | Focus time of a member, last 7 days and total |
| `/focus leaderboard` | Everyone | Top ten of the last 7 days, or of all time |
| `/focus forget` | Everyone | Erase your own focus time in the server |

Settings of `/timer create` and `/timer edit`:

| Option | Default | |
|---|---|---|
| `focus`, `short_break`, `long_break` | 25, 5, 15 | Minutes |
| `rounds` | 4 | Focus phases before the long break |
| `auto_start` | on | Start when somebody enters the empty room |
| `chime` | on | Join the room and ring |
| `ping` | on | Mention the people in the room |
| `presence_rounds` | 0 | Full rounds without a sign of life before the member is removed, with a warning one round earlier (with 1, everybody is asked at every round, 40 people at most). 0 for never |
| `room` | your channel | The voice channel |

## How it works

```
schedule.py   the arithmetic of a timer: which phase, until when, how much focus
store.py      SQLite: timers, focus seconds per member and per day
engine.py     what happens to the timers; synchronous, knows nothing about Discord
bot.py        the Discord client: events go to the engine, its changes are shown
commands.py   slash commands, buttons, permission checks
card.py       every text that members read
bell.py       joining a voice channel and ringing
```

- **A running timer is one number**, the second it started. The current phase is computed from it, so timers do not drift, and a bot that restarts lands in the right phase. If the phase has not changed in the meantime, the restart is silent.
- **The countdown costs nothing.** The card uses Discord's relative timestamps, which each client updates by itself. The bot edits nothing between two phases.
- **The channel is never renamed.** Discord allows about two renames per ten minutes, which a short break exceeds. The channel status has room for the same information.
- **The bell is sent as recorded.** The two sounds are stored as Opus packets, the format Discord plays, so nothing is decoded or encoded at run time. `scripts/make_sounds.py` synthesizes them.
- **The bell waits for the encryption.** Discord voice is end-to-end encrypted: what is sent before the keys are ready is dropped by the listeners, and the first note would be missing.

## Permissions

| Permission | Why |
|---|---|
| View Channel, Connect, Send Messages, Embed Links | The card |
| Connect, Speak, Set Voice Channel Status | The bell and the channel status |
| Move Members | The presence check, and the bell in a voice channel that has a user limit |

With `chime` off the bot does not enter the room, and Discord then asks for Manage Channels to set the status. Without that permission, the status is left alone, after one last silent visit to clear it if `chime` is turned off during a session and the bot can still enter the room.

## Data

The database holds the settings of the timers and, for each member, the number of focus seconds per day. No names, no messages. `/focus forget` erases a member's data in a server, and removing the bot from a server erases everything about it, provided that the bot is running at that moment.

With Docker Compose, the database is `/data/pomobell.db` in the `data` volume, and `POMOBELL_DB` in `.env` is ignored. If you had set it to another file under `/data`, that file is still in the volume: write its path in `compose.yaml` to keep using it.

## Limits

- A bot has one voice connection per server: when several rooms change phase at the same second, they ring one after the other.
- If the bot crashes, the focus time of the phase in progress is lost, up to one phase per member. A normal stop loses nothing.
- The presence check warns at most 40 people per round, the longest silent first. The others are warned, and removed, in later rounds.
- While the bot is cut off from Discord, members are assumed to stay where they were.
- An empty room is only noticed at the next phase change: whoever enters before that joins the phase in progress.
- Days are UTC days.
- One process, one SQLite file. No sharding, which Discord requires from 2,500 servers.
- English only.

## Development

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check .
```

The tests run the real discord.py client against a local stand-in for Discord (`tests/fake_discord.py`). Voice connections are outside its reach.

## License

[MIT](LICENSE). The idea comes from the Pomodoro rooms of [LionBot](https://github.com/StudyLions/StudyLion). This is an independent implementation, with none of its code or assets.
