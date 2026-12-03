// Copyright 2025 IBM Corp.
// Licensed under the Apache License, Version 2.0

import type {
  NpxPublishMode,
  Tool,
  Skill,
  Snippet,
  VMCPServer,
  VNFSServer,
  SearchResult,
  ExecutionResult,
  Plugin,
  PluginActionResult,
  ApplyUpdateResult,
} from '@/types';
import type { CliArtifact, CliFormat, CliPlatform } from '@/types/cli';

const API_BASE = '';

class ApiError extends Error {
  constructor(
    message: string,
    public status?: number
  ) {
    super(message);
    this.name = 'ApiError';
  }
}

async function handleResponse<T>(response: Response): Promise<T> {
  if (!response.ok) {
    const error = await response.json().catch(() => ({
      detail: response.statusText,
    }));
    const detail = error.detail;
    const message = Array.isArray(detail)
      ? detail.map((e: any) => e.msg || JSON.stringify(e)).join('; ')
      : typeof detail === 'string'
        ? detail
        : JSON.stringify(detail);
    throw new ApiError(message || 'An error occurred', response.status);
  }
  return response.json();
}

// ── Shared shape for paginated list responses ────────────────────────────
export interface PagedResponse<T> {
  items: T[];
  total: number;
  offset: number;
  limit: number | null;
}

// ── Facets returned by GET /facets/{type} ────────────────────────────────
export interface FacetsResponse {
  tags: string[];
  namespaces: string[];
  states: string[];
}

// Options accepted by the paginated list endpoints (snippets/skills/tools).
export interface ListPagedOptions {
  limit: number;
  offset: number;
  search?: string;
  tags?: string[];
  state?: string;
  sort?: string;
  fields?: string;
}

export interface SkillListOptions {
  fields?: string;
}

function buildListParams(opts: ListPagedOptions): URLSearchParams {
  const params = new URLSearchParams();
  params.set('limit', String(opts.limit));
  params.set('offset', String(opts.offset));
  if (opts.fields) params.set('fields', opts.fields);
  if (opts.search) params.set('search', opts.search);
  if (opts.state) params.set('state', opts.state);
  if (opts.sort) params.set('sort', opts.sort);
  if (opts.tags && opts.tags.length > 0) {
    opts.tags.forEach(t => params.append('tags', t));
  }
  return params;
}

// Tools API
export const toolsApi = {
  list: async (): Promise<Tool[]> => {
    const response = await fetch(`${API_BASE}/tools/`);
    return handleResponse<Tool[]>(response);
  },

  listPaged: async (opts: ListPagedOptions): Promise<PagedResponse<Tool>> => {
    const params = buildListParams(opts);
    const response = await fetch(`${API_BASE}/tools/?${params.toString()}`);
    return handleResponse<PagedResponse<Tool>>(response);
  },

  facets: async (): Promise<FacetsResponse> => {
    const response = await fetch(`${API_BASE}/facets/tools`);
    return handleResponse<FacetsResponse>(response);
  },

  get: async (uuid: string): Promise<Tool> => {
    // ?fields=full — the get endpoints default to the ``narrow`` preset
    // (see services/field_selection.py), which is scoped to what the
    // list page renders. Detail views and export flows need every
    // persisted field, so we opt into ``full`` here.
    const response = await fetch(`${API_BASE}/tools/${uuid}?fields=full`);
    return handleResponse<Tool>(response);
  },

  getModule: async (name: string): Promise<string> => {
    const response = await fetch(`${API_BASE}/tools/${name}/module`);
    if (!response.ok) {
      throw new ApiError('Failed to fetch module', response.status);
    }
    return response.text();
  },

  create: async (moduleFile: File, toolName?: string, update = false): Promise<Tool> => {
    const formData = new FormData();
    formData.append('tool', moduleFile);
    
    // Add optional parameters as query params
    const params = new URLSearchParams();
    if (toolName) {
      params.append('tool_name', toolName);
    }
    params.append('update', String(update));

    const response = await fetch(`${API_BASE}/tools/add?${params.toString()}`, {
      method: 'POST',
      body: formData,
    });
    return handleResponse<Tool>(response);
  },

  update: async (uuid: string, tool: Tool): Promise<{ message: string }> => {
    const response = await fetch(`${API_BASE}/tools/${uuid}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(tool),
    });
    return handleResponse<{ message: string }>(response);
  },

  delete: async (uuid: string): Promise<{ message: string }> => {
    const response = await fetch(`${API_BASE}/tools/${uuid}`, {
      method: 'DELETE',
    });
    return handleResponse<{ message: string }>(response);
  },

  execute: async (
    name: string,
    parameters?: Record<string, any>
  ): Promise<ExecutionResult> => {
    const response = await fetch(`${API_BASE}/tools/${name}/execute`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(parameters || {}),
    });
    return handleResponse<ExecutionResult>(response);
  },

  search: async (
    searchTerm: string,
    maxResults = 5,
    threshold = 1
  ): Promise<SearchResult[]> => {
    const params = new URLSearchParams({
      search_term: searchTerm,
      max_number_of_results: maxResults.toString(),
      similarity_threshold: threshold.toString(),
    });
    const response = await fetch(`${API_BASE}/search/tools?${params}`);
    return handleResponse<SearchResult[]>(response);
  },

  searchProjected: async (
    searchTerm: string,
    maxResults = 5,
    threshold = 1,
    fields = 'narrow',
  ): Promise<Array<Tool & { similarity_score: number }>> => {
    const params = new URLSearchParams({
      search_term: searchTerm,
      max_number_of_results: maxResults.toString(),
      similarity_threshold: threshold.toString(),
      fields,
    });
    const response = await fetch(`${API_BASE}/search/tools?${params}`);
    return handleResponse<Array<Tool & { similarity_score: number }>>(response);
  },
};

// Skills API
export const skillsApi = {
  // `fields` selects the returned fields (default: the server's `narrow`
  // preset). The skill binding picker asks for `parent` and `created_at`, which
  // `narrow` omits, to tell the latest version of each name.
  list: async (options: SkillListOptions = {}): Promise<Skill[]> => {
    const query = options.fields ? `?${new URLSearchParams({ fields: options.fields })}` : '';
    const response = await fetch(`${API_BASE}/skills/${query}`);
    return handleResponse<Skill[]>(response);
  },

  listPaged: async (opts: ListPagedOptions): Promise<PagedResponse<Skill>> => {
    const params = buildListParams(opts);
    const response = await fetch(`${API_BASE}/skills/?${params.toString()}`);
    return handleResponse<PagedResponse<Skill>>(response);
  },

  facets: async (): Promise<FacetsResponse> => {
    const response = await fetch(`${API_BASE}/facets/skills`);
    return handleResponse<FacetsResponse>(response);
  },

  get: async (uuid: string): Promise<Skill> => {
    // ?fields=full — see toolsApi.get; on skills, ``full`` is also what
    // triggers the ``_populate`` mechanism that inlines ``tools`` /
    // ``snippets`` on the returned object.
    const response = await fetch(`${API_BASE}/skills/${uuid}?fields=full`);
    return handleResponse<Skill>(response);
  },

  // The `npx skills add` command for one skill, composed server-side.
  //
  // `_npx_install` carries no preset tag, so it has to be named explicitly —
  // that is deliberate: the value is a capability URL and should not ride along
  // on payloads nobody asked for (docs/design/npx.md §4.3.5). `npx_agent` is
  // what the agent picker sends, so the command string has exactly one author.
  //
  // Resolves to `null` when the store does not publish for npx, does not know
  // its own public URL, or this is a superseded version of the skill. None of
  // those is an error the reader can act on.
  npxInstallCommand: async (
    uuidOrName: string,
    agent: string
  ): Promise<string | null> => {
    return (await skillsApi.npxState(uuidOrName, agent)).command;
  },

  // Everything the "Install with npx" card needs, in one request: the command
  // (when there is one) plus the state its switch renders — the store's master
  // switch, this skill's own flag, and whether the caller may change it.
  //
  // Fetched together rather than derived from the skill the page already holds,
  // because the command depends on the chosen agent and has to be re-fetched
  // when the picker changes anyway.
  npxState: async (
    uuidOrName: string,
    agent: string
  ): Promise<{
    command: string | null;
    mode: NpxPublishMode | null;
    flag: boolean | null;
    editable: boolean;
  }> => {
    const params = new URLSearchParams({
      fields: 'npx_publish,npx_publish_mode,npx_publish_editable,_npx_install',
      npx_agent: agent,
    });
    const response = await fetch(
      `${API_BASE}/skills/${encodeURIComponent(uuidOrName)}?${params}`
    );
    const body = await handleResponse<{
      _npx_install?: string;
      npx_publish?: boolean | null;
      npx_publish_mode?: NpxPublishMode;
      npx_publish_editable?: boolean;
    }>(response);
    return {
      command: body._npx_install ?? null,
      mode: body.npx_publish_mode ?? null,
      flag: body.npx_publish ?? null,
      editable: body.npx_publish_editable === true,
    };
  },

  create: async (skill: Omit<Skill, 'uuid'>): Promise<Skill> => {
    const response = await fetch(`${API_BASE}/skills/`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(skill),
    });
    return handleResponse<Skill>(response);
  },

  update: async (name: string, skill: Skill): Promise<{ message: string }> => {
    const response = await fetch(`${API_BASE}/skills/${name}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(skill),
    });
    return handleResponse<{ message: string }>(response);
  },

  delete: async (
    name: string,
    options?: { deleteTools?: boolean; deleteSnippets?: boolean }
  ): Promise<{ message: string }> => {
    const params = new URLSearchParams();
    if (options?.deleteTools) params.set('delete_tools', 'true');
    if (options?.deleteSnippets) params.set('delete_snippets', 'true');
    const query = params.toString() ? `?${params}` : '';
    const response = await fetch(`${API_BASE}/skills/${name}${query}`, {
      method: 'DELETE',
    });
    return handleResponse<{ message: string }>(response);
  },

  search: async (
    searchTerm: string,
    maxResults = 5,
    threshold = 1
  ): Promise<SearchResult[]> => {
    const params = new URLSearchParams({
      search_term: searchTerm,
      max_number_of_results: maxResults.toString(),
      similarity_threshold: threshold.toString(),
    });
    const response = await fetch(`${API_BASE}/search/skills?${params}`);
    return handleResponse<SearchResult[]>(response);
  },

  searchProjected: async (
    searchTerm: string,
    maxResults = 5,
    threshold = 1,
    fields = 'narrow',
  ): Promise<Array<Skill & { similarity_score: number }>> => {
    const params = new URLSearchParams({
      search_term: searchTerm,
      max_number_of_results: maxResults.toString(),
      similarity_threshold: threshold.toString(),
      fields,
    });
    const response = await fetch(`${API_BASE}/search/skills?${params}`);
    return handleResponse<Array<Skill & { similarity_score: number }>>(response);
  },
};

// Snippets API
export const snippetsApi = {
  list: async (): Promise<Snippet[]> => {
    const response = await fetch(`${API_BASE}/snippets/`);
    return handleResponse<Snippet[]>(response);
  },

  listPaged: async (opts: ListPagedOptions): Promise<PagedResponse<Snippet>> => {
    const params = buildListParams(opts);
    const response = await fetch(`${API_BASE}/snippets/?${params.toString()}`);
    return handleResponse<PagedResponse<Snippet>>(response);
  },

  facets: async (): Promise<FacetsResponse> => {
    const response = await fetch(`${API_BASE}/facets/snippets`);
    return handleResponse<FacetsResponse>(response);
  },

  get: async (uuid: string): Promise<Snippet> => {
    // ?fields=full — see toolsApi.get. Without this the response omits
    // ``content`` and the detail view / export path both break.
    const response = await fetch(`${API_BASE}/snippets/${uuid}?fields=full`);
    return handleResponse<Snippet>(response);
  },

  create: async (snippet: Omit<Snippet, 'uuid'>): Promise<Snippet> => {
    // Build query parameters for form data
    const params = new URLSearchParams({
      name: snippet.name,
      description: snippet.description,
      content: snippet.content ?? '',
      version: snippet.version || '1.0.0',
      content_type: snippet.content_type || 'text/plain',
      state: snippet.state || 'approved',
    });
    
    // Add tags as separate parameters
    if (snippet.tags && Array.isArray(snippet.tags)) {
      snippet.tags.forEach(tag => params.append('tags', tag));
    }
    
    // Add extra field as JSON string if present
    if (snippet.extra && Object.keys(snippet.extra).length > 0) {
      params.append('extra', JSON.stringify(snippet.extra));
    }
    
    const response = await fetch(`${API_BASE}/snippets/?${params}`, {
      method: 'POST',
    });
    return handleResponse<Snippet>(response);
  },

  update: async (
    uuid: string,
    snippet: Snippet
  ): Promise<{ message: string }> => {
    const response = await fetch(`${API_BASE}/snippets/${uuid}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(snippet),
    });
    return handleResponse<{ message: string }>(response);
  },

  delete: async (uuid: string): Promise<{ message: string }> => {
    const response = await fetch(`${API_BASE}/snippets/${uuid}`, {
      method: 'DELETE',
    });
    return handleResponse<{ message: string }>(response);
  },

  search: async (
    searchTerm: string,
    maxResults = 5,
    threshold = 1
  ): Promise<SearchResult[]> => {
    const params = new URLSearchParams({
      search_term: searchTerm,
      max_number_of_results: maxResults.toString(),
      similarity_threshold: threshold.toString(),
    });
    const response = await fetch(`${API_BASE}/search/snippets?${params}`);
    return handleResponse<SearchResult[]>(response);
  },

  searchProjected: async (
    searchTerm: string,
    maxResults = 5,
    threshold = 1,
    fields = 'narrow',
  ): Promise<Array<Snippet & { similarity_score: number }>> => {
    const params = new URLSearchParams({
      search_term: searchTerm,
      max_number_of_results: maxResults.toString(),
      similarity_threshold: threshold.toString(),
      fields,
    });
    const response = await fetch(`${API_BASE}/search/snippets?${params}`);
    return handleResponse<Array<Snippet & { similarity_score: number }>>(response);
  },
};

// VMCP Servers API
export const vmcpApi = {
  list: async (): Promise<VMCPServer[]> => {
    const response = await fetch(`${API_BASE}/vmcp_servers/`);
    return handleResponse<VMCPServer[]>(response);
  },

  listPaged: async (opts: ListPagedOptions): Promise<PagedResponse<VMCPServer>> => {
    const params = buildListParams(opts);
    const response = await fetch(`${API_BASE}/vmcp_servers/?${params.toString()}`);
    return handleResponse<PagedResponse<VMCPServer>>(response);
  },

  facets: async (): Promise<FacetsResponse> => {
    const response = await fetch(`${API_BASE}/facets/vmcp_servers`);
    return handleResponse<FacetsResponse>(response);
  },

  get: async (uuid: string): Promise<VMCPServer> => {
    // ?fields=full — see toolsApi.get.
    const response = await fetch(`${API_BASE}/vmcp_servers/${uuid}?fields=full`);
    return handleResponse<VMCPServer>(response);
  },

  create: async (
    server: Omit<VMCPServer, 'uuid' | 'runtime' | 'running'>
  ): Promise<{ message: string; name: string; uuid: string; port: number }> => {
    const params = new URLSearchParams();
    params.append('name', server.name);
    if (server.description) params.append('description', server.description);
    if (server.version) params.append('version', server.version);
    if (server.state) params.append('state', server.state);
    if (server.port) params.append('port', server.port.toString());
    if (server.skill_uuid) params.append('skill_uuid', server.skill_uuid);
    // The skill reference: a name follows, a UUID pins (docs/update-channel.md §11.1).
    if (server.skill_uuid_or_name) params.append('skill_uuid_or_name', server.skill_uuid_or_name);
    if (server.update_policy) params.append('update_policy', server.update_policy);
    if (server.tags) {
      server.tags.forEach(tag => params.append('tags', tag));
    }
    // Add extra field as JSON string if present
    if (server.extra && Object.keys(server.extra).length > 0) {
      params.append('extra', JSON.stringify(server.extra));
    }

    const response = await fetch(`${API_BASE}/vmcp_servers/?${params}`, {
      method: 'POST',
    });
    return handleResponse<{ message: string; name: string; uuid: string; port: number }>(response);
  },

  update: async (
    uuid: string,
    server: Partial<VMCPServer>
  ): Promise<{ message: string }> => {
    const params = new URLSearchParams();
    if (server.description) params.append('description', server.description);
    if (server.version) params.append('version', server.version);
    if (server.state) params.append('state', server.state);
    if (server.port) params.append('port', server.port.toString());
    if (server.skill_uuid) params.append('skill_uuid', server.skill_uuid);
    // The skill reference: a name follows, a UUID pins (docs/update-channel.md §11.1).
    if (server.skill_uuid_or_name) params.append('skill_uuid_or_name', server.skill_uuid_or_name);
    if (server.update_policy) params.append('update_policy', server.update_policy);
    if (server.tags) {
      server.tags.forEach(tag => params.append('tags', tag));
    }

    const response = await fetch(`${API_BASE}/vmcp_servers/${uuid}?${params}`, {
      method: 'PUT',
    });
    return handleResponse<{ message: string }>(response);
  },

  delete: async (uuid: string): Promise<{ message: string }> => {
    const response = await fetch(`${API_BASE}/vmcp_servers/${uuid}`, {
      method: 'DELETE',
    });
    return handleResponse<{ message: string }>(response);
  },

  // Apply what the server's skill reference resolves to now (§11.8).
  applyUpdate: async (uuidOrName: string): Promise<ApplyUpdateResult> => {
    const response = await fetch(
      `${API_BASE}/vmcp_servers/${encodeURIComponent(uuidOrName)}/apply-update`,
      { method: 'POST' }
    );
    return handleResponse<ApplyUpdateResult>(response);
  },

  start: async (name: string): Promise<{ message: string; port: number }> => {
    const response = await fetch(`${API_BASE}/vmcp_servers/${name}/start`, {
      method: 'POST',
    });
    return handleResponse<{ message: string; port: number }>(response);
  },

  search: async (
    searchTerm: string,
    maxResults = 5,
    threshold = 1
  ): Promise<SearchResult[]> => {
    const params = new URLSearchParams({
      search_term: searchTerm,
      max_number_of_results: maxResults.toString(),
      similarity_threshold: threshold.toString(),
    });
    const response = await fetch(`${API_BASE}/search/vmcp_servers?${params}`);
    return handleResponse<SearchResult[]>(response);
  },

  searchProjected: async (
    searchTerm: string,
    maxResults = 5,
    threshold = 1,
    fields = 'narrow',
  ): Promise<Array<VMCPServer & { similarity_score: number }>> => {
    const params = new URLSearchParams({
      search_term: searchTerm,
      max_number_of_results: maxResults.toString(),
      similarity_threshold: threshold.toString(),
      fields,
    });
    const response = await fetch(`${API_BASE}/search/vmcp_servers?${params}`);
    return handleResponse<Array<VMCPServer & { similarity_score: number }>>(response);
  },
};

// vNFS Servers API
export const vnfsApi = {
  list: async (): Promise<VNFSServer[]> => {
    const response = await fetch(`${API_BASE}/vnfs_servers/`);
    return handleResponse<VNFSServer[]>(response);
  },

  listPaged: async (opts: ListPagedOptions): Promise<PagedResponse<VNFSServer>> => {
    const params = buildListParams(opts);
    const response = await fetch(`${API_BASE}/vnfs_servers/?${params.toString()}`);
    return handleResponse<PagedResponse<VNFSServer>>(response);
  },

  facets: async (): Promise<FacetsResponse> => {
    const response = await fetch(`${API_BASE}/facets/vnfs_servers`);
    return handleResponse<FacetsResponse>(response);
  },

  get: async (uuid: string): Promise<VNFSServer> => {
    // ?fields=full — see toolsApi.get.
    const response = await fetch(`${API_BASE}/vnfs_servers/${uuid}?fields=full`);
    return handleResponse<VNFSServer>(response);
  },

  create: async (
    server: Omit<VNFSServer, 'uuid' | 'running' | 'export_path'>
  ): Promise<{ message: string; name: string; uuid: string; port: number }> => {
    const params = new URLSearchParams();
    params.append('name', server.name);
    if (server.description) params.append('description', server.description);
    if (server.version) params.append('version', server.version);
    if (server.state) params.append('state', server.state);
    if (server.port) params.append('port', server.port.toString());
    if (server.skill_uuid) params.append('skill_uuid', server.skill_uuid);
    // The skill reference: a name follows, a UUID pins (docs/update-channel.md §11.1).
    if (server.skill_uuid_or_name) params.append('skill_uuid_or_name', server.skill_uuid_or_name);
    if (server.update_policy) params.append('update_policy', server.update_policy);
    if (server.protocol) params.append('protocol', server.protocol);
    if (server.tags) {
      server.tags.forEach(tag => params.append('tags', tag));
    }
    if (server.extra && Object.keys(server.extra).length > 0) {
      params.append('extra', JSON.stringify(server.extra));
    }
    const response = await fetch(`${API_BASE}/vnfs_servers/?${params}`, { method: 'POST' });
    return handleResponse<{ message: string; name: string; uuid: string; port: number }>(response);
  },

  update: async (
    uuid: string,
    server: Partial<VNFSServer>
  ): Promise<{ message: string }> => {
    const params = new URLSearchParams();
    if (server.description) params.append('description', server.description);
    if (server.version) params.append('version', server.version);
    if (server.state) params.append('state', server.state);
    if (server.port) params.append('port', server.port.toString());
    if (server.skill_uuid) params.append('skill_uuid', server.skill_uuid);
    // The skill reference: a name follows, a UUID pins (docs/update-channel.md §11.1).
    if (server.skill_uuid_or_name) params.append('skill_uuid_or_name', server.skill_uuid_or_name);
    if (server.update_policy) params.append('update_policy', server.update_policy);
    if (server.protocol) params.append('protocol', server.protocol);
    if (server.tags) {
      server.tags.forEach(tag => params.append('tags', tag));
    }
    const response = await fetch(`${API_BASE}/vnfs_servers/${uuid}?${params}`, { method: 'PUT' });
    return handleResponse<{ message: string }>(response);
  },

  delete: async (uuid: string): Promise<{ message: string }> => {
    const response = await fetch(`${API_BASE}/vnfs_servers/${uuid}`, { method: 'DELETE' });
    return handleResponse<{ message: string }>(response);
  },

  // Apply what the server's skill reference resolves to now (§11.8).
  applyUpdate: async (uuidOrName: string): Promise<ApplyUpdateResult> => {
    const response = await fetch(
      `${API_BASE}/vnfs_servers/${encodeURIComponent(uuidOrName)}/apply-update`,
      { method: 'POST' }
    );
    return handleResponse<ApplyUpdateResult>(response);
  },

  start: async (name: string): Promise<{ message: string; port: number }> => {
    const response = await fetch(`${API_BASE}/vnfs_servers/${name}/start`, { method: 'POST' });
    return handleResponse<{ message: string; port: number }>(response);
  },

  search: async (
    searchTerm: string,
    maxResults = 5,
    threshold = 1
  ): Promise<SearchResult[]> => {
    const params = new URLSearchParams({
      search_term: searchTerm,
      max_number_of_results: maxResults.toString(),
      similarity_threshold: threshold.toString(),
    });
    const response = await fetch(`${API_BASE}/search/vnfs_servers?${params}`);
    return handleResponse<SearchResult[]>(response);
  },

  searchProjected: async (
    searchTerm: string,
    maxResults = 5,
    threshold = 1,
    fields = 'narrow',
  ): Promise<Array<VNFSServer & { similarity_score: number }>> => {
    const params = new URLSearchParams({
      search_term: searchTerm,
      max_number_of_results: maxResults.toString(),
      similarity_threshold: threshold.toString(),
      fields,
    });
    const response = await fetch(`${API_BASE}/search/vnfs_servers?${params}`);
    return handleResponse<Array<VNFSServer & { similarity_score: number }>>(response);
  },
};

// Plugins API
export const pluginsApi = {
  list: async (): Promise<Plugin[]> => {
    const response = await fetch(`${API_BASE}/plugins/`);
    return handleResponse<Plugin[]>(response);
  },

  get: async (name: string): Promise<Plugin> => {
    const response = await fetch(`${API_BASE}/plugins/${name}`);
    return handleResponse<Plugin>(response);
  },

  setEnabled: async (name: string, enabled: boolean): Promise<Plugin> => {
    const response = await fetch(`${API_BASE}/plugins/${name}`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled }),
    });
    return handleResponse<Plugin>(response);
  },

  executeAction: async (
    pluginName: string,
    action: string,
    params: Record<string, any>
  ): Promise<PluginActionResult> => {
    const response = await fetch(`${API_BASE}/plugins/${pluginName}/${action}`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(params),
    });
    return handleResponse<PluginActionResult>(response);
  },
};

/**
 * The CLI download surface (docs/design/new_cli.md §5.5).
 *
 * One endpoint. `inspect` sends `HEAD` to learn whether a platform is available
 * and what its artifact should hash to, without transferring ~32 MB; `url` builds
 * the href a plain `<a download>` points at.
 *
 * No credentials are sent, deliberately: the endpoint is unauthenticated in every
 * access-control mode, and the download is offered on the sign-in screen — where
 * no session exists yet. `fetch` here must therefore behave identically before
 * and after login.
 */
export const cliApi = {
  /** The download href for one platform and format. */
  url: (platform: CliPlatform, format: CliFormat = 'raw'): string =>
    `${API_BASE}/cli/download?platform=${encodeURIComponent(platform)}` +
    `&format=${encodeURIComponent(format)}`,

  /**
   * What the store would serve for a platform, read from response headers.
   *
   * Returns `null` when the platform has no artifact (404) and throws when the
   * store cannot be reached at all, so the caller can tell "not offered" from
   * "something is wrong".
   */
  inspect: async (
    platform: CliPlatform,
    format: CliFormat = 'raw'
  ): Promise<CliArtifact | null> => {
    const response = await fetch(cliApi.url(platform, format), { method: 'HEAD' });

    if (response.status === 404) return null;
    if (response.status === 503) {
      return {
        platform,
        state: 'preparing',
        retryAfter: Number(response.headers.get('Retry-After')) || 10,
      };
    }
    if (!response.ok) {
      throw new ApiError(
        `The store returned HTTP ${response.status} for the ${platform} build`,
        response.status
      );
    }

    return {
      platform,
      state: 'ready',
      sha256: response.headers.get('X-SBS-SHA256') ?? '',
      size: Number(response.headers.get('Content-Length')) || 0,
      version: response.headers.get('X-SBS-CLI-Version') ?? '',
      urlInjection:
        (response.headers.get('X-SBS-CLI-URL-Injection') as CliArtifact['urlInjection']) ??
        undefined,
    };
  },
};

export { ApiError };