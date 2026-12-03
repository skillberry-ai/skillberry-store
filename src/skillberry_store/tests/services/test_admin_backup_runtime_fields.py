"""A backup carries stored state, never runtime-only fields."""

import io
import json
import zipfile
from unittest.mock import MagicMock

from skillberry_store.services.admin_service import AdminService


def test_backup_strips_vnfs_runtime_fields_but_keeps_the_served_state(monkeypatch):
    vnfs = {
        "uuid": "u1",
        "name": "f",
        "skill_uuid_or_name": "pdf",
        "served_uuid": "s1",
        "served_digest": "sha256:x",
        "follow_status": "ok",
        # Runtime-only: GET enrichment writes these into the cached record.
        "running": True,
        "export_path": "/tmp/vnfs_u1",
        "served_path": "/tmp/vnfs_u1/v3",
    }
    handlers = {t: MagicMock(iter_dicts=MagicMock(return_value=[])) for t in
                ("skill", "tool", "snippet", "vmcp", "vnfs")}
    handlers["vnfs"].iter_dicts.return_value = [vnfs]
    monkeypatch.setattr(
        "skillberry_store.modules.object_handler.get_object_handler",
        lambda t: handlers[t],
    )
    payload = AdminService().backup_all()
    with zipfile.ZipFile(io.BytesIO(payload)) as zf:
        data = json.loads(zf.read(zf.namelist()[0]))
    (server,) = data["vnfs_servers"]
    for runtime_field in ("running", "export_path", "served_path"):
        assert runtime_field not in server
    for stored in ("skill_uuid_or_name", "served_uuid", "served_digest", "follow_status"):
        assert server[stored] == vnfs[stored]
