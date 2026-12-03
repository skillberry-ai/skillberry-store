"""Refresh vNFS and vMCP servers when the skill they serve changes.

docs/update-channel.md §11.4. Content events tell us *which* servers may be
affected; each affected server then runs its venue's ``reconcile``, which
compares a digest of what the server should serve with what it serves and does
nothing when they match (§11.5). A periodic sweep reconciles every server, as a
safety net for changes that emit no event (§11.4, L5).

Handlers are registered by :func:`register_follow_handlers`, which the server
calls right after ``initialize_services`` and **before** the plugin loader is
constructed. The loader attributes handlers to plugins by diffing the handler
registry around plugin import, so handlers registered earlier stay unowned:
they always run, with no ambient subject. They therefore read through object
handlers and services directly, never through ``StoreAPI``.
"""

from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Protocol, Set, Tuple

logger = logging.getLogger(__name__)

RECONCILE_INTERVAL_ENV = "SBS_FOLLOW_RECONCILE_INTERVAL"
DEFAULT_RECONCILE_INTERVAL = 60.0


class FollowVenue(Protocol):
    """What the coordinator needs from a venue's service (vNFS, vMCP)."""

    def reconcile(self, uuid: str) -> str:
        """Bring one server up to date; return the result label (§11.5)."""

    def follow_targets(self, names: Set[str], served_uuids: Set[str]) -> List[str]:
        """UUIDs of the servers that follow one of ``names`` or serve one of
        ``served_uuids``."""

    def all_server_uuids(self) -> List[str]:
        """UUIDs of every runtime server (for the sweep)."""


@dataclass
class _ServerState:
    running: bool = False
    dirty: bool = False


@dataclass
class FollowCoordinator:
    """Maps content events to affected servers and runs their reconciles.

    **Coalescing.** An import emits several events. Per server, at most one
    reconcile runs at a time and at most one more is queued: an event that
    arrives while a reconcile is running only marks the server dirty, and the
    running loop reconciles once more when it finishes. The digest comparison
    makes the extra pass cheap when nothing changed.
    """

    venues: Dict[str, FollowVenue]
    skills_handler: Any = None
    tools_handler: Any = None
    snippets_handler: Any = None
    _state: Dict[Tuple[str, str], _ServerState] = field(default_factory=dict)
    _tasks: Set[asyncio.Task] = field(default_factory=set)

    # ------------------------------------------------------------------
    # Finding affected servers (§11.4 table)
    # ------------------------------------------------------------------

    def _skill_name(self, uuid: str) -> Optional[str]:
        if self.skills_handler is None:
            return None
        try:
            return self.skills_handler.read_dict(uuid).get("name")
        except Exception:
            return None

    def _skills_using(self, handler: Any, uuid: str) -> Set[str]:
        """UUIDs of the skills that reference the tool or snippet ``uuid``."""
        if handler is None:
            return set()
        try:
            dependents = handler.dependency_manager.get_dependents(uuid)
        except Exception:
            return set()
        return {ref_uuid for ref_type, ref_uuid in dependents if ref_type == "skill"}

    def affected(self, event: str, uuid: str) -> List[Tuple[str, str]]:
        """``(venue, server_uuid)`` pairs an event may affect.

        - ``content_added:skill`` / ``content_updated:skill`` *u*: followers of
          ``name(u)``, plus any server serving *u*. An update covers an in-place
          edit and a rename (the follower of the old name serves *u*, so it is
          reconciled and sees ``skill_not_found``).
        - ``content_deleted:skill`` *u*: servers serving *u* (R4). The record is
          gone, so these are found by served UUID, not by name.
        - ``content_updated:tool`` / ``content_updated:snippet`` *t*: servers
          serving a skill that references *t* (A2; removable once in-place
          updates are gone).
        """
        names: Set[str] = set()
        served: Set[str] = set()
        if event in ("content_added:skill", "content_updated:skill"):
            name = self._skill_name(uuid)
            if name:
                names.add(name)
            served.add(uuid)
        elif event == "content_deleted:skill":
            served.add(uuid)
        elif event == "content_updated:tool":
            served |= self._skills_using(self.tools_handler, uuid)
        elif event == "content_updated:snippet":
            served |= self._skills_using(self.snippets_handler, uuid)
        if not names and not served:
            return []
        pairs: List[Tuple[str, str]] = []
        for venue_name, venue in self.venues.items():
            try:
                targets = venue.follow_targets(names, served)
            except Exception as e:
                logger.error(f"Finding {venue_name} servers affected by {event}: {e}")
                continue
            pairs.extend((venue_name, target) for target in targets)
        return pairs

    # ------------------------------------------------------------------
    # Running reconciles
    # ------------------------------------------------------------------

    async def reconcile(self, venue_name: str, uuid: str) -> None:
        """Reconcile one server, coalescing with any reconcile already running."""
        key = (venue_name, uuid)
        state = self._state.setdefault(key, _ServerState())
        if state.running:
            state.dirty = True
            return
        state.running = True
        try:
            while True:
                state.dirty = False
                venue = self.venues[venue_name]
                try:
                    # Exporting and writing files block: run off the loop.
                    await asyncio.to_thread(venue.reconcile, uuid)
                except Exception as e:
                    logger.error(f"Reconcile of {venue_name} server {uuid} failed: {e}")
                if not state.dirty:
                    break
        finally:
            state.running = False
            self._state.pop(key, None)

    async def handle(self, event: str, uuid: str) -> None:
        """Reconcile every server ``event`` on ``uuid`` may affect."""
        pairs = self.affected(event, uuid)
        if pairs:
            logger.debug(f"{event} {uuid}: reconciling {pairs}")
            await asyncio.gather(*(self.reconcile(v, u) for v, u in pairs))

    async def sweep(self) -> int:
        """Reconcile every runtime server once; return how many were scheduled."""
        pairs: List[Tuple[str, str]] = []
        for venue_name, venue in self.venues.items():
            try:
                pairs.extend((venue_name, u) for u in venue.all_server_uuids())
            except Exception as e:
                logger.error(f"Listing {venue_name} servers for the sweep: {e}")
        if pairs:
            await asyncio.gather(*(self.reconcile(v, u) for v, u in pairs))
        return len(pairs)

    async def run_sweeps(self, interval: float) -> None:
        """Sweep every ``interval`` seconds until cancelled; ``0`` disables."""
        if interval <= 0:
            logger.info("Skill follow sweep disabled (interval 0)")
            return
        logger.info(f"Skill follow sweep every {interval:g}s")
        while True:
            await asyncio.sleep(interval)
            try:
                await self.sweep()
            except asyncio.CancelledError:
                raise
            except Exception as e:  # one failed sweep must not end the task
                logger.error(f"Skill follow sweep failed: {e}")


def reconcile_interval() -> float:
    """``SBS_FOLLOW_RECONCILE_INTERVAL`` in seconds (default 60; ``0`` disables)."""
    raw = os.environ.get(RECONCILE_INTERVAL_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_RECONCILE_INTERVAL
    try:
        value = float(raw)
    except ValueError:
        logger.warning(
            f"Ignoring invalid {RECONCILE_INTERVAL_ENV}={raw!r}; "
            f"using {DEFAULT_RECONCILE_INTERVAL:g}"
        )
        return DEFAULT_RECONCILE_INTERVAL
    return max(value, 0.0)


# The handlers currently registered, so that registering again (a second SBS
# instance in one process, as the tests create) replaces them instead of adding
# a second set bound to stale services.
_registered: List[Tuple[str, Callable]] = []

FOLLOW_EVENTS = (
    "content_added:skill",
    "content_updated:skill",
    "content_deleted:skill",
    "content_updated:tool",
    "content_updated:snippet",
)


def unregister_follow_handlers() -> None:
    """Remove the handlers :func:`register_follow_handlers` added."""
    from skillberry_store.plugins import events

    for event, handler in _registered:
        handlers = events._event_handlers.get(event, [])
        if handler in handlers:
            handlers.remove(handler)
    _registered.clear()


def register_follow_handlers(
    vnfs_service: Optional[FollowVenue] = None,
    vmcp_service: Optional[FollowVenue] = None,
    skills_handler: Any = None,
    tools_handler: Any = None,
    snippets_handler: Any = None,
) -> FollowCoordinator:
    """Subscribe to the content events that can change what a server serves.

    Uses the ``on_content_*`` decorators called as functions. ``emit_event``
    passes the object's UUID as a keyword argument, so each handler has the
    signature ``async def handler(uuid: str)``.

    Returns:
        The coordinator, which the server keeps for the periodic sweep.
    """
    from skillberry_store.modules.object_handler import get_object_handler
    from skillberry_store.plugins.events import (
        on_content_added,
        on_content_deleted,
        on_content_updated,
    )

    venues: Dict[str, FollowVenue] = {}
    if vnfs_service is not None:
        venues["vnfs"] = vnfs_service
    if vmcp_service is not None:
        venues["vmcp"] = vmcp_service
    coordinator = FollowCoordinator(
        venues=venues,
        skills_handler=skills_handler or get_object_handler("skill"),
        tools_handler=tools_handler or get_object_handler("tool"),
        snippets_handler=snippets_handler or get_object_handler("snippet"),
    )

    unregister_follow_handlers()
    decorators = {
        "content_added": on_content_added,
        "content_updated": on_content_updated,
        "content_deleted": on_content_deleted,
    }
    for event in FOLLOW_EVENTS:
        kind, content_type = event.split(":")

        def _make(event_name: str):
            async def handler(uuid: str) -> None:
                await coordinator.handle(event_name, uuid)

            handler.__name__ = f"skill_follow_{event_name.replace(':', '_')}"
            return handler

        handler = _make(event)
        decorators[kind](content_type)(handler)
        _registered.append((event, handler))
    logger.info(f"Skill follow handlers registered for {sorted(venues)}")
    return coordinator
