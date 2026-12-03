"""Pydantic schema for virtual MCP server objects."""

from typing import Any, Dict, Optional
from pydantic import BaseModel, Field

from .manifest_schema import ManifestSchema
from .skill_binding import UpdatePolicy


class VmcpSchema(ManifestSchema):
    """
    Pydantic schema for a virtual MCP server.
    
    This schema extends ManifestSchema and represents the structure of a virtual
    MCP server in the skillberry-store system. A virtual MCP server is a dynamically
    created MCP server that exposes a skill from the skillberry-store.
    """
    
    port: Optional[int] = Field(
        default=None,
        description="Port on which the virtual MCP server is running. If None, an available port will be auto-assigned.",
        gt=0,
        lt=65536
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
    
    def to_dict(self) -> Dict[str, Any]:
        """Convert the vmcp schema to a dictionary."""
        return self.model_dump(exclude_none=False)
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "VmcpSchema":
        """Create a VmcpSchema instance from a dictionary.
        
        Only passes known fields to avoid **kwargs issues.
        """
        # Get the model's field names to filter out unknown fields
        valid_fields = cls.model_fields.keys()
        filtered_data = {k: v for k, v in data.items() if k in valid_fields}
        
        return cls(**filtered_data)