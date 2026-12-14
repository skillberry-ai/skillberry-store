// Copyright 2025 IBM Corp.
// Licensed under the Apache License, Version 2.0

/**
 * The list-page labels for a vNFS or vMCP server's skill binding
 * (docs/update-channel.md §11.9): "Follows" or "Pinned", plus "Update
 * available" while a change waits under the `notify` policy and "Skill not
 * found" when a followed name is gone. All of them come from fields in the
 * list endpoint's `narrow` preset.
 */

import { Label, Tooltip } from '@patternfly/react-core';
import type { SkillBinding } from '@/types';
import { isPinnedReference } from './SkillBindingPicker';

export function BindingLabels({ server }: { server: SkillBinding }) {
  const reference = server.skill_uuid_or_name;
  if (!reference) return <>-</>;
  const pinned = isPinnedReference(reference);
  return (
    <div style={{ display: 'flex', gap: '0.25rem', flexWrap: 'wrap' }}>
      <Tooltip content={pinned ? `Pinned to version ${reference}` : `Follows the latest version of ${reference}`}>
        <Label isCompact color={pinned ? 'grey' : 'blue'}>
          {pinned ? 'Pinned' : 'Follows'}
        </Label>
      </Tooltip>
      {server.pending_uuid && (
        <Label isCompact color="orange">
          Update available
        </Label>
      )}
      {server.follow_status === 'skill_not_found' && (
        <Label isCompact color="red">
          Skill not found
        </Label>
      )}
    </div>
  );
}
