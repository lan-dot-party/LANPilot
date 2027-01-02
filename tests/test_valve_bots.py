"""Bots of Counter-Strike, Condition Zero, Team Fortress 2 and Jabroni Brawl over RCON, against the
simulators."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import pytest
from pydantic import SecretStr

from lanpilot.core.adapters import (
    BotMode,
    BotSettings,
    Capability,
    CommandRejectedError,
    MapRef,
    ProtocolError,
)
from lanpilot.core.adapters.registry import load_registry
from lanpilot.games.valve.common import RconBots, variable_value
from lanpilot.testing.goldsrc import GoldSrcSimulator
from lanpilot.testing.source import SourceSimulator
from lanpilot.testing.source_modes import JabroniBrawlSimulator
from lanpilot.testing.valve_bots import BotCommands

PASSWORD = "rcon-s3cret"
WITH_BOTS = ["css", "csgo", "cs2", "tf2", "tf2c", "jbep3", "czero"]


def simulator(game: str) -> Any:
    if game == "czero":
        return GoldSrcSimulator(password=PASSWORD, folder="czero", game="Condition Zero", app_id=80)
    if game == "tf2":
        identity = ("tf", "Team Fortress", 440, "11138802")
        return SourceSimulator(password=PASSWORD, game="css", identity=identity)
    if game == "jbep3":
        return JabroniBrawlSimulator(password=PASSWORD)
    if game == "tf2c":
        identity = ("tf2classified", "Team Fortress", 0, "5208")
        return SourceSimulator(password=PASSWORD, game="css", identity=identity)
    return SourceSimulator(password=PASSWORD, game=game)  # type: ignore[arg-type]


@asynccontextmanager
async def running(game: str) -> AsyncIterator[tuple[Any, BotCommands, Any]]:
    """A server with one person and no bots, and the adapter for it."""
    adapter_class = load_registry().get(game)
    assert adapter_class is not None and issubclass(adapter_class, RconBots)
    async with simulator(game) as server:
        bots: BotCommands = server.bot_commands
        bots.roster[:] = [player for player in bots.roster if not player.bot]
        while len(bots.roster) > 1:
            bots.roster.pop()
        adapter = adapter_class(
            adapter_class.connection_schema.model_validate(
                {"host": "127.0.0.1", "port": server.port, "rcon_password": SecretStr(PASSWORD)}
            )
        )
        try:
            yield server, bots, adapter
        finally:
            await adapter.close()


def test_games_with_bots() -> None:
    """Counter-Strike 1.6 has none: its server registers no bot variables (measured)."""
    with_bots = {
        adapter.id for adapter in load_registry().all() if Capability.BOTS in adapter.capabilities
    }
    assert set(WITH_BOTS) <= with_bots
    assert with_bots.isdisjoint({"cs16", "hldm", "tfc", "dod", "opfor", "dods", "hl2dm"})
    # The Specialists, Action Half-Life and Vampire Slayer have bots, but none ever joined.
    assert with_bots.isdisjoint({"ts", "ahl", "vs"})


@pytest.mark.parametrize(
    ("answer", "name", "value"),
    [
        ('"bot_quota" = "0"\n game notify replicated\n - The number of bots.\n', "bot_quota", "0"),
        ('"bot_quota" = "5" ( def. "0" )\n game notify replicated\n', "bot_quota", "5"),
        ('"bot_quota" = "10" game replicated     - The number of bots.\n', "bot_quota", "10"),
        ("bot_quota_mode = fill\n", "bot_quota_mode", "fill"),
        ("sv_auto_adjust_bot_difficulty = true\n", "sv_auto_adjust_bot_difficulty", "true"),
        ('"bot_quota" is "4"\n', "bot_quota", "4"),
        ('L 12/27/2026: x\n"bot_quota" is "4"\n', "bot_quota", "4"),
        ('"bot_quota" = ""\n', "bot_quota", ""),
        ('"bot_quota_mode" = "fill"\n', "bot_quota", None),
        ('Unknown command "bot_quota"\n', "bot_quota", None),
        ("", "bot_quota", None),
    ],
)
def test_variables_are_read(answer: str, name: str, value: str | None) -> None:
    assert variable_value(answer, name) == value


@pytest.mark.parametrize("game", ["css", "csgo", "cs2", "tf2"])
async def test_filling_up_counts_people(game: str) -> None:
    async with running(game) as (_, bots, adapter):
        await adapter.set_bots(BotSettings(4, BotMode.FILL, "2"))
        assert len(bots.bots) == 3  # and one person

        await adapter.set_bots(BotSettings(4, BotMode.FIXED, "2"))
        assert len(bots.bots) == 4
        assert await adapter.read_bots() == BotSettings(4, BotMode.FIXED, "2")


@pytest.mark.parametrize("game", WITH_BOTS)
async def test_a_new_difficulty_replaces_the_bots(game: str) -> None:
    async with running(game) as (_, bots, adapter):
        await adapter.set_bots(BotSettings(3, BotMode.FIXED, "0"))
        first = [bot.userid for bot in bots.bots]
        assert [bot.skill for bot in bots.bots] == [0, 0, 0]

        await adapter.set_bots(BotSettings(3, BotMode.FIXED, "3"))
        assert [bot.skill for bot in bots.bots] == [3, 3, 3]
        second = [bot.userid for bot in bots.bots]
        assert set(first).isdisjoint(second)

        # The same difficulty with another number leaves the ones that play alone.
        await adapter.set_bots(BotSettings(4, BotMode.FIXED, "3"))
        assert [bot.userid for bot in bots.bots][:3] == second

        await adapter.set_bots(BotSettings(0, BotMode.FIXED, "3"))
        assert bots.bots == []
        assert len(bots.roster) == 1  # the person stays


async def test_condition_zero_has_only_a_fixed_number() -> None:
    async with running("czero") as (server, _, adapter):
        assert adapter.bot_options.modes == (BotMode.FIXED,)
        await adapter.set_bots(BotSettings(2, BotMode.FIXED, "1"))
        assert not any("quota_mode" in command for command in server.commands)


@pytest.mark.parametrize("game", ["csgo", "cs2"])
async def test_the_game_no_longer_adapts_the_bots(game: str) -> None:
    async with running(game) as (_, bots, adapter):
        # While it does, the difficulty is only where the bots start from.
        assert (await adapter.read_bots()).level is None

        bots.run("bot_quota", "4")
        first = [bot.userid for bot in bots.bots]
        await adapter.set_bots(BotSettings(3, BotMode.FILL, "1"))

        assert bots.adapt is False
        # Replaced, although the number for new bots was the same already.
        assert set(first).isdisjoint(bot.userid for bot in bots.bots)
        assert await adapter.read_bots() == BotSettings(3, BotMode.FILL, "1")


@pytest.mark.parametrize("game", ["csgo", "cs2"])
async def test_the_game_mode_sets_the_bots_with_every_map(game: str) -> None:
    async with running(game) as (_, _, adapter):
        await adapter.set_bots(BotSettings(3, BotMode.FIXED, "3"))
        await adapter.change_map(MapRef("de_nuke"))

        assert await adapter.read_bots() == BotSettings(10, BotMode.FILL, "1")


@pytest.mark.parametrize("game", ["css", "tf2", "czero"])
async def test_other_games_keep_the_values(game: str) -> None:
    async with running(game) as (_, _, adapter):
        await adapter.set_bots(BotSettings(3, BotMode.FIXED, "3"))
        await adapter.change_map(MapRef("de_nuke"))

        assert await adapter.read_bots() == BotSettings(3, BotMode.FIXED, "3")


async def test_values_lanpilot_does_not_offer_are_shown_as_unknown() -> None:
    async with running("css") as (_, bots, adapter):
        bots.values.update(quota_mode="match", quota="2", difficulty="7")
        assert await adapter.read_bots() == BotSettings(2, None, None)
        bots.values.update(quota="many")
        assert (await adapter.read_bots()).count == 0


async def test_a_server_without_the_variables_is_reported() -> None:
    async with running("css") as (server, _, adapter):
        server.bot_commands = None
        with pytest.raises(ProtocolError, match="bot_quota"):
            await adapter.read_bots()


@pytest.mark.parametrize(
    "settings",
    [
        BotSettings(3, None, "1"),
        BotSettings(3, BotMode.FILL, None),
        BotSettings(3, BotMode.FILL, "1; quit"),
    ],
)
async def test_nothing_unchecked_becomes_a_command(settings: BotSettings) -> None:
    async with running("css") as (server, _, adapter):
        with pytest.raises(CommandRejectedError):
            await adapter.set_bots(settings)
        assert server.commands == []
