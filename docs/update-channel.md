# Skill update channels: delivering new skill versions after installation

**Status.** This document has four parts:

- **Part I (§1–§9) — research.** The original survey of delivery venues and their update support. Its
  recommendations (§5–§7) are **superseded** by Part II, but its findings stand.
- **Part II (§10) — interim design.** The converged decisions, valid under the stated assumptions.
- **Part III (§11) — detailed design** of the interim design.
- **Part IV (§12) — implementation plan**, in stages.

The design and plan are written against `main` at `da481ee`. The files Part I cites are identical on
`main` and on `sbs_opt`, where the research was done.

---

# Part I — Research

This part asks whether a skill that a user installs once from skillberry-store (SBS) can later be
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
- **The artifact-evolution design** (`docs/design/artifact_evolution_store.md` §34, on branch `sbs_opt`)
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
   `docs/design/artifact_evolution_store.md` §26 (branch `sbs_opt`).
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

- SBS code at commit `7ba9907` (branch `sbs_opt`); the cited files are unchanged on `main` at
  `da481ee`. File links inline.
- [docs/design/npx.md](design/npx.md): the npx protocol, lockfile and update behaviour, verified
  against `skills@1.6.0`.
- `skills@1.7.0` CLI bundle (`node_modules/skills/dist/cli.mjs` in the local npx cache):
  - `runUpdate`;
  - `parseUpdateOptions` / `resolveUpdateScope` (lines 7039-7075);
  - the command dispatch (lines 8398-8401).
- `docs/design/artifact_evolution_store.md` §34 (branch `sbs_opt`): the target
  identity and pointer model.

---

# Part II — Interim design

## 10. Interim design

> **Implemented** on the `update-channel` branch, stages 1–8 of §12 (see each stage's heading and
> implementation notes for the commit and for where the implementation refined this design).

This part records what was decided after the research. It replaces the recommendations in §5–§7. It
holds **only while the assumptions in §10.1 hold**. §10.4 says what to revisit when one of them
changes.

### 10.1 Assumptions

| # | Assumption | Consequence |
|---|---|---|
| **A1** | **Every new version is approved when it is admitted.** There is no separate promotion step | The latest version of a name (HEAD) is the released version. No `stable` pointer is needed (§5.2 #2 is dropped). Admission is the only gate: checks must run before a create, not after |
| **A2** | **In-place updates exist today and will be removed later, for every object kind** | Until they are removed, a version's content can change under a fixed UUID: through `PUT` on the skill, or on one of its tools or snippets. Change detection must therefore compare *content*, not only UUIDs (§11.3). Once they are removed, the digest check finds nothing to do for a pinned UUID, and refreshes triggered by tool or snippet events become unnecessary |
| **A3** | **A new version of a skill is created under the same name** (re-import, re-create) | "Newer version of this skill" means "new HEAD of this name". Optimizer output stored as `<name>_optimized` is a different skill, not an update, and stays that way |
| **A4** | **Agents load skill files when they load the skill**, usually at session start | Mounted files change immediately, but an agent sees the change on its next load. SBS does not signal agents to reload, except through MCP list-changed notifications (§11.7.4) |

### 10.2 Decisions per venue

| Venue | Update channel | Change in SBS |
|---|---|---|
| **npx** (V8) | Installs by name. `npx skills update` is manual; a scheduled `npx skills update -y` is transparent | **None to its design.** One bug fix found in review also repairs npx: a module edit through `PUT /tools/{x}/module` does not change the published digest today (§11.4) |
| **REST / `sbs` CLI / SDK** (V1–V4) | Pull by name returns the latest version. The caller decides when to pull again | **None** |
| **Control MCP** (V5) | Each call reads the latest version | **None** |
| **vNFS: WebDAV and NFS** (V7) | The skill is referenced by **name or UUID**, like every other resource. **The reference decides**: a name follows the name's HEAD; a UUID pins that version. Policy is `auto` or `notify` | Follow mode, refresh on change, atomic swap, persisted served state, an apply action, GUI |
| **vMCP** (V6) | Same rule as vNFS | Same as vNFS, plus a tool and prompt swap inside the running server, list-changed notifications, and a fix for the restart bug (§3.4) |

### 10.3 Rules

- **R0. The skill reference is a name or a UUID, like every other resource.** Everywhere else in
  SBS an object is addressed by `uuid_or_name` and resolved by `ObjectHandler.resolve_to_uuid`: a
  value that parses as a UUID is that UUID, and anything else is a name, resolved to its HEAD.
  vNFS and vMCP take the same kind of reference. Today the server **managers** read the skill with
  `read_dict(skill_uuid)`, which accepts a UUID only (§11.2.1). This feature fixes that.
- **R1. The form of the reference decides whether a server follows.**
  - A name means follow: serve whatever the name currently resolves to.
  - A UUID means pinned: serve exactly that version.
  - There is no separate `follow` flag, so "follow, but starting from an older UUID" cannot be
    expressed. It was never meaningful: the first refresh would move the server to HEAD anyway.
- **R2. Policy.** `update_policy` is `auto` (the default) or `notify`.
  - `auto` applies a change as soon as it is detected.
  - `notify` records the change as *pending*, shows it in the API and the GUI, and applies it only
    when someone calls *apply-update*.
  - There is no `pinned` policy: pinning is what a UUID reference means.
- **R3. The policy covers both kinds of change.** A pinned server can still see its version change
  in place (A2), so the policy applies to that case too. After A2's removal, a pinned server never
  changes.
- **R4. Removal is applied immediately, whatever the policy.** If the version being served no longer
  exists, the server moves on at once:
  - a follower moves to the new HEAD, which is the previous version, so deleting the HEAD acts as a
    rollback;
  - if the name is gone, the follower serves nothing and reports `skill_not_found`.

  `notify` never keeps content exposed after the store has deleted it.
- **R5. One name lookup.** Every venue resolves a name through the skill handler's `name_cache`.
  That is the same lookup `GET /skills/{name}` and the npx index already use.
- **R6. Change is detected by a digest of the served content,** not by UUIDs or timestamps (§11.3).
- **R7. The served state is stored apart from the skill reference.** `served_uuid` and `served_digest` are
  written only when a change is applied. That way a restart can never apply a pending `notify`
  change silently.
- **R8. Dependents.**
  - A pinned server keeps registering a dependency on its skill, as today, so that skill cannot be
    deleted while it is served.
  - A following server registers no dependency, so versions of its line can be deleted freely, and
    R4 handles the deletion.
  - Today the services register a dependent whenever `skill_uuid` is set. Since followers now carry
    `skill_uuid` too (§11.1), registration must be keyed on "is pinned" (`is_following` is false),
    **not** on the presence of `skill_uuid`.

### 10.4 When to revisit

| If this changes | Do this |
|---|---|
| A1: approval is separated from admission | Add a promoted pointer per line. A name reference gains an optional pointer (for example `pdf@stable`), and the default stays HEAD. Because every name lookup goes through one function (R5), this is a single change |
| A2: in-place updates are removed | Delete the tool and snippet event subscriptions (§11.4). The digest check stays as a cheap safety net |
| A3: the optimizer gains "publish as a new version" | Nothing in this design changes. Its results start arriving at followers automatically |

### 10.5 Decision log

Decisions taken in review. They are listed so the implementation does not reopen them.

| # | Decision | Rejected alternative, and why |
|---|---|---|
| D1 | No change to the design of npx, REST, CLI, SDK or Control MCP (the `set_module` bug fix in §11.4 is the only change npx sees) | `content_digest` and `ETag` on REST, an `sbs skill install/update` lifecycle, a change feed (Part I §5–§6). A pull by name already returns the latest version, and npx already covers managed installs |
| D2 | No `stable` pointer | Promotion: under A1 it would always equal HEAD |
| D3 | One skill reference, `skill_uuid_or_name`; its form decides follow or pin | A separate `skill_name` field, or a `follow` flag. Both allow meaningless combinations. The name matches the `uuid_or_name` spelling used by every other resource (233 uses, no other spelling), prefixed with the referenced kind as `skill_uuid` is |
| D4 | `skill_uuid` is kept, means "the version served", and is a deprecated request alias | Dropping it would break the list filter, the simulate plugin and the GUI. Widening `skill_uuid` to accept names would make a field called `..._uuid` hold names |
| D5 | Policies are `auto` and `notify` only | A `pinned` policy: a UUID reference already pins |
| D6 | Deletion of the served version is applied immediately, whatever the policy | Deferring under `notify`: it would keep content exposed after the store deleted it |
| D7 | Followers register no dependent; pinned servers keep theirs | Registering followers: deleting a HEAD would fail with 409, which would block rollback |
| D8 | Change detection uses a digest of the served content, per venue | UUID comparison misses in-place and member edits. Reusing the npx digest fails because the npx bytes differ (slug name, stripped prefix, metadata) |
| D9 | vMCP swaps tools and prompts inside the running server | Restart on every update: rebinding the port can fail on `TIME_WAIT`, and the server would then move to another port |
| D10 | NFS refreshes every mounted `PathFS` in place | Restarting with a persisted HMAC secret: fileids are reassigned on restart, so an old handle could point at a different file |
| D11 | Events plus a periodic sweep | Events alone miss synchronous callers, restore and purge. Polling alone is slower |
| D12 | A name previously stored in vMCP's `skill_uuid` now follows that name | Pinning it with a deprecation warning: under D3 a name means follow |
| D13 | Reference conflicts are checked in the service and answered with 400 | A pydantic validator returning 422: the update rule needs the stored record, which a request validator cannot see |
| D14 | `PUT /tools/{x}/module` bumps `modified_at` and emits `content_updated:tool` | Leaving it as is: module edits through this path would never reach followers, and npx would keep publishing a stale digest |

---

# Part III — Detailed design

## 11. Detailed design

### 11.1 Data model

**Request fields.** Both `VnfsSchema`
([vnfs_schema.py](../src/skillberry_store/schemas/vnfs_schema.py)) and `VmcpSchema`
([vmcp_schema.py](../src/skillberry_store/schemas/vmcp_schema.py)) change as follows:

| Field | Type | Default | Meaning |
|---|---|---|---|
| `skill_uuid_or_name` (**new**, canonical) | `Optional[str]` | `None` | The skill reference, `uuid_or_name` (R0). A UUID pins, a name follows (R1) |
| `skill_uuid` (**kept**, deprecated alias) | `Optional[str]` | `None` | In a request: a deprecated alias of `skill_uuid_or_name`, with the same parsing, so existing clients, the GUI and the SDK keep working; see the update rule below. In a response: the version served |
| `update_policy` (**new**) | `Optional[UpdatePolicy]` (`"auto"` \| `"notify"`) | unset: `"auto"` on create; on update, the stored policy is kept | §10.3 R2. Unset rather than defaulting to `"auto"` in the schema, for the same reason as the `skill_uuid` rule below: an old client's read-modify-write must not reset `notify` to `auto` |

**Why this name.** Every other place that takes a name-or-UUID reference spells it `uuid_or_name`:
233 occurrences across `fast_api/`, `services/`, `schemas/` and the plugins, with no other
spelling. A bare `uuid_or_name` would be ambiguous in a vNFS or vMCP request, because it already
names the server itself (`/vnfs_servers/{uuid_or_name}`). The field takes the referenced kind as a
prefix, as `skill_uuid` does today, which gives `skill_uuid_or_name`. `skill_uuid` is not widened
to accept names, because a field named `skill_uuid` that holds a name would mislead every reader.

**Shared definitions.**

- `src/skillberry_store/schemas/skill_binding.py` (new) holds the `UpdatePolicy` string enum that
  both schemas use.
- `merge_skill_reference(request, record=None) -> Optional[str]` lives with the resolver in
  `modules/skill_binding.py` (§11.2.2), because it needs the stored record. It applies the rules below and
  returns the effective `skill_uuid_or_name`. It raises `SkillReferenceConflictError`, a new
  `ValueError` subclass in [services/exceptions.py](../src/skillberry_store/services/exceptions.py)
  next to `PortConflictError`. The vNFS and vMCP APIs map that error to **400**.

The rules need the stored record (the update rule below), so they run in the **service**, not in a
pydantic validator. A pydantic validator only sees the request. A server with no skill stays valid,
as today. Whether a reference *exists* is also checked by the service: an unknown name or UUID is a
**404** on create and update. That matches how a `{uuid_or_name}` path parameter that matches
nothing is answered, and replaces today's silent empty export (§11.2.1).

**What is stored and returned.**

- The record stores `skill_uuid_or_name` exactly as given: the normalized UUID, or the name.
- The record also keeps **`skill_uuid`, meaning "the skill version this server serves"**. It is
  always equal to `served_uuid`, and is rewritten on every apply. For a pinned server this is the
  pinned UUID, exactly as today. Keeping it populated, rather than setting it to `null` for
  followers, is required by existing readers:
  - the `skill_uuid` filter on `GET /vmcp_servers/` and `GET /vnfs_servers/`
    ([vmcp_service.py:340-341](../src/skillberry_store/services/vmcp_service.py#L340-L341)), which
    filters on the stored field;
  - the simulate plugin, which finds "the real vMCP for skill X" by `skill_uuid`
    ([orchestrator.py:45-72](../plugins/skillberry-plugin-simulate/src/skillberry_plugin_simulate/orchestrator.py#L45-L72));
  - the GUI detail pages, which fetch `skillsApi.get(server.skill_uuid)`.
- **Read-modify-write must not convert a follower into a pinned server.** Today's GUI, and any
  client that GETs a record and PUTs it back, sends `skill_uuid` and knows nothing of
  `skill_uuid_or_name`. So on **update**, a request `skill_uuid` equal to the record's current
  `served_uuid` counts as "unchanged" and is ignored. The record keeps its existing
  `skill_uuid_or_name` unless the request sets that field. Any *other* `skill_uuid` value on update
  is the deprecated alias (a new reference). On **create**, `skill_uuid` is always the alias.
- **Conflicts.** After the update rule has dropped an "unchanged" `skill_uuid`, a request that still
  carries both fields with different values is a 400 (`SkillReferenceConflictError`). This applies
  on create and on update.
- **Legacy records** (only `skill_uuid` set) are migrated on load to `skill_uuid_or_name = skill_uuid`. A vMCP
  record holding a name in `skill_uuid` therefore becomes a follower, which is what a name means
  under R1. That also fixes the restart bug, where such a record came back with no tools (§3.4).

**Stored state.** The following fields are written by the service only. They are deliberately **not**
schema fields, so a client cannot set them through the query-parameter schema:

| Field | Meaning |
|---|---|
| `served_uuid` | The skill version currently served |
| `served_digest` | The digest of the served content (§11.3) |
| `served_at` | ISO 8601 time of the last apply |
| `pending_uuid`, `pending_digest` | A detected change not yet applied (`notify` only). `null` when nothing is pending |
| `follow_status` | `"ok"`, or `"skill_not_found"` when the skill reference resolves to nothing |

`update` passes the whole record to `write_dict` (§3.5), so it must carry this state over. It
recomputes the state anyway, because an update restarts the server.

**Field selection.** Add the new fields to `VNFS_FIELD_TAGS` and `VMCP_FIELD_TAGS` in
[field_selection.py](../src/skillberry_store/services/field_selection.py):

- `skill_uuid_or_name`, `update_policy`, `follow_status` and `pending_uuid` in the `narrow` preset, so the
  list pages can show a badge;
- the rest in `wide` and `full`.

### 11.2 Resolving the skill reference

#### 11.2.1 Where name resolution is missing today

The gap is in the **server managers**, which resolve the skill themselves:

| Code path | Reads the skill with | Effect of a name |
|---|---|---|
| `VirtualNfsServerManager._resolve_skill`, used by `add_server` (create, update, start) and `load_servers` ([vnfs_server_manager.py:203-265](../src/skillberry_store/modules/vnfs_server_manager.py#L203-L265)) | `skills_handler.read_dict(skill_uuid)` | the read fails and the error is logged. The exporter is then handed an empty skill, raises `KeyError: 'name'`, and the server **fails to start** (a 500 on create; skipped on load). Found while implementing stage 1; the design first assumed an empty export |
| `VirtualMcpServerManager.load_servers` ([vmcp_server_manager.py:197-216](../src/skillberry_store/modules/vmcp_server_manager.py#L197-L216)) | `skills_handler.read_dict(skill_uuid)` | after a restart, the server comes back **with no tools** |
| `VmcpService._resolve_skill_uuids` (create, update, start; [vmcp_service.py:94-124](../src/skillberry_store/services/vmcp_service.py#L94-L124)) | `get_service("skill").get(...)`, which resolves names | works, but resolves once, so the server stays on that version |

A fourth path bypasses the service: `StoreAPI.start_vmcp`, the plugin-facing API, reads the record
and calls `_resolve_skill_uuids` and `server_manager.add_server` itself
([store_api.py:689-710](../src/skillberry_store/plugins/store_api.py#L689-L710)).

The fix is therefore made **in the managers**: both replace `read_dict(skill_uuid)` with
`resolve_binding` (below). `VmcpService._resolve_skill_uuids` is changed to go through the same
function, and `StoreAPI.start_vmcp` is changed to call `VmcpService.start(uuid_or_name, env_id)`
instead of duplicating it. After that the paths cannot disagree again.

#### 11.2.2 The resolver

A new module, `src/skillberry_store/modules/skill_binding.py`, is used by the server managers when
they load servers and by the services. It lives in `modules/` because the managers run before the
service registry exists. They are constructed as arguments to `initialize_services`
([server.py:293-296](../src/skillberry_store/fast_api/server.py#L293-L296)), so this module must use
object handlers only, as the managers already do.

```python
def is_following(record: dict) -> bool:
    """A name reference follows; a UUID reference is pinned (R1)."""
    ref = record.get("skill_uuid_or_name")
    return bool(ref) and normalize_uuid(ref) is None          # same parse as resolve_to_uuid

def resolve_binding(record: dict, skills_handler) -> Optional[str]:
    """The skill uuid this server should serve now, or None."""
    ref = record.get("skill_uuid_or_name")
    if not ref:
        return None
    uuid = normalize_uuid(ref) or skills_handler.name_to_uuid(ref)   # = resolve_to_uuid (R0, R5)
    return uuid if uuid and skills_handler.object_exists(uuid) else None

def migrate_legacy_record(record: dict) -> bool: ...          # §11.1: skill_uuid -> skill_uuid_or_name
```

The two calls are exactly what `ObjectHandler.resolve_to_uuid` does, inlined only because
`resolve_to_uuid` logs a WARNING for every unresolved name. A follower whose skill is missing would
otherwise log a warning on every reconcile. `resolve_to_uuid` is the function behind every
`{uuid_or_name}` path parameter. For a name it reads
`name_cache.get_head` (`ObjectHandler.name_to_uuid`). The npx publisher's `is_head` and `head_skills`
read the same cache. Every venue therefore agrees on what "the latest version of a name" is, by
construction.

A skill whose *name* parses as a UUID is ambiguous here, as it is for every other resource:
`resolve_to_uuid` treats it as a UUID. That behaviour is shared, not new.

### 11.3 Digest of the served content

Each venue hashes **exactly what it serves**. That gives two properties:

- a change that does not affect the served content (tags, `state`, `extra`) triggers no refresh;
- every change that does affect it is caught, including in-place edits and member edits (A2).

The npx archive digest is not reused, because the bytes differ:

- npx renames the frontmatter `name` to the slug;
- npx strips the `<name>/` prefix;
- npx adds `metadata`.

**vNFS.** A new function, `tree_digest(files: Dict[str, bytes]) -> str`, goes in
[exporter.py](../src/skillberry_store/tools/anthropic/exporter.py), next to `build_deterministic_zip`.
It returns `"sha256:" + sha256(build_deterministic_zip(files))`.

- `files` is the output of `_build_file_structure(skill, tools, snippets, tool_modules)`, the same
  mapping `export_skill_to_directory` writes.
- Split `export_skill_to_directory` into "build `files`" and "write `files`", so that one build feeds
  both the digest and the write.
- The marker file (§11.6.3) is added *after* hashing, so it is not part of the digest.

**vMCP.** A new function, `surface_digest(tool_manifests, tool_modules, snippets) -> str`, goes in
[vmcp_server.py](../src/skillberry_store/modules/vmcp_server.py). It hashes the canonical JSON
(`sort_keys=True`, compact separators) of:

- **for each tool**, sorted by name: an allowlist of the manifest fields that shape the MCP tool or
  its execution, plus the tool's module source. The allowlist is `uuid`, `name`, `description`,
  `params`, `returns`, `packaging_format`, `packaging_params`, `module_name` and `dependencies`.
  `uuid` was added in stage 1: execution reads the module by the pinned manifest's UUID, so a new
  skill version pointing at new tool versions with identical content must still swap, or the
  server would keep running the old tool versions and fail once they are deleted. It was
  checked against the code:
  - `tool_dict_to_mcp_tool` builds the MCP tool from `name`, `description` and `params`, and passes
    every other key as an extra to `mcp.types.Tool`, which ignores unknown ones;
  - `_HandlerToolSource.execute` uses `name`, `module_name`, `uuid` and `dependencies`
    ([vmcp_server.py:131-170](../src/skillberry_store/modules/vmcp_server.py#L131-L170)).

  Pin the allowlist with a unit test.
- **for each snippet**, sorted by name: `name`, `description` and `content`.

An allowlist is used rather than a denylist so that a new metadata field cannot cause spurious
refreshes.

**Inputs.** Both digests are computed from the inputs the manager already gathers:

- vNFS: `VirtualNfsServerManager._resolve_skill`
  ([vnfs_server_manager.py:203](../src/skillberry_store/modules/vnfs_server_manager.py#L203));
- vMCP: `_load_manifests` for the tool manifests, the snippet source for snippets, and, for each
  tool's module, the same `handler.read_file(uuid, module_name, raw_content=True)` call that
  `_HandlerToolSource.execute` makes.

Startup and event-driven refreshes therefore hash identical inputs. Two different gathering paths
could disagree and cause a spurious refresh after every boot.

### 11.4 What triggers a check

A new module, `src/skillberry_store/modules/skill_follow.py`, provides
`register_follow_handlers(vnfs_service, vmcp_service)`.

**Where it is called.** [server.py](../src/skillberry_store/fast_api/server.py) calls it right after
`initialize_services` and **before** `PluginLoader` is constructed. The loader attributes handlers to
plugins by diffing the handler registry around plugin import (`_handler_snapshot`,
[loader.py:121-127](../src/skillberry_store/plugins/loader.py#L121-L127)). Handlers registered
earlier stay unowned, so they always run and run with no ambient subject. They read through object
handlers and services directly, never through `StoreAPI`, which is the rule for identity-less code
(the [events.py](../src/skillberry_store/plugins/events.py) docstring and the [publish_api.py](../src/skillberry_store/fast_api/publish_api.py) handler rules).

**Subscriptions**, using the `on_content_*` decorators called as functions. `emit_event` passes the
object's UUID as a keyword argument, so each handler has the signature `async def handler(uuid: str)`:

| Event | Affected servers |
|---|---|
| `content_added:skill` *u* | followers of `name(u)`, plus any server with `served_uuid == u` |
| `content_updated:skill` *u* | the same as above. This covers an in-place edit, and a rename, where the follower of the old name sees `skill_not_found` |
| `content_deleted:skill` *u* | servers with `served_uuid == u` (R4). The record is gone, so these are found by served UUID, not by name |
| `content_updated:tool` *t* / `content_updated:snippet` *s* | servers whose `served_uuid` is one of the skills that depend on *t* or *s*, found through `dependency_manager.get_dependents` on the tool or snippet handler (A2; removable later) |

Tool and snippet *deletion* needs no subscription: deleting a tool or snippet that a skill references
already fails with 409 (`ObjectInUseError`).

**Finding affected servers.** Each manager scans its in-memory runtime servers; each runtime object
carries its skill reference and served state. There are few servers, so there is no separate index to keep
consistent.

**Running the check.** The handler is async. It runs each affected server's `reconcile` in a worker
thread (`asyncio.to_thread`), because exporting and writing files block.

**Coalescing.** An import emits several events. A per-server "dirty" flag ensures that at most one
reconcile runs per server at a time and at most one more is queued. The digest comparison makes a
redundant reconcile cheap.

**Ordering.** The services emit an event *after* updating `name_cache` and the dependents
([skills_service.py:216-234](../src/skillberry_store/services/skills_service.py#L216-L234)), so a
reconcile always sees the new HEAD.

**A missing event that must be added: `PUT /tools/{uuid_or_name}/module`.** `ToolsService.set_module`
([tools_service.py:444-475](../src/skillberry_store/services/tools_service.py#L444-L475)) rewrites a
tool's module file, but emits no event and does not bump the tool's `modified_at`. Two consequences:

- no follower would see a module edit made this way;
- **npx is affected too**, which is a pre-existing bug. The npx archive cache is keyed on
  `modified_at` (`cache_key`, [publish.py:448](../src/skillberry_store/tools/publish.py#L448)), so
  after a module edit the index keeps publishing the old digest. `npx skills update` then never
  delivers the change.

Fix: `set_module` sets `modified_at` on the tool manifest and calls
`emit_content_updated("tool", uuid)`, inside the same write lock, like `update` does.

**The safety net: a periodic sweep.** Events can still be missed:

- `emit_event` skips handlers when no event loop is running, which covers synchronous callers,
  scripts and unit tests;
- `/admin/restore` and purge emit no events;
- handlers are fire-and-forget, so a crash in one loses that check.

A background task therefore reconciles every runtime server every `SBS_FOLLOW_RECONCILE_INTERVAL`
seconds (default `60`; `0` disables it). It is started from `_sbs_lifespan`
([server.py:210](../src/skillberry_store/fast_api/server.py#L210)), next to the existing background
warmups, and documented in [docs/config-env-vars.md](config-env-vars.md). Because of the digest
check, a sweep that finds nothing costs one export build per server and changes nothing. Unit tests
call `reconcile` directly.

### 11.5 Reconcile

This is one service method per venue, `VnfsService.reconcile(uuid)` and `VmcpService.reconcile(uuid)`,
run under the record's `handler.write_lock(uuid)`:

```text
record  = read_dict(uuid)
target  = resolve_binding(record)                       # §11.2
if target is None:                                      # R4: name gone / pinned skill gone
    apply(empty surface); follow_status = skill_not_found; clear pending; persist; return
inputs  = gather(target); digest = venue_digest(inputs) # §11.3
if (target, digest) == (served_uuid, served_digest):
    clear pending if set; persist if changed; return "noop"
served_gone = served_uuid is not None and not skills_handler.object_exists(served_uuid)
if policy == auto or served_uuid is None or served_gone:      # first build, or R4
    apply(target, inputs, digest); return "applied"
if (pending_uuid, pending_digest) != (target, digest):
    set pending; persist; log; (vMCP) send notifications/message; return "pending"
return "noop"
```

`apply` builds the new surface, swaps it in atomically (§11.6, §11.7), and persists `served_uuid`,
`served_digest`, `served_at` and `follow_status = "ok"`. It also clears the pending fields.

**apply-update** (§11.8) runs the same steps with the policy forced to `auto`. It applies *what the
skill reference resolves to now*, which may be newer than the recorded pending change. Its response says
what was applied.

**Restart** (`load_servers`):

- Under `auto`, or when the record has no `served_uuid`: build from `target`.
- Under `notify`: build from `served_uuid` if that version still exists. Then compare with `target`
  and record any pending change.
- **Limitation (A2):** if `served_uuid` was edited in place while SBS was down, its old bytes no
  longer exist. SBS serves the current bytes, updates `served_digest` and logs a warning. The
  limitation disappears when in-place updates are removed.

**Create, update and start:**

- **create** builds from `target` (the first-build branch), so `served_*` is set from the start;
- **update and start** restart the runtime and then follow the restart rule above. Under `notify`, a
  `PUT` that only edits a description does not apply a pending change as a side effect. A `PUT` that
  changes the skill reference applies the new reference immediately, because that is an explicit
  choice by the caller.

**Metrics.** Prometheus counters `sts_service_vnfs_reconcile_counter{result}` and
`sts_service_vmcp_reconcile_counter{result}`, where `result` is one of `applied`, `pending`, `noop`,
`not_found` or `error`. They follow the counter style already in each service.

### 11.6 vNFS runtime

#### 11.6.1 Version directories

`VirtualNfsServer` keeps its `tempfile.mkdtemp` root and writes each applied version into a fresh
subdirectory, `root/v<N>/`. After a swap, the previous directory is kept until the next swap, so
reads already in progress can finish; older ones are deleted.

`export_path` keeps its current meaning, the server's root directory, created in the constructor.
`test_export_path_creation` ([test_vnfs_server.py:131-149](../src/skillberry_store/tests/modules/test_vnfs_server.py#L131-L149))
relies on that. A new runtime field, `served_path`, reported by `GET` next to `export_path` and
added to `VNFS_FIELD_TAGS`, is the current version directory.

The public signatures of `VirtualNfsServer.__init__` and `start(skill, tools, snippets,
tool_modules)` stay as they are, because existing unit tests construct and mock them. `start` builds
the files and calls `apply`. `refresh()` is replaced by:

- `apply(files, marker)`: write the files, then swap;
- `swap(path)` on the backend.

`refresh()` is never called today (§3.5), so nothing else depends on it.

`FilesystemServerBackend` gains an abstract `swap(export_path: str)`.

#### 11.6.2 Backends

**WebDAV.** A `SwappableFilesystemProvider(FilesystemProvider)`, whose `swap` assigns
`root_folder_path`. wsgidav 4.3.3's `_loc_to_file_path` reads that attribute on every request, and a
single attribute assignment is atomic in CPython. A unit test asserts that the method still reads
it, so a wsgidav upgrade that changes this fails loudly.

wsgidav 4.4 (installed when stage 2 was built) also checks every resolved path against
`root_folder_path_real`, captured once in `__init__`. Swapping only `root_folder_path` would then
answer 403 to every request after a swap, and swapping both is two assignments, not one. The
provider therefore pins `root_folder_path_real` to the server root (the *jail* that holds every
version directory) and still swaps only `root_folder_path`. Because the jail also holds the previous
version directory, a path with a `..` segment is refused, so a client cannot reach another version.
The pin test covers both attributes.

**NFS.** ShenanigaNFS calls the filesystem factory **once per mount**
(`FileSystemManager.mount_fs_by_root`), so every mounted client holds its own `PathFS` snapshot:

- `PathFS.__init__` registers each instance in a `weakref.WeakSet` on the backend.
- `swap` schedules `replace_tree(path)` for each instance on the backend's event loop
  (`loop.call_soon_threadsafe`, waiting on a future). That keeps every filesystem mutation on the
  thread that serves NFS.
- `replace_tree` removes every child of the root (`remove_entry`), repopulates from `path`, and runs
  `sanity_check()`.
- The factory reads the current path, so new mounts see the current version.

Why this is safe:

- **Old handles fail cleanly.** `SimpleFS._gen_fileid` only counts up, so a handle to a removed file
  never resolves to a different file. It returns a stale-handle error instead. Stale handles are
  acceptable; serving the wrong file would not be.
- **Mounts survive.** The root directory entry, and so the mount itself, survives the swap.

A **restart** (`PUT`, or an SBS restart) still creates a new HMAC secret and invalidates all handles,
which is today's behaviour. Persisting the secret would not help: fileids are reassigned on restart,
so a reused handle could point at a different file. Clients must remount after a restart; document
this.

#### 11.6.3 The version marker

Each version directory carries `.sbs-version.json` at its root, next to `<skill-name>/`:

```json
{"skill_uuid_or_name": "pdf", "skill_name": "pdf", "skill_uuid": "…", "content_digest": "sha256:…",
 "served_at": "…", "binding": "follow" }
```

`binding` is `"follow"` or `"pinned"`. Agents look for skill directories, so a dotfile at the mount
root is ignored, and the user can see which version is mounted. The marker is not part of the digest
(§11.3).

### 11.7 vMCP runtime

#### 11.7.1 Swapping the served tools and prompts

`VirtualMcpServer.replace_surface(tool_uuids, snippet_uuids)` makes the change in place, with no
restart and no port rebinding:

- It loads the new manifests into a **new** dict, then rebinds `self._tool_manifests`. `invoke_tool`
  reads the manifest once per call (the pin at
  [vmcp_server.py:645-652](../src/skillberry_store/modules/vmcp_server.py#L645-L652)), so a call
  already running finishes on the old manifest.
- It replaces FastMCP's registrations on the server's own loop (`self._loop.call_soon_threadsafe`),
  or directly when the server has no transport (in-process mode, `self.mcp is None`). For tools it
  calls `ToolManager.remove_tool`/`add_tool`; for prompts it replaces the `PromptManager._prompts`
  mapping. FastMCP 1.29.0 answers `tools/list` and `prompts/list` from these managers on every
  request (`FastMCP.list_tools` and `list_prompts`), so the next list call returns the new surface.
  Verified in the installed package.
- Today `_register_tools` and `_register_prompts` read `self` state and are called once from the
  constructor. Refactor them to take the tool and prompt lists as arguments, so the constructor and
  `replace_surface` share one code path for building handlers.
- The two touch points into FastMCP's internals are `_tool_manager` and `_prompt_manager._prompts`.
  They are isolated in two helpers and pinned by a unit test against the installed `mcp` (1.29.0).
- If the helpers find the internals missing after an upgrade, the fallback is a restart on the same
  port. The test makes that drift visible.

Restarting on every update was rejected as the primary mechanism. Rebinding a port right after
`stop()` can fail on sockets still in `TIME_WAIT`. `_is_port_available` binds without
`SO_REUSEADDR`, so a refresh would then move the server to a different port and break every client.

#### 11.7.2 Restart bug fix

`load_servers` runs `migrate_legacy_record` and then resolves through `resolve_binding` (§11.2)
instead of `skills_handler.read_dict(skill_uuid)`. A vMCP whose record holds a name now comes back
with its tools after a restart, and follows that name from then on. The same change in
`VirtualNfsServerManager._resolve_skill` fixes vNFS (§11.2.1).

#### 11.7.3 What vMCP serves

vMCP still serves tools and prompts only, not `SKILL.md`; that is out of scope. A version that
changes only the skill's instructions produces the same `surface_digest`, which is correct, because
nothing vMCP serves changed.

#### 11.7.4 List-changed notifications

This is best-effort and ships in a separate stage:

- **Track sessions.** Wrap the server's list and call handlers to record
  `request_context.session` in a `WeakSet`.
- **After a swap,** call `send_tool_list_changed()` and `send_prompt_list_changed()` on each tracked
  session. These are coroutines, so they are scheduled on the server's loop.
- **In `notify` mode,** a pending change sends `notifications/message`, level `info`, naming the
  pending version.
- **Failures are ignored.** A session that has disconnected or raises is skipped.
- **Clients that ignore list-changed** see the change on their next list call or reconnect.

### 11.8 API

| Change | Detail |
|---|---|
| Create and update for both venues | accept `skill_uuid_or_name` (with `skill_uuid` as its deprecated alias) and `update_policy`. An unknown reference is a 404, and conflicting values are a 400 (§11.1). The create response adds `served_uuid` and `follow_status` |
| GET, list and search for both venues | return the stored-state fields (§11.1), subject to field selection |
| **New:** `POST /vnfs_servers/{uuid_or_name}/apply-update` | `@requires("vnfs_servers", "update")`, `x-cli-name: "apply-vnfs-server-update"`, `x-mcp-tool: True`. Returns `{applied, served_uuid, served_digest, follow_status}`. 404 for an unknown server. With nothing pending it returns 200 with `applied: false` |
| **New:** `POST /vmcp_servers/{uuid_or_name}/apply-update` | the same, with `vmcp_servers` and `apply-vmcp-server-update` |

**ACL.** Both endpoints reuse the existing `update` verb, so no ACL config file changes. The RBAC
audit needs the `@requires` markers, which the table includes.

**CLI.** The two commands are generated from `x-cli-name`. The names collide with nothing reserved
(`test_cli_command_names.py`). Add them to the vMCP and vNFS sections of [docs/cli.md](cli.md).

**SDK.** It is regenerated from `/openapi.json` (`make generate-sdk`). The Python e2e tests here use
`httpx` directly, as the existing vNFS and vMCP e2e tests do, so they do not depend on regenerating
the SDK. Regenerate it in the final stage.

### 11.9 GUI

Today the vNFS and vMCP pages create, view and edit a server for a **specific skill UUID**:

- the create dialogs pick a skill from `skillsApi.list` and send `skill_uuid` (`handleSelectSkill`,
  [VNFSServersPage.tsx:193-207](../src/skillberry_store/ui/src/pages/VNFSServersPage.tsx#L193-L207),
  and the same in `VMCPServersPage.tsx`);
- `VMCPServerDetailPage` edits `skill_uuid`.

`skillsApi.list` returns **every version** (no HEAD filter), so the picker can show one name several
times. The GUI gains:

**1. `SkillBindingPicker`**, a new component in `src/skillberry_store/ui/src/components/`, used by
both create dialogs and by the edit form on both detail pages:

- A choice between two modes, built from the PatternFly `Radio` the vNFS page already uses for the
  protocol:
  - **"Follow the latest version of a skill (by name)"**, the default;
  - **"Pin a specific version"**.
- **Follow mode** lists *names*: the deduplicated names of `skillsApi.list`. It sends the name as
  `skill_uuid_or_name`.
- **Pin mode** lists versions with their UUID and `created_at`, newest first, with the current HEAD
  marked "latest". It sends the UUID as `skill_uuid_or_name`.
- **Data.** The default (`narrow`) skill listing has neither `parent` nor `created_at`. The picker
  therefore lists with `fields=uuid,name,description,parent,created_at`, through a `fields` option
  added to `skillsApi.list`. The HEAD of a name is the version that no other version of that name
  names as its `parent`, which is the rule `ObjectHandler._find_head_uuid` uses. The newest
  `created_at` is the fallback for a broken chain.
- An **update policy** control (`auto` / `notify`), with the help text "Notify: changes wait for you
  to apply them".
- Picking a skill still pre-fills the server name and description, as today.

**2. `ServedVersionPanel`**, a new component on both detail pages, showing:

- the binding ("Follows **pdf**" or "Pinned to **pdf** @ `uuid`") and the policy;
- the served version (UUID, short digest, `served_at`) and a link to that skill version;
- `follow_status = skill_not_found` as a warning ("No skill named **pdf** exists; serving nothing");
- when something is pending, an info alert ("A newer version is available") with an **Apply update**
  button that calls `apply-update`. The button is disabled when the user lacks `update` on the
  resource, following the `_editable` pattern the npx publish card uses
  ([NpxInstallCommand.tsx](../src/skillberry_store/ui/src/components/NpxInstallCommand.tsx)).

**3. On the list pages,** a "Follows" or "Pinned" label per row, and an "Update available" label when
`pending_uuid` is set. Both come from fields in the `narrow` preset (§11.1).

**4. Types and API client:**

- in `types/index.ts`, the new fields on `VMCPServer` and `VNFSServer`;
- in `services/api.ts`, `applyUpdate` on `vmcpApi` and `vnfsApi`, and `skill_uuid_or_name` and
  `update_policy` passed through `create` and `update`.

**5. Detail pages** keep fetching `skillsApi.get(server.skill_uuid)`. Under §11.1 it is the served
version for followers too, so this code needs no change. The edit forms send
`skill_uuid_or_name`, not `skill_uuid`.

### 11.10 What does not change

- npx, REST, CLI, SDK and Control MCP behaviour (§10.2), apart from the `set_module` fix (§11.4);
- the binary visibility model and the ACL config files;
- pinned servers (`skill_uuid`), except that in-place edits now reach them according to their policy
  (R3);
- tool and snippet storage, and skill versioning;
- what `skill_uuid` means to its readers: it is still "the skill version this server serves".

### 11.11 Known limitations

All of these are accepted for the interim design. Each is caused by in-place updates (A2), or is
outside SBS.

| # | Limitation | Ends when |
|---|---|---|
| L1 | Under `notify`, a vMCP holds back the **tool list and manifests** but not **tool code**. `_HandlerToolSource.execute` reads the module and its dependencies from disk at call time ([vmcp_server.py:146-160](../src/skillberry_store/modules/vmcp_server.py#L146-L160)), so an in-place module edit runs at once. Changing execution to use pinned source is out of scope | A2 |
| L2 | A `notify` server restarted after its served version was edited in place serves the current bytes, because the old ones no longer exist (§11.5) | A2 |
| L3 | A restart (`PUT`, or an SBS restart) invalidates NFS file handles; clients must remount. This is unchanged from today (§11.6.2) | — |
| L4 | Agents see mounted changes on their next skill load, usually the next session (A4) | outside SBS |
| L5 | Changes made through paths that emit no event reach servers on the next sweep (§11.4), within `SBS_FOLLOW_RECONCILE_INTERVAL` | — |
| L6 | vMCP does not serve `SKILL.md`, so instruction-only changes do not reach vMCP clients (§11.7.3) | out of scope |

---

# Part IV — Implementation plan

## 12. Implementation plan

### 12.0 Starting in a fresh session

The implementation runs in a session with no memory of the design discussion. This document is the
complete brief.

- **Read first:** §10 (decisions and assumptions), §11 (design), and §12. Part I is background. The
  decision log (§10.5) lists what is settled; do not reopen those decisions without asking the
  user.
- **Check out the branch:**

  ```bash
  git fetch fork && git switch update-channel && git pull
  ```

  It tracks `fork/update-channel` (`git@github.com:erezh16/skillberry-store.git`). Do not branch
  from `sbs_opt`: that branch is behind `main`.
- **The working tree has many untracked files** that are not part of this work (`blog/`, `data/`,
  `skill-sets/`, `plugin_config.json`, and others). Stage files by explicit path; never
  `git add -A` or `git add .`.
- **`git push` runs a hook** that executes `make ci_pull_request` before pushing, so a push takes a
  while. Let it finish. If it fails, fix the cause; do not skip the hook.
- **Before starting a stage**, check that the code it touches still matches the line references in
  §11. `main` may have moved. If a reference is stale, find the code by symbol name. If the code
  itself changed in a way that affects the design, stop and ask.
- **When a stage is done,** update its heading in §12.2 to `— done (<commit>)` in the same commit, so
  the next session can see where to resume.

### 12.1 Working rules (apply to every stage)

- **Branch:** `update-channel`, tracking `fork/update-channel`. It is based on `main` (`da481ee`).
  Each stage ends with one or more commits, each pushed (`git push`) immediately after it is made.
- **Environment:** `source .venv/bin/activate` before every `make` or `python` command.
- **Definition of done for a stage:**
  1. The stage's code and its unit and e2e tests are written.
  2. `make test` passes: the whole suite, old and new tests, including e2e (~10 minutes; run it in
     the background).
  3. For stages that touch the UI: `make ui-typecheck` and `make ui-test` pass, and so does
     `npm run test:e2e` in `src/skillberry_store/ui` for Playwright specs added by the stage.
  4. `make lint` passes. `black` covers `modules`, `tools`, `fast_api` and `utils`. `services/` is
     not linted; do not reformat it as a drive-by.
  5. Commit and push.
- **Locations follow the existing layout:**

  | Kind of file | Location |
  |---|---|
  | Schemas | `src/skillberry_store/schemas/` |
  | Runtime pieces | `src/skillberry_store/modules/` |
  | Business logic | `src/skillberry_store/services/` |
  | Routes | `src/skillberry_store/fast_api/` |
  | Pure helpers | `src/skillberry_store/tools/` |
  | Unit tests | `src/skillberry_store/tests/{modules,services,fast_api,tools}/`. There is no `tests/schemas/`; schema tests go in `tests/services/`, as `test_field_selection.py` does |
  | Python e2e tests | `src/skillberry_store/tests/e2e/` (session `run_sbs` fixture, `httpx` against `localhost:8000`, as in `test_vnfs_api.py`) |
  | UI component tests | next to the component (`*.test.tsx`, vitest) |
  | Playwright specs | `src/skillberry_store/ui/e2e/` |

- **Docs and changelog:** each stage that changes behaviour adds its entry under `## Unreleased` in
  `CHANGELOG.md` (structure guarded by `tests/test_changelog.py`). Nothing here is breaking. The one
  behaviour change, a name in vMCP's `skill_uuid` now following that name (stage 1), is called out
  there.

### 12.2 Stages

#### Stage 0: design (this document)

Commit the research and Parts II–IV, and push. **Done.**

#### Stage 1: name-or-UUID skill reference, policy and stored state, with no refresh yet — done ("Accept a skill name or UUID for vNFS and vMCP servers; a name follows, a UUID pins")

*Implements §11.1, §11.2, §11.5 (first build only), §11.7.2 and the API fields in §11.8.*
`update_policy` is accepted and stored in this stage, but every server behaves as `auto` until
stage 4 implements `notify`. Since stage 1 has no refresh, that only matters after a restart.

- **Schemas.**
  - Add `schemas/skill_binding.py` with `UpdatePolicy`.
  - Add `skill_uuid_or_name` and `update_policy` to `VnfsSchema` and `VmcpSchema`; keep
    `skill_uuid` as an alias.
- **Resolution.** Add `modules/skill_binding.py`: `is_following`, `resolve_binding` (the same
  lookup as `ObjectHandler.resolve_to_uuid`), `merge_skill_reference` and `migrate_legacy_record`.
  Add `SkillReferenceConflictError` to `services/exceptions.py`, mapped to 400 in `vnfs_api.py` and
  `vmcp_api.py`.
- **Services.** `VnfsService` and `VmcpService`:
  - `create`, `update` and `start` resolve through `resolve_binding`. An unknown reference is a
    404 instead of an empty export;
  - they register a dependent **only** for pinned servers (R8);
  - they compute and persist `served_uuid`, `served_digest`, `served_at` and `follow_status`;
  - `VmcpService._resolve_skill_uuids` goes through `resolve_binding`; the stored state is carried
    over on `update`.
- **Digests.** Add `tree_digest` in `exporter.py` and split `export_skill_to_directory` into build
  and write. Add `surface_digest` in `vmcp_server.py`.
- **Managers** (§11.2.1). `VirtualNfsServerManager._resolve_skill` and
  `VirtualMcpServerManager.load_servers` replace `read_dict(skill_uuid)` with `resolve_binding`, after
  migrating legacy records. This makes names work for vNFS at all, and fixes the vMCP restart bug.
- **Field selection.** Add the new fields to `VNFS_FIELD_TAGS` and `VMCP_FIELD_TAGS`.
- **`skill_uuid` compatibility** (§11.1): keep it equal to `served_uuid`, and apply the
  read-modify-write rule on update.
- **`StoreAPI.start_vmcp`** delegates to `VmcpService.start` (§11.2.1).
- **Unit tests:**
  - `tests/services/test_skill_binding_schema.py`: both schemas accept `skill_uuid_or_name`,
    `skill_uuid` and `update_policy`, reject an unknown policy, and survive `from_dict` (which keeps only
    `model_fields`). The stored-state fields (`served_*`, `pending_*`, `follow_status`) are *not*
    schema fields, so `from_dict` drops them; services must never pass a stored record through
    `from_dict`.
  - `tests/modules/test_skill_binding.py`:
    - `merge_skill_reference`: on create, `skill_uuid` is the alias; on update, a `skill_uuid` equal
      to `served_uuid` is ignored; two different remaining values raise
      `SkillReferenceConflictError`; no reference is accepted;
    - a name resolves to the HEAD, including after a second create under the same name;
    - a UUID resolves to itself, and to `None` when it does not exist;
    - an unknown name resolves to `None`;
    - `is_following` uses the same UUID parse as `resolve_to_uuid`;
    - migrating a legacy record.
  - `tests/tools/test_exporter_tree_digest.py`:
    - the digest is deterministic;
    - an in-place change to description, snippet content or a tool module changes it;
    - changes to `tags`, `state` or `extra` do not;
    - it equals the hash of what `export_skill_to_directory` writes.
  - `tests/modules/test_vmcp_surface_digest.py`: the same properties for the allowlisted fields.
  - Extend `tests/services/test_vnfs_service.py` and `test_vmcp_service.py`:
    - a follower has no dependent, and a pinned server has one;
    - the stored state is set on create;
    - an unknown reference is a `KeyError` (404 at the API);
    - an update that sends back `skill_uuid == served_uuid` keeps a follower following, and any
      other `skill_uuid` re-binds it;
    - `skill_uuid` equals `served_uuid` for followers and for pinned servers;
    - the `skill_uuid` list filter finds a follower by the version it serves.
  - Extend `tests/test_store_api_vmcp.py`: `start_vmcp` goes through `VmcpService.start` and works
    for a follower.
  - The simulate plugin's tests (`plugins/skillberry-plugin-simulate/tests/`) pass unchanged.
    `make test` runs bare `pytest` from the repository root, so it collects the plugin test trees
    too.
  - Extend `tests/modules/test_vnfs_server.py` and `tests/modules/test_vmcp_server.py` (the manager
    tests):
    - a vNFS created with a name exports the skill, not an empty tree;
    - a legacy vMCP record with a name in `skill_uuid` loads with its tools.
- **e2e:** new `tests/e2e/test_skill_follow.py`:
  - create a vNFS and a vMCP with `skill_uuid_or_name=<name>`: `served_uuid` equals the HEAD's UUID, and
    `follow_status` is `ok`. Read `SKILL.md` over WebDAV to check the export is not empty;
  - create with `skill_uuid_or_name=<uuid>`: the server is pinned;
  - the deprecated `skill_uuid=<name>` behaves like `skill_uuid_or_name=<name>`;
  - two different values in `skill_uuid_or_name` and `skill_uuid` on create: 400; an unknown
    reference: 404;
  - **old-client round trip:** GET a follower, PUT it back with only the fields today's GUI sends
    (including `skill_uuid`). It still follows;
  - deleting the followed skill's HEAD is no longer blocked (not 409), while deleting a pinned
    server's skill is still 409.
- **Commit:** "Accept a skill name or UUID for vNFS and vMCP servers; a name follows, a UUID pins".
- **Implementation notes** (decisions made while implementing; the design text above is updated
  to match):
  - **Boot-time dependents.** `_bootstrap_dependency_managers` (`object_handler.py`) rebuilds the
    skill dependents from disk at boot, and keyed them on `skill_uuid`. Followers carry
    `skill_uuid` too, so a restart would have re-blocked deleting a followed HEAD. It now migrates
    each record in memory and registers a dependent only for a pinned server (R8), with a unit test.
  - **`update_policy` is optional in the request** (§11.1): unset means `auto` on create and "keep"
    on update.
  - **`uuid` is in the vMCP surface allowlist** (§11.3).
  - **Start of a follower whose name is gone** follows the restart rule (R4): it starts serving
    nothing with `follow_status = skill_not_found`, rather than 404. A 404 is answered when a
    create, or an update that changes the reference, names a skill that does not exist (§11.1).
    An update that keeps the reference follows R4 as well.
  - **No reference** (a server with no skill): `follow_status` is `null`, and nothing is served.
  - **The dict cache hands out live entries** (`read_dict`, `list_all_dicts`). The services and
    managers copy a record before migrating or updating it.
  - `VirtualNfsServer` and `VirtualMcpServer` carry `skill_uuid_or_name`, `served_uuid`,
    `served_digest` and `update_policy`, set by the managers, so stage 2 can find affected servers
    by scanning the runtime servers (§11.4). `VirtualMcpServer.gather_surface` is the one
    gathering path for the vMCP digest, and execution and the digest read a tool's module through
    the same `_HandlerToolSource.read_module`.
  - **Pre-existing bug, fixed here because the old-client round trip depends on it:** today's GUI
    sends no `name` on a vNFS or vMCP update (`services/api.ts`), and the update stored
    `name: null`. The runtime was then registered as `None_<uuid>`, while the next update, delete
    or start looked for `_<uuid>`, so the old server was never stopped and kept its port. An update
    that omits `name` now keeps the stored name, like the skill reference.
  - **e2e port range.** A stopped server can leave its port in TIME_WAIT, and the port checks bind
    without `SO_REUSEADDR`, so `test_skill_follow.py` auto-assigns from 12000 (vNFS) and 12500
    (vMCP), away from the fixed ports other e2e modules use (9000–11101).
  - **Environment:** the tests run on Python 3.11, as CI does. ShenanigaNFS imports `xdrlib`,
    which Python 3.13 removed, so NFS cannot run on 3.13. The installed versions are
    `mcp` 1.30.0 and `wsgidav` 4.4.1, newer than the 1.29.0 and 4.3.3 this design was checked
    against; stages 2 and 5 re-verify the internals they rely on.

#### Stage 2: automatic refresh for vNFS over WebDAV — done ("Refresh followed and in-place-edited skills on vNFS WebDAV servers")

*Implements §11.4, §11.5 (`auto`), §11.6.1, the WebDAV half of §11.6.2, and §11.6.3.*

- **Follow handlers.** Add `modules/skill_follow.py` with `register_follow_handlers` and the per-server
  coalescing. Call it in `server.py` after `initialize_services` and before `PluginLoader`.
- **Reconcile.** Add `VnfsService.reconcile`, plus a manager hook to find affected servers (§11.4
  table).
- **Runtime.** In `vnfs_server.py`: version directories, `apply`, `SwappableFilesystemProvider`,
  `swap` on the backend ABC, and the `.sbs-version.json` marker. For NFS, stage 2's `swap` only
  updates the path the mount factory reads: new mounts see the new version, and existing mounts
  keep the old one until stage 3. A restart is deliberately **not** used, because it would
  invalidate every mount.
- **Metrics.** The reconcile counter.
- **`set_module` event** (§11.4): bump `modified_at` and emit `content_updated:tool`.
- **Periodic sweep** (§11.4): the lifespan task and `SBS_FOLLOW_RECONCILE_INTERVAL`, documented in
  `docs/config-env-vars.md`.
- **Unit tests:**
  - `tests/modules/test_skill_follow.py`:
    - maps each event type to the affected servers, using fake managers;
    - coalesces a burst of events into at most two reconciles;
    - the sweep reconciles every server, and does nothing with interval `0`.
  - `tests/services/` (the tools service tests): `set_module` bumps `modified_at` and emits
    `content_updated:tool`. Add a publish-cache test showing that the npx digest changes after
    `set_module`, which is the regression test for the npx bug.
  - `tests/services/test_vnfs_service.py`: `reconcile` returns `noop` for an unchanged digest,
    `applied` for a new HEAD, `applied` for an in-place edit of a pinned UUID, and `not_found` with
    an empty tree when the name is deleted.
  - `tests/modules/test_vnfs_server.py`:
    - a swap is atomic, so a reader sees either the old tree or the new one in full;
    - files removed upstream disappear;
    - the previous version directory is kept for one swap;
    - the marker's contents.
  - A pin test that `FilesystemProvider._loc_to_file_path` reads `root_folder_path`.
- **e2e** (`test_skill_follow.py`), reading `SKILL.md` over WebDAV with `httpx` as
  `test_vnfs_server_webdav_accessibility` does. Poll with a **10-second** deadline. That is
  deliberately shorter than the default sweep interval (60 s), so these tests prove the *event*
  path; the sweep is covered by unit tests:
  - **new version:** a second `POST /skills/` under the same name; the follower serves the new
    content, and `served_uuid` changes;
  - **in-place edit:** `PUT /skills/{name}` with a new description; the follower's and the pinned
    server's `SKILL.md` both change, and `served_uuid` stays the same;
  - **member edit:** `PUT /tools/{name}` on one of the skill's tools, and separately
    `PUT /tools/{name}/module` (the `set_module` path); in both cases the tool's file in the tree
    changes;
  - **pinned stays pinned:** a new version under the same name leaves the pinned server unchanged;
  - **rollback:** deleting the new HEAD makes the follower serve the previous version;
  - **gone:** deleting the last version gives `follow_status = skill_not_found` and an empty tree.
- **Commit:** "Refresh followed and in-place-edited skills on vNFS WebDAV servers".
- **Implementation notes:**
  - `root_folder_path_real` (wsgidav 4.4): see §11.6.2.
  - `register_follow_handlers(vnfs_service=…)` registers the vNFS venue only; vMCP joins in stage 5.
    Registering again (a second `SBS` in one process, as the tests create) replaces the handlers
    instead of adding a second set bound to stale services.
  - The coordinator talks to a venue through three methods: `reconcile(uuid)`,
    `follow_targets(names, served_uuids)` and `all_server_uuids()`. `VirtualNfsServerManager` gains
    `find_servers`, `get_server_by_uuid`, `build_version` and `apply_version`; `build_version`
    gathers through `_resolve_skill`, the same path a startup build uses.
  - `reconcile` of a server whose runtime is not running is a `noop`: there is nothing to swap, and
    `start` builds from the current target anyway. A missing reference returns `not_found` on every
    pass, but swaps only when the served state actually differs.
  - `set_module` now takes the tool's write lock (it held a read lock while writing).
  - `served_path` is a runtime field like `export_path`. `VnfsService.get` writes both into the
    cached record (pre-existing behaviour), so the admin backup strips `served_path` too, and the
    backup/restore e2e test treats it as runtime-only.

#### Stage 3: live refresh over NFS — done ("Refresh vNFS NFS mounts in place without invalidating the mount")

*Implements the NFS half of §11.6.2.*

- `ShenanigaNFSBackend`: the `WeakSet` of `PathFS` instances, `replace_tree`, `swap` on the backend
  loop, and a factory that reads the current path.
- **Unit tests** (`tests/modules/test_vnfs_server.py`), driving `PathFS` in-process:
  - after `replace_tree`, `lookup` finds the new files;
  - removed fileids resolve to `None`;
  - fileids are never reused;
  - `sanity_check` passes;
  - two instances created through the factory are both updated;
  - a factory call made after a swap reads the new tree.
- **e2e:** create an NFS follower and create a new version. `served_uuid` and `served_digest` change.
  Mounting NFS needs privileges CI does not have, so the
  NFS read path is covered by the in-process unit tests. Say so in the test's docstring.
- **Commit:** "Refresh vNFS NFS mounts in place without invalidating the mount".
- **Implementation notes:**
  - `PathFS` moved to module level (`path_fs_class()`, lazily importing ShenanigaNFS) so the unit
    tests can drive it in-process; the mount factory is `ShenanigaNFSBackend.make_filesystem`.
  - `FileSystemManager.filesystems` holds a strong reference to every mounted `PathFS`, so the
    backend's `WeakSet` tracks exactly the live mounts.
  - `swap` waits for the refresh on the NFS loop with a timeout (`SWAP_TIMEOUT_SECONDS`, 30 s). It
    must never be called from the NFS loop itself; reconciles run in worker threads.
  - An extra unit test starts the real backend and swaps while its loop is serving, because the
    e2e test has no mount and so never exercises that path.

#### Stage 4: `notify` policy and apply-update (vNFS) — done ("Add the notify update policy and apply-update for vNFS servers")

*Implements the `notify` branch of §11.5, the restart rules, and the vNFS half of §11.8.*

- `VnfsService.reconcile`: pending state. Add `apply_update`.
- `load_servers`: the `notify` restart rule, plus the in-place-edit limitation, with its warning.
- **API.** `POST /vnfs_servers/{uuid_or_name}/apply-update` in `vnfs_api.py`.
- **Docs.** `docs/cli.md`.
- **Unit tests:**
  - a change under `notify` sets pending without swapping;
  - `apply_update` swaps and clears pending;
  - apply with nothing pending returns `applied: false`;
  - R4 overrides `notify`: if the served version is deleted, the server moves on immediately;
  - restart under `notify` serves `served_uuid`, not the target;
  - a `PUT` that only changes the description under `notify` keeps the pending change pending,
    and a `PUT` that changes the skill reference applies the new reference (§11.5);
  - a fastapi test for the route: 404, the RBAC marker present, and the audit passes in standalone
    mode, using the existing access-control test helpers.
- **e2e:** create a `notify` follower and create a new version. The old `SKILL.md` is still served
  and `pending_uuid` is set. `apply-update` serves the new one and clears pending.
- **Commit:** "Add the notify update policy and apply-update for vNFS servers".
- **Implementation notes:**
  - The restart rule is shared by `load_servers`, `start` and an `update` that keeps the reference:
    `restart_served_uuid` picks what to build (under `notify`, the served version if it still
    exists; a reference that resolves to nothing builds nothing), and `record_restart_state`
    records it and, when the target differs, the pending change. The target's digest is built
    only when the target differs, so `auto` still costs one build. Both live in
    `modules/skill_binding.py`, for vMCP to reuse in stage 5.
  - The second identical pending change is a `noop`, not another `pending`.
  - `apply-update` on a server whose runtime is not running returns `applied: false`; `start`
    follows the restart rule.
  - The route test (`tests/fast_api/test_apply_update_api.py`) also checks a real `SBS()` in
    standalone mode behind the PEP: 401 anonymous, 403 for a reader, 404 for an admin.

#### Stage 5: vMCP follow, swap and notify — done ("Follow skills on vMCP servers with in-place tool and prompt swaps")

*Implements §11.5 and §11.7.1 for vMCP, and the vMCP half of §11.8.*

- `VirtualMcpServer.replace_surface` and the two FastMCP helpers, with the restart-on-same-port
  fallback.
- `VmcpService.reconcile` and `apply_update`; vMCP joins `skill_follow`.
- **API.** `POST /vmcp_servers/{uuid_or_name}/apply-update`.
- **Docs.** `docs/cli.md`.
- **Unit tests:**
  - helper pin tests against `mcp` 1.29.0;
  - `replace_surface` adds and removes tools and prompts;
  - a call already running completes on the old manifest;
  - an unchanged surface gives `noop`;
  - the `notify` and apply paths, as in stage 4.
- **e2e:** connect an MCP SSE client, following the existing pattern in
  `tests/e2e/test_vmcp_sse_event_loop_bug.py`, to a vMCP that follows a skill, and list the tools.
  Then:
  - create a new version with an extra tool; a new list call shows it, the port is unchanged, and
    the same client session is still usable;
  - edit a tool's description in place; the listed description changes;
  - repeat under `notify` with `apply-update`.
- **Commit:** "Follow skills on vMCP servers with in-place tool and prompt swaps".
- **Implementation notes:**
  - Verified against the installed `mcp` 1.30.0 (the design was checked against 1.29.0): the
    internals are unchanged. `ToolManager.add_tool` keeps an existing tool of the same name
    instead of replacing it, so `fastmcp_replace_tools` removes every tool first; both helpers
    run on the server's loop, so no list call sees a half-swapped surface. The manifests are
    rebound in the same callback, so `invoke_tool` never sees a tool listed but not invokable.
  - `_register_tools` / `_register_prompts` take optional lists and build through
    `_build_tool_handlers` / `_build_prompts`, which `replace_surface` shares. Prompts are built
    with `Prompt.from_function`, which is what FastMCP's `@prompt` decorator does.
  - The fallback, `VirtualMcpServerManager.apply_surface`, restarts on the same port when the
    helpers raise `FastMCPInternalsError`, and replaces the runtime object.
  - The vMCP target digest is gathered with `compute_surface_digest(tools, snippets)` on the
    running server, the same gathering path as at startup.

#### Stage 6: MCP list-changed notifications — done ("Notify connected MCP clients when a followed skill changes")

*Implements §11.7.4.*

- Session tracking, list-changed notifications after a swap, and a `notifications/message` for a
  pending change.
- **Unit tests:**
  - sessions are tracked and released when their weak references die;
  - a disconnected session is skipped;
  - notifications are scheduled on the server's loop.
- **e2e:** an MCP client with a `message_handler` receives `notifications/tools/list_changed` within
  a deadline after a new version is created, and a `notifications/message` under `notify`.
- **Commit:** "Notify connected MCP clients when a followed skill changes".
- **Implementation notes:**
  - Sessions are tracked by wrapping FastMCP's handlers for `ListToolsRequest`,
    `ListPromptsRequest`, `CallToolRequest` and `GetPromptRequest` in the low-level server's
    `request_handlers`, which run with the request context set. A session that has only
    initialized is not tracked; it sees a change on its first list call.
  - **Added beyond the design:** vMCP servers advertise `listChanged: true` for tools and prompts
    (FastMCP's SSE handshake otherwise declares `false`), by wrapping
    `create_initialization_options` in a third isolated helper. A server that sends list-changed
    notifications should declare it, or clients that honour capabilities ignore them.
  - Notifications are scheduled with `asyncio.run_coroutine_threadsafe` on the server's loop and
    not awaited; a session that raises is skipped and dropped from the set. If the helpers find
    FastMCP's internals missing, notifications are disabled with a warning, and swaps still work.

#### Stage 7: GUI — done ("GUI: create following or pinned vNFS and vMCP servers, and apply updates")

*Implements §11.9.*

- New components `SkillBindingPicker.tsx` and `ServedVersionPanel.tsx`, and a `fields` option on
  `skillsApi.list` (§11.9).
- Wire them into `VNFSServersPage`, `VMCPServersPage`, `VNFSServerDetailPage` and
  `VMCPServerDetailPage`.
- Add the list-page labels, and the type and API-client additions.
- **Unit tests (vitest):**
  - `SkillBindingPicker.test.tsx`:
    - follow mode lists each name once and sends the name as `skill_uuid_or_name`;
    - pin mode lists versions newest first, marks the latest, and sends the UUID as
      `skill_uuid_or_name`;
    - the latest version is found by the `parent` rule, with `created_at` as the fallback, from a
      listing requested with `fields=uuid,name,description,parent,created_at`;
    - the edit form of an existing follower opens in follow mode with its name selected;
    - switching mode clears the chosen skill;
    - the policy is passed through.
  - `ServedVersionPanel.test.tsx`: renders follow, pinned, `skill_not_found` and pending; Apply calls
    `applyUpdate` and refreshes; Apply is disabled without update rights.
  - Extend the existing `VMCPServerDetailPage*.test.tsx` suites so they still pass with the new
    panel, and add cases for a follower.
- **e2e:**
  - a Playwright spec, `ui/e2e/skill-follow.spec.ts`: create a vNFS in follow mode from the dialog,
    see "Follows **name**", create a new version through the API, and see the served version update.
    Under `notify`, see "Update available", click Apply, and see the change.
  - The Python e2e suite already covers the API the GUI calls.
- **Gates:** `make ui-typecheck`, `make ui-test`, `npm run test:e2e`, then `make test` and
  `make lint`.
- **Commit:** "GUI: create following or pinned vNFS and vMCP servers, and apply updates".
- **Implementation notes:**
  - **Update after merging `main` (#331):** #331 made every gate green, adopted this stage's vitest
    and Playwright config changes as they were, and put the UI type check, vitest and the
    Playwright GUI suite (including `skill-follow.spec.ts`) under `make test`. After the merge,
    `make test` passes with no failures; the note below describes the state before it.
  - **The UI gates were red before this stage**, on `main` too: `make ui-typecheck` reported 152
    errors and `make ui-test` 53 failing tests. The stage's bar was therefore *no new type error
    and no new failing test*, with every new and extended test green; both hold (152 errors, all
    pre-existing; 11 failing tests, all pre-existing and unrelated). Fixed along the way because
    this stage extends those suites: the four `VMCPServerDetailPage*` suites mocked `useParams`
    as `{ name }` while the page reads `{ uuid }`, so the page never loaded (and the name appears
    three times once it does); vitest collected the Playwright specs; the Playwright config
    pointed at port 5173. Still failing, unrelated: the Skill page cascade-delete suites, one
    importer test, one `openApiGenerator` test, and two edge-case tests that assert
    `URL.revokeObjectURL` ran while mocking the function that calls it.
  - **`update_editable`** (added to the vNFS and vMCP GET responses, computed per caller like
    `npx_publish_editable`) disables Apply update for a user without `update`. It is added to a
    copy of the record, so it never reaches the dict cache or a backup.
  - New test files assert with plain DOM properties rather than jest-dom matchers, like the
    type-clean suites: the project's TypeScript setup does not know the jest-dom matcher types.
  - `skillsApi.list` takes `{ fields }`; call sites that passed it straight to `queryFn` now wrap
    it, since React Query would pass its context object as the options.
  - The skill pickers fetch their own listing (`['skills', 'binding-picker']`); the pages'
    unfiltered `skillsApi.list` queries that only fed the old picker are gone.
  - Running Playwright here needed Chromium's system libraries, installed without root from
    conda-forge and passed through `LD_LIBRARY_PATH` / `FONTCONFIG_FILE`; CI images normally
    have them.

#### Stage 8: documentation, SDK and changelog — done ("Document skill follow mode; regenerate the SDK")

- Regenerate the SDK (`make generate-sdk`) so its models include `skill_uuid_or_name`, `update_policy` and the
  apply-update methods.
- Update the vNFS/vMCP sections of `README.md` and `docs/cli.md`.
- Add a CHANGELOG entry covering:
  - the new fields, the endpoints and the GUI;
  - the vMCP restart fix and the `set_module` / npx freshness fix;
  - the note that `skill_uuid` is a deprecated request alias of `skill_uuid_or_name`, still
    reported as the version served, and that a name in vMCP's `skill_uuid` now follows that name.
- Mark §10 of this document as implemented.
- **Tests:** the existing SDK-based e2e integration tests (`tests/e2e/integration/`) pass against the
  regenerated SDK. Add one SDK-level e2e test that creates a following vNFS through the generated
  client.
- **Commit:** "Document skill follow mode; regenerate the SDK".
- **Implementation notes:**
  - `make generate-sdk` rewrites every SDK file, because each embeds the API version (the git
    hash). Apart from that header, the diff is this feature plus two endpoints the committed SDK
    had missed (`CliApi`, `update_tool_module`). Its post-processing also rewrote the SDK's
    `setup.py` and `pyproject.toml` with the same `[cli]` extra but without their explanatory
    comments; those two files were restored, with only the version header updated.
  - The SDK tests in `tests/e2e/integration/` skip unless a store is already up (their conftest
    checks before `run_sbs` starts one); `make test` runs them after other e2e modules have
    started it. The new `test_vnfs_follow_integration.py` asks for `run_sbs` itself.

### 12.3 Sequence and dependencies

```text
0 ── 1 ── 2 ── 3
          │
          ├── 4
          └── 5 ── 6
1..6 ──────────── 7 ── 8
```

- Stages 3, 4 and 5 depend only on stage 2's follow machinery and can be done in any order.
- Stage 7 needs the API from stages 1, 4 and 5.
- Each stage leaves the store working, with all tests passing:
  - after stage 1, followers are correctly bound but refresh only on restart or `PUT`;
  - after stage 2, WebDAV followers are transparent.

### 12.4 Risks

| Risk | Mitigation |
|---|---|
| FastMCP internals change (`_tool_manager`, `_prompt_manager`) | Isolated helpers, pin tests, and the restart-on-same-port fallback (§11.7.1) |
| wsgidav changes how it resolves `root_folder_path` | Pin test (stage 2) |
| An event storm during a bulk import | Per-server coalescing plus the digest no-op; the reconcile counter makes it visible |
| Spurious refreshes after boot from mismatched inputs | One gathering path per venue (§11.3); a unit test asserts that the boot digest equals the event-path digest |
| NFS clients holding handles to removed files | A stale-handle error, never the wrong file (§11.6.2); documented |
| A notify-mode restart after an in-place edit | Documented limitation (§11.11 L2); it ends with A2 |
| Missed events (synchronous callers, restore) | The periodic sweep (§11.4) |
| Old clients turning a follower into a pinned server on read-modify-write | The served-UUID rule on update (§11.1), covered by an e2e round-trip test |
| A sweep costing too much on stores with many servers | The interval is configurable, and `0` disables the sweep; the reconcile counter shows the cost |
