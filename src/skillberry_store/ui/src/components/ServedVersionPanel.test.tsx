import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor, fireEvent } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { ServedVersionPanel, shortDigest } from './ServedVersionPanel';
import { vmcpApi, vnfsApi } from '@/services/api';
import type { SkillBinding } from '@/types';

const V1 = '11111111-1111-4111-8111-111111111111';
const V2 = '22222222-2222-4222-8222-222222222222';
const DIGEST = 'sha256:0123456789abcdef0123456789abcdef';

type Server = SkillBinding & { uuid: string };

const FOLLOWER: Server = {
  uuid: 'srv-1',
  skill_uuid_or_name: 'pdf',
  update_policy: 'auto',
  served_uuid: V1,
  served_digest: DIGEST,
  served_at: '2026-01-01T00:00:00Z',
  follow_status: 'ok',
  pending_uuid: null,
  pending_digest: null,
  update_editable: true,
};

function renderPanel(
  server: Server,
  kind: 'vnfs' | 'vmcp' = 'vnfs',
  skillName?: string,
  onApplied = vi.fn()
) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const invalidate = vi.spyOn(client, 'invalidateQueries');
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ServedVersionPanel kind={kind} server={server} skillName={skillName} onApplied={onApplied} />
      </MemoryRouter>
    </QueryClientProvider>
  );
  return { ...view, invalidate, onApplied };
}

describe('shortDigest', () => {
  it('shows the first twelve hex characters', () => {
    expect(shortDigest(DIGEST)).toBe('0123456789ab');
    expect(shortDigest(null)).toBe('-');
  });
});

describe('ServedVersionPanel', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('renders a follower', () => {
    renderPanel(FOLLOWER);
    expect((screen.getByTestId('served-binding')).textContent).toContain('Follows pdf');
    expect(screen.getByText('Auto')).toBeTruthy();
    expect((screen.getByText(V1).closest('a'))?.getAttribute('href')).toBe(`/skills/${V1}`);
    expect(screen.getByText('0123456789ab')).toBeTruthy();
    expect(screen.queryByText('A newer version is available')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Apply update' })).toBeNull();
  });

  it('renders a pinned server', () => {
    renderPanel({ ...FOLLOWER, skill_uuid_or_name: V1 }, 'vnfs', 'pdf');
    expect((screen.getByTestId('served-binding')).textContent).toContain(`Pinned to pdf @ ${V1}`);
  });

  it('warns when the followed skill is gone', () => {
    renderPanel({
      ...FOLLOWER,
      served_uuid: null,
      follow_status: 'skill_not_found',
    });
    expect((screen.getByText(/No skill named/)).textContent).toContain(
      'No skill named pdf exists; serving nothing'
    );
    expect(screen.getByText('Nothing')).toBeTruthy();
  });

  it('renders a pending update with the notify policy', () => {
    renderPanel({
      ...FOLLOWER,
      update_policy: 'notify',
      pending_uuid: V2,
      pending_digest: 'sha256:ffff',
    });
    expect(screen.getByText('Notify')).toBeTruthy();
    expect(screen.getByText('A newer version is available')).toBeTruthy();
    expect(screen.getByText(V2)).toBeTruthy();
    expect((screen.getByRole('button', { name: 'Apply update' }) as HTMLButtonElement).disabled).toBe(false);
  });

  it('describes a pending in-place change of the served version', () => {
    renderPanel({ ...FOLLOWER, update_policy: 'notify', pending_uuid: V1, pending_digest: 'sha256:ffff' });
    expect(screen.getByText(/changed in place/)).toBeTruthy();
  });

  it.each([
    ['vnfs' as const, () => vnfsApi],
    ['vmcp' as const, () => vmcpApi],
  ])('Apply calls applyUpdate on %s and refreshes', async (kind, api) => {
    const result = { applied: true, served_uuid: V2, served_digest: 'sha256:ffff', follow_status: 'ok' as const };
    const apply = vi.spyOn(api(), 'applyUpdate').mockResolvedValue(result);
    const { invalidate, onApplied } = renderPanel(
      { ...FOLLOWER, update_policy: 'notify', pending_uuid: V2, pending_digest: 'sha256:ffff' },
      kind
    );
    fireEvent.click(screen.getByRole('button', { name: 'Apply update' }));
    await waitFor(() => expect(apply).toHaveBeenCalledWith('srv-1'));
    await waitFor(() => expect(onApplied).toHaveBeenCalledWith(result));
    expect(invalidate).toHaveBeenCalledWith({ queryKey: [`${kind}-servers`] });
  });

  it('shows an error when applying fails', async () => {
    vi.spyOn(vnfsApi, 'applyUpdate').mockRejectedValue(new Error('boom'));
    renderPanel({ ...FOLLOWER, update_policy: 'notify', pending_uuid: V2, pending_digest: 'sha256:ffff' });
    fireEvent.click(screen.getByRole('button', { name: 'Apply update' }));
    expect(await screen.findByText('boom')).toBeTruthy();
  });

  it('disables Apply without update rights', () => {
    const apply = vi.spyOn(vnfsApi, 'applyUpdate');
    renderPanel({
      ...FOLLOWER,
      update_policy: 'notify',
      pending_uuid: V2,
      pending_digest: 'sha256:ffff',
      update_editable: false,
    });
    const button = screen.getByRole('button', { name: 'Apply update' });
    expect((button as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(button);
    expect(apply).not.toHaveBeenCalled();
  });

  it('says so when the server has no skill', () => {
    renderPanel({ uuid: 'srv-2', skill_uuid_or_name: null });
    expect(screen.getByText('This server is not bound to a skill.')).toBeTruthy();
  });
});

beforeEach(() => {
  // Keep each test's API spies isolated.
  vi.restoreAllMocks();
});
