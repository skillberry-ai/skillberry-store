# Skill update channels: delivering new skill versions after installation

This document asks whether a skill that a user installs once from skillberry-store (SBS) can later be
updated to a newer version without a second installation. It answers three questions:

1. **Which venues deliver a stored skill to an agent?** (§2)
2. **Which of them support an update channel, or could?** This covers three update modes: transparent,
   notify-and-approve, and manual. (§3, §4)
3. **What should change in SBS so that each venue gets an update channel?** (§5, §6)

**Terms.**

- **Setup** is the one-time step that retrieves a skill, installs it at the agent and establishes the
  channel.
- **Update** is any later step that ends with the new version installed in place of the old one.
- The three **modes** are:
  - **M1 (transparent):** the update happens without the user's involvement.
  - **M2 (notify):** the update is automatic, but the user is told and may have to approve it.
  - **M3 (manual):** the user is asked to run the update.

---

## 1. Summary

**Only one venue has a working update channel today: `npx skills`.** It supports M3 out of the box and
M1 through a scheduled `npx skills update -y`. Every other venue is a one-shot snapshot: the REST
export, the `sbs` CLI, the SDK, the Control MCP, virtual MCP servers and virtual NFS/WebDAV mounts.

**The mount and virtual-MCP venues are the closest to transparent updates.** The agent reads their
content live, so a store-side refresh reaches the agent with nothing installed client-side. Both are
pinned to a skill **UUID** at creation, though, and neither refreshes:

- `VirtualNfsServer.refresh()` exists but nothing calls it.
- The NFS backend copies the files into memory when it starts, so even a refresh would not reach NFS
  clients.

**Checking a skill by name for a new UUID is not a reliable version signal.** It misses three of the
five ways a skill's content changes (§1.1):

- an in-place `PUT /skills/{name}`, which keeps the UUID;
- a change to a tool or snippet that the skill references, which leaves the skill manifest untouched;
- a skill-optimizer result, which is stored under a **different name** (`<name>_optimized`).

The signal that works is the one the npx path already uses: a **digest of the exported content**. SBS
can compute it because the export ZIP is now byte-deterministic.

**Recommendations, in order of value:**

1. Expose a per-skill **content digest** on every read path (§5.1).
2. Define **what an installation follows**: a name line plus an optional *promoted* pointer, not the
   raw HEAD. Make the optimizer able to publish onto the original line (§5.2).
3. Add a durable, per-skill **change query**. A push channel (webhook or SSE) is optional and comes
   later (§5.3).
4. Per venue:
   - make npx the default channel for file-based agents (§6.1);
   - give the CLI an `install`/`status`/`update` trio with a lockfile (§6.2);
   - give vNFS and vMCP a `follow` mode with event-driven, atomic refresh (§6.4, §6.5);
   - expose skills as subscribable MCP resources on the Control MCP (§6.3).

### 1.1 How a skill's content changes in SBS, and which signals see it

The rows are based on [skills_service.py](../src/skillberry_store/services/skills_service.py),
[object_handler.py](../src/skillberry_store/modules/object_handler.py) and the importer and optimizer
plugins.

| Change | How it happens | New UUID under the same name? | Skill `modified_at` changes? | Export digest changes? |
|---|---|---|---|---|
| New version, same name | `POST /skills/` with an existing name (re-import via skills.sh or `import-anthropic`, a manual re-create). The new object's `parent` points at the old HEAD, and `name_cache` moves HEAD to it ([skills_service.py:216-220](../src/skillberry_store/services/skills_service.py#L216-L220)) | **yes** | n/a (new object) | yes |
| In-place edit | `PUT /skills/{name}` writes back to the same UUID ([skills_service.py:548-575](../src/skillberry_store/services/skills_service.py#L548-L575)) | **no** | yes | yes |
| A member tool or snippet edited | `PUT /tools/{name}` or `PUT /snippets/{name}`. The skill manifest is untouched; only `content_updated:tool` is emitted | **no** | **no** | yes |
| Optimizer output | the skill-optimizer plugin creates `<name>_optimized` (or `<name>_optimized(N)`) and records `optimization.source_skill_uuid` ([plugin.py:310-321, 541-558](../plugins/skillberry-plugin-skill-optimizer/src/skillberry_plugin_skill_optimizer/plugin.py#L310-L321)) | **no**: different name | n/a | n/a (different line) |
| Deletion of HEAD | `DELETE /skills/{name}` | name resolves to the previous HEAD, or 404 | n/a | yes, or gone |

The export digest is the only signal that sees every content change on a line. The npx publisher
already computes a freshness key over the skill's and all its members' `modified_at`
([publish.py:448-473](../src/skillberry_store/tools/publish.py#L448-L473)) and a SHA-256 over the
deterministic archive ([exporter.py:380-404](../src/skillberry_store/tools/anthropic/exporter.py#L380-L404)).
No signal sees the optimizer case: SBS records it as a new skill, not as a new version (§5.2).

Two other observations matter for update policy:

- **HEAD means "most recently created", not "approved".** A skill has a `state` field (`new` /
  `checked` / `approved`, [lifecycle.py](../src/skillberry_store/modules/lifecycle.py)), and search
  can filter on it. HEAD resolution ignores it. An update channel that follows HEAD will deliver an
  unvetted re-import as soon as it lands.
- **The artifact-evolution design** ([artifact_evolution_store.md §34](design/artifact_evolution_store.md))
  replaces UUIDs with `content_digest` (the git tree hash of the served tree) and has HEAD move only
  by compare-and-set to a *promoted* snapshot (§26 item 6, G3/G4). Everything recommended here is
  compatible with that design and gets simpler under it (§5.5).

---

## 2. Venues that deliver a stored skill

| # | Venue | Setup today | What reaches the agent | Bound to |
|---|---|---|---|---|
| V1 | **REST export** | `GET /skills/{uuid_or_name}/export-anthropic` → ZIP with a `<name>/` prefix; the caller unzips it into `.claude/skills/` | Anthropic skill files | whatever the caller passed; a name resolves to HEAD *at that moment* |
| V2 | **REST read** | `GET /skills/{uuid_or_name}?fields=full` → manifest with inlined tools and snippets; the caller renders the skill | JSON; client-side rendering | same as V1 |
| V3 | **`sbs` CLI** | `sbs export-anthropic-skill <name>`, `sbs get-skill <name>`. restish over the OpenAPI schema ([docs/cli.md](cli.md)) | same as V1/V2 | same as V1 |
| V4 | **Python SDK** | the generated `skillberry_store_sdk`, `SkillsApi.export_anthropic_skill(...)` | same as V1/V2 | same as V1 |
| V5 | **Control MCP** | the agent connects to `/control_sse` (or a per-user mount in `standalone` mode) and calls curated tools: `get-skill`, `list-skills`, `search-skills` and others marked `x-mcp-tool` ([server.py:385-430](../src/skillberry_store/fast_api/server.py#L385-L430)). **`export-anthropic-skill` is not an MCP tool** | a manifest the agent reads in-conversation | per call |
| V6 | **Virtual MCP server (vMCP)** | `POST /vmcp_servers/ {skill_uuid}` → a FastMCP server on its own port that exposes the skill's tools as MCP tools and its snippets as MCP prompts ([vmcp_server.py](../src/skillberry_store/modules/vmcp_server.py)) | tools and prompts, not a `SKILL.md` | **skill UUID**; the tool UUID list is resolved once at create/start |
| V7 | **Virtual filesystem (vNFS)** | `POST /vnfs_servers/ {skill_uuid, protocol: webdav\|nfs}` → the skill is exported to a temp dir and served read-only; the user mounts it, for example under `~/.claude/skills/` ([vnfs_server.py](../src/skillberry_store/modules/vnfs_server.py)) | Anthropic skill files (`<name>/SKILL.md` …), live over the mount | **skill UUID**, read with `read_dict(skill_uuid)` (no name resolution, [vnfs_server_manager.py:203-265](../src/skillberry_store/modules/vnfs_server_manager.py#L203-L265)) |
| V8 | **`npx skills add`** | `npx skills add <SBS_PUBLIC_URL>/pub/<ref>` against `GET /pub/{ref}/.well-known/agent-skills/index.json` + `{slug}.zip` ([publish_api.py](../src/skillberry_store/fast_api/publish_api.py), [npx.md](design/npx.md)). Enabled by `npx_publish` in the ACL config | Anthropic skill files installed into each agent's skills dir; provenance in `skills-lock.json` | **name** (slug) → HEAD, resolved on every request |

V1–V4 are one mechanism, an HTTP pull, with different front ends, so §3 treats them together.

The UI, the plugin `StoreAPI` and the importers are not delivery venues. The UI's download is a front
end to V1, `StoreAPI` is in-process, and the importers bring skills *into* SBS.

---

## 3. Per-venue findings

### 3.1 V8: `npx skills`, the only working channel today

**Setup:** `npx skills add …/pub/<ref>` installs the skill and writes a `skills-lock.json` entry with
`sourceType: "well-known"`, `sourceUrl` and `wellKnownDigest` ([npx.md §1.5](design/npx.md)).

**Update:** `npx skills update` re-fetches each `sourceUrl`'s index with `X-Skills-Update-Check: 1`.
It re-downloads only entries whose digest changed. When an index goes empty, it offers to remove the
local copy ([npx.md §4.3.8](design/npx.md)). SBS counts update checks separately in Prometheus
(`sts_publish_index_counter{update_check=…}`, [publish_api.py:707-711](../src/skillberry_store/fast_api/publish_api.py#L707-L711)).

What the installed CLI (`skills@1.7.0`, read from the npx cache) supports:

- **`check`, `update` and `upgrade` are one command.** All three dispatch to `runUpdate`
  (`cli.mjs:8398-8401`). **There is no check-only or dry-run mode.**
- **`-y`/`--yes` and a non-TTY stdin skip the scope prompt** (`parseUpdateOptions` /
  `resolveUpdateScope`, `cli.mjs:7039-7075`). `update` can therefore run unattended from cron, a
  systemd timer, a git hook or an agent `SessionStart` hook.
- **`update <skill>` updates a single skill;** `-g` and `-p` select global or project scope.

| Mode | Supported? | How |
|---|---|---|
| M3 manual | **yes, out of the box** | the user runs `npx skills update` |
| M1 transparent | **yes, with setup** | schedule `npx skills update -y` (cron, a Claude Code `SessionStart` hook, CI). SBS needs no changes |
| M2 notify | **no** | no check-only command exists, and SBS has no server-side subscription to notify from. Could be built client-side by comparing `wellKnownDigest` in `skills-lock.json` with the live index (§6.1) |

What the store side already gets right:

- The index is built from HEADs only (one entry per name).
- The digest covers member tools and snippets through the freshness key.
- A `?digest=` selector closes the index-to-archive race ([npx.md §5.14](design/npx.md)).

**Gaps:**

1. **The optimizer's output is never offered.** `pdf_optimized` gets its own slug, and the installed
   `pdf` never sees it (§1.1).
2. **Raw HEAD is delivered, so there is no approval gate.** Any re-import with the same name reaches
   every M1 installation on its next run.
3. **Renaming a skill orphans installs.** The slug changes, the old index 404s, and `update` treats
   the skill as deleted ([npx.md §5.8 #5](design/npx.md)).
4. **Rotating the publish token breaks every lockfile that carries it.** Tokens are derived, so the
   breakage is silent ([npx.md §4.3.3](design/npx.md)). This works as designed for revocation, but an
   M1 user only learns of it when updates stop arriving.

### 3.2 V1–V4: REST export and read, the `sbs` CLI and the SDK

**Setup:** retrieve the skill, then write it to the agent's skills dir. SBS records nothing about the
installation, and no client-side lockfile exists.

**Update detection today:** the client must remember what it installed and poll. The available
signals are weak:

- `GET /skills/{name}?fields=minimal` → `uuid`. This misses in-place and member edits (§1.1).
- `GET /skills/{name}` → `modified_at`. This misses member edits.
- `GET /changes` → a global mutation counter ([changes.py](../src/skillberry_store/fast_api/changes.py),
  [admin_api.py:155-171](../src/skillberry_store/fast_api/admin_api.py#L155-L171)). It is **in-memory
  and resets on restart**, it is **global** (any write to any object bumps it), and it needs
  `admin:list`. It was built for UI refresh, not for clients.
- Re-downloading the export and hashing it locally works, because the ZIP is now deterministic. It
  costs a full download per check, and the REST export sends no `ETag` or digest header (the npx
  archive sends `X-Skill-Digest`, but V1 does not).

| Mode | Supported? | Notes |
|---|---|---|
| M3 | **with client scripting** | the user re-runs the export. Nothing tells them to |
| M1 / M2 | **with client scripting only** | a script polls and compares. Correct only if it hashes the export, not the UUID |

### 3.3 V5: the Control MCP

The agent can call `get-skill`/`search-skills` during a conversation, so it always sees the current
HEAD when it asks. Nothing is installed, so there is nothing to update. If the agent rendered a skill
from a previous call and saved it, that copy goes stale silently.

The Control MCP is mounted with `fastapi_mcp`, which turns curated OpenAPI operations into MCP
tools. It exposes no MCP resources and sends no notifications.

| Mode | Supported? | Notes |
|---|---|---|
| M1 | **implicitly, for in-conversation use only** | every call reads the live HEAD |
| M2 / M3 | **no** | no installation exists, and no notification path |

### 3.4 V6: virtual MCP servers

**Setup:** create a vMCP for a `skill_uuid`. The service resolves the skill's `tool_uuids` and
`snippet_uuids` once ([vmcp_service.py:94-124, 165-176](../src/skillberry_store/services/vmcp_service.py#L94-L124)).
The server then loads the tool manifests and executes **the manifest pinned at registration time**
([vmcp_server.py:346-370, 645-652](../src/skillberry_store/modules/vmcp_server.py#L346-L370)). The
agent's MCP client lists tools when it connects.

**Update today:** there is no automatic update. Two manual paths exist:

- `PUT /vmcp_servers/{name}` with a new `skill_uuid` re-resolves and restarts the server. The port is
  kept if the server record carries it.
- `POST …/start` re-resolves too.

In both cases MCP clients see a dropped connection, and most of them reconnect and re-list.

**Structural fit:** vMCP is the most natural M1 venue. MCP has `notifications/tools/list_changed` and
`notifications/prompts/list_changed` for exactly this case. A server that swaps its tool set in place
and emits those notifications updates connected agents with no client work. The pieces that are
missing:

- following a name rather than a UUID;
- a trigger;
- the hot swap;
- the notification.

| Mode | Supported? | Notes |
|---|---|---|
| M3 | **yes, operator-side** | `PUT` the vMCP with the new `skill_uuid`. The agent user is not involved, and is not told either |
| M1 | **no**; best fit with changes | §6.5 |
| M2 | **no** | MCP has no approval primitive. A server-side `notify` policy can stage the new version and log it to the client; approval happens through the SBS API (§6.5) |

Note: vMCP delivers **tools and prompts, not a skill**. Changes to the skill's `SKILL.md` body or
description never reach the agent through this venue.

### 3.5 V7: virtual filesystem mounts (WebDAV and NFS)

**Setup:**

1. Create a vNFS for a `skill_uuid`.
2. SBS writes the export into a fresh temp dir ([vnfs_server.py:231-249](../src/skillberry_store/modules/vnfs_server.py#L231-L249)).
3. SBS serves the dir read-only.
4. The user mounts it. Because the tree root is `<skill-name>/…`
   ([exporter.py:320-378](../src/skillberry_store/tools/anthropic/exporter.py#L320-L378)), mounting it
   at the agent's skills dir yields `.claude/skills/<skill-name>/SKILL.md`.

From then on the agent reads the files **through the mount**. That makes this the only venue where an
update needs nothing on the client: change the served files and the agent sees them on its next read.

**Why it does not work today:**

1. **It is pinned to a UUID.** `_resolve_skill` calls `read_dict(skill_uuid)`, so a new version
   under the same name is never picked up.
2. **Nothing triggers a refresh.** `VirtualNfsServer.refresh()` regenerates the files
   ([vnfs_server.py:261-274](../src/skillberry_store/modules/vnfs_server.py#L261-L274)), but nothing
   in the code base calls it. No event handler connects `content_*:skill`/`tool`/`snippet` to the
   vNFS manager, even though the skill service already records the vNFS as a dependent of its skill
   ([vnfs_service.py:444-446](../src/skillberry_store/services/vnfs_service.py#L444-L446)).
3. **The NFS backend snapshots into memory.** `PathFS` copies every file's bytes into `SimpleFile`
   objects at `start()` ([vnfs_server.py:59-84](../src/skillberry_store/modules/vnfs_server.py#L59-L84)).
   A disk refresh is invisible to NFS clients. WebDAV's `FilesystemProvider` serves the directory
   live, so a refresh *would* reach WebDAV clients.
4. **`refresh()` is not atomic and leaves stale files.** It overwrites in place file by file and
   never deletes files that were removed upstream. A reader in the middle of an update can see a mix
   of two versions.
5. **A restart breaks NFS mounts.** `PUT /vnfs_servers/{name}` does remove plus add: a new temp dir,
   and a new `VerifyingFileHandleEncoder(hmac_secret=secrets.token_bytes(16))`
   ([vnfs_server.py:86](../src/skillberry_store/modules/vnfs_server.py#L86)). Every file handle an
   NFS client holds is then invalid (`ESTALE`), and the user has to remount.

| Mode | Supported? | Notes |
|---|---|---|
| M3 | **operator-side, disruptive** | `PUT` the vNFS with the new `skill_uuid`. NFS clients must remount |
| M1 | **no**; best fit with changes | §6.4 |
| M2 | **no** | §6.4: stage, then apply |

---

## 4. Current state at a glance

| Venue | M1 transparent | M2 notify | M3 manual | What SBS is missing |
|---|---|---|---|---|
| V8 npx | ✅ with a scheduled `update -y` | ❌ (no check-only mode) | ✅ `npx skills update` | promoted-pointer gating, optimizer lineage, rename stability |
| V1–V4 REST/CLI/SDK | ⚠️ client polling script | ⚠️ client polling script | ⚠️ re-export by hand | digest on reads, ETag, a change query, a CLI lockfile |
| V5 Control MCP | ✅ in-conversation only | ❌ | ❌ | MCP resources and subscriptions |
| V6 vMCP | ❌ | ❌ | ⚠️ operator `PUT` | follow-by-name, a refresh trigger, hot swap, `list_changed` |
| V7 vNFS | ❌ | ❌ | ⚠️ operator `PUT`, NFS remount | follow-by-name, a refresh trigger, atomic swap, a live NFS provider |

✅ works · ⚠️ possible only with work outside SBS, or disruptive · ❌ not possible today

---

## 5. Cross-cutting recommendations

These apply to every venue. §6 builds on them.

### 5.1 One version signal: a per-skill content digest on every read path

Add a computed `content_digest` field to skill reads: `GET /skills/{name}` with
`fields=…,content_digest`, and on list and search.

- **Value:** the SHA-256 of the deterministic export archive, the same bytes and the same hash that
  the npx index publishes. One builder, one digest (the same principle as
  [npx.md §5.13](design/npx.md)).
- **Cost:** low. `publish.py` already keeps an `ArtifactCache` keyed on the skill's and its members'
  `modified_at`, so a repeated read is a dictionary lookup.
- **REST export (V1):** send it as `ETag` and honour `If-None-Match` with a `304`. A client poll then
  costs one request and no body.
- **Inside installed trees:** write it into a small marker file (`.sbs-version.json`:
  `{name, uuid, content_digest, source_url, installed_at}`) in every tree SBS produces for an agent
  (vNFS export, CLI install). The agent and the user can then see which version they have.
  - Under the npx path, the lockfile already records the digest, and the archive must stay
    byte-identical to what the index hashes. Add the marker there only as a file *inside* the
    archive, and only once the digest covers it.

Why not UUIDs: §1.1. Why not `modified_at`: it misses member edits, and comparing timestamps across
clocks invites mistakes. Under the artifact-evolution design this field *is* the identity
(`content_digest = <format>:<tree>`, §34.5), so adding it now is forward-compatible.

### 5.2 Define what an installation follows

An update channel needs an answer to "what counts as a newer version of *this* skill?" Today the only
answer is "the HEAD of this name". That answer is too loose, because it delivers unvetted
re-imports. It is also too narrow, because it misses optimizer outputs. Recommendations:

1. **The followed unit is a name line.** Every venue binds to a name, not a UUID. This is already
   true for V8. V6 and V7 need a `follow` mode (§6.4, §6.5).
2. **Add an optional promoted pointer per line,** named `stable` for example. An installation
   follows either `head` (the default today) or `stable`. Moving `stable` is an explicit act:
   - an API call, `POST /skills/{name}/promote {uuid}`; or
   - a policy, such as "promote when `state` becomes `approved`" (the kagenti-approver plugin is the
     natural owner).

   This puts the M1/M2 distinction where it belongs. **M1 users follow `stable`; whoever promotes is
   the approver.** Under §34 this is a named pointer that moves by compare-and-set, so the concept
   carries over unchanged.
3. **Let the optimizer publish onto the original line.** Add an option to `optimize_skill` such as
   `publish_as: new_skill | new_version`. With `new_version` the plugin creates the result under the
   *original* name, which makes it a new HEAD with `parent` set to the source. Keep the
   `optimization` metadata. The default should stay `new_skill` until promotion exists: otherwise an
   unevaluated optimizer candidate would reach every M1 installation.
   - The alternative is a `successor` link on the old line ("superseded by `pdf_optimized`"). It is
     weaker: venues would have to follow cross-name links, and slugs would change under installed
     users.
4. **Treat renames as a line change, and make them redirect.** When a HEAD is renamed, record
   `renamed_from` so name resolution (and the npx index) can answer the old name for a grace period.
   Installations then do not orphan silently.

### 5.3 A durable, per-skill change query, with push optional

Pull is enough for every mode. Polling with an ETag (§5.1) is cheap, works across NAT and firewalls,
and leaves the schedule with the client. Add:

- **`GET /skills/{name}/versions`**: the line's history (uuid, `content_digest`, `created_at`,
  `state`, `promoted`, `parent`), newest first. Clients use it to show "what changed" in M2/M3 and
  to roll back. The data already exists on the `parent` chain.
- **`GET /skills/updates?since=<cursor>&names=a,b,c`**: lines whose digest changed since a cursor.
  It needs a **persistent** per-object sequence, unlike the in-memory global `/changes`.
  - The cheapest version keeps `{name: (seq, content_digest)}` and bumps it from the existing
    `content_added`/`content_updated` events, mapping tool and snippet events to their dependent
    skills (§6.4).
  - It is useful for a client that has installed many skills (one request instead of N).

Push is a later, optional step, for deployments that need updates faster than a polling interval:

- a **webhook** subscription (`POST /subscriptions {names, url, secret}`), fed from the same event
  bus that plugins use ([events.py](../src/skillberry_store/plugins/events.py)); or
- an **SSE stream** (`GET /skills/updates/stream`).

Both add delivery state, retries and ACL questions (a subscriber must keep `skills:get`), and SBS
deliberately avoids a database (§34.20). Push should therefore wait until a concrete deployment
needs it.

### 5.4 Where the update policy lives

| Venue type | Policy lives | Why |
|---|---|---|
| Client-installed copies (V1–V4, V8) | **client side**: lockfile plus scheduler | SBS cannot write to the agent's disk. It only answers "is there something newer?" |
| Server-served content (V6, V7) | **server side**: a field on the vMCP or vNFS record (`update_policy`) | SBS owns the bytes that the agent reads |

Both should use the same three values:

- `auto` (M1);
- `notify` (M2): stage the new version and tell the user, then apply it on approval;
- `pinned` (M3): never move on its own; the user runs the update.

### 5.5 How this maps onto the artifact-evolution design

None of the above depends on UUIDs or on the current storage layout:

- `content_digest` becomes the §34.5 identity instead of a derived field.
- "line" becomes `<kind>/<name>`.
- `stable` becomes a named pointer.
- `/versions` becomes the line's commit and pointer history.

Doing §5.1–§5.3 now on today's store therefore produces the API surface that the §34 migration would
keep.

---

## 6. Per-venue recommendations

### 6.1 V8 npx: make it the default channel for file-based agents

npx already has an install, a lockfile and an update command, and it supports ~70 agents. The
changes on the SBS side are small:

1. **Offer the M1 recipe, not only the install command.** The `_npx_install` field and the UI card
   should also produce a recipe for automatic updates. Examples:
   - a Claude Code `SessionStart` hook running `npx -y skills update -y <slug>`;
   - a crontab line.

   SBS has no code to run here; this is documentation and UI.
2. **An index option for the followed pointer.** `/pub/<ref>` resolves `head`. Add a way to resolve
   `stable` instead (§5.2), as a property of the ref's scope (for example `skill:<slug>@stable`), so
   that the install command records the policy in the lockfile's `sourceUrl`.
3. **M2 with a small client-side checker.** Because `npx skills check` is only an alias of `update`,
   M2 needs one of these:
   - **(a)** a short script, shipped as an `sbs` subcommand (§6.2), that reads `skills-lock.json`,
     fetches each well-known `sourceUrl` index with `X-Skills-Update-Check: 1`, compares the digests
     and prints what is outdated. This is read-only and needs no SBS change.
   - **(b)** an upstream feature request for a true check-only mode in `skills`.
4. **Rename redirects (§5.2 #4)** and **stable slugs** ([npx.md §5.6](design/npx.md)), so that
   `update` keeps finding installed skills.
5. **Token rotation:** when the token derived for a ref changes, an index request with the old token
   returns 404, and `update` reports "deleted upstream". Consider returning a distinguishable JSON
   body for this case. The CLI ignores the body, but a user debugging with `curl` would see the
   reason. Only do this if it does not weaken the "404 for every failure" rule against probing;
   it may not be worth it.

### 6.2 V1–V4: give the `sbs` CLI an install lifecycle

Today the CLI is a generated, stateless mirror of the REST API. Add three hand-written commands on
top of it:

| Command | Does |
|---|---|
| `sbs skill install <name> [--agent claude-code] [--dir …] [--follow head\|stable] [--policy auto\|notify\|pinned]` | export, unpack into the agent's skills dir, write `.sbs-version.json` and an entry in `~/.config/sbs/installed.json` (or reuse `skills-lock.json`'s format, so `npx skills` and `sbs` agree) |
| `sbs skill status` | for each installed skill, a conditional GET (`If-None-Match: <digest>`) or one `GET /skills/updates` → up to date / outdated / deleted / renamed |
| `sbs skill update [<name>] [-y]` | for each outdated skill, download, then atomically replace the directory (stage next to it, then rename) and update the lockfile |

Policies:

- `auto` is `update -y` on a schedule.
- `notify` is `status` on a schedule, ending in a desktop or agent notification.
- `pinned` is never scheduled.

SBS needs §5.1 (digest and ETag) and, for several skills at once, §5.3. For the SDK: add
`content_digest` to `SkillSchema`'s read model, and expose the conditional export.

**If npx is acceptable to the user base, consider skipping `install`/`update`** and shipping only
`sbs skill status`, the M2 checker from §6.1. One lockfile format and one updater are less to
maintain than two.

### 6.3 V5 Control MCP: skills as subscribable resources

For agents that consume skills through MCP rather than from disk:

- Expose each visible skill as an **MCP resource** (`sbs://skills/<name>/SKILL.md`, plus its files),
  with `resources/subscribe` support. When a subscribed line's digest changes (§5.3 events), send
  `notifications/resources/updated`. Clients that honour subscriptions re-read, which gives M1.
- Add a `check-skill-updates` MCP tool that takes `{name: content_digest}` pairs and returns the
  outdated ones. An agent that saved skills locally can then ask on its own, which gives M2: the
  agent tells the user and asks whether to update.
- Expose `export-anthropic-skill` as content (resource or tool) so an MCP-only agent can perform the
  update itself.

**Implementation caveat:** `fastapi_mcp` generates *tools* from OpenAPI operations. Resources and
subscriptions would need a separate MCP server object, or the MCP SDK's low-level server mounted
alongside, plus tracking of connected sessions. Size this before committing to it. The
`check-skill-updates` tool is cheap and has none of these costs, so it should come first.

### 6.4 V7 vNFS: follow mode with an atomic, event-driven refresh

This is the strongest M1 candidate, and it needs the most server work.

1. **Follow by name.** Add `follow: {name, pointer: head|stable}` to `VnfsSchema` next to
   `skill_uuid`, which keeps meaning "pinned to this exact version". Resolve the pointer at start and
   on every refresh.
2. **Trigger.** Register handlers for `content_added:skill`, `content_updated:skill`,
   `content_deleted:skill`, and for the tool and snippet events, mapped through the existing
   dependents index (tool → skills that reference it). For each affected vNFS, recompute the digest
   and refresh only if it changed. Debounce, because an import emits many events.
3. **Atomic swap.**
   - **WebDAV:** export each version into `export_root/<digest>/` and serve a provider whose root
     resolves through a single current-pointer the provider reads on each request. The swap is one
     assignment, and removed files disappear. Garbage-collect old version dirs after a grace period.
   - **NFS:** replace the in-memory `PathFS` snapshot with a provider that answers from the current
     version dir. Keep one `hmac_secret` per vNFS **for the lifetime of the record**, persisted with
     it, so file handles survive refreshes and restarts. Without that, every update forces a remount
     and M1 is impossible over NFS.
4. **Policy (§5.4):**
   - `auto` swaps on change.
   - `notify` exports the new version, records `pending: {uuid, content_digest}` on the vNFS record,
     and exposes it through `GET /vnfs_servers/{name}` and an `UPDATE_AVAILABLE` file at the mount
     root that the agent can see. `POST /vnfs_servers/{name}/apply` swaps; `discard` drops it.
   - `pinned` does nothing until `apply` is called.
5. **The marker file.** Write `.sbs-version.json` at the tree root so the agent and the user can see
   which version is live.
6. **The `<skill-name>/` root becomes a hazard under follow mode.** If a followed skill is renamed,
   the directory under the mount point changes name and the agent's path breaks. Either keep the
   directory name fixed at the name the vNFS was created with, or redirect (§5.2 #4).

Agents cache skills, and Claude Code reads a skill's `SKILL.md` when it loads the skill. An update
therefore takes effect when the agent next loads the skill. That is usually the next session; it is
not instant, and the doc for users should say so.

### 6.5 V6 vMCP: follow mode with hot swap and `list_changed`

1. **Follow by name**, as in §6.4 #1, on `VmcpSchema`.
2. **The same trigger** as §6.4 #2.
3. **Hot swap.** Rebuild the tool and prompt registrations from the new HEAD and replace
   `_tool_manifests` under a lock. In-flight calls finish on the manifest they started with; the
   pinned-manifest rule at [vmcp_server.py:645-652](../src/skillberry_store/modules/vmcp_server.py#L645-L652)
   already gives that per call. Then emit `notifications/tools/list_changed` and
   `notifications/prompts/list_changed` to connected sessions.
   - **Caveat:** FastMCP's high-level API does not make it easy to remove tools or to broadcast to
     sessions. This may need the low-level MCP server, or a restart on the same port as a fallback.
     The fallback is acceptable, because MCP clients reconnect, and it is what `PUT` does today.
4. **Policy:** `auto` / `notify` / `pinned` as in §6.4 #4, with `pending` and `apply` on the vMCP
   record. For `notify`, the server can also send an MCP `notifications/message` (a log message) to
   connected clients saying that an update is staged.
5. **Consider serving `SKILL.md` as well.** It could be an MCP prompt or resource. Without it, this
   venue can never deliver the part of a skill that cap-evolve-style optimizers change most often:
   the instructions.

---

## 7. Suggested sequence

| Step | Change | Unlocks | Size |
|---|---|---|---|
| 1 | `content_digest` field on skill reads; `ETag`/`If-None-Match` on `export-anthropic` (§5.1) | correct, cheap polling for V1–V4; the basis for everything else | S |
| 2 | Documentation and UI: the M1 recipe for npx (`SessionStart` hook / cron with `update -y`) (§6.1 #1) | M1 for every npx-supported agent, now | XS |
| 3 | `sbs skill status`: the lockfile-based checker for npx and CLI installs (§6.1 #3a, §6.2) | M2 for V8 and V1–V4 | S |
| 4 | `check-skill-updates` Control-MCP tool (§6.3) | M2 for MCP-driven agents | S |
| 5 | Optimizer `publish_as: new_version` + `GET /skills/{name}/versions` (§5.2 #3, §5.3) | optimizer results become updates; users can see what changed | M |
| 6 | Promoted pointer `stable` + `promote` API + `@stable` publish scope (§5.2 #2, §6.1 #2) | safe M1: only approved versions auto-deploy | M |
| 7 | vNFS follow mode, event trigger, atomic WebDAV swap, persistent NFS secret (§6.4) | transparent M1 over mounts | L |
| 8 | vMCP follow mode and hot swap (§6.5) | transparent M1 over MCP | M–L |
| 9 | Persistent `GET /skills/updates?since=` (§5.3) | efficient multi-skill checks | M |
| 10 | Push (webhook/SSE), only if a deployment needs it (§5.3) | sub-polling-interval latency | L |

Steps 1–4 need no change to versioning semantics and can ship independently. Steps 5–6 settle the
policy question of what may reach an M1 user. Do them before steps 7–8, which turn transparency on
for every mounted or served skill.

---

## 8. Open questions

1. **Should M1 ever follow raw HEAD?** The recommendation is to default M1 to `stable` once it
   exists, and to allow `head` only by explicit choice. Until then, decide whether the npx M1 recipe
   is offered at all on stores where untrusted imports land.
2. **Who promotes?** A human, the evaluator plugin when the evidence passes, or the kagenti approver.
   This is the same question as the HEAD-means-promoted point in
   [artifact_evolution_store.md §26](design/artifact_evolution_store.md).
3. **Does a member-tool edit count as a new skill version?** It changes the delivered bytes, so the
   digest says yes. Under §34 (G5) aggregates pin member snapshots, so a tool edit reaches a skill
   only when the skill adopts it. If that model is adopted, the event fan-out in §6.4 #2 shrinks to
   skill events only.
4. **What should rollback look like?** `/versions` + `promote <older uuid>` covers the server side.
   For client-installed copies, `sbs skill update --to <digest>` needs the archive-by-digest
   selector that `/pub/*.zip?digest=` already has, extended to the REST export.
5. **One lockfile or two?** `skills-lock.json` (npx) and a native `sbs` lockfile, or a single format.
   §6.2 recommends one.
6. **Agent-side reload.** Even with transparent server-side updates, agents load skills at session
   start. Is next-session latency acceptable, or does a deployment need a reload signal the agent
   understands? This is outside SBS's control.

---

## 9. Sources

- SBS code at commit `7ba9907` (branch `sbs_opt`); file links inline.
- [docs/design/npx.md](design/npx.md): the npx protocol, lockfile and update behaviour, verified
  against `skills@1.6.0`.
- `skills@1.7.0` CLI bundle (`node_modules/skills/dist/cli.mjs` in the local npx cache):
  - `runUpdate`;
  - `parseUpdateOptions` / `resolveUpdateScope` (lines 7039-7075);
  - the command dispatch (lines 8398-8401).
- [docs/design/artifact_evolution_store.md §34](design/artifact_evolution_store.md): the target
  identity and pointer model.
