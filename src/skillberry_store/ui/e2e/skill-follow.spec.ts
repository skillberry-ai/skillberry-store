// Copyright 2025 IBM Corp.
// Licensed under the Apache License, Version 2.0

import { test, expect, type APIRequestContext, type Page } from '@playwright/test';

/**
 * Skill follow mode in the GUI (docs/update-channel.md §11.9, stage 7).
 *
 * Creates a vNFS server in follow mode from the dialog, then creates a new
 * version of its skill through the API, and checks that the detail page shows
 * the server moving to it: at once under `auto`, and through "Update available"
 * and Apply under `notify`.
 *
 * Needs a running store. `npm run test:e2e` starts the Vite dev server, which
 * proxies the API to http://localhost:8000; or set PLAYWRIGHT_BASE_URL to a
 * store that serves the built UI itself.
 */

const unique = (prefix: string) => `${prefix}_${Math.random().toString(36).slice(2, 10)}`;

async function createSkillVersion(request: APIRequestContext, name: string, description: string) {
  const response = await request.post('/skills/', { params: { name, description } });
  expect(response.ok(), await response.text()).toBeTruthy();
  return (await response.json()).uuid as string;
}

async function createFollowerFromTheDialog(page: Page, skillName: string, policy: 'Auto' | 'Notify') {
  await page.goto('/ui/vnfs-servers');
  await page.waitForLoadState('networkidle');
  await page.getByRole('button', { name: 'Create vNFS Server' }).first().click();
  const dialog = page.getByRole('dialog');
  await expect(
    dialog.getByLabel('Follow the latest version of a skill (by name)')
  ).toBeChecked();
  await dialog.getByLabel('Skill to follow').selectOption(skillName);
  // Picking a skill pre-fills the server's name.
  await expect(dialog.locator('#server-name')).toHaveValue(skillName);
  if (policy === 'Notify') {
    await dialog.getByLabel('Notify', { exact: true }).check();
  }
  await dialog.getByRole('button', { name: 'Create', exact: true }).click();
  await expect(dialog).toBeHidden();
  // Open the new server's detail page from the list.
  await page.getByRole('gridcell', { name: skillName, exact: true }).first().click();
  await expect(page.getByTestId('served-binding')).toContainText(`Follows ${skillName}`);
}

async function deleteServer(request: APIRequestContext, name: string) {
  const response = await request.get(`/vnfs_servers/${encodeURIComponent(name)}`);
  if (response.ok()) {
    const { uuid } = await response.json();
    await request.delete(`/vnfs_servers/${uuid}`);
  }
}

test.describe('Skill follow mode', () => {
  test('a follower created from the dialog moves to a new version', async ({ page, request }) => {
    const name = unique('ui_follow');
    const v1 = await createSkillVersion(request, name, 'Version one');
    try {
      await createFollowerFromTheDialog(page, name, 'Auto');
      await expect(page.getByRole('link', { name: v1 })).toBeVisible();

      const v2 = await createSkillVersion(request, name, 'Version two');
      await expect(async () => {
        await page.reload();
        await expect(page.getByRole('link', { name: v2 })).toBeVisible({ timeout: 1000 });
      }).toPass({ timeout: 15_000 });
      await expect(page.getByText('A newer version is available')).toBeHidden();
    } finally {
      await deleteServer(request, name);
    }
  });

  test('under notify, an update waits until Apply is clicked', async ({ page, request }) => {
    const name = unique('ui_notify');
    const v1 = await createSkillVersion(request, name, 'Version one');
    try {
      await createFollowerFromTheDialog(page, name, 'Notify');
      await expect(page.getByRole('link', { name: v1 })).toBeVisible();

      const v2 = await createSkillVersion(request, name, 'Version two');
      await expect(async () => {
        await page.reload();
        await expect(page.getByText('A newer version is available')).toBeVisible({ timeout: 1000 });
      }).toPass({ timeout: 15_000 });
      // Still serving the old version.
      await expect(page.getByRole('link', { name: v1 })).toBeVisible();

      await page.getByRole('button', { name: 'Apply update' }).click();
      await expect(page.getByRole('link', { name: v2 })).toBeVisible({ timeout: 10_000 });
      await expect(page.getByText('A newer version is available')).toBeHidden();
    } finally {
      await deleteServer(request, name);
    }
  });
});
