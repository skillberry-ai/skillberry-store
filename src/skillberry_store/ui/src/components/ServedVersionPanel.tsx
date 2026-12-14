// Copyright 2025 IBM Corp.
// Licensed under the Apache License, Version 2.0

/**
 * What a vNFS or vMCP server serves, and whether a newer version waits
 * (docs/update-channel.md §11.9).
 *
 * Shows the binding ("Follows pdf" / "Pinned to pdf @ uuid") and the policy,
 * the served version, a warning when a followed name no longer exists, and,
 * when an update is pending, an Apply update button. The button is disabled
 * when the caller lacks `update` on the server, from the server-computed
 * `update_editable` flag, the pattern the npx publish card uses.
 */

import { useState } from 'react';
import { Link } from 'react-router-dom';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import {
  Alert,
  Button,
  Card,
  CardBody,
  CardTitle,
  DescriptionList,
  DescriptionListDescription,
  DescriptionListGroup,
  DescriptionListTerm,
  Label,
  Tooltip,
} from '@patternfly/react-core';
import { vmcpApi, vnfsApi } from '@/services/api';
import type { ApplyUpdateResult, SkillBinding } from '@/types';
import { isPinnedReference } from './SkillBindingPicker';

export interface ServedVersionPanelProps {
  kind: 'vnfs' | 'vmcp';
  server: SkillBinding & { uuid: string };
  /** Name of the skill served, for a pinned server (its reference is a UUID). */
  skillName?: string;
  onApplied?: (result: ApplyUpdateResult) => void;
}

/** `sha256:0123…` → `0123456789ab`. */
export function shortDigest(digest: string | null | undefined): string {
  if (!digest) return '-';
  const hex = digest.includes(':') ? digest.split(':', 2)[1] : digest;
  return hex.slice(0, 12);
}

export function ServedVersionPanel({ kind, server, skillName, onApplied }: ServedVersionPanelProps) {
  const queryClient = useQueryClient();
  const [applyError, setApplyError] = useState<string | null>(null);
  const reference = server.skill_uuid_or_name ?? '';
  const pinned = isPinnedReference(reference);
  const policy = server.update_policy ?? 'auto';
  const pending = !!server.pending_uuid || !!server.pending_digest;
  const editable = server.update_editable !== false;

  const applyMutation = useMutation({
    mutationFn: () =>
      kind === 'vnfs' ? vnfsApi.applyUpdate(server.uuid) : vmcpApi.applyUpdate(server.uuid),
    onSuccess: result => {
      setApplyError(null);
      queryClient.invalidateQueries({ queryKey: [`${kind}-servers`] });
      onApplied?.(result);
    },
    onError: (error: Error) => setApplyError(error.message || 'Failed to apply the update'),
  });

  if (!reference) {
    return (
      <Card isPlain>
        <CardTitle>Served version</CardTitle>
        <CardBody>This server is not bound to a skill.</CardBody>
      </Card>
    );
  }

  const applyButton = (
    <Button
      variant="primary"
      onClick={() => applyMutation.mutate()}
      isLoading={applyMutation.isPending}
      isDisabled={!editable || applyMutation.isPending}
    >
      Apply update
    </Button>
  );

  return (
    <Card isPlain>
      <CardTitle>Served version</CardTitle>
      <CardBody>
        <p style={{ marginBottom: '0.75rem' }} data-testid="served-binding">
          {pinned ? (
            <>
              Pinned to <strong>{skillName ?? 'skill'}</strong> @ <code>{reference}</code>
            </>
          ) : (
            <>
              Follows <strong>{reference}</strong>
            </>
          )}{' '}
          <Label isCompact color={policy === 'notify' ? 'orange' : 'blue'}>
            {policy === 'notify' ? 'Notify' : 'Auto'}
          </Label>
        </p>

        {server.follow_status === 'skill_not_found' && (
          <Alert variant="warning" isInline title="Skill not found" style={{ marginBottom: '0.75rem' }}>
            No skill named <strong>{reference}</strong> exists; serving nothing
          </Alert>
        )}

        {pending && (
          <Alert
            variant="info"
            isInline
            title="A newer version is available"
            style={{ marginBottom: '0.75rem' }}
            actionLinks={
              editable ? (
                applyButton
              ) : (
                <Tooltip content="You are not allowed to update this server">
                  <span>{applyButton}</span>
                </Tooltip>
              )
            }
          >
            {server.pending_uuid && server.pending_uuid !== server.served_uuid ? (
              <>
                Version <code>{server.pending_uuid}</code> is waiting to be applied.
              </>
            ) : (
              <>The served version was changed in place; the change is waiting to be applied.</>
            )}
          </Alert>
        )}

        {applyError && (
          <Alert variant="danger" isInline title="Error" style={{ marginBottom: '0.75rem' }}>
            {applyError}
          </Alert>
        )}

        <DescriptionList isCompact isHorizontal>
          <DescriptionListGroup>
            <DescriptionListTerm>Served version</DescriptionListTerm>
            <DescriptionListDescription>
              {server.served_uuid ? (
                <Link to={`/skills/${server.served_uuid}`}>
                  <code>{server.served_uuid}</code>
                </Link>
              ) : (
                'Nothing'
              )}
            </DescriptionListDescription>
          </DescriptionListGroup>
          <DescriptionListGroup>
            <DescriptionListTerm>Content digest</DescriptionListTerm>
            <DescriptionListDescription>
              <code title={server.served_digest ?? undefined}>{shortDigest(server.served_digest)}</code>
            </DescriptionListDescription>
          </DescriptionListGroup>
          <DescriptionListGroup>
            <DescriptionListTerm>Served since</DescriptionListTerm>
            <DescriptionListDescription>
              {server.served_at ? new Date(server.served_at).toLocaleString() : '-'}
            </DescriptionListDescription>
          </DescriptionListGroup>
        </DescriptionList>
      </CardBody>
    </Card>
  );
}
