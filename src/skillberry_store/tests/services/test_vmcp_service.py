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


# ── reconcile, swap and notify (docs/update-channel.md §11.5, §11.7, stage 5) ──


@pytest.fixture()
def live_env(tmp_path, monkeypatch):
    """A real VmcpService over real handlers and a real manager; FastMCP is
    real, but no port is bound and no uvicorn thread is started."""
    import asyncio

    from skillberry_store.modules import vmcp_server as vmcp_mod
    from skillberry_store.modules import vmcp_server_manager as mgr_mod
    from skillberry_store.modules.vmcp_server import VirtualMcpServer
    from skillberry_store.modules.vmcp_server_manager import VirtualMcpServerManager

    handlers = {
        t: ObjectHandler(str(tmp_path / t), t) for t in ("skill", "tool", "snippet", "vmcp")
    }
    monkeypatch.setattr(mgr_mod, "get_object_handler", lambda t: handlers[t])
    monkeypatch.setattr(vmcp_mod, "get_object_handler", lambda t: handlers[t])
    monkeypatch.setattr(mgr_mod, "get_vmcp_directory", lambda: str(tmp_path / "vmcp"))
    monkeypatch.setattr(VirtualMcpServer, "_start_server", lambda self: None)
    monkeypatch.setattr(VirtualMcpServer, "stop", lambda self: None)
    skill_service = MagicMock()
    skill_service.handler = handlers["skill"]
    skill_service.get.side_effect = lambda u: handlers["skill"].read_dict(u)
    monkeypatch.setattr(
        "skillberry_store.services.registry.get_service", lambda _t: skill_service
    )
    manager = VirtualMcpServerManager()
    svc = VmcpService(handlers["vmcp"], manager)

    def listed(uuid):
        runtime = manager.get_server_by_uuid(uuid)
        tools = asyncio.run(runtime.mcp.list_tools())
        return {t.name: t.description for t in tools}

    yield svc, handlers, listed
    manager.cleanup_all_servers()


def _tool(handlers, name, description="Tool"):
    uuid = str(_uuidlib.uuid4())
    handlers["tool"].write_dict(
        uuid,
        {
            "uuid": uuid,
            "name": name,
            "description": description,
            "params": {"type": "object", "properties": {}},
            "module_name": f"{name}.py",
        },
    )
    handlers["tool"].write_file(uuid, f"{name}.py", f"def {name}():\n    return 1\n")
    return uuid


def _skill(handlers, name, tools, description="Skill"):
    uuid = str(_uuidlib.uuid4())
    skills = handlers["skill"]
    skills.write_dict(
        uuid,
        {
            "uuid": uuid,
            "name": name,
            "description": description,
            "parent": skills.get_cache_parent_for_head(uuid, name),
            "tool_uuids": tools,
            "snippet_uuids": [],
        },
    )
    skills.update_cache(uuid, new_name=name)
    return uuid


def test_reconcile_is_a_noop_for_an_unchanged_surface(live_env):
    svc, handlers, listed = live_env
    _skill(handlers, "pdf", [_tool(handlers, "fill")])
    uuid = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
    before = dict(handlers["vmcp"].read_dict(uuid))
    assert svc.reconcile(uuid) == "noop"
    assert handlers["vmcp"].read_dict(uuid) == before


def test_a_new_version_with_an_extra_tool_is_swapped_in(live_env):
    svc, handlers, listed = live_env
    fill = _tool(handlers, "fill")
    _skill(handlers, "pdf", [fill])
    uuid = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
    runtime = svc.server_manager.get_server_by_uuid(uuid)
    port = runtime.port
    assert set(listed(uuid)) == {"fill"}
    v2 = _skill(handlers, "pdf", [fill, _tool(handlers, "sign")])
    assert svc.reconcile(uuid) == "applied"
    assert set(listed(uuid)) == {"fill", "sign"}
    assert svc.server_manager.get_server_by_uuid(uuid) is runtime  # no restart
    assert runtime.port == port
    stored = handlers["vmcp"].read_dict(uuid)
    assert stored["served_uuid"] == stored["skill_uuid"] == v2


def test_an_in_place_tool_edit_is_swapped_in(live_env):
    svc, handlers, listed = live_env
    fill = _tool(handlers, "fill", "Fill a form")
    _skill(handlers, "pdf", [fill])
    uuid = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
    record = dict(handlers["tool"].read_dict(fill))
    handlers["tool"].write_dict(fill, {**record, "description": "Fill a PDF form"})
    assert svc.reconcile(uuid) == "applied"
    assert listed(uuid) == {"fill": "Fill a PDF form"}


def test_an_instruction_only_change_leaves_the_surface_alone(live_env):
    """§11.7.3: vMCP serves tools and prompts, not SKILL.md."""
    svc, handlers, listed = live_env
    fill = _tool(handlers, "fill")
    v1 = _skill(handlers, "pdf", [fill], description="One")
    uuid = svc.create({"name": "p", "skill_uuid_or_name": v1})["uuid"]
    record = dict(handlers["skill"].read_dict(v1))
    handlers["skill"].write_dict(v1, {**record, "description": "Two"})
    assert svc.reconcile(uuid) == "noop"


def test_a_deleted_name_serves_nothing(live_env):
    svc, handlers, listed = live_env
    v1 = _skill(handlers, "pdf", [_tool(handlers, "fill")])
    uuid = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
    handlers["skill"].update_cache(v1, new_name=None, old_name="pdf", old_parent=None)
    handlers["skill"].delete_object(v1)
    assert svc.reconcile(uuid) == "not_found"
    assert listed(uuid) == {}
    assert handlers["vmcp"].read_dict(uuid)["follow_status"] == "skill_not_found"


def test_notify_sets_pending_and_apply_update_swaps(live_env):
    svc, handlers, listed = live_env
    fill = _tool(handlers, "fill")
    v1 = _skill(handlers, "pdf", [fill])
    uuid = svc.create(
        {"name": "f", "skill_uuid_or_name": "pdf", "update_policy": "notify"}
    )["uuid"]
    v2 = _skill(handlers, "pdf", [fill, _tool(handlers, "sign")])
    assert svc.reconcile(uuid) == "pending"
    stored = handlers["vmcp"].read_dict(uuid)
    assert stored["served_uuid"] == v1 and stored["pending_uuid"] == v2
    assert set(listed(uuid)) == {"fill"}
    result = svc.apply_update(uuid)
    assert result["applied"] is True and result["served_uuid"] == v2
    assert set(listed(uuid)) == {"fill", "sign"}
    assert handlers["vmcp"].read_dict(uuid)["pending_uuid"] is None
    assert svc.apply_update(uuid)["applied"] is False


def test_removal_of_the_served_version_overrides_notify(live_env):
    svc, handlers, listed = live_env
    fill = _tool(handlers, "fill")
    v1 = _skill(handlers, "pdf", [fill])
    v2 = _skill(handlers, "pdf", [fill, _tool(handlers, "sign")])
    uuid = svc.create(
        {"name": "f", "skill_uuid_or_name": "pdf", "update_policy": "notify"}
    )["uuid"]
    handlers["skill"].update_cache(v2, new_name=None, old_name="pdf", old_parent=v1)
    handlers["skill"].delete_object(v2)
    assert svc.reconcile(uuid) == "applied"
    assert handlers["vmcp"].read_dict(uuid)["served_uuid"] == v1
    assert set(listed(uuid)) == {"fill"}


def test_restart_under_notify_serves_the_served_uuid(live_env):
    from skillberry_store.modules.vmcp_server_manager import VirtualMcpServerManager

    svc, handlers, _ = live_env
    fill = _tool(handlers, "fill")
    v1 = _skill(handlers, "pdf", [fill])
    uuid = svc.create(
        {"name": "f", "skill_uuid_or_name": "pdf", "update_policy": "notify"}
    )["uuid"]
    v2 = _skill(handlers, "pdf", [fill, _tool(handlers, "sign")])
    svc.server_manager.cleanup_all_servers()
    manager = VirtualMcpServerManager()
    try:
        runtime = manager.get_server_by_uuid(uuid)
        assert runtime.served_uuid == v1
        assert runtime.tool_uuids == [fill]
        stored = handlers["vmcp"].read_dict(uuid)
        assert stored["served_uuid"] == v1 and stored["pending_uuid"] == v2
    finally:
        manager.cleanup_all_servers()


def test_a_put_under_notify_keeps_pending_and_a_new_reference_applies(live_env):
    svc, handlers, _ = live_env
    fill = _tool(handlers, "fill")
    v1 = _skill(handlers, "pdf", [fill])
    uuid = svc.create(
        {"name": "f", "skill_uuid_or_name": "pdf", "update_policy": "notify"}
    )["uuid"]
    v2 = _skill(handlers, "pdf", [fill, _tool(handlers, "sign")])
    svc.reconcile(uuid)
    svc.update(uuid, {"description": "edited"})
    stored = handlers["vmcp"].read_dict(uuid)
    assert stored["served_uuid"] == v1 and stored["pending_uuid"] == v2
    other = _skill(handlers, "docx", [fill])
    svc.update(uuid, {"skill_uuid_or_name": "docx"})
    stored = handlers["vmcp"].read_dict(uuid)
    assert stored["served_uuid"] == other and stored["pending_uuid"] is None


def test_vmcp_follow_targets_and_all_server_uuids(live_env):
    svc, handlers, _ = live_env
    v1 = _skill(handlers, "pdf", [_tool(handlers, "fill")])
    f = svc.create({"name": "f", "skill_uuid_or_name": "pdf"})["uuid"]
    p = svc.create({"name": "p", "skill_uuid_or_name": v1})["uuid"]
    assert svc.follow_targets({"pdf"}, set()) == [f]
    assert sorted(svc.follow_targets(set(), {v1})) == sorted([f, p])
    assert sorted(svc.all_server_uuids()) == sorted([f, p])
