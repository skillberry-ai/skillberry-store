import pytest
from unittest.mock import MagicMock, patch
from fastapi import HTTPException
from skillberry_store.services.vmcp_service import VmcpService


def _handler(exists=False):
    h = MagicMock()
    h.object_exists.return_value = exists
    h.get_cache_parent_for_head.return_value = None
    h.resolve_to_uuid_or_error.return_value = "eeee-5555"
    h.read_dict.return_value = {
        "uuid": "eeee-5555", "name": "vm1", "port": 8100,
        "created_at": "2024-01-01T00:00:00+00:00", "parent": None,
        "skill_uuid": None,
    }
    h.list_all_dicts.return_value = [{"uuid": "eeee-5555", "name": "vm1", "port": 8100, "modified_at": "2024-02-01"}]
    return h


def _manager():
    m = MagicMock()
    runtime = MagicMock()
    runtime.port = 8100
    runtime.name = "vm1"
    runtime.description = ""
    runtime.tool_uuids = []
    m.add_server.return_value = runtime
    m.get_server.return_value = runtime
    m.get_server_details.return_value = {"port": 8100}
    return m


def test_create_returns_dict_with_port():
    svc = VmcpService(_handler(), _manager())
    result = svc.create({"name": "vm1", "uuid": None}, env_id="")
    assert "uuid" in result
    assert result["port"] == 8100


def test_create_raises_on_duplicate():
    svc = VmcpService(_handler(exists=True), _manager())
    with pytest.raises(ValueError, match="already exists"):
        svc.create({"name": "vm1", "uuid": None}, env_id="")


def test_list_includes_running_status():
    svc = VmcpService(_handler(), _manager())
    result = svc.list_all()
    # After Phase 3 (vmcp/vnfs) the wrapper was dropped for parity with the
    # other list endpoints — the service now returns a bare list of enriched
    # server dicts, and the current-page enrichment adds ``running``.
    assert isinstance(result, list)
    assert len(result) == 1
    assert result[0]["running"] is True


def test_delete_stops_runtime_and_removes_persistent():
    h = _handler()
    mgr = _manager()
    svc = VmcpService(h, mgr)
    with patch("skillberry_store.services.registry.get_service", return_value=MagicMock()):
        svc.delete("vm1")
    mgr.remove_server.assert_called_once()
    h.delete_object.assert_called_once()


# ── Phase 3 (vmcp/vnfs) — pagination / facets / enrichment ──────────────


def _multi_handler(items):
    h = _handler()
    h.list_all_dicts.return_value = items
    return h


def test_list_all_pagination_envelope():
    items = [
        {"uuid": f"u{i}", "name": f"vm{i}", "port": 8000 + i, "modified_at": f"2024-01-{i:02d}"}
        for i in range(1, 6)
    ]
    svc = VmcpService(_multi_handler(items), _manager())
    result = svc.list_all(limit=2, offset=0)
    assert isinstance(result, dict)
    assert result["total"] == 5
    assert result["offset"] == 0
    assert result["limit"] == 2
    assert len(result["items"]) == 2


def test_list_all_enrichment_only_runs_on_the_page():
    """Runtime enrichment must not fan out over discarded pages."""
    items = [
        {"uuid": f"u{i}", "name": f"vm{i}", "port": 8000 + i, "modified_at": f"2024-01-{i:02d}"}
        for i in range(1, 6)
    ]
    mgr = _manager()
    svc = VmcpService(_multi_handler(items), mgr)
    svc.list_all(limit=2, offset=0)
    assert mgr.get_server.call_count == 2


def test_list_all_fields_list_preset_projects_and_still_enriches():
    items = [
        {
            "uuid": "u1",
            "name": "vm1",
            "port": 8100,
            "modified_at": "2024-02-01",
            "extra_disk_field": {"heavy": "x"},
        },
    ]
    svc = VmcpService(_multi_handler(items), _manager())
    result = svc.list_all(fields="narrow")
    assert result[0]["name"] == "vm1"
    assert result[0]["running"] is True  # enrichment survives projection
    assert "extra_disk_field" not in result[0]  # not in the preset


def test_list_all_search_filter():
    items = [
        {"uuid": "u1", "name": "alpha", "description": "d", "modified_at": "2024-03"},
        {"uuid": "u2", "name": "beta", "description": "matchable", "modified_at": "2024-02"},
    ]
    svc = VmcpService(_multi_handler(items), _manager())
    result = svc.list_all(search="MATCH")
    assert [i["name"] for i in result] == ["beta"]


def test_list_all_does_not_mutate_cache_entries():
    """Enrichment must be on fresh copies — cache entries stay clean."""
    original = {"uuid": "u1", "name": "vm1", "port": 8100, "modified_at": "2024-02-01"}
    svc = VmcpService(_multi_handler([original]), _manager())
    svc.list_all()
    assert "running" not in original
    assert "runtime" not in original


def test_facets_returns_tags_namespaces_states():
    items = [
        {"uuid": "u1", "tags": ["prod", "namespace:team-a"], "state": "approved"},
        {"uuid": "u2", "tags": ["dev"], "state": "new"},
    ]
    svc = VmcpService(_multi_handler(items), _manager())
    facets = svc.facets()
    assert set(facets["tags"]) >= {"prod", "dev"}
    assert facets["namespaces"] == ["team-a"]
    assert set(facets["states"]) == {"approved", "new"}


# ── Skill follow mode (docs/update-channel.md §11.1, stage 1) ──────────

import uuid as _uuidlib
from contextlib import contextmanager

from skillberry_store.modules.object_handler import ObjectHandler
from skillberry_store.services.exceptions import SkillReferenceConflictError


class _Store:
    """In-memory stand-in for the vMCP handler: just enough for the service."""

    def __init__(self):
        self.records = {}

    def handler(self):
        h = MagicMock()
        h.descriptions = None
        h.get_cache_parent_for_head.return_value = None
        h.object_exists.side_effect = lambda u: u in self.records
        h.write_dict.side_effect = lambda u, d: self.records.__setitem__(u, dict(d))
        h.read_dict.side_effect = lambda u: self.records[u]
        h.list_all_dicts.side_effect = lambda: list(self.records.values())
        h.resolve_to_uuid_or_error.side_effect = lambda u: u
        return h


def _follow_manager():
    m = MagicMock()

    def _add(**kwargs):
        runtime = MagicMock()
        runtime.port = 8100
        runtime.name = kwargs["name"]
        runtime.tool_uuids = kwargs["tools"]
        runtime.served_uuid = kwargs.get("served_uuid")
        runtime.served_digest = f"sha256:{kwargs.get('served_uuid')}"
        return runtime

    m.add_server.side_effect = _add
    m.get_server.return_value = None
    return m


def _new_skill_version(skills: ObjectHandler, name: str, tools=None) -> str:
    uuid = str(_uuidlib.uuid4())
    skills.write_dict(
        uuid,
        {
            "uuid": uuid,
            "name": name,
            "parent": skills.get_cache_parent_for_head(uuid, name),
            "tool_uuids": tools or [],
            "snippet_uuids": [],
        },
    )
    skills.update_cache(uuid, new_name=name)
    return uuid


@pytest.fixture()
def follow_env(tmp_path):
    skills = ObjectHandler(str(tmp_path / "skills"), "skill")
    skill_service = MagicMock()
    skill_service.handler = skills
    skill_service.get.side_effect = lambda u: skills.read_dict(u)
    store = _Store()
    svc = VmcpService(store.handler(), _follow_manager())

    @contextmanager
    def registry():
        with patch(
            "skillberry_store.services.registry.get_service",
            return_value=skill_service,
        ):
            yield

    return svc, store, skills, skill_service, registry


def test_follower_registers_no_dependent_and_pinned_server_does(follow_env):
    svc, store, skills, skill_service, registry = follow_env
    v1 = _new_skill_version(skills, "pdf")
    with registry():
        follower = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})
        pinned = svc.create({"name": "p", "skill_uuid_or_name": v1})
    calls = skill_service.add_dependent.call_args_list
    assert [c.args for c in calls] == [("vmcp", pinned["uuid"], [v1])]
    assert follower["uuid"] not in str(calls)


def test_stored_state_is_set_on_create_and_tools_come_from_the_head(follow_env):
    svc, store, skills, _, registry = follow_env
    _new_skill_version(skills, "pdf", tools=["t-old"])
    v2 = _new_skill_version(skills, "pdf", tools=["t-new"])
    with registry():
        result = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})
    stored = store.records[result["uuid"]]
    assert stored["served_uuid"] == v2
    assert stored["served_digest"] == f"sha256:{v2}"
    assert stored["served_at"]
    assert stored["follow_status"] == "ok"
    assert stored["update_policy"] == "auto"
    kwargs = svc.server_manager.add_server.call_args.kwargs
    assert kwargs["tools"] == ["t-new"]
    assert kwargs["skill_uuid_or_name"] == "pdf"
    assert kwargs["served_uuid"] == v2


def test_an_unknown_reference_is_a_key_error(follow_env):
    svc, store, skills, _, registry = follow_env
    with registry():
        with pytest.raises(KeyError):
            svc.create({"name": "f", "skill_uuid_or_name": "nope"})
    assert store.records == {}
    svc.server_manager.add_server.assert_not_called()


def test_conflicting_references_on_create_raise(follow_env):
    svc, store, skills, _, registry = follow_env
    v1 = _new_skill_version(skills, "pdf")
    with registry():
        with pytest.raises(SkillReferenceConflictError):
            svc.create({"name": "f", "skill_uuid_or_name": "pdf", "skill_uuid": v1})


def test_update_sending_back_the_served_uuid_keeps_a_follower_following(follow_env):
    svc, store, skills, skill_service, registry = follow_env
    v1 = _new_skill_version(skills, "pdf")
    with registry():
        uuid = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
        v2 = _new_skill_version(skills, "pdf")
        svc.update(uuid, {"name": "f", "description": "new", "skill_uuid": v1})
    stored = store.records[uuid]
    assert stored["skill_uuid_or_name"] == "pdf"
    assert stored["served_uuid"] == stored["skill_uuid"] == v2
    skill_service.add_dependent.assert_not_called()


def test_update_with_another_skill_uuid_rebinds(follow_env):
    svc, store, skills, skill_service, registry = follow_env
    _new_skill_version(skills, "pdf")
    other = _new_skill_version(skills, "docx")
    with registry():
        uuid = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
        svc.update(uuid, {"name": "f", "skill_uuid": other})
    stored = store.records[uuid]
    assert stored["skill_uuid_or_name"] == other
    assert stored["served_uuid"] == other
    skill_service.add_dependent.assert_called_once_with("vmcp", uuid, [other])


def test_skill_uuid_equals_served_uuid_for_followers_and_pinned(follow_env):
    svc, store, skills, _, registry = follow_env
    v1 = _new_skill_version(skills, "pdf")
    v2 = _new_skill_version(skills, "pdf")
    with registry():
        f = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
        p = svc.create({"name": "p", "skill_uuid_or_name": v1})["uuid"]
    assert store.records[f]["skill_uuid"] == store.records[f]["served_uuid"] == v2
    assert store.records[p]["skill_uuid"] == store.records[p]["served_uuid"] == v1


def test_the_skill_uuid_filter_finds_a_follower_by_the_version_it_serves(follow_env):
    svc, store, skills, _, registry = follow_env
    _new_skill_version(skills, "pdf")
    v2 = _new_skill_version(skills, "pdf")
    with registry():
        f = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
    assert [i["uuid"] for i in svc.list_all(skill_uuid=v2)] == [f]


def test_start_migrates_a_legacy_record_holding_a_name(follow_env):
    svc, store, skills, _, registry = follow_env
    v1 = _new_skill_version(skills, "pdf", tools=["t-1"])
    store.records["vm-legacy"] = {"uuid": "vm-legacy", "name": "old", "skill_uuid": "pdf"}
    with registry():
        svc.start("vm-legacy")
    stored = store.records["vm-legacy"]
    assert stored["skill_uuid_or_name"] == "pdf"
    assert stored["served_uuid"] == stored["skill_uuid"] == v1
    assert svc.server_manager.add_server.call_args.kwargs["tools"] == ["t-1"]


def test_update_without_a_name_keeps_the_stored_name(follow_env):
    """Today's GUI sends no name on update; see the vNFS test of the same name."""
    svc, store, skills, _, registry = follow_env
    _new_skill_version(skills, "pdf")
    with registry():
        uuid = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
        svc.update(uuid, {"description": "edited"})
        svc.update(uuid, {"description": "again"})
    assert store.records[uuid]["name"] == "f"
    removed = [c.args for c in svc.server_manager.remove_server.call_args_list]
    assert removed == [("f", uuid), ("f", uuid)]
    added = [c.kwargs["name"] for c in svc.server_manager.add_server.call_args_list]
    assert added == ["f", "f", "f"]
