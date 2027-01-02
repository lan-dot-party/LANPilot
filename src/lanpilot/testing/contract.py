"""Contract every game adapter has to fulfil.

Call :func:`check_adapter` from a test with an adapter instance that is connected to a
protocol simulator (or a real server). It exercises exactly the capabilities the adapter
declares and verifies that the rest is refused properly.

    async def test_contract(simulator):
        adapter = MyAdapter(MyConnection(host=simulator.host, port=simulator.port, ...))
        await check_adapter(adapter)
"""

from __future__ import annotations

import html
from collections.abc import Awaitable, Callable, Sequence
from ipaddress import IPv4Network

from lanpilot.core.adapters import (
    BotMode,
    BotSettings,
    Capability,
    CommandList,
    GameAdapter,
    Limits,
    MapRef,
    Player,
    RestartMode,
    Rotation,
    RotationScope,
    RotationStorage,
    ServerStatus,
    UnsupportedError,
    validate_adapter_class,
)
from lanpilot.core.adapters.base import LIMIT_KEY
from lanpilot.core.commands import COMMAND_NAME
from lanpilot.core.rotation import cleaned, same_map, same_order


async def _refuses(adapter: GameAdapter, capability: Capability) -> None:
    nobody = Player(id="1", name="nobody")
    calls: dict[Capability, tuple[Callable[[], Awaitable[object]], ...]] = {
        Capability.MAP_LIST: (adapter.list_maps,),
        Capability.MAP_CHANGE: (lambda: adapter.change_map(MapRef("no_such_map")),),
        Capability.PLAYERS: (adapter.list_players,),
        Capability.KICK: (lambda: adapter.kick(nobody),),
        Capability.BAN: (lambda: adapter.ban(nobody),),
        Capability.CONSOLE: (lambda: adapter.console("status"),),
        Capability.COMMAND_LIST: (adapter.list_commands,),
        Capability.MANUAL_MAPS: (lambda: adapter.look_up_map("no_such_map"),),
        Capability.DISCOVER: (lambda: type(adapter).discover([IPv4Network("127.0.0.1/32")], 0.1),),
        Capability.BOTS: (
            adapter.read_bots,
            lambda: adapter.set_bots(BotSettings(0, BotMode.FILL, "easy")),
        ),
        Capability.LIMITS: (adapter.read_limits, lambda: adapter.set_limits({"time": 10})),
        Capability.CHAT: (lambda: adapter.say("hello"),),
        Capability.ROTATION: (
            adapter.read_rotation,
            lambda: adapter.set_rotation([MapRef("no_such_map")]),
            lambda: adapter.rotation_file([MapRef("no_such_map")], ""),
        ),
    }
    for call in calls.get(capability, ()):
        try:
            await call()
        except UnsupportedError:
            continue
        raise AssertionError(
            f"{capability} is not declared, but the call did not raise UnsupportedError"
        )


async def _check_bots(adapter: GameAdapter, places: int) -> None:
    options = adapter.bot_options
    assert options is not None  # validate_adapter_class() has checked it
    before = await adapter.read_bots()
    assert isinstance(before, BotSettings), "read_bots() must return BotSettings"
    assert before.mode is None or before.mode in options.modes, "read_bots(): unknown mode"
    assert before.level is None or before.level in options.levels, "read_bots(): unknown level"

    most = min(options.max_count, places) if places else options.max_count
    levels = list(options.levels)
    first, last = levels[0], levels[-1]
    wanted = [BotSettings(count, options.modes[0], first) for count in (1, most, 0)]
    wanted += [BotSettings(min(3, most), mode, first) for mode in options.modes]
    wanted += [BotSettings(min(3, most), options.modes[0], level) for level in levels]
    wanted.append(BotSettings(min(2, most), options.modes[-1], last))
    for settings in wanted:
        await adapter.set_bots(settings)
        now = await adapter.read_bots()
        assert now == settings, f"after set_bots({settings}) read_bots() returned {now}"


async def _check_limits(adapter: GameAdapter) -> None:
    before = await adapter.read_limits()
    assert isinstance(before, Limits), "read_limits() must return Limits"
    status = await adapter.query()
    assert before.game_type == (status.game_type or ""), (
        f"read_limits() names the game type {before.game_type!r}, the status {status.game_type!r}"
    )
    keys = [item.key for item in before.fields]
    assert len(keys) == len(set(keys)), "read_limits(): a field appears twice"
    assert all(LIMIT_KEY.fullmatch(key) for key in keys), "read_limits(): bad field key"
    assert set(before.values) == set(keys), "read_limits(): values and fields differ"
    for item in before.fields:
        for value in (
            max(1, item.least),
            max(min(7, item.most), item.least),
            item.most,
            item.least,
        ):
            await adapter.set_limits({item.key: value})
            now = await adapter.read_limits()
            assert now.values[item.key] == value, (
                f"after set_limits({{{item.key!r}: {value}}}) read_limits() returned {now.values}"
            )
        own = before.values[item.key]
        if own is not None and item.least <= own <= item.most:  # also runs on real servers
            await adapter.set_limits({item.key: own})


async def _check_rotation(adapter: GameAdapter, maps: Sequence[MapRef]) -> None:
    storage = adapter.rotation_storage
    assert storage is not None  # validate_adapter_class() has checked it
    before = await adapter.read_rotation()
    assert isinstance(before, Rotation), "read_rotation() must return a Rotation"
    status = await adapter.query()
    expected = status.game_type or ""
    if adapter.rotation_scope is not RotationScope.PER_GAME_TYPE:
        expected = ""
    assert before.game_type == expected, (
        f"read_rotation() names the game type {before.game_type!r} instead of {expected!r}"
    )
    fitting = [
        item
        for item in maps
        if adapter.playable(item.key)
        and adapter.in_rotation(item)
        and (not expected or item.game_type in (None, "", expected))
    ]
    mixed = adapter.rotation_scope is RotationScope.MIXED
    chosen = cleaned(MapRef(i.key, i.name, i.game_type if mixed else None) for i in fitting)[:3]
    assert chosen, "no map of the list fits into a rotation"
    file = await adapter.rotation_file(chosen, before.game_type)
    assert file.name and file.hint, "rotation_file() needs a name and a hint"
    # Trackmania writes file names XML-escaped, the others as they are.
    assert all(html.escape(item.key) in file.text for item in chosen), "rotation_file(): maps lack"
    if storage is RotationStorage.BY_HAND:
        return

    for order, first in ((chosen, 0), (chosen[::-1], len(chosen) - 1), (chosen[:1], 0)):
        await adapter.set_rotation(order, first)
        now = await adapter.read_rotation()
        if storage is not RotationStorage.STEERED:
            assert same_order(order, cleaned(now.maps)), (
                f"after set_rotation({order}) read_rotation() returned {now.maps}"
            )
        if storage is RotationStorage.STEERED or (now.next and adapter.rotation_takes_next):
            assert now.next is not None and same_map(now.next, order[first]), (
                f"{order[first]} should come next, read_rotation() returned {now.next}"
            )
    if before.maps or storage is not RotationStorage.FILE:
        await adapter.set_rotation(cleaned(before.maps), 0, before.source)
        after = await adapter.read_rotation()
        assert same_order(cleaned(before.maps), cleaned(after.maps)), (
            "the server's own rotation did not come back"
        )


async def _check_command_list(adapter: GameAdapter) -> None:
    assert adapter.supports(Capability.CONSOLE), "COMMAND_LIST is of no use without CONSOLE"
    found = await adapter.list_commands()
    assert isinstance(found, CommandList), "list_commands() must return a CommandList"
    assert found.commands, "list_commands() returned no commands"
    names = [item.name for item in found.commands]
    assert all(COMMAND_NAME.fullmatch(name) for name in names), "list_commands(): bad name"
    assert len(names) == len(set(names)), "list_commands() returned duplicate commands"


async def check_adapter(adapter: GameAdapter) -> None:
    """Run the contract checks; raises ``AssertionError`` describing the first violation.

    The checks change the server's state (map, restart), so point the adapter at a
    simulator or a server that is yours to disturb.
    """
    validate_adapter_class(type(adapter))

    status = await adapter.query()
    assert isinstance(status, ServerStatus), "query() must return a ServerStatus"
    assert status.players >= 0, "players must not be negative"
    assert status.max_players >= 0, "max_players must not be negative"
    assert all(
        isinstance(name, str) and isinstance(value, str) for name, value in status.details.items()
    ), "details must map text to text"
    if adapter.supports(Capability.LOAD_STATS):
        assert status.load, "LOAD_STATS is declared, but query() returned no load values"

    maps: list[MapRef] = []
    if adapter.supports(Capability.MAP_LIST):
        maps = list(await adapter.list_maps())
        assert maps, "list_maps() returned no maps"
        assert all(isinstance(item, MapRef) and item.key for item in maps), "maps need a key"
        keys = [(item.key, item.game_type) for item in maps]
        assert len(keys) == len(set(keys)), "list_maps() returned duplicate maps"

        if adapter.supports(Capability.MAP_CHANGE):
            current = status.map.key if status.map else None
            target = next((item for item in maps if item.key != current), maps[0])
            await adapter.change_map(target)
            after = await adapter.query()
            assert after.map is not None and after.map.key == target.key, (
                "after change_map() the status still reports another map"
            )

    for mode, capability in (
        (RestartMode.SOFT, Capability.RESTART_SOFT),
        (RestartMode.HARD, Capability.RESTART_HARD),
    ):
        if adapter.supports(capability):
            await adapter.restart(mode)
        else:
            try:
                await adapter.restart(mode)
            except UnsupportedError:
                pass
            else:
                raise AssertionError(f"restart({mode}) must raise UnsupportedError")

    if adapter.supports(Capability.PLAYERS):
        players = list(await adapter.list_players())
        assert all(isinstance(item, Player) and item.id for item in players), "players need an id"
        ids = [item.id for item in players]
        assert len(ids) == len(set(ids)), "player ids must be unique"

    if adapter.supports(Capability.BOTS):
        await _check_bots(adapter, status.max_players)
    if adapter.supports(Capability.LIMITS):
        await _check_limits(adapter)
    if adapter.supports(Capability.ROTATION):
        await _check_rotation(adapter, maps)
    if adapter.supports(Capability.COMMAND_LIST):
        await _check_command_list(adapter)
    if adapter.supports(Capability.CHAT):
        # Everything an operator can type; the adapter has to make it harmless.
        for message in (
            "hello",
            'a "quote"; quit // $x % \\ | äöü €',
            "x" * adapter.chat_max_length,
        ):
            await adapter.say(message)

    for capability in Capability:
        if not adapter.supports(capability):
            await _refuses(adapter, capability)

    await adapter.close()
    await adapter.close()  # closing twice must be harmless
