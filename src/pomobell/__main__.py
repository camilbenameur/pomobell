import asyncio
import contextlib
import os
import signal
import sys

import discord

from pomobell.bot import Pomobell
from pomobell.engine import Engine
from pomobell.store import Store

DEFAULT_DATABASE = "data/pomobell.db"


async def run(token: str, database: str) -> None:
    store = Store(database)
    stopping = asyncio.Event()
    async with Pomobell(Engine(store)) as bot:
        for name in (signal.SIGINT, signal.SIGTERM):
            with contextlib.suppress(NotImplementedError):  # Windows
                asyncio.get_running_loop().add_signal_handler(name, stopping.set)
        running = asyncio.create_task(bot.start(token))
        stopped = asyncio.create_task(stopping.wait())
        await asyncio.wait({running, stopped}, return_when=asyncio.FIRST_COMPLETED)
        stopped.cancel()
        await bot.close()
        await running
    store.close()


def main() -> None:
    token = os.environ.get("DISCORD_TOKEN", "").strip()
    if not token:
        sys.exit("DISCORD_TOKEN is not set. See .env.example.")
    # An empty path would be a temporary database: SQLite drops it at exit.
    database = os.environ.get("POMOBELL_DB", "").strip() or DEFAULT_DATABASE
    discord.utils.setup_logging()
    try:
        asyncio.run(run(token, database))
    except discord.LoginFailure:
        sys.exit("Discord refused DISCORD_TOKEN. Reset it in the developer portal.")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
