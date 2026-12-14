"""Shared definitions for how a vNFS or vMCP server binds to a skill.

See docs/update-channel.md §10.3 and §11.1. The skill reference itself
(``skill_uuid_or_name``) is a plain string on each schema: a UUID pins that
version, and a name follows the name's latest version (HEAD).
"""

from enum import Enum


class UpdatePolicy(str, Enum):
    """When a detected change to the served skill is applied (§10.3 R2).

    ``auto`` applies a change as soon as it is detected. ``notify`` records it
    as pending and applies it only when someone calls apply-update. There is no
    ``pinned`` policy: pinning is what a UUID reference means.
    """

    AUTO = "auto"
    NOTIFY = "notify"


DEFAULT_UPDATE_POLICY = UpdatePolicy.AUTO.value
