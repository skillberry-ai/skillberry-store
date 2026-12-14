import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { useState } from 'react';
import {
  SkillBindingPicker,
  SKILL_PICKER_FIELDS,
  isPinnedReference,
  latestVersions,
  type SkillBindingChange,
} from './SkillBindingPicker';
import { skillsApi } from '@/services/api';
import type { Skill, UpdatePolicy } from '@/types';

const PDF_V1 = '11111111-1111-4111-8111-111111111111';
const PDF_V2 = '22222222-2222-4222-8222-222222222222';
const DOCX_V1 = '33333333-3333-4333-8333-333333333333';

function skill(uuid: string, name: string, parent: string | null, created_at: string): Skill {
  return { uuid, name, description: `${name} ${created_at}`, parent, created_at } as Skill;
}

// Two versions of pdf (v2 is HEAD: v2.parent = v1) and one of docx. The listing
// order is deliberately not the display order.
const SKILLS = [
  skill(PDF_V2, 'pdf', PDF_V1, '2026-02-01T00:00:00Z'),
  skill(DOCX_V1, 'docx', null, '2026-01-15T00:00:00Z'),
  skill(PDF_V1, 'pdf', null, '2026-01-01T00:00:00Z'),
];

interface HarnessProps {
  initial?: string;
  initialPolicy?: UpdatePolicy;
  onChange?: (change: SkillBindingChange) => void;
  onPolicyChange?: (policy: UpdatePolicy) => void;
}

/** A parent that holds the value, as the create and edit forms do. */
function Harness({ initial = '', initialPolicy = 'auto', onChange, onPolicyChange }: HarnessProps) {
  const [value, setValue] = useState(initial);
  const [policy, setPolicy] = useState<UpdatePolicy>(initialPolicy);
  return (
    <SkillBindingPicker
      value={value}
      policy={policy}
      onChange={change => {
        setValue(change.skill_uuid_or_name);
        onChange?.(change);
      }}
      onPolicyChange={next => {
        setPolicy(next);
        onPolicyChange?.(next);
      }}
    />
  );
}

function renderPicker(props: HarnessProps = {}) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <Harness {...props} />
    </QueryClientProvider>
  );
}

const optionLabels = (select: HTMLElement) =>
  Array.from((select as HTMLSelectElement).options).map(o => o.textContent ?? '');

describe('latestVersions', () => {
  it('finds the HEAD of each name by the parent rule', () => {
    const heads = latestVersions(SKILLS);
    expect(heads.get('pdf')?.uuid).toBe(PDF_V2);
    expect(heads.get('docx')?.uuid).toBe(DOCX_V1);
  });

  it('falls back to the newest created_at for a broken chain', () => {
    // Neither version points at the other: two candidates.
    const broken = [
      skill(PDF_V1, 'pdf', null, '2026-01-01T00:00:00Z'),
      skill(PDF_V2, 'pdf', null, '2026-03-01T00:00:00Z'),
    ];
    expect(latestVersions(broken).get('pdf')?.uuid).toBe(PDF_V2);
    // A cycle: no candidate at all.
    const cycle = [
      skill(PDF_V1, 'pdf', PDF_V2, '2026-04-01T00:00:00Z'),
      skill(PDF_V2, 'pdf', PDF_V1, '2026-03-01T00:00:00Z'),
    ];
    expect(latestVersions(cycle).get('pdf')?.uuid).toBe(PDF_V1);
  });
});

describe('isPinnedReference', () => {
  it('treats a UUID as pinned and a name as following', () => {
    expect(isPinnedReference(PDF_V1)).toBe(true);
    expect(isPinnedReference(PDF_V1.toUpperCase())).toBe(true);
    expect(isPinnedReference('pdf')).toBe(false);
    expect(isPinnedReference('')).toBe(false);
    expect(isPinnedReference(null)).toBe(false);
  });
});

describe('SkillBindingPicker', () => {
  beforeEach(() => {
    vi.spyOn(skillsApi, 'list').mockResolvedValue(SKILLS);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('requests the fields it needs to find the latest version', async () => {
    renderPicker();
    await screen.findByLabelText('Skill to follow');
    expect(skillsApi.list).toHaveBeenCalledWith({ fields: SKILL_PICKER_FIELDS });
    expect(SKILL_PICKER_FIELDS).toBe('uuid,name,description,parent,created_at');
  });

  it('defaults to follow mode', async () => {
    renderPicker();
    await screen.findByLabelText('Skill to follow');
    const follow = screen.getByLabelText(
      'Follow the latest version of a skill (by name)'
    ) as HTMLInputElement;
    expect(follow.checked).toBe(true);
    expect((screen.getByLabelText('Pin a specific version') as HTMLInputElement).checked).toBe(false);
  });

  it('lists each name once in follow mode and sends the name', async () => {
    const onChange = vi.fn();
    renderPicker({ onChange });
    const select = await screen.findByLabelText('Skill to follow');
    expect(optionLabels(select)).toEqual(['Select a skill...', 'docx', 'pdf']);
    await userEvent.selectOptions(select, 'pdf');
    expect(onChange).toHaveBeenLastCalledWith({
      skill_uuid_or_name: 'pdf',
      // The latest version, so the form can pre-fill name and description.
      skill: expect.objectContaining({ uuid: PDF_V2, name: 'pdf' }),
    });
  });

  it('lists versions newest first in pin mode, marks the latest, and sends the UUID', async () => {
    const onChange = vi.fn();
    renderPicker({ onChange });
    await screen.findByLabelText('Skill to follow');
    fireEvent.click(screen.getByLabelText('Pin a specific version'));
    const select = await screen.findByLabelText('Skill version to pin');
    const labels = optionLabels(select).slice(1);
    expect(labels.map(l => l.split(' @ ')[1].split(' ')[0])).toEqual([PDF_V2, DOCX_V1, PDF_V1]);
    expect(labels[0]).toContain('latest');
    expect(labels[1]).toContain('latest'); // the only docx version is its HEAD
    expect(labels[2]).not.toContain('latest');
    await userEvent.selectOptions(select, PDF_V1);
    expect(onChange).toHaveBeenLastCalledWith({
      skill_uuid_or_name: PDF_V1,
      skill: expect.objectContaining({ uuid: PDF_V1 }),
    });
  });

  it('opens an existing follower in follow mode with its name selected', async () => {
    renderPicker({ initial: 'pdf' });
    const select = (await screen.findByLabelText('Skill to follow')) as HTMLSelectElement;
    expect(select.value).toBe('pdf');
    const follow = screen.getByLabelText(
      'Follow the latest version of a skill (by name)'
    ) as HTMLInputElement;
    expect(follow.checked).toBe(true);
  });

  it('opens a pinned server in pin mode with its version selected', async () => {
    renderPicker({ initial: PDF_V1 });
    const select = (await screen.findByLabelText('Skill version to pin')) as HTMLSelectElement;
    expect(select.value).toBe(PDF_V1);
    expect((screen.getByLabelText('Pin a specific version') as HTMLInputElement).checked).toBe(true);
  });

  it('clears the chosen skill when the mode switches', async () => {
    const onChange = vi.fn();
    renderPicker({ initial: 'pdf', onChange });
    await screen.findByLabelText('Skill to follow');
    fireEvent.click(screen.getByLabelText('Pin a specific version'));
    expect(onChange).toHaveBeenLastCalledWith({ skill_uuid_or_name: '' });
    const select = (await screen.findByLabelText('Skill version to pin')) as HTMLSelectElement;
    expect(select.value).toBe('');
  });

  it('passes the policy through', async () => {
    const onPolicyChange = vi.fn();
    renderPicker({ onPolicyChange });
    await screen.findByLabelText('Skill to follow');
    expect((screen.getByLabelText('Auto') as HTMLInputElement).checked).toBe(true);
    expect(screen.getByText('Notify: changes wait for you to apply them')).toBeTruthy();
    fireEvent.click(screen.getByLabelText('Notify'));
    expect(onPolicyChange).toHaveBeenCalledWith('notify');
    await waitFor(() => expect((screen.getByLabelText('Notify') as HTMLInputElement).checked).toBe(true));
  });
});
