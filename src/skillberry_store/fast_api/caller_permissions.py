"""Per-caller permission flags that a client uses to disable controls."""

from __future__ import annotations

from fastapi import Request


def caller_may_update(request: Request, resource: str) -> bool:
    """Whether the caller holds ``<resource>:update``.

    Returned as ``update_editable`` on a vNFS or vMCP server's GET, following
    ``npx_publish_editable``: the UI disables its Apply update button instead
    of offering one whose use would 403 (docs/update-channel.md §11.9). It is a
    convenience for the UI, not a security boundary: the PEP still decides.
    """
    cfg = getattr(request.app.state, "acl_cfg", None)
    if cfg is None or cfg.mode == "disabled":
        return True
    subject = getattr(request.state, "subject", None)
    if subject is None:
        return False
    from skillberry_store.access_control import pdp

    return pdp.authorize(subject, resource, "update", cfg).allowed
