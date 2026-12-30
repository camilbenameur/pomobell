import discord
import pytest

from pomobell import __main__ as entry


@pytest.mark.parametrize("value", ["", "  "])
def test_an_empty_database_path_means_the_default_one(monkeypatch, value):
    used = []

    async def run(token: str, database: str) -> None:
        used.append(database)

    monkeypatch.setattr(entry, "run", run)
    monkeypatch.setattr(discord.utils, "setup_logging", lambda: None)
    monkeypatch.setenv("DISCORD_TOKEN", "token")
    monkeypatch.setenv("POMOBELL_DB", value)
    entry.main()
    assert used == [entry.DEFAULT_DATABASE]
