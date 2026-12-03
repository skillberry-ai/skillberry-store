"""E2E tests for skill follow mode on vNFS and vMCP servers.

docs/update-channel.md §10–§12. A server's skill reference,
``skill_uuid_or_name``, is a name or a UUID: a name follows the name's latest
version (HEAD), a UUID pins that version.
"""

import asyncio
import time
import uuid as uuidlib

import httpx
import pytest

BASE_URL = "http://localhost:8000"
TIMEOUT = 30.0


@pytest.fixture(scope="module", autouse=True)
def _own_port_range():
    """Auto-assign this module's server ports away from the fixed ones.

    Other e2e modules pin ports in 9000-11101. A server stopped here can leave
    its port in TIME_WAIT for a minute, and port checks bind without
    SO_REUSEADDR, so auto-assigning from the default start ports would make the
    next module's fixed ports unavailable. The managers read these variables
    on every allocation, so setting them here takes effect in the running store.
    """
    import os

    saved = {k: os.environ.get(k) for k in ("VNFS_SERVERS_START_PORT", "VMCP_SERVERS_START_PORT")}
    os.environ["VNFS_SERVERS_START_PORT"] = "12000"
    os.environ["VMCP_SERVERS_START_PORT"] = "12500"
    yield
    for key, value in saved.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value


def _unique(prefix: str) -> str:
    return f"{prefix}_{uuidlib.uuid4().hex[:8]}"


async def _create_skill(client: httpx.AsyncClient, name: str, description: str) -> str:
    response = await client.post(
        f"{BASE_URL}/skills/", params={"name": name, "description": description}
    )
    assert response.status_code == 200, response.text
    return response.json()["uuid"]


async def _create_server(client: httpx.AsyncClient, kind: str, **params) -> httpx.Response:
    return await client.post(f"{BASE_URL}/{kind}_servers/", params=params)


async def _get_server(client: httpx.AsyncClient, kind: str, uuid: str) -> dict:
    response = await client.get(f"{BASE_URL}/{kind}_servers/{uuid}")
    assert response.status_code == 200, response.text
    return response.json()


async def _delete_server(client: httpx.AsyncClient, kind: str, uuid: str) -> None:
    await client.delete(f"{BASE_URL}/{kind}_servers/{uuid}")


async def _webdav_skill_md(client: httpx.AsyncClient, port: int, skill_name: str) -> str:
    response = await client.get(f"http://localhost:{port}/{skill_name}/SKILL.md")
    assert response.status_code == 200, (
        f"SKILL.md not served over WebDAV: {response.status_code} {response.text[:200]}"
    )
    return response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["vnfs", "vmcp"])
async def test_create_with_a_name_follows_the_head(run_sbs, kind):
    name = _unique("follow_skill")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        await _create_skill(client, name, "Version one")
        head = await _create_skill(client, name, "Version two")
        response = await _create_server(
            client, kind, name=_unique(f"{kind}_follower"), skill_uuid_or_name=name
        )
        assert response.status_code == 200, response.text
        created = response.json()
        try:
            assert created["served_uuid"] == head
            assert created["follow_status"] == "ok"
            assert created["skill_uuid_or_name"] == name
            server = await _get_server(client, kind, created["uuid"])
            assert server["skill_uuid_or_name"] == name
            assert server["served_uuid"] == head
            # skill_uuid keeps meaning "the version this server serves".
            assert server["skill_uuid"] == head
            assert server["follow_status"] == "ok"
            assert server["update_policy"] == "auto"
            assert server["served_digest"].startswith("sha256:")
            if kind == "vnfs":
                # The export is the skill, not an empty tree (§11.2.1).
                skill_md = await _webdav_skill_md(client, created["port"], name)
                assert "Version two" in skill_md
        finally:
            await _delete_server(client, kind, created["uuid"])


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["vnfs", "vmcp"])
async def test_create_with_a_uuid_pins_that_version(run_sbs, kind):
    name = _unique("pin_skill")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        v1 = await _create_skill(client, name, "Version one")
        await _create_skill(client, name, "Version two")
        response = await _create_server(
            client, kind, name=_unique(f"{kind}_pinned"), skill_uuid_or_name=v1
        )
        assert response.status_code == 200, response.text
        created = response.json()
        try:
            server = await _get_server(client, kind, created["uuid"])
            assert server["skill_uuid_or_name"] == v1
            assert server["served_uuid"] == server["skill_uuid"] == v1
            if kind == "vnfs":
                skill_md = await _webdav_skill_md(client, created["port"], name)
                assert "Version one" in skill_md
        finally:
            await _delete_server(client, kind, created["uuid"])


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["vnfs", "vmcp"])
async def test_the_deprecated_skill_uuid_with_a_name_follows(run_sbs, kind):
    name = _unique("alias_skill")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        head = await _create_skill(client, name, "Only version")
        response = await _create_server(
            client, kind, name=_unique(f"{kind}_alias"), skill_uuid=name
        )
        assert response.status_code == 200, response.text
        created = response.json()
        try:
            server = await _get_server(client, kind, created["uuid"])
            assert server["skill_uuid_or_name"] == name
            assert server["served_uuid"] == head
            assert server["follow_status"] == "ok"
        finally:
            await _delete_server(client, kind, created["uuid"])


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["vnfs", "vmcp"])
async def test_conflicting_references_are_400_and_unknown_is_404(run_sbs, kind):
    name = _unique("conflict_skill")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        other = await _create_skill(client, _unique("other_skill"), "Other")
        await _create_skill(client, name, "Mine")
        response = await _create_server(
            client,
            kind,
            name=_unique(f"{kind}_conflict"),
            skill_uuid_or_name=name,
            skill_uuid=other,
        )
        assert response.status_code == 400, response.text
        for reference in (_unique("no_such_skill"), str(uuidlib.uuid4())):
            response = await _create_server(
                client, kind, name=_unique(f"{kind}_unknown"), skill_uuid_or_name=reference
            )
            assert response.status_code == 404, response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["vnfs", "vmcp"])
async def test_an_old_client_round_trip_keeps_a_follower_following(run_sbs, kind):
    name = _unique("roundtrip_skill")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        await _create_skill(client, name, "Version one")
        server_name = _unique(f"{kind}_roundtrip")
        response = await _create_server(
            client, kind, name=server_name, skill_uuid_or_name=name
        )
        assert response.status_code == 200, response.text
        uuid = response.json()["uuid"]
        try:
            server = await _get_server(client, kind, uuid)
            # Exactly the fields today's GUI sends on update (services/api.ts):
            # it knows nothing of skill_uuid_or_name or update_policy.
            params = {
                "description": "edited by an old client",
                "state": server["state"],
                "port": server["port"],
                "skill_uuid": server["skill_uuid"],
            }
            if kind == "vnfs":
                params["protocol"] = server["protocol"]
            response = await client.put(f"{BASE_URL}/{kind}_servers/{uuid}", params=params)
            assert response.status_code == 200, response.text
            server = await _get_server(client, kind, uuid)
            assert server["skill_uuid_or_name"] == name, "the follower was pinned"
            assert server["description"] == "edited by an old client"
            # The GUI sends no name either; the update keeps it.
            assert server["name"] == server_name
            # Still a follower: an update restarts the server, which then serves
            # the new HEAD.
            head = await _create_skill(client, name, "Version two")
            response = await client.put(
                f"{BASE_URL}/{kind}_servers/{uuid}", params={"description": "again"}
            )
            assert response.status_code == 200, response.text
            server = await _get_server(client, kind, uuid)
            assert server["skill_uuid_or_name"] == name
            assert server["served_uuid"] == head
        finally:
            await _delete_server(client, kind, uuid)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["vnfs", "vmcp"])
async def test_deleting_a_followed_head_is_allowed_but_a_pinned_skill_is_protected(
    run_sbs, kind
):
    followed = _unique("followed_skill")
    pinned_name = _unique("pinned_skill")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        await _create_skill(client, followed, "Version one")
        followed_head = await _create_skill(client, followed, "Version two")
        pinned_uuid = await _create_skill(client, pinned_name, "Pinned")
        follower = (
            await _create_server(
                client, kind, name=_unique(f"{kind}_f"), skill_uuid_or_name=followed
            )
        ).json()
        pinned = (
            await _create_server(
                client, kind, name=_unique(f"{kind}_p"), skill_uuid_or_name=pinned_uuid
            )
        ).json()
        try:
            # A follower registers no dependent (R8), so a rollback by deleting
            # the HEAD is not blocked.
            response = await client.delete(f"{BASE_URL}/skills/{followed_head}")
            assert response.status_code == 200, response.text
            # A pinned server still protects the version it pins.
            response = await client.delete(f"{BASE_URL}/skills/{pinned_uuid}")
            assert response.status_code == 409, response.text
        finally:
            await _delete_server(client, kind, follower["uuid"])
            await _delete_server(client, kind, pinned["uuid"])


# ── Stage 2: automatic refresh on vNFS over WebDAV (§11.4–§11.6) ──────
#
# Each check polls with a 10-second deadline, deliberately shorter than the
# default sweep interval (60 s): these tests prove the *event* path. The sweep
# is covered by unit tests.

REFRESH_DEADLINE = 10.0


async def _eventually(check, timeout: float = REFRESH_DEADLINE, interval: float = 0.2):
    """Retry ``check`` (an async callable raising AssertionError) until it passes."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            return await check()
        except AssertionError as exc:
            if time.monotonic() > deadline:
                raise AssertionError(f"not within {timeout:g}s: {exc}") from exc
        await asyncio.sleep(interval)


async def _webdav_get(client: httpx.AsyncClient, port: int, path: str) -> httpx.Response:
    return await client.get(f"http://localhost:{port}/{path}")


async def _create_tool(client: httpx.AsyncClient, name: str) -> str:
    module = f"def {name}(x):\n    return x  # v1\n"
    response = await client.post(
        f"{BASE_URL}/tools/",
        params={
            "name": name,
            "description": f"Tool {name}",
            "programming_language": "python",
            "packaging_format": "code",
        },
        files={"module": (f"{name}.py", module.encode(), "text/x-python")},
    )
    assert response.status_code == 200, response.text
    return response.json()["uuid"]


async def _put_back(client: httpx.AsyncClient, kind: str, uuid: str, **changes) -> None:
    """GET an object with every persisted field, change some, PUT it back."""
    response = await client.get(f"{BASE_URL}/{kind}/{uuid}", params={"fields": "wide"})
    assert response.status_code == 200, response.text
    body = {**response.json(), **changes}
    response = await client.put(f"{BASE_URL}/{kind}/{uuid}", json=body)
    assert response.status_code == 200, response.text


async def _new_vnfs(client: httpx.AsyncClient, reference: str) -> dict:
    response = await _create_server(
        client, "vnfs", name=_unique("vnfs_refresh"), skill_uuid_or_name=reference
    )
    assert response.status_code == 200, response.text
    return response.json()


def _serves(client, server, skill_name, text):
    async def check():
        response = await _webdav_get(client, server["port"], f"{skill_name}/SKILL.md")
        assert response.status_code == 200, f"SKILL.md: {response.status_code}"
        assert text in response.text, f"{text!r} not in SKILL.md"
        return response.text

    return check


@pytest.mark.asyncio
async def test_a_new_version_reaches_a_follower(run_sbs):
    name = _unique("refresh_skill")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        v1 = await _create_skill(client, name, "Version one")
        follower = await _new_vnfs(client, name)
        try:
            await _serves(client, follower, name, "Version one")()
            v2 = await _create_skill(client, name, "Version two")
            await _eventually(_serves(client, follower, name, "Version two"))
            server = await _get_server(client, "vnfs", follower["uuid"])
            assert server["served_uuid"] == server["skill_uuid"] == v2 != v1
            assert server["follow_status"] == "ok"
            marker = await _webdav_get(client, follower["port"], ".sbs-version.json")
            assert marker.status_code == 200
            assert marker.json()["skill_uuid"] == v2
            assert marker.json()["binding"] == "follow"
            assert marker.json()["content_digest"] == server["served_digest"]
        finally:
            await _delete_server(client, "vnfs", follower["uuid"])


@pytest.mark.asyncio
async def test_an_in_place_edit_reaches_followers_and_pinned_servers(run_sbs):
    name = _unique("inplace_skill")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        v1 = await _create_skill(client, name, "Original text")
        follower = await _new_vnfs(client, name)
        pinned = await _new_vnfs(client, v1)
        try:
            await _put_back(client, "skills", name, description="Edited in place")
            await _eventually(_serves(client, follower, name, "Edited in place"))
            await _eventually(_serves(client, pinned, name, "Edited in place"))
            for server in (follower, pinned):
                record = await _get_server(client, "vnfs", server["uuid"])
                assert record["served_uuid"] == v1
        finally:
            await _delete_server(client, "vnfs", follower["uuid"])
            await _delete_server(client, "vnfs", pinned["uuid"])


@pytest.mark.asyncio
async def test_a_member_edit_reaches_a_follower(run_sbs):
    name = _unique("member_skill")
    tool = _unique("member_tool")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        tool_uuid = await _create_tool(client, tool)
        response = await client.post(
            f"{BASE_URL}/skills/",
            params={"name": name, "description": "Has a tool", "tool_uuids": [tool_uuid]},
        )
        assert response.status_code == 200, response.text
        follower = await _new_vnfs(client, name)
        port = follower["port"]
        try:
            response = await _webdav_get(client, port, f"{name}/scripts/{tool}.py")
            assert response.status_code == 200 and "# v1" in response.text

            # PUT /tools/{name}: a file: tag moves the tool's file in the tree.
            await _put_back(client, "tools", tool, tags=["file:scripts/moved.py"])

            async def moved():
                response = await _webdav_get(client, port, f"{name}/scripts/moved.py")
                assert response.status_code == 200, f"moved.py: {response.status_code}"
                old = await _webdav_get(client, port, f"{name}/scripts/{tool}.py")
                assert old.status_code == 404, f"old path still served: {old.status_code}"

            await _eventually(moved)

            # PUT /tools/{name}/module: the set_module path (D14).
            new_module = f"def {tool}(x):\n    return x  # v2\n"
            response = await client.put(
                f"{BASE_URL}/tools/{tool}/module", json={"content": new_module}
            )
            assert response.status_code == 200, response.text

            async def rewritten():
                response = await _webdav_get(client, port, f"{name}/scripts/moved.py")
                assert response.status_code == 200, f"moved.py: {response.status_code}"
                assert "# v2" in response.text, "module edit not served"

            await _eventually(rewritten)
        finally:
            await _delete_server(client, "vnfs", follower["uuid"])


@pytest.mark.asyncio
async def test_a_pinned_server_stays_pinned_on_a_new_version(run_sbs):
    name = _unique("pinned_skill")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        v1 = await _create_skill(client, name, "Version one")
        pinned = await _new_vnfs(client, v1)
        control = await _new_vnfs(client, name)  # proves the event was processed
        try:
            await _create_skill(client, name, "Version two")
            await _eventually(_serves(client, control, name, "Version two"))
            await _serves(client, pinned, name, "Version one")()
            record = await _get_server(client, "vnfs", pinned["uuid"])
            assert record["served_uuid"] == v1
        finally:
            await _delete_server(client, "vnfs", pinned["uuid"])
            await _delete_server(client, "vnfs", control["uuid"])


@pytest.mark.asyncio
async def test_deleting_the_head_rolls_a_follower_back(run_sbs):
    name = _unique("rollback_skill")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        v1 = await _create_skill(client, name, "Version one")
        v2 = await _create_skill(client, name, "Version two")
        follower = await _new_vnfs(client, name)
        try:
            await _serves(client, follower, name, "Version two")()
            response = await client.delete(f"{BASE_URL}/skills/{v2}")
            assert response.status_code == 200, response.text
            await _eventually(_serves(client, follower, name, "Version one"))
            record = await _get_server(client, "vnfs", follower["uuid"])
            assert record["served_uuid"] == v1
        finally:
            await _delete_server(client, "vnfs", follower["uuid"])


@pytest.mark.asyncio
async def test_deleting_the_last_version_serves_nothing(run_sbs):
    name = _unique("gone_skill")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        v1 = await _create_skill(client, name, "Only version")
        follower = await _new_vnfs(client, name)
        try:
            response = await client.delete(f"{BASE_URL}/skills/{v1}")
            assert response.status_code == 200, response.text

            async def gone():
                record = await _get_server(client, "vnfs", follower["uuid"])
                assert record["follow_status"] == "skill_not_found", record["follow_status"]
                assert record["served_uuid"] is None
                response = await _webdav_get(client, follower["port"], f"{name}/SKILL.md")
                assert response.status_code == 404, f"SKILL.md: {response.status_code}"

            await _eventually(gone)
        finally:
            await _delete_server(client, "vnfs", follower["uuid"])


# ── Stage 3: live refresh over NFS (§11.6.2) ──────────────────────────


@pytest.mark.asyncio
async def test_an_nfs_follower_moves_to_a_new_version(run_sbs):
    """An NFS follower swaps to a new version without a restart.

    Mounting NFS needs privileges CI does not have, so this test checks the
    served state only. The NFS read path (existing mounts refreshed in place,
    new mounts seeing the new tree, stale handles never reaching another file)
    is covered by the in-process PathFS tests in tests/modules/test_vnfs_server.py.
    """
    name = _unique("nfs_skill")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        v1 = await _create_skill(client, name, "Version one")
        response = await _create_server(
            client,
            "vnfs",
            name=_unique("nfs_follower"),
            skill_uuid_or_name=name,
            protocol="nfs",
        )
        assert response.status_code == 200, response.text
        created = response.json()
        try:
            before = await _get_server(client, "vnfs", created["uuid"])
            assert before["protocol"] == "nfs"
            assert before["running"] is True
            assert before["served_uuid"] == v1
            v2 = await _create_skill(client, name, "Version two")

            async def moved():
                server = await _get_server(client, "vnfs", created["uuid"])
                assert server["served_uuid"] == v2, server["served_uuid"]
                assert server["served_digest"] != before["served_digest"]
                assert server["port"] == before["port"]  # no restart
                assert server["running"] is True
                return server

            await _eventually(moved)
        finally:
            await _delete_server(client, "vnfs", created["uuid"])


# ── Stage 4: the notify policy and apply-update (§11.5, §11.8) ───────


@pytest.mark.asyncio
async def test_a_notify_follower_waits_for_apply_update(run_sbs):
    name = _unique("notify_skill")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        v1 = await _create_skill(client, name, "Version one")
        response = await _create_server(
            client,
            "vnfs",
            name=_unique("vnfs_notify"),
            skill_uuid_or_name=name,
            update_policy="notify",
        )
        assert response.status_code == 200, response.text
        follower = response.json()
        try:
            v2 = await _create_skill(client, name, "Version two")

            async def pending():
                record = await _get_server(client, "vnfs", follower["uuid"])
                assert record["pending_uuid"] == v2, record["pending_uuid"]
                return record

            record = await _eventually(pending)
            assert record["served_uuid"] == v1
            assert record["update_policy"] == "notify"
            # The old version is still served.
            await _serves(client, follower, name, "Version one")()

            response = await client.post(
                f"{BASE_URL}/vnfs_servers/{follower['uuid']}/apply-update"
            )
            assert response.status_code == 200, response.text
            result = response.json()
            assert result["applied"] is True
            assert result["served_uuid"] == v2
            assert result["follow_status"] == "ok"
            await _serves(client, follower, name, "Version two")()
            record = await _get_server(client, "vnfs", follower["uuid"])
            assert record["pending_uuid"] is None
            assert record["served_uuid"] == v2

            # Nothing pending now: applied is false.
            response = await client.post(
                f"{BASE_URL}/vnfs_servers/{follower['uuid']}/apply-update"
            )
            assert response.status_code == 200
            assert response.json()["applied"] is False
        finally:
            await _delete_server(client, "vnfs", follower["uuid"])


@pytest.mark.asyncio
async def test_apply_update_of_an_unknown_vnfs_server_is_404(run_sbs):
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        response = await client.post(f"{BASE_URL}/vnfs_servers/no-such-server/apply-update")
        assert response.status_code == 404


# ── Stage 5: vMCP follow with an in-place tool and prompt swap (§11.7) ─


async def _wait_for_mcp(url: str, timeout: float = 15.0) -> None:
    """Wait until a freshly started vMCP accepts an SSE session."""
    from mcp import ClientSession
    from mcp.client.sse import sse_client

    deadline = time.monotonic() + timeout
    while True:
        try:
            async with asyncio.timeout(5):
                async with sse_client(url) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        return
        except Exception:
            if time.monotonic() > deadline:
                raise
            await asyncio.sleep(0.3)


async def _skill_with_tools(client: httpx.AsyncClient, name: str, tool_uuids) -> str:
    response = await client.post(
        f"{BASE_URL}/skills/",
        params={"name": name, "description": "vMCP skill", "tool_uuids": list(tool_uuids)},
    )
    assert response.status_code == 200, response.text
    return response.json()["uuid"]


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["auto", "notify"])
async def test_a_vmcp_follower_swaps_tools_in_place_for_a_live_session(run_sbs, policy):
    from mcp import ClientSession
    from mcp.client.sse import sse_client

    name = _unique("vmcp_follow_skill")
    tool_a, tool_b = _unique("tool_a"), _unique("tool_b")
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        a_uuid = await _create_tool(client, tool_a)
        b_uuid = await _create_tool(client, tool_b)
        await _skill_with_tools(client, name, [a_uuid])
        response = await _create_server(
            client,
            "vmcp",
            name=_unique("vmcp_follower"),
            skill_uuid_or_name=name,
            update_policy=policy,
        )
        assert response.status_code == 200, response.text
        created = response.json()
        port = created["port"]
        url = f"http://127.0.0.1:{port}/sse"

        async def apply_if_notify():
            if policy == "notify":
                record = await _get_server(client, "vmcp", created["uuid"])
                assert record["pending_uuid"], "no pending change yet"
                response = await client.post(
                    f"{BASE_URL}/vmcp_servers/{created['uuid']}/apply-update"
                )
                assert response.status_code == 200, response.text
                assert response.json()["applied"] is True

        try:
            await _wait_for_mcp(url)
            async with asyncio.timeout(60):
                async with sse_client(url) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()

                        async def listed():
                            result = await session.list_tools()
                            return {t.name: t.description for t in result.tools}

                        assert set(await listed()) == {tool_a}

                        # A new version with an extra tool.
                        v2 = await _skill_with_tools(client, name, [a_uuid, b_uuid])
                        if policy == "notify":
                            await _eventually(apply_if_notify)

                        async def has_b():
                            tools = await listed()
                            assert set(tools) == {tool_a, tool_b}, tools

                        await _eventually(has_b)
                        record = await _get_server(client, "vmcp", created["uuid"])
                        assert record["port"] == port  # swapped, not restarted
                        assert record["served_uuid"] == v2
                        assert record["pending_uuid"] is None

                        # An in-place edit of a tool's description.
                        await _put_back(
                            client, "tools", tool_a, description="Edited in place"
                        )
                        if policy == "notify":
                            await _eventually(apply_if_notify)

                        async def edited():
                            tools = await listed()
                            assert tools[tool_a] == "Edited in place", tools

                        await _eventually(edited)
                        # The same session is still usable after both swaps.
                        assert set(await listed()) == {tool_a, tool_b}
        finally:
            await _delete_server(client, "vmcp", created["uuid"])


@pytest.mark.asyncio
async def test_apply_update_of_an_unknown_vmcp_server_is_404(run_sbs):
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        response = await client.post(f"{BASE_URL}/vmcp_servers/no-such-server/apply-update")
        assert response.status_code == 404


# ── Stage 6: MCP list-changed notifications (§11.7.4) ─────────────────


@pytest.mark.asyncio
@pytest.mark.parametrize("policy", ["auto", "notify"])
async def test_a_connected_mcp_client_is_notified(run_sbs, policy):
    """Under auto: notifications/tools/list_changed after a new version.
    Under notify: a notifications/message naming the pending version."""
    from mcp import ClientSession
    from mcp.client.sse import sse_client

    name = _unique("vmcp_notify_skill")
    tool_a, tool_b = _unique("tool_a"), _unique("tool_b")
    received = []

    async def message_handler(message):
        root = getattr(message, "root", None)
        method = getattr(root, "method", None)
        if method:
            received.append((method, getattr(root, "params", None)))

    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        a_uuid = await _create_tool(client, tool_a)
        b_uuid = await _create_tool(client, tool_b)
        await _skill_with_tools(client, name, [a_uuid])
        response = await _create_server(
            client,
            "vmcp",
            name=_unique("vmcp_notified"),
            skill_uuid_or_name=name,
            update_policy=policy,
        )
        assert response.status_code == 200, response.text
        created = response.json()
        url = f"http://127.0.0.1:{created['port']}/sse"
        try:
            await _wait_for_mcp(url)
            async with asyncio.timeout(60):
                async with sse_client(url) as (read, write):
                    async with ClientSession(
                        read, write, message_handler=message_handler
                    ) as session:
                        init = await session.initialize()
                        assert init.capabilities.tools.listChanged is True
                        await session.list_tools()  # the server now tracks us
                        v2 = await _skill_with_tools(client, name, [a_uuid, b_uuid])
                        expected = (
                            "notifications/tools/list_changed"
                            if policy == "auto"
                            else "notifications/message"
                        )

                        async def notified():
                            methods = [m for m, _ in received]
                            assert expected in methods, methods
                            return [p for m, p in received if m == expected]

                        params = await _eventually(notified)
                        if policy == "notify":
                            assert v2 in str(params[0].data)
                            assert params[0].level == "info"
                        else:
                            assert "notifications/prompts/list_changed" in [
                                m for m, _ in received
                            ]
        finally:
            await _delete_server(client, "vmcp", created["uuid"])
