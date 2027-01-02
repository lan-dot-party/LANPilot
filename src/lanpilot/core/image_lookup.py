"""Finding map images online: the chain of sources, remembered misses, a background queue.

The sources configured in ``images.sources`` are asked in order; the first image that can
be fetched and processed is stored like an upload (``MapImageIndex.store``) with the
source's id as provider. Maps no source had an image for are remembered in
``map_image_misses`` so they are not asked about with every poll, and so is an image an
administrator removed, so it does not come straight back. Maps LANPilot brings a picture
along for are never looked up, nor are maps that show the picture of another game.

How hard to try depends on who asks (``Reach``): LANPilot itself asks for the current map of
every server and, after it has read a map list, for all maps of that list, and respects every
remembered miss; "fetch missing images" asks again for maps that were not found before; a
request for one map asks in any case. The current maps and single requests go first.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import itertools
import json
import logging
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from lanpilot import __version__
from lanpilot.config import ImageSettings
from lanpilot.core import catalog, image_sources
from lanpilot.core.adapters import MapRef
from lanpilot.core.adapters.registry import AdapterRegistry
from lanpilot.core.image_sources import Fetcher, FetchError, ImageSource
from lanpilot.core.map_images import (
    ImageError,
    MapImageIndex,
    images_directory,
    normalise_key,
    picture_of,
)
from lanpilot.db.base import utcnow
from lanpilot.db.models import AppSetting, MapImageMiss

logger = logging.getLogger(__name__)

REASON_NOT_FOUND = "not_found"
REASON_REMOVED = "removed"
WAYS_SETTING = "image_lookup.ways"  # key in app_settings
RETRY_AFTER_FAILURE_SECONDS = 600.0
# The poll reports the current map every few seconds. After a lookup found nothing, or a
# remembered miss applied, it is not queued again for this long (memory only).
QUIET_AFTER_MISS_SECONDS = 3600.0
# Maps the lookup remembers not to ask for again soon; expired ones are dropped beyond this.
MAX_REMEMBERED = 10_000
PAUSE_SECONDS = 0.5  # between two maps, to be gentle with the sources
# After this many lookups in a row that reached no source, LANPilot assumes that there is no
# internet, as at some LAN parties, and tries only one map every OFFLINE_PAUSE_SECONDS.
FAILURES_WHEN_OFFLINE = 3
OFFLINE_PAUSE_SECONDS = 60.0
# While idle, the index is read again this often: "lanpilot images prefetch" stores images
# from another process.
RELOAD_SECONDS = 60.0
MAX_QUEUE = 10_000


class Reach(StrEnum):
    AUTOMATIC = "automatic"  # the current map of a polled server
    BACKGROUND = "background"  # the other maps of a server's list
    MISSING = "missing"  # an administrator asked for all missing images
    ONE = "one"  # an administrator asked for this map


#: What is looked up before everything else: somebody looks at the server right now.
FIRST = frozenset({Reach.AUTOMATIC, Reach.ONE})


class Outcome(StrEnum):
    FOUND = "found"
    NOT_FOUND = "not_found"
    FAILED = "failed"  # a source could not be reached; worth trying again later
    SKIPPED = "skipped"  # there is an image already, or a remembered miss applies


@dataclass(frozen=True)
class Wanted:
    adapter_id: str
    lookup: Mapping[str, str]
    ref: MapRef
    reach: Reach

    @property
    def key(self) -> tuple[str, str]:
        """Images belong to a game (adapter id) and a lower-case map key."""
        return self.adapter_id, normalise_key(self.ref.key)


class ImageLookup:
    def __init__(
        self,
        settings: ImageSettings,
        *,
        index: MapImageIndex,
        sessionmaker: async_sessionmaker[AsyncSession],
        data_dir: Path,
        registry: AdapterRegistry,
        sources: Mapping[str, ImageSource] | None = None,
        fetcher: Callable[[frozenset[str]], Fetcher] | None = None,
        pause_seconds: float = PAUSE_SECONDS,
        on_found: Callable[[], None] | None = None,
    ) -> None:
        self._settings = settings
        self._index = index
        self._sessionmaker = sessionmaker
        self._data_dir = data_dir
        self._registry = registry
        available = image_sources.SOURCES if sources is None else sources
        self._sources = [available[name] for name in settings.sources if name in available]
        self._fetcher = fetcher
        self._pause = pause_seconds
        self.on_found = on_found
        # Map -> monotonic time before which the poll does not queue it again.
        self._not_before: dict[tuple[str, str], float] = {}
        # (0 for FIRST, 1 for the rest; running number; what is wanted)
        self._queue: asyncio.PriorityQueue[tuple[int, int, Wanted]] = asyncio.PriorityQueue(
            MAX_QUEUE
        )
        self._numbers = itertools.count()
        self._queued: dict[tuple[str, str], int] = {}  # map -> its best place in the queue
        self._task: asyncio.Task[None] | None = None

    @property
    def enabled(self) -> bool:
        return self._settings.online and bool(self._sources)

    @property
    def hosts(self) -> frozenset[str]:
        return frozenset().union(*(source.hosts for source in self._sources))

    # --- queue -------------------------------------------------------------------------

    def start(self) -> None:
        if self.enabled and self._task is None:
            self._task = asyncio.create_task(self._work(), name="map image lookup")

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    def open_fetcher(self) -> Fetcher:
        """A fetcher limited to the hosts of the configured sources."""
        factory = image_sources.Fetcher if self._fetcher is None else self._fetcher
        return factory(self.hosts)

    def want(self, adapter_id: str, ref: MapRef, reach: Reach = Reach.AUTOMATIC) -> bool:
        """Queue a lookup for a map of the given game. Cheap; returns whether it was queued."""
        adapter = self._registry.get(adapter_id)
        if not self.enabled or adapter is None:
            return False
        wanted = Wanted(adapter_id, adapter.image_lookup, ref, reach)
        place = 0 if reach in FIRST else 1
        if self._queued.get(wanted.key, 2) <= place or self._has_image(wanted):
            return False
        now = time.monotonic()
        automatic = reach in (Reach.AUTOMATIC, Reach.BACKGROUND)
        if automatic and self._not_before.get(wanted.key, 0) > now:
            return False
        if len(self._not_before) > MAX_REMEMBERED:
            self._not_before = {
                key: until for key, until in self._not_before.items() if until > now
            }
        try:
            self._queue.put_nowait((place, next(self._numbers), wanted))
        except asyncio.QueueFull:
            return False
        self._queued[wanted.key] = place
        return True

    def want_listed(self, adapter_id: str, refs: Iterable[MapRef]) -> int:
        """Queue the maps of a server's list that people can play, behind the current ones."""
        adapter = self._registry.get(adapter_id)
        if adapter is None:
            return 0
        playable = [ref for ref in refs if adapter.playable(ref.key)]
        return self.want_all(adapter_id, playable, Reach.BACKGROUND)

    def want_all(self, adapter_id: str, refs: Iterable[MapRef], reach: Reach) -> int:
        return sum(self.want(adapter_id, ref, reach) for ref in refs)

    async def _work(self) -> None:
        failures = 0
        async with self.open_fetcher() as fetcher:
            while True:
                try:
                    async with asyncio.timeout(RELOAD_SECONDS):
                        _, _, wanted = await self._queue.get()
                except TimeoutError:
                    await self._reload_index()
                    continue
                if wanted.key not in self._queued:
                    continue  # it was moved to the front and is done
                try:
                    outcome = await self.lookup(fetcher, wanted)
                except Exception:
                    logger.exception("looking up an image for %s failed", wanted.ref.key)
                    outcome = Outcome.FAILED
                finally:
                    self._queued.pop(wanted.key, None)
                if outcome is Outcome.FOUND and self.on_found is not None:
                    self.on_found()
                if outcome in (Outcome.NOT_FOUND, Outcome.SKIPPED):
                    self._not_before[wanted.key] = time.monotonic() + QUIET_AFTER_MISS_SECONDS
                if outcome is Outcome.FAILED and wanted.reach is Reach.BACKGROUND:
                    # Nobody asks for it again before the next start: back to the end.
                    self._not_before.pop(wanted.key, None)
                    self.want(wanted.adapter_id, wanted.ref, wanted.reach)
                if outcome is not Outcome.SKIPPED:
                    failures = failures + 1 if outcome is Outcome.FAILED else 0
                    offline = failures >= FAILURES_WHEN_OFFLINE
                    await asyncio.sleep(OFFLINE_PAUSE_SECONDS if offline else self._pause)

    async def _reload_index(self) -> None:
        async with self._sessionmaker() as db:
            changed = await self._index.load(db)
        if changed and self.on_found is not None:
            self.on_found()

    # --- one lookup --------------------------------------------------------------------

    async def lookup(self, fetcher: Fetcher, wanted: Wanted) -> Outcome:
        """Ask the sources for one map and store the first usable image."""
        game, key = wanted.key
        if self._has_image(wanted) or await self._remembered_miss(wanted):
            return Outcome.SKIPPED

        stock = catalog.load().name(wanted.adapter_id, wanted.ref.key) is not None
        failed = False
        for source in self._sources:
            if source.custom_maps_only and stock:
                continue
            try:
                url = await source.find(fetcher, wanted.lookup, wanted.ref)
                data = await fetcher.get_image(url) if url else None
            except FetchError as exc:
                logger.info("image source %s: %s", source.id, exc)
                failed = True
                continue
            if url is None or data is None:
                continue
            try:
                async with self._sessionmaker() as db:
                    await self._index.store(
                        db,
                        images_directory(self._data_dir),
                        game,
                        key,
                        data,
                        provider=source.id,
                        source_url=url[:500],
                    )
                    await self._forget_miss(db, game, key)
            except ImageError:
                continue  # not an image after all; try the next source
            logger.info("map image for %s/%s from %s", game, key, source.id)
            return Outcome.FOUND

        if failed:
            self._not_before[wanted.key] = time.monotonic() + RETRY_AFTER_FAILURE_SECONDS
            return Outcome.FAILED
        async with self._sessionmaker() as db:
            await remember_miss(db, game, key, REASON_NOT_FOUND)
            await db.commit()
        return Outcome.NOT_FOUND

    def _has_image(self, wanted: Wanted) -> bool:
        picture = picture_of(self._index, *wanted.key)
        return picture is not None and not picture.of_game

    async def _remembered_miss(self, wanted: Wanted) -> bool:
        if wanted.reach is Reach.ONE:
            return False
        game, key = wanted.key
        async with self._sessionmaker() as db:
            miss = await _miss(db, game, key)
        if miss is None:
            return False
        if miss.reason == REASON_REMOVED:
            return True
        if wanted.reach is Reach.MISSING:
            return False
        return miss.checked_at > utcnow() - timedelta(days=self._settings.retry_days)

    async def _forget_miss(self, db: AsyncSession, game: str, key: str) -> None:
        await db.execute(
            delete(MapImageMiss).where(MapImageMiss.game == game, MapImageMiss.map_key == key)
        )
        await db.commit()


async def _miss(db: AsyncSession, game: str, key: str) -> MapImageMiss | None:
    query = select(MapImageMiss).where(MapImageMiss.game == game, MapImageMiss.map_key == key)
    return (await db.execute(query)).scalar_one_or_none()


async def remember_miss(db: AsyncSession, game: str, map_key: str, reason: str) -> None:
    """Record that no online image is wanted for this map right now. Does not commit."""
    key = normalise_key(map_key)
    miss = await _miss(db, game, key)
    if miss is None:
        miss = MapImageMiss(game=game, map_key=key)
        db.add(miss)
    miss.reason = reason
    miss.checked_at = utcnow()
    await db.flush()


def _ways_to_look(registry: AdapterRegistry, sources: Iterable[str]) -> str:
    """Stands for everything that decides what a lookup can find."""
    games = {item.id: dict(item.image_lookup) for item in registry.all()}
    text = json.dumps([__version__, list(sources), games], sort_keys=True)
    return hashlib.sha256(text.encode()).hexdigest()


async def forget_not_found(
    db: AsyncSession, registry: AdapterRegistry, sources: Iterable[str]
) -> int:
    """Forget every "not found" if there are new ways to look since. Called at start-up: an
    update or another configuration may have brought new sources or identifiers, which deserve
    a chance before ``retry_days`` have passed. A mere restart must not ask the sources for
    hundreds of maps again. Images an administrator removed stay remembered. Commits."""
    ways = _ways_to_look(registry, sources)
    stored = await db.get(AppSetting, WAYS_SETTING)
    if stored is not None and stored.value == ways:
        return 0
    if stored is None:
        db.add(AppSetting(key=WAYS_SETTING, value=ways))
    else:
        stored.value = ways
    result = await db.execute(delete(MapImageMiss).where(MapImageMiss.reason == REASON_NOT_FOUND))
    await db.commit()
    return int(getattr(result, "rowcount", 0) or 0)


async def misses(db: AsyncSession, game: str) -> dict[str, MapImageMiss]:
    rows = (await db.execute(select(MapImageMiss).where(MapImageMiss.game == game))).scalars()
    return {row.map_key: row for row in rows}
