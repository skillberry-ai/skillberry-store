// Copyright 2025 IBM Corp.
// Licensed under the Apache License, Version 2.0

/**
 * Choose the skill a vNFS or vMCP server serves, and how it follows it
 * (docs/update-channel.md §11.9).
 *
 * The reference's form decides the binding (§10.3 R1): a **name** follows the
 * latest version of that skill, a **UUID** pins one version. Both are sent as
 * `skill_uuid_or_name`. The picker offers the two modes explicitly, so the
 * user never has to know that rule:
 *
 * - "Follow" lists each skill *name* once and sends the name;
 * - "Pin" lists every version, newest first, with the latest one marked, and
 *   sends the version's UUID.
 *
 * The default (`narrow`) skill listing has neither `parent` nor `created_at`,
 * so the picker asks for them explicitly. The latest version (HEAD) of a name
 * is the one no other version of that name points at as its `parent`, the
 * rule the server uses; the newest `created_at` is the fallback for a broken
 * chain.
 */

import { useEffect, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import {
  FormGroup,
  FormSelect,
  FormSelectOption,
  HelperText,
  HelperTextItem,
  Radio,
  Spinner,
} from '@patternfly/react-core';
import { skillsApi } from '@/services/api';
import type { Skill, UpdatePolicy } from '@/types';

export const SKILL_PICKER_FIELDS = 'uuid,name,description,parent,created_at';

export type BindingMode = 'follow' | 'pin';

const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** Whether a reference pins a version (a UUID) rather than following a name. */
export function isPinnedReference(reference: string | null | undefined): boolean {
  return !!reference && UUID_RE.test(reference.trim());
}

function byNewest(a: Skill, b: Skill): number {
  return (b.created_at ?? '').localeCompare(a.created_at ?? '');
}

/**
 * The latest version of each name, keyed by name.
 *
 * The HEAD is the version no other version of the name names as its
 * `parent`. If the chain is broken (no such version, or several), the newest
 * `created_at` among the candidates wins.
 */
export function latestVersions(skills: Skill[]): Map<string, Skill> {
  const byName = new Map<string, Skill[]>();
  for (const skill of skills) {
    const versions = byName.get(skill.name) ?? [];
    versions.push(skill);
    byName.set(skill.name, versions);
  }
  const heads = new Map<string, Skill>();
  for (const [name, versions] of byName) {
    const parents = new Set(versions.map(v => v.parent).filter(Boolean));
    const candidates = versions.filter(v => !parents.has(v.uuid));
    const pool = candidates.length > 0 ? candidates : versions;
    heads.set(name, [...pool].sort(byNewest)[0]);
  }
  return heads;
}

export interface SkillBindingChange {
  /** The value to send as `skill_uuid_or_name`; `''` when nothing is chosen. */
  skill_uuid_or_name: string;
  /** The chosen skill (the latest version, in follow mode). */
  skill?: Skill;
}

export interface SkillBindingPickerProps {
  /** The current `skill_uuid_or_name` (`''` for none). */
  value: string;
  policy: UpdatePolicy;
  onChange: (change: SkillBindingChange) => void;
  onPolicyChange: (policy: UpdatePolicy) => void;
  /** Prefix for element ids, so two pickers can share a page. */
  idPrefix?: string;
}

export function SkillBindingPicker({
  value,
  policy,
  onChange,
  onPolicyChange,
  idPrefix = 'skill-binding',
}: SkillBindingPickerProps) {
  const [mode, setMode] = useState<BindingMode>(isPinnedReference(value) ? 'pin' : 'follow');

  // An edit form receives its value after the server loads: keep the mode in
  // step with a value that arrives later (an existing follower opens in follow
  // mode with its name selected, a pinned server in pin mode).
  useEffect(() => {
    if (value) setMode(isPinnedReference(value) ? 'pin' : 'follow');
  }, [value]);

  const { data: skills, isLoading } = useQuery({
    queryKey: ['skills', 'binding-picker'],
    queryFn: () => skillsApi.list({ fields: SKILL_PICKER_FIELDS }),
  });

  const heads = useMemo(() => latestVersions(skills ?? []), [skills]);
  const names = useMemo(() => [...heads.keys()].sort((a, b) => a.localeCompare(b)), [heads]);
  const versions = useMemo(() => [...(skills ?? [])].sort(byNewest), [skills]);
  const headUuids = useMemo(() => new Set([...heads.values()].map(h => h.uuid)), [heads]);

  const switchMode = (next: BindingMode) => {
    if (next === mode) return;
    setMode(next);
    // The chosen skill means something different in each mode: clear it.
    onChange({ skill_uuid_or_name: '' });
  };

  const choose = (selected: string) => {
    if (!selected) {
      onChange({ skill_uuid_or_name: '' });
      return;
    }
    if (mode === 'follow') {
      onChange({ skill_uuid_or_name: selected, skill: heads.get(selected) });
    } else {
      onChange({ skill_uuid_or_name: selected, skill: versions.find(v => v.uuid === selected) });
    }
  };

  const followId = `${idPrefix}-follow`;
  const pinId = `${idPrefix}-pin`;
  const selectId = `${idPrefix}-skill`;

  return (
    <>
      <FormGroup label="Skill" fieldId={selectId} role="radiogroup" isStack>
        <Radio
          id={followId}
          name={`${idPrefix}-mode`}
          label="Follow the latest version of a skill (by name)"
          isChecked={mode === 'follow'}
          onChange={() => switchMode('follow')}
        />
        <Radio
          id={pinId}
          name={`${idPrefix}-mode`}
          label="Pin a specific version"
          isChecked={mode === 'pin'}
          onChange={() => switchMode('pin')}
        />
        {isLoading ? (
          <Spinner size="md" aria-label="Loading skills" />
        ) : (
          <FormSelect
            id={selectId}
            aria-label={mode === 'follow' ? 'Skill to follow' : 'Skill version to pin'}
            value={value}
            onChange={(_e, selected) => choose(selected)}
          >
            <FormSelectOption
              value=""
              label={mode === 'follow' ? 'Select a skill...' : 'Select a version...'}
            />
            {mode === 'follow'
              ? names.map(name => (
                  <FormSelectOption key={name} value={name} label={name} />
                ))
              : versions.map(version => (
                  <FormSelectOption
                    key={version.uuid}
                    value={version.uuid}
                    label={`${version.name} @ ${version.uuid}${
                      version.created_at ? ` (${version.created_at})` : ''
                    }${headUuids.has(version.uuid) ? ' — latest' : ''}`}
                  />
                ))}
          </FormSelect>
        )}
        <HelperText>
          <HelperTextItem>
            {mode === 'follow'
              ? 'The server moves to each new version of this skill.'
              : 'The server keeps serving this exact version.'}
          </HelperTextItem>
        </HelperText>
      </FormGroup>
      <FormGroup label="Update policy" fieldId={`${idPrefix}-policy`} role="radiogroup" isInline>
        <Radio
          id={`${idPrefix}-policy-auto`}
          name={`${idPrefix}-policy`}
          label="Auto"
          isChecked={policy === 'auto'}
          onChange={() => onPolicyChange('auto')}
        />
        <Radio
          id={`${idPrefix}-policy-notify`}
          name={`${idPrefix}-policy`}
          label="Notify"
          isChecked={policy === 'notify'}
          onChange={() => onPolicyChange('notify')}
        />
        <HelperText>
          <HelperTextItem>Notify: changes wait for you to apply them</HelperTextItem>
        </HelperText>
      </FormGroup>
    </>
  );
}
