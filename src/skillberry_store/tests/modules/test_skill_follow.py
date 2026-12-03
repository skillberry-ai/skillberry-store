"""Unit tests for the skill follow coordinator (docs/update-channel.md §11.4).

The venues are fakes: these tests are about which servers an event reaches,
how a burst coalesces, and the sweep. Each venue's ``reconcile`` itself is
tested in the service tests.
"""

import asyncio
import threading
import time
from unittest.mock import MagicMock

import pytest

from skillberry_store.modules import skill_follow
from skillberry_store.modules.dependency_manager import DependencyManager
from skillberry_store.modules.skill_follow import (
    FOLLOW_EVENTS,
    FollowCoordinator,
    reconcile_interval,
    register_follow_handlers,
    unregister_follow_handlers,
)


class FakeVenue:
    """Servers as ``uuid -> (followed name or None, served uuid)``."""

    def __init__(self, servers, delay: float = 0.0):
        self.servers = servers
        self.delay = delay
        self.calls = []
        self._lock = threading.Lock()

    def follow_targets(self, names, served_uuids):
        return [
            uuid
            for uuid, (name, served) in self.servers.items()
            if (name is not None and name in names) or served in served_uuids
        ]

    def all_server_uuids(self):
        return list(self.servers)

    def reconcile(self, uuid):
        if self.delay:
            time.sleep(self.delay)
        with self._lock:
            self.calls.append(uuid)
        return "noop"


def _skills(names):
    h = MagicMock()
    h.read_dict.side_effect = lambda u: {"uuid": u, "name": names[u]}
    return h


def _coordinator(venues, skill_names=None, tools=None, snippets=None):
    return FollowCoordinator(
        venues=venues,
        skills_handler=_skills(skill_names or {}),
        tools_handler=tools,
        snippets_handler=snippets,
    )


@pytest.fixture()
def venues():
    vnfs = FakeVenue(
        {
            "f-pdf": ("pdf", "pdf-v1"),  # follows pdf, serves v1
            "p-pdf-v1": (None, "pdf-v1"),  # pinned to v1
            "f-docx": ("docx", "docx-v1"),
            "empty": (None, None),
        }
    )
    vmcp = FakeVenue({"m-pdf": ("pdf", "pdf-v1"), "m-docx": (None, "docx-v1")})
    return {"vnfs": vnfs, "vmcp": vmcp}


def test_a_new_version_reaches_followers_of_its_name(venues):
    c = _coordinator(venues, {"pdf-v2": "pdf"})
    assert sorted(c.affected("content_added:skill", "pdf-v2")) == [
        ("vmcp", "m-pdf"),
        ("vnfs", "f-pdf"),
    ]


def test_an_in_place_update_reaches_followers_and_servers_serving_it(venues):
    c = _coordinator(venues, {"pdf-v1": "pdf"})
    assert sorted(c.affected("content_updated:skill", "pdf-v1")) == [
        ("vmcp", "m-pdf"),
        ("vnfs", "f-pdf"),
        ("vnfs", "p-pdf-v1"),
    ]


def test_a_rename_reaches_the_follower_of_the_old_name(venues):
    # pdf-v1 is renamed to "pdf2": the follower of "pdf" serves it, so it is
    # reconciled (and will see skill_not_found).
    c = _coordinator(venues, {"pdf-v1": "pdf2"})
    assert ("vnfs", "f-pdf") in c.affected("content_updated:skill", "pdf-v1")


def test_a_deletion_reaches_servers_serving_it_by_uuid(venues):
    # The record is gone, so the name cannot be read: only served UUID matters.
    skills = MagicMock()
    skills.read_dict.side_effect = KeyError("gone")
    c = FollowCoordinator(venues=venues, skills_handler=skills)
    assert sorted(c.affected("content_deleted:skill", "pdf-v1")) == [
        ("vmcp", "m-pdf"),
        ("vnfs", "f-pdf"),
        ("vnfs", "p-pdf-v1"),
    ]
    skills.read_dict.assert_not_called()


def test_a_member_edit_reaches_servers_serving_a_skill_that_uses_it(venues):
    tools = MagicMock()
    tools.dependency_manager = DependencyManager()
    tools.dependency_manager.add("skill", "docx-v1", ["tool-1"])
    tools.dependency_manager.add("tool", "tool-9", ["tool-1"])  # tool->tool: ignored
    snippets = MagicMock()
    snippets.dependency_manager = DependencyManager()
    snippets.dependency_manager.add("skill", "pdf-v1", ["snip-1"])
    c = _coordinator(venues, tools=tools, snippets=snippets)
    assert sorted(c.affected("content_updated:tool", "tool-1")) == [
        ("vmcp", "m-docx"),
        ("vnfs", "f-docx"),
    ]
    assert sorted(c.affected("content_updated:snippet", "snip-1")) == [
        ("vmcp", "m-pdf"),
        ("vnfs", "f-pdf"),
        ("vnfs", "p-pdf-v1"),
    ]


def test_an_unrelated_event_reaches_nothing(venues):
    c = _coordinator(venues, {"x-v1": "x"})
    assert c.affected("content_added:skill", "x-v1") == []
    assert c.affected("content_added:tool", "t") == []


def test_a_burst_of_events_coalesces_into_at_most_two_reconciles(venues):
    vnfs = FakeVenue({"f-pdf": ("pdf", "pdf-v1")}, delay=0.2)
    c = _coordinator({"vnfs": vnfs}, {"pdf-v2": "pdf"})

    async def burst():
        await asyncio.gather(
            *(c.handle("content_added:skill", "pdf-v2") for _ in range(20))
        )

    asyncio.run(burst())
    assert vnfs.calls == ["f-pdf", "f-pdf"]


def test_an_event_after_a_reconcile_finished_runs_again(venues):
    vnfs = FakeVenue({"f-pdf": ("pdf", "pdf-v1")})
    c = _coordinator({"vnfs": vnfs}, {"pdf-v2": "pdf"})

    async def twice():
        await c.handle("content_added:skill", "pdf-v2")
        await c.handle("content_added:skill", "pdf-v2")

    asyncio.run(twice())
    assert vnfs.calls == ["f-pdf", "f-pdf"]


def test_servers_reconcile_concurrently_but_each_one_at_a_time():
    vnfs = FakeVenue({"a": ("pdf", None), "b": ("pdf", None)}, delay=0.2)
    c = _coordinator({"vnfs": vnfs}, {"pdf-v2": "pdf"})
    start = time.monotonic()
    asyncio.run(c.handle("content_added:skill", "pdf-v2"))
    assert sorted(vnfs.calls) == ["a", "b"]
    assert time.monotonic() - start < 0.39


def test_a_failing_reconcile_is_logged_and_does_not_propagate(caplog):
    venue = FakeVenue({"a": ("pdf", None)})
    venue.reconcile = MagicMock(side_effect=RuntimeError("boom"))
    c = _coordinator({"vnfs": venue}, {"pdf-v2": "pdf"})
    asyncio.run(c.handle("content_added:skill", "pdf-v2"))
    assert "boom" in caplog.text


def test_the_sweep_reconciles_every_server(venues):
    c = _coordinator(venues)
    assert asyncio.run(c.sweep()) == 6
    assert sorted(venues["vnfs"].calls) == ["empty", "f-docx", "f-pdf", "p-pdf-v1"]
    assert sorted(venues["vmcp"].calls) == ["m-docx", "m-pdf"]


def test_run_sweeps_repeats_until_cancelled(venues):
    c = _coordinator(venues)

    async def run():
        task = asyncio.create_task(c.run_sweeps(0.05))
        await asyncio.sleep(0.18)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    assert len(venues["vnfs"].calls) >= 4 * 2


def test_an_interval_of_zero_disables_the_sweep(venues):
    c = _coordinator(venues)
    asyncio.run(asyncio.wait_for(c.run_sweeps(0), timeout=1))
    assert venues["vnfs"].calls == []


@pytest.mark.parametrize(
    "raw, expected",
    [(None, 60.0), ("", 60.0), ("15", 15.0), ("0", 0.0), ("-3", 0.0), ("x", 60.0)],
)
def test_reconcile_interval(monkeypatch, raw, expected):
    if raw is None:
        monkeypatch.delenv(skill_follow.RECONCILE_INTERVAL_ENV, raising=False)
    else:
        monkeypatch.setenv(skill_follow.RECONCILE_INTERVAL_ENV, raw)
    assert reconcile_interval() == expected


def test_register_subscribes_once_and_dispatches(venues):
    from skillberry_store.plugins import events

    try:
        register_follow_handlers(
            venues["vnfs"],
            venues["vmcp"],
            skills_handler=_skills({"pdf-v2": "pdf"}),
            tools_handler=MagicMock(),
            snippets_handler=MagicMock(),
        )
        # A second registration replaces the first rather than doubling up.
        coordinator = register_follow_handlers(
            venues["vnfs"],
            venues["vmcp"],
            skills_handler=_skills({"pdf-v2": "pdf"}),
            tools_handler=MagicMock(),
            snippets_handler=MagicMock(),
        )
        for event in FOLLOW_EVENTS:
            ours = [
                h
                for h in events._event_handlers.get(event, [])
                if h.__name__.startswith("skill_follow_")
            ]
            assert len(ours) == 1, event
        assert set(coordinator.venues) == {"vnfs", "vmcp"}

        async def emit_and_wait():
            events.emit_content_added("skill", "pdf-v2")
            await asyncio.gather(*list(events._background_tasks))

        asyncio.run(emit_and_wait())
        assert venues["vnfs"].calls == ["f-pdf"]
        assert venues["vmcp"].calls == ["m-pdf"]
    finally:
        unregister_follow_handlers()
    for event in FOLLOW_EVENTS:
        assert not [
            h
            for h in events._event_handlers.get(event, [])
            if h.__name__.startswith("skill_follow_")
        ]
