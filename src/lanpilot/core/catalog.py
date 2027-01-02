"""Bundled knowledge about stock maps: their display names, per game.

The catalogue lives in ``lanpilot/catalog/*.toml``: one table per adapter id, mapping a map
key to the name users know it by (``de_dust2 = "Dust II"``). It only adds names; which maps
a server has still comes from the server, except for games whose protocol cannot list
maps: their adapters take the stock maps from here (``keys()``).

``same_files.toml`` beside them says which games have the very same map file, so that one
picture of the map serves all of them (``games_with_same_map()``).
"""

from __future__ import annotations

import dataclasses
import functools
import re
import tomllib
from collections.abc import Mapping
from importlib import resources

from lanpilot.core.adapters import MapRef

PACKAGE = "lanpilot.catalog"
SAME_FILES = "same_files.toml"
KEY_PATTERN = re.compile(r"[A-Za-z0-9_./-]{1,200}")
MAX_NAME_LENGTH = 100


class CatalogError(Exception):
    """A bundled catalogue file is malformed; this is a bug in LANPilot."""


class Catalog:
    def __init__(self, names: Mapping[str, Mapping[str, str]]) -> None:
        # adapter id -> lower-case map key -> display name
        self._names = {
            adapter_id: {key.lower(): name for key, name in entries.items()}
            for adapter_id, entries in names.items()
        }

    def name(self, adapter_id: str, map_key: str) -> str | None:
        return self._names.get(adapter_id, {}).get(map_key.lower())

    def named(self, adapter_id: str, ref: MapRef) -> MapRef:
        """``ref`` with the catalogue's name, unless the server already gave one."""
        if ref.name:
            return ref
        name = self.name(adapter_id, ref.key)
        return dataclasses.replace(ref, name=name) if name else ref

    def keys(self, adapter_id: str) -> list[str]:
        """The map keys of a game, for games whose protocol cannot list maps."""
        return sorted(self._names.get(adapter_id, {}))

    def games(self) -> list[str]:
        return sorted(self._names)


def parse(text: str, source: str) -> dict[str, dict[str, str]]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise CatalogError(f"{source}: {exc}") from exc
    names: dict[str, dict[str, str]] = {}
    for adapter_id, entries in data.items():
        if not isinstance(entries, dict):
            raise CatalogError(f"{source}: {adapter_id} must be a table")
        for key, name in entries.items():
            if not KEY_PATTERN.fullmatch(key):
                raise CatalogError(f"{source}: [{adapter_id}] {key!r} is not a map key")
            if (
                not isinstance(name, str)
                or not name.strip()
                or len(name) > MAX_NAME_LENGTH
                or not name.isprintable()
            ):
                raise CatalogError(f"{source}: [{adapter_id}] {key} needs a short printable name")
        names.setdefault(adapter_id, {}).update(entries)
    return names


@functools.cache
def load() -> Catalog:
    """The bundled catalogue. Read once per process."""
    names: dict[str, dict[str, str]] = {}
    for entry in sorted(resources.files(PACKAGE).iterdir(), key=lambda item: item.name):
        if entry.name.endswith(".toml") and entry.name != SAME_FILES:
            for adapter_id, entries in parse(entry.read_text("utf-8"), entry.name).items():
                names.setdefault(adapter_id, {}).update(entries)
    return Catalog(names)


def parse_same_files(text: str, source: str) -> dict[tuple[str, str], tuple[str, ...]]:
    """(adapter id, lower-case map key) -> the other games with the same file, in the order
    their pictures are tried."""
    try:
        groups = tomllib.loads(text)["same"]
        others: dict[tuple[str, str], tuple[str, ...]] = {}
        for group in groups:
            games, keys = group["games"], group["maps"]
            if len(set(games)) != len(games) or len(games) < 2:
                raise CatalogError(f"{source}: a group needs two or more different games")
            for key in keys:
                if not KEY_PATTERN.fullmatch(key) or key != key.lower():
                    raise CatalogError(f"{source}: {key!r} is not a lower-case map key")
                for game in games:
                    if (game, key) in others:
                        raise CatalogError(f"{source}: {game} has {key} in two groups")
                    others[game, key] = tuple(other for other in games if other != game)
    except (tomllib.TOMLDecodeError, KeyError, TypeError) as exc:
        raise CatalogError(f"{source}: {exc!r}") from exc
    return others


@functools.cache
def _same_files() -> dict[tuple[str, str], tuple[str, ...]]:
    return parse_same_files((resources.files(PACKAGE) / SAME_FILES).read_text("utf-8"), SAME_FILES)


def games_with_same_map(adapter_id: str, map_key: str) -> tuple[str, ...]:
    """Other games whose file of this map is identical, not merely named alike."""
    return _same_files().get((adapter_id, map_key.strip().lower()), ())
