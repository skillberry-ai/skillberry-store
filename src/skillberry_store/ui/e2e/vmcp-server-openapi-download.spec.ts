// Copyright 2025 IBM Corp.
// Licensed under the Apache License, Version 2.0

import { test, expect, type APIRequestContext, type Page } from '@playwright/test';

/**
 * E2E tests for the OpenAPI specification download feature on VMCP Server Detail Page
 *
 * These tests verify:
 * 1. The download button is present and properly disabled when not connected
 * 2. The download button becomes enabled when connected to MCP server
 * 3. Clicking the download button triggers a file download
 * 4. The downloaded file has the correct name format
 * 5. The downloaded file contains valid OpenAPI JSON
 *
 * The specs seed their own tool, skill and vMCP server through the API and
 * remove them afterwards, so they do not depend on what the store already
 * holds. They need a running store: `npm run test:e2e` starts the Vite dev
 * server, which proxies the API to http://localhost:8000; or set
 * PLAYWRIGHT_BASE_URL to a store that serves the built UI itself (what
 * src/skillberry_store/tests/e2e/test_ui_playwright.py does under `make test`).
 */

const unique = (prefix: string) => `${prefix}_${Math.random().toString(36).slice(2, 10)}`;

const TOOL_CODE = (name: string) => `def ${name}(first: str, second: str) -> str:
    """Concatenate two strings

    Args:
        first: first string
        second: second string

    Returns:
        Concatenated string
    """
    return first + " " + second
`;

interface Seeded {
  toolUuid: string;
  skillUuid: string;
  serverUuid: string;
  serverName: string;
  port: number;
}

async function ok(response: Awaited<ReturnType<APIRequestContext['get']>>) {
  expect(response.ok(), `${response.url()}: ${await response.text()}`).toBeTruthy();
  return response.json();
}

async function seedServer(request: APIRequestContext): Promise<Seeded> {
  const toolName = unique('ui_concat');
  const tool = await ok(
    await request.post('/tools/add', {
      params: { tool_name: toolName, update: 'true' },
      multipart: {
        tool: { name: `${toolName}.py`, mimeType: 'text/x-python', buffer: Buffer.from(TOOL_CODE(toolName)) },
      },
    })
  );
  const skill = await ok(
    await request.post('/skills/', {
      params: new URLSearchParams({
        name: unique('ui_skill'),
        description: 'Skill behind the OpenAPI download e2e spec',
        tool_uuids: tool.uuid,
      }),
    })
  );
  // Upper case and punctuation exercise the filename sanitising.
  const serverName = unique('UI-OpenAPI');
  const server = await ok(
    await request.post('/vmcp_servers/', {
      params: { name: serverName, description: 'OpenAPI download e2e server', skill_uuid: skill.uuid },
    })
  );
  // The server is started in the background; wait until the store reports it.
  await expect(async () => {
    const current = await ok(await request.get(`/vmcp_servers/${server.uuid}`));
    expect(current.running).toBe(true);
  }).toPass({ timeout: 30_000 });
  return { toolUuid: tool.uuid, skillUuid: skill.uuid, serverUuid: server.uuid, serverName, port: server.port };
}

async function removeSeeded(request: APIRequestContext, seeded: Seeded | undefined) {
  if (!seeded) return;
  await request.delete(`/vmcp_servers/${seeded.serverUuid}`);
  await request.delete(`/skills/${seeded.skillUuid}`);
  await request.delete(`/tools/${seeded.toolUuid}`);
}

const downloadButton = (page: Page) => page.getByRole('button', { name: /download openapi spec/i });
// Exact match: a /connected/i regex also matches the "Disconnected" label.
const connectedLabel = (page: Page) => page.getByText('Connected', { exact: true });
const disconnectedLabel = (page: Page) => page.getByText('Disconnected', { exact: true });

test.describe('VMCP Server OpenAPI Download', () => {
  // One seeded server shared by the specs in this file.
  test.describe.configure({ mode: 'serial' });

  let seeded: Seeded | undefined;

  test.beforeAll(async ({ request }) => {
    seeded = await seedServer(request);
  });

  test.afterAll(async ({ request }) => {
    await removeSeeded(request, seeded);
  });

  async function openServer(page: Page) {
    // Navigate to the VMCP servers list page and open the seeded server from it
    await page.goto('/ui/vmcp-servers');
    // Search for it: the list is paginated, and the store may hold other servers.
    await page.getByPlaceholder('Search VMCP servers...').fill(seeded!.serverName);
    await page.getByText(seeded!.serverName, { exact: true }).first().click();
    await expect(page).toHaveURL(new RegExp(`/ui/vmcp-servers/${seeded!.serverUuid}$`));
    await expect(page.getByRole('heading', { name: seeded!.serverName })).toBeVisible();
  }

  async function openConnectedServer(page: Page) {
    await openServer(page);
    // The page connects to the server's MCP endpoint on its own.
    await expect(connectedLabel(page)).toBeVisible({ timeout: 20_000 });
  }

  // Make the page's MCP connection fail, leaving it disconnected.
  async function blockMcpEndpoint(page: Page) {
    await page.route(`http://localhost:${seeded!.port}/**`, route => route.abort());
  }

  test('should show download button in disabled state when not connected', async ({ page }) => {
    await blockMcpEndpoint(page);
    await openServer(page);

    await expect(disconnectedLabel(page)).toBeVisible({ timeout: 20_000 });
    await expect(downloadButton(page)).toBeVisible();
    await expect(downloadButton(page)).toBeDisabled();
  });

  test('should enable download button when connected to MCP server', async ({ page }) => {
    await openConnectedServer(page);

    await expect(downloadButton(page)).toBeEnabled();
  });

  test('should show tooltip on download button', async ({ page }) => {
    await openConnectedServer(page);

    // Hover over the button to show tooltip
    await downloadButton(page).hover();

    const tooltip = page.locator('[role="tooltip"]');
    await expect(tooltip).toBeVisible({ timeout: 2000 });
    await expect(tooltip).toHaveText(/download openapi specification/i);
  });

  test('should trigger download when button is clicked (if connected)', async ({ page }) => {
    await openConnectedServer(page);

    // Set up download listener before clicking
    const downloadPromise = page.waitForEvent('download', { timeout: 5000 });
    await downloadButton(page).click();
    const download = await downloadPromise;

    // Verify the filename format: {sanitised server name}_openapi.json
    const expectedName = `${seeded!.serverName.replace(/[^a-z0-9]/gi, '_').toLowerCase()}_openapi.json`;
    expect(download.suggestedFilename()).toBe(expectedName);

    const spec = await readJson(download);

    // Verify it's a valid OpenAPI spec
    expect(spec.openapi).toBe('3.0.3');
    expect(spec.info.title).toBe(`${seeded!.serverName} - Virtual MCP Server API`);
    expect(spec.servers[0].url).toBe(`http://localhost:${seeded!.port}`);
    expect(spec.paths).toBeDefined();
    expect(spec.components).toBeDefined();
  });

  test('should generate OpenAPI spec with tools and prompts', async ({ page }) => {
    await openConnectedServer(page);
    await expect(page.getByText(/available tools/i)).toBeVisible();

    const downloadPromise = page.waitForEvent('download', { timeout: 5000 });
    await downloadButton(page).click();
    const spec = await readJson(await downloadPromise);

    // The seeded skill carries one tool, which must show up as a path with
    // its request schema.
    const toolPaths = Object.keys(spec.paths).filter(p => p.startsWith('/tools/'));
    expect(toolPaths).toHaveLength(1);
    const schemaName = toolPaths[0].slice('/tools/'.length) + 'Request';
    expect(spec.components.schemas[schemaName].properties).toHaveProperty('first');
    expect(spec.components.schemas[schemaName].properties).toHaveProperty('second');
  });

  test('should display download button with correct icon', async ({ page }) => {
    await openServer(page);

    await expect(downloadButton(page)).toBeVisible();
    // Verify the button has a download icon (DownloadIcon from PatternFly)
    await expect(downloadButton(page).locator('svg')).toBeVisible();
  });

  test('should position download button correctly in the page header', async ({ page }) => {
    await openServer(page);

    // The download button should be in the same row as Edit and Delete buttons
    const editButton = page.getByRole('button', { name: 'Edit', exact: true });
    const deleteButton = page.getByRole('button', { name: 'Delete', exact: true });

    await expect(downloadButton(page)).toBeVisible();
    await expect(editButton).toBeVisible();
    await expect(deleteButton).toBeVisible();

    const downloadBox = await downloadButton(page).boundingBox();
    const editBox = await editButton.boundingBox();
    expect(downloadBox).not.toBeNull();
    expect(editBox).not.toBeNull();
    // Buttons should be roughly on the same horizontal line (within 20px)
    expect(Math.abs(downloadBox!.y - editBox!.y)).toBeLessThan(20);
  });

  test('should not trigger download when disconnected', async ({ page }) => {
    await blockMcpEndpoint(page);
    await openServer(page);
    await expect(disconnectedLabel(page)).toBeVisible({ timeout: 20_000 });

    // Button should be disabled
    await expect(downloadButton(page)).toBeDisabled();

    // Verify no download event occurs even if we try to click
    let downloadTriggered = false;
    page.on('download', () => {
      downloadTriggered = true;
    });

    // Try to click (should not work since disabled)
    await downloadButton(page).click({ force: true }).catch(() => {
      // Expected to fail since button is disabled
    });

    // Wait a bit to ensure no download was triggered
    await page.waitForTimeout(1000);
    expect(downloadTriggered).toBe(false);
  });
});

async function readJson(download: { createReadStream(): Promise<NodeJS.ReadableStream> }) {
  const stream = await download.createReadStream();
  const chunks: Buffer[] = [];
  for await (const chunk of stream) {
    chunks.push(chunk as Buffer);
  }
  return JSON.parse(Buffer.concat(chunks).toString('utf-8'));
}
