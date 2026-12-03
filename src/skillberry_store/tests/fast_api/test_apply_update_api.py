"""The apply-update endpoints (docs/update-channel.md §11.8).

``POST /vnfs_servers/{uuid_or_name}/apply-update`` and its vMCP twin reuse the resource's ``update`` verb, so no ACL config file changes. These
tests pin the route shape, the RBAC marker, the CLI / MCP opt-ins, and that the
coverage audit passes in ``standalone`` mode, both on a synthetic app and on a
real ``SBS()`` behind the PEP.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from skillberry_store.access_control.audit import (
    audit_rbac_coverage,
    stamp_rbac_markers,
    walk_api_routes,
)
from skillberry_store.access_control.config import AccessControlConfig
from skillberry_store.access_control.decorator import get_marker
from skillberry_store.tests.fast_api.test_access_control import (  # noqa: F401
    _standalone_yaml,
    fresh_sbs_factory,
)

VENUES = [
    # (kind, register function path, resource, cli name)
    ("vnfs", "skillberry_store.fast_api.vnfs_api.register_vnfs_api", "vnfs_servers",
     "apply-vnfs-server-update"),
    ("vmcp", "skillberry_store.fast_api.vmcp_api.register_vmcp_api", "vmcp_servers",
     "apply-vmcp-server-update"),
]


def _app(kind: str, register: str, service) -> FastAPI:
    import importlib

    module, func = register.rsplit(".", 1)
    app = FastAPI()
    getattr(importlib.import_module(module), func)(app, service=service)
    return app


def _route(app: FastAPI, path: str):
    (walked,) = [
        w for w in walk_api_routes(app) if w.path == path and "POST" in w.route.methods
    ]
    return walked.route


@pytest.mark.parametrize("kind, register, resource, cli_name", VENUES)
def test_apply_update_returns_the_service_result(kind, register, resource, cli_name):
    service = MagicMock()
    service.apply_update.return_value = {
        "applied": True,
        "served_uuid": "u2",
        "served_digest": "sha256:x",
        "follow_status": "ok",
    }
    client = TestClient(_app(kind, register, service))
    response = client.post(f"/{kind}_servers/srv/apply-update")
    assert response.status_code == 200
    assert response.json()["applied"] is True
    service.apply_update.assert_called_once_with("srv")


@pytest.mark.parametrize("kind, register, resource, cli_name", VENUES)
def test_an_unknown_server_is_404(kind, register, resource, cli_name):
    service = MagicMock()
    service.apply_update.side_effect = KeyError("not found")
    client = TestClient(_app(kind, register, service))
    assert client.post(f"/{kind}_servers/nope/apply-update").status_code == 404


@pytest.mark.parametrize("kind, register, resource, cli_name", VENUES)
def test_the_route_carries_the_update_marker_and_its_opt_ins(
    kind, register, resource, cli_name
):
    app = _app(kind, register, MagicMock())
    route = _route(app, f"/{kind}_servers/{{uuid_or_name}}/apply-update")
    assert get_marker(route.endpoint) == (resource, "update")
    assert route.openapi_extra["x-cli-name"] == cli_name
    assert route.openapi_extra["x-mcp-tool"] is True
    assert route.name == f"apply_{kind}_server_update"  # the SDK method name


@pytest.mark.parametrize("kind, register, resource, cli_name", VENUES)
def test_the_audit_passes_in_standalone_mode(kind, register, resource, cli_name):
    app = _app(kind, register, MagicMock())
    stamp_rbac_markers(app)
    audit_rbac_coverage(app, AccessControlConfig(mode="standalone"))
    route = _route(app, f"/{kind}_servers/{{uuid_or_name}}/apply-update")
    assert route.openapi_extra["x-rbac-resource"] == resource
    assert route.openapi_extra["x-rbac-verb"] == "update"


@pytest.mark.parametrize("kind", [v[0] for v in VENUES])
def test_behind_the_pep_update_rights_are_required(fresh_sbs_factory, kind):
    """A real SBS() in standalone mode: SBS.__init__ runs the audit, so building
    it is itself the assertion that the new route is covered. A reader may not
    apply an update; an admin reaches the handler (404 for an unknown server)."""
    client = fresh_sbs_factory(_standalone_yaml())

    def login(user):
        token = client.post(
            "/auth/login", json={"username": user, "password": f"{user}-pw"}
        ).json()["token"]
        return {"Authorization": f"Bearer {token}"}

    path = f"/{kind}_servers/no-such-server/apply-update"
    assert client.post(path).status_code == 401
    assert client.post(path, headers=login("alice")).status_code == 403
    assert client.post(path, headers=login("root")).status_code == 404
    spec = client.app.openapi()
    op = spec["paths"][f"/{kind}_servers/{{uuid_or_name}}/apply-update"]["post"]
    assert op["operationId"] == f"apply_{kind}_server_update"


# ── update_editable: may this caller apply an update? (§11.9) ─────────


def test_caller_may_update_without_access_control():
    from types import SimpleNamespace

    from skillberry_store.fast_api.caller_permissions import caller_may_update

    request = SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace()), state=SimpleNamespace())
    assert caller_may_update(request, "vnfs_servers") is True
    request.app.state.acl_cfg = AccessControlConfig(mode="disabled")
    assert caller_may_update(request, "vnfs_servers") is True


@pytest.mark.parametrize("kind, register, resource, cli_name", VENUES)
def test_get_reports_update_editable(kind, register, resource, cli_name):
    service = MagicMock()
    service.get.return_value = {"uuid": "u1", "name": "srv"}
    client = TestClient(_app(kind, register, service))
    body = client.get(f"/{kind}_servers/srv").json()
    assert body["update_editable"] is True
    # The flag is added to a copy: the service's (cached) record is untouched.
    assert "update_editable" not in service.get.return_value


@pytest.mark.parametrize("kind", [v[0] for v in VENUES])
def test_update_editable_behind_the_pep(fresh_sbs_factory, kind):
    client = fresh_sbs_factory(_standalone_yaml())

    def login(user):
        token = client.post(
            "/auth/login", json={"username": user, "password": f"{user}-pw"}
        ).json()["token"]
        return {"Authorization": f"Bearer {token}"}

    root, alice = login("root"), login("alice")
    response = client.post(f"/{kind}_servers/", params={"name": f"perm-{kind}"}, headers=root)
    assert response.status_code == 200, response.text
    uuid = response.json()["uuid"]
    try:
        assert client.get(f"/{kind}_servers/{uuid}", headers=root).json()["update_editable"] is True
        reader_view = client.get(f"/{kind}_servers/{uuid}", headers=alice)
        assert reader_view.status_code == 200
        assert reader_view.json()["update_editable"] is False
    finally:
        client.delete(f"/{kind}_servers/{uuid}", headers=root)
