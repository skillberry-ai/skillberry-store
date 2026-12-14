"""Pydantic schema for virtual NFS server objects."""

from typing import Any, Dict, Optional
from pydantic import Field

from .manifest_schema import ManifestSchema
from .skill_binding import UpdatePolicy


class VnfsSchema(ManifestSchema):
    """Pydantic schema for a virtual NFS server.

    Extends ManifestSchema to represent a vNFS endpoint that exposes a single
    skill as a mountable filesystem (WebDAV or NFSv3).
    """

    port: Optional[int] = Field(
        default=None,
        description="Port for the vNFS server. Auto-assigned if None.",
        gt=0,
        lt=65536,
    )
    skill_uuid_or_name: Optional[str] = Field(
        default=None,
        description=(
            "The skill this server serves, by name or UUID. A name follows the "
            "latest version of that skill; a UUID pins that exact version."
        ),
    )
    skill_uuid: Optional[str] = Field(
        default=None,
        description=(
            "Deprecated request alias of skill_uuid_or_name. In a response, the "
            "UUID of the skill version this server currently serves."
        ),
    )
    update_policy: Optional[UpdatePolicy] = Field(
        default=None,
        description=(
            "When a change to the served skill is applied: 'auto' (the default) "
            "applies it at once; 'notify' holds it as pending until apply-update "
            "is called. Omitted on update keeps the current policy."
        ),
    )
    protocol: str = Field(
        default="webdav",
        description="Network filesystem protocol: 'webdav' or 'nfs'",
    )

    def to_dict(self) -> Dict[str, Any]:
        """Convert the vnfs schema to a dictionary."""
        return self.model_dump(exclude_none=False)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "VnfsSchema":
        """Create a VnfsSchema instance from a dictionary.

        Only passes known fields to avoid **kwargs issues.
        """
        valid_fields = cls.model_fields.keys()
        filtered_data = {k: v for k, v in data.items() if k in valid_fields}
        return cls(**filtered_data)
