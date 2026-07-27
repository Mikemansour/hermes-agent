# Managed Local Agent Runtime Implementation Plan

> **For Hermes:** Use subagent-driven-development skill to implement this plan task-by-task.

**Goal:** Give Hermes a durable, provider-neutral control plane that can observe and safely operate trusted local external agents through `/agents`, `/agent`, RPC, and the dashboard while keeping provider-specific Codex/tmux behavior outside core.

**Architecture:** Add a profile-scoped managed-runtime service under `agent/managed_runtime/` with typed provider contracts, SQLite persistence, leases, idempotency, append-only events, and a shared `AgentView`. Existing native agent sources and managed runtimes feed one additive read model; all mutations pass through one capability-checked, authorized control dispatcher. Hermes core ships only the generic contract and a deterministic fake provider; the live Codex adapter is a standalone external plugin.

**Tech Stack:** Python 3.11+, stdlib SQLite, FastAPI, Hermes plugin context, pytest/pytest-asyncio, React 19, TypeScript 6, Vitest, existing gateway/TUI/Desktop RPC infrastructure.

**Canonical design:** `docs/plans/2026-07-27-managed-local-agent-runtime-design.md`

**Tracked issue:** [#72676](https://github.com/NousResearch/hermes-agent/issues/72676)

**Source baseline:** `origin/main` at `d71033a4077a6dfdcdb42c9e9eeab4c41e4a7012`

**Historical source to credit:** `d71537c138537438cc272fbf20229d0538c2efc7` / PR #18493 by `dodo-reach`; salvage store/lease/test ideas only, not the model-facing `agent_control` toolset.

---

## Global constraints

- Do not add a model-facing tool or alter stable prompt bytes.
- Managed runtimes are disabled by default in `config.yaml`.
- The core must contain no Codex/tmux-specific parser, command, or special case.
- The external plugin may control only operator-allowlisted local sessions.
- Read-only `/agents` remains non-interrupting during active Hermes turns.
- Gateway mutations require an explicit configured admin. `SlashAccessPolicy.is_admin()` returning true while gating is disabled is not sufficient.
- Group mutations require a second explicit config opt-in.
- All mutations require an idempotency key, a short lease, an append-only audit event, and a bounded provider deadline.
- Ambiguous mutation timeout becomes `outcome_unknown`; never auto-retry it.
- Raw terminal text, unrestricted paths, environment variables, and provider exceptions never enter status/event DTOs.
- Preserve existing `agents.list.processes` and existing native `/agents` rendering during additive rollout.
- Use behavioral tests and real temp `HERMES_HOME` integration tests, not string-presence or enumeration-count snapshots.
- Before editing a named function, rerun `gbrain code-blast <symbol>` and `gbrain code-callers <symbol>` if the PGLite lock is available. If unavailable, record the failed precheck and use source references/tests without claiming graph coverage.

---

### Task 1: Reproduce the current observability gap and lock compatibility contracts

**Objective:** Add RED tests proving external managed runtimes are absent from current surfaces and protecting current native `/agents` contracts before refactoring.

**Files:**
- Create: `tests/agent/test_agent_view_contract.py`
- Create: `tests/cli/test_cli_agents_command.py`
- Create: `tests/tui_gateway/test_agents_rpc.py`
- Modify: `tests/gateway/test_agents_command_delegations.py`

**Step 1: Write failing aggregate contract tests**

Define an expected additive DTO independent of implementation:

```python
def test_agent_view_exposes_source_kind_status_health_and_capabilities():
    view = build_test_agent_view()
    assert view.to_dict().keys() >= {
        "id", "source", "kind", "status", "health", "capabilities"
    }
```

Add a fake external-runtime fixture and assert current collectors do not provide an extension point yet.

**Step 2: Lock legacy compatibility**

Test that:

- CLI `/agents` still renders running processes and background delegations.
- gateway `/agents` remains query-only during a running turn.
- `agents.list` still returns top-level `processes` with `session_id`, `command`, `status`, and `uptime`.

**Step 3: Run RED tests**

Run:

```bash
uv run pytest -q \
  tests/agent/test_agent_view_contract.py \
  tests/cli/test_cli_agents_command.py \
  tests/gateway/test_agents_command_delegations.py \
  tests/tui_gateway/test_agents_rpc.py
```

Expected: new managed-runtime/AgentView tests fail because no shared DTO/collector exists; legacy tests pass.

**Step 4: Commit RED baseline**

```bash
git add tests/agent/test_agent_view_contract.py \
  tests/cli/test_cli_agents_command.py \
  tests/gateway/test_agents_command_delegations.py \
  tests/tui_gateway/test_agents_rpc.py
git commit -m "test: define managed agent visibility contract"
```

---

### Task 2: Add managed-runtime types, provider ABC, registry, and fake provider

**Objective:** Establish the provider-neutral contract and deterministic test provider without adding any model tool.

**Files:**
- Create: `agent/managed_runtime/__init__.py`
- Create: `agent/managed_runtime/types.py`
- Create: `agent/managed_runtime/provider.py`
- Create: `agent/managed_runtime/registry.py`
- Create: `agent/managed_runtime/fake_provider.py`
- Create: `tests/agent/test_managed_runtime_provider.py`
- Create: `tests/agent/test_managed_runtime_registry.py`

**Step 1: Write provider and registry tests**

Cover:

- typed capability snapshots;
- distinct `cancel` versus `stop` outcomes;
- fake provider start/attach/inspect/prompt/pause/resume/cancel/stop/events;
- duplicate provider name rejection;
- unsupported capability fails before provider invocation;
- sanitized provider handle serialization.

**Step 2: Run RED tests**

```bash
uv run pytest -q \
  tests/agent/test_managed_runtime_provider.py \
  tests/agent/test_managed_runtime_registry.py
```

Expected: import failures for the new package.

**Step 3: Implement immutable types and state transition table**

In `types.py`, add `StrEnum`/dataclass models for:

- `RuntimeStatus`
- `RuntimeHealth`
- `RuntimeCapability`
- `ControlOutcomeStatus`
- `RuntimeCapabilities`
- `StartSpec`, `AttachSpec`, `PromptRequest`, `ControlRequest`, `StopRequest`
- `ProviderHandle`, `RuntimeSnapshot`, `ControlOutcome`, `ProviderEvent`, `ProviderEventPage`
- `AgentView`

Add one explicit transition validator so state invariants live in one place.

**Step 4: Implement ABC and registry**

In `provider.py`, define `ManagedRuntimeAdapter` as an ABC or runtime-checkable protocol with the canonical methods from the design.

In `registry.py`, implement:

```python
register_provider(adapter)
unregister_provider(name)
get_provider(name)
list_providers()
clear_providers_for_tests()
```

Use a lock and reject duplicate names.

**Step 5: Implement fake provider**

The fake provider must support deterministic state changes, event cursors, injected delays/errors, and call counters so later service tests can prove no duplicate mutation.

**Step 6: Run GREEN tests**

```bash
uv run pytest -q \
  tests/agent/test_managed_runtime_provider.py \
  tests/agent/test_managed_runtime_registry.py
uv run ruff check agent/managed_runtime tests/agent/test_managed_runtime_provider.py tests/agent/test_managed_runtime_registry.py
```

Expected: all targeted tests pass; Ruff passes.

**Step 7: Commit**

```bash
git add agent/managed_runtime tests/agent/test_managed_runtime_provider.py tests/agent/test_managed_runtime_registry.py
git commit -m "feat: define managed runtime provider contract"
```

Include when code or tests materially reuse #18493:

```text
Co-authored-by: dodo-reach <254021826+dodo-reach@users.noreply.github.com>
Salvaged-from: d71537c138537438cc272fbf20229d0538c2efc7 (#18493)
```

---

### Task 3: Build the profile-scoped SQLite store

**Objective:** Persist agents, runtime handles, runs, events, leases, and idempotency outcomes safely across restarts.

**Files:**
- Create: `agent/managed_runtime/store.py`
- Create: `tests/agent/test_managed_runtime_store.py`
- Reference: `cron/executions.py`
- Reference: `hermes_cli/sqlite_safe_read.py`
- Reference: `hermes_state.py::apply_wal_with_fallback`

**Step 1: Write RED store tests**

Cover:

- schema creation in temp `HERMES_HOME`;
- WAL/busy timeout initialization;
- agent/runtime/run CRUD;
- monotonic append-only event ordering;
- duplicate idempotency key returns the recorded outcome;
- compare-and-swap lease blocks a second owner;
- owner-only renewal/release;
- lease expiry;
- connection closure on success and exception;
- profile-home isolation;
- no raw-byte inspection while a tracked connection is open.

**Step 2: Run RED tests**

```bash
uv run pytest -q tests/agent/test_managed_runtime_store.py
```

Expected: store imports or methods fail.

**Step 3: Implement schema and migrations**

Use a dedicated profile DB such as:

```text
<HERMES_HOME>/runtime/managed_runtimes.db
```

Tables:

- `managed_agents`
- `runtime_handles`
- `managed_runs`
- `runtime_events`
- `idempotency_records`
- `schema_meta`

Use `connect_tracked`, `PRAGMA busy_timeout=5000`, `apply_wal_with_fallback`, `PRAGMA synchronous=FULL`, foreign keys, short transactions, and explicit migration versions.

**Step 4: Implement CAS lease and idempotency methods**

Keep provider calls outside DB transactions. Lease acquisition must be one conditional SQL update inside `BEGIN IMMEDIATE`, not Python read-modify-write.

**Step 5: Run GREEN tests**

```bash
uv run pytest -q tests/agent/test_managed_runtime_store.py
uv run ruff check agent/managed_runtime/store.py tests/agent/test_managed_runtime_store.py
```

**Step 6: Commit**

```bash
git add agent/managed_runtime/store.py tests/agent/test_managed_runtime_store.py
git commit -m "feat: persist managed runtime lifecycle"
```

Preserve #18493 credit if store/lease code is ported.

---

### Task 4: Implement redaction and the read-only service path

**Objective:** Inspect configured runtimes with bounded retries, stale detection, and one redaction funnel before persistence/rendering.

**Files:**
- Create: `agent/managed_runtime/redaction.py`
- Create: `agent/managed_runtime/service.py`
- Create: `tests/agent/test_managed_runtime_service_read.py`

**Step 1: Write RED tests**

Cover:

- list/get returns sanitized provider data;
- raw provider handle, env vars, terminal output, and unrestricted paths never appear;
- inspect timeout retries only the configured bounded count;
- exhausted read timeout marks health unavailable/stale without mutating nominal provider status to failed;
- expired heartbeat becomes `stale`;
- provider exception is sanitized in stored event and response;
- service can recover state after constructing a new instance on the same temp home.

**Step 2: Run RED tests**

```bash
uv run pytest -q tests/agent/test_managed_runtime_service_read.py
```

**Step 3: Implement redaction funnel**

Add one function used before both DB persistence and DTO rendering:

```python
redact_managed_runtime_payload(payload: Mapping[str, object]) -> dict[str, object]
```

Bound text sizes and replace path/env/secret-shaped values.

**Step 4: Implement service read methods**

Add:

```python
list_agents()
get_agent(agent_id)
inspect(agent_id)
list_events(agent_id, cursor=None, limit=...)
```

Use bounded timeout/retry/backoff for inspect only.

**Step 5: Run GREEN tests**

```bash
uv run pytest -q tests/agent/test_managed_runtime_service_read.py
uv run ruff check agent/managed_runtime
```

**Step 6: Commit**

```bash
git add agent/managed_runtime/redaction.py agent/managed_runtime/service.py tests/agent/test_managed_runtime_service_read.py
git commit -m "feat: inspect managed runtimes safely"
```

---

### Task 5: Implement lease-protected control semantics

**Objective:** Safely support prompt, pause, resume, cancel-current-run, and stop-runtime with idempotency, rate limits, audit, and unknown outcomes.

**Files:**
- Modify: `agent/managed_runtime/service.py`
- Create: `tests/agent/test_managed_runtime_service_control.py`

**Step 1: Write RED mutation tests**

Cover:

- required idempotency key;
- duplicate key invokes adapter exactly once and returns recorded outcome;
- lease collision returns busy without adapter call;
- unsupported capability returns deterministic error;
- overlong prompt rejected before adapter call;
- per-actor/runtime/action rate limit;
- successful action appends requested and result events;
- provider mutation timeout records `outcome_unknown` and does not retry;
- `cancel` updates the run, not runtime termination;
- `stop` updates runtime status only after confirmed provider outcome;
- provider-declined stop never falls back to generic `kill -9`.

**Step 2: Run RED tests**

```bash
uv run pytest -q tests/agent/test_managed_runtime_service_control.py
```

**Step 3: Implement one central control dispatcher**

```python
control(
    agent_id,
    action,
    payload,
    actor,
    source_surface,
    idempotency_key,
) -> ControlOutcome
```

The dispatcher validates config/capability/input, checks idempotency, acquires lease, writes request event, calls provider outside the transaction, records outcome, releases/renews lease, and returns sanitized DTO.

**Step 4: Run GREEN tests and store regression**

```bash
uv run pytest -q \
  tests/agent/test_managed_runtime_store.py \
  tests/agent/test_managed_runtime_service_read.py \
  tests/agent/test_managed_runtime_service_control.py
```

**Step 5: Commit**

```bash
git add agent/managed_runtime/service.py tests/agent/test_managed_runtime_service_control.py
git commit -m "feat: control managed runtimes safely"
```

---

### Task 6: Register managed-runtime providers through PluginContext

**Objective:** Allow external plugins to register adapters through a generic, validated core extension point.

**Files:**
- Modify: `hermes_cli/plugins.py`
- Create: `tests/hermes_cli/test_managed_runtime_plugin_registration.py`

**Prerequisite blast radius:**

```bash
gbrain code-blast PluginContext --depth 4
gbrain code-callers PluginContext --limit 100
```

If PGLite is locked, record the failure and inspect `PluginContext` references with source search instead.

**Step 1: Write RED plugin tests**

Test:

- valid adapter registration;
- duplicate provider rejected without replacing the first;
- invalid object rejected;
- plugin unload/test reset removes registration;
- plugin load failure does not crash Hermes startup;
- no provider config or handle leaks into plugin diagnostics.

**Step 2: Run RED tests**

```bash
uv run pytest -q tests/hermes_cli/test_managed_runtime_plugin_registration.py
```

**Step 3: Add registration method**

Add `PluginContext.register_managed_runtime_provider(adapter)` alongside existing provider registration methods, using the managed-runtime registry. Follow the existing public `subagent_lifecycle` DTO/ABC boundary and provider registration error handling.

**Step 4: Run GREEN and plugin regressions**

```bash
uv run pytest -q \
  tests/hermes_cli/test_managed_runtime_plugin_registration.py \
  tests/hermes_cli/test_plugins.py \
  tests/plugins/web/test_web_search_provider_plugins.py \
  tests/plugins/browser/test_browser_provider_plugins.py
```

**Step 5: Commit**

```bash
git add hermes_cli/plugins.py tests/hermes_cli/test_managed_runtime_plugin_registration.py
git commit -m "feat: expose managed runtime provider hook"
```

---

### Task 7: Add disabled-by-default config and setup documentation

**Objective:** Add one config source of truth, mirrored where current CLI defaults require it, with no new non-secret environment variables.

**Files:**
- Modify: `hermes_cli/config.py`
- Modify: `cli.py`
- Modify: `cli-config.yaml.example`
- Create: `tests/hermes_cli/test_managed_runtime_config.py`

**Prerequisite blast radius:**

```bash
gbrain code-blast load_config --depth 4
gbrain code-callers load_config --limit 100
```

**Step 1: Write RED config tests**

Cover:

- `managed_runtime.enabled` defaults false;
- CLI and library defaults match structurally;
- YAML round-trip preserves provider/agent allowlists;
- managed-scope overlay may pin the feature disabled;
- no `HERMES_MANAGED_*` behavior variable is introduced;
- invalid limits fail closed or normalize deterministically.

**Step 2: Run RED tests**

```bash
uv run pytest -q tests/hermes_cli/test_managed_runtime_config.py
```

**Step 3: Implement config block**

Add:

```yaml
managed_runtime:
  enabled: false
  providers: {}
  agents: {}
  gateway:
    allow_group_mutations: false
  control:
    prompt_max_chars: 8000
    inspect_timeout_seconds: 3.0
    mutation_timeout_seconds: 10.0
    read_retry_attempts: 2
    rate_limit_window_seconds: 60
    rate_limit_max_mutations: 10
```

Mirror in `cli.py` only because current main has duplicate defaults; add a drift test so the duplication cannot silently diverge.

**Step 4: Run GREEN and config regressions**

```bash
uv run pytest -q tests/hermes_cli/test_managed_runtime_config.py tests/hermes_cli/test_config.py
```

**Step 5: Commit**

```bash
git add hermes_cli/config.py cli.py cli-config.yaml.example tests/hermes_cli/test_managed_runtime_config.py
git commit -m "feat: configure managed runtimes explicitly"
```

---

### Task 8: Build one additive AgentView aggregator for native and managed work

**Objective:** Eliminate divergent agent listings by normalizing existing sources and managed runtimes into one shared read model without changing controls.

**Files:**
- Create: `agent/managed_runtime/views.py`
- Modify: `tests/agent/test_agent_view_contract.py`
- Create: `tests/agent/test_agent_view_native_sources.py`

**Step 1: Write RED native-source tests**

Cover stable IDs and mappings for:

- `process_registry` process;
- gateway running turn supplied by the gateway caller;
- background async delegation;
- live subagent;
- managed runtime;
- source-specific capabilities;
- duplicate-looking records remain distinct by source/id;
- legacy `processes` projection remains unchanged.

**Step 2: Run RED tests**

```bash
uv run pytest -q \
  tests/agent/test_agent_view_contract.py \
  tests/agent/test_agent_view_native_sources.py
```

**Step 3: Implement pure collectors and renderers**

Add collectors that accept existing registry data as inputs rather than importing gateway singleton state. Add plain-text and JSON renderers with deterministic ordering and bounded fields.

**Step 4: Run GREEN tests**

```bash
uv run pytest -q tests/agent/test_agent_view_contract.py tests/agent/test_agent_view_native_sources.py
```

**Step 5: Commit**

```bash
git add agent/managed_runtime/views.py tests/agent/test_agent_view_contract.py tests/agent/test_agent_view_native_sources.py
git commit -m "refactor: unify agent activity views"
```

---

### Task 9: Extend CLI `/agents` and add CLI `/agent`

**Objective:** Make managed runtimes visible and controllable in the interactive CLI through the shared services.

**Files:**
- Modify: `hermes_cli/commands.py`
- Modify: `cli.py`
- Modify: `hermes_cli/cli_commands_mixin.py`
- Modify: `tests/cli/test_cli_agents_command.py`
- Create: `tests/cli/test_cli_agent_command.py`

**Prerequisite blast radius:**

```bash
gbrain code-blast _handle_agents_command --depth 5
gbrain code-callers _handle_agents_command --limit 100
gbrain code-refs _handle_agents_command --limit 100
```

**Step 1: Write RED CLI tests**

Cover:

- `/agents` preserves native sections and adds managed section;
- `/agent <id>` detail;
- `/agent events <id>` bounded list;
- prompt/pause/resume/cancel/stop route through service;
- required confirmation for cancel/stop in interactive CLI;
- unsupported capability and stale runtime errors;
- `/stop` broad native behavior remains unchanged.

**Step 2: Run RED tests**

```bash
uv run pytest -q tests/cli/test_cli_agents_command.py tests/cli/test_cli_agent_command.py
```

**Step 3: Implement command registry and handlers**

Register `/agent`; keep `/agents`/`/tasks` aliases. Parse subcommands structurally and never build shell text.

**Step 4: Run GREEN and slash parity tests**

```bash
uv run pytest -q tests/cli/test_cli_agents_command.py tests/cli/test_cli_agent_command.py tests/gateway/test_command_bypass_active_session.py
```

**Step 5: Commit**

```bash
git add hermes_cli/commands.py cli.py hermes_cli/cli_commands_mixin.py tests/cli
git commit -m "feat: operate managed agents from CLI"
```

---

### Task 10: Extend gateway `/agents` and add strictly authorized `/agent`

**Objective:** Expose read-only visibility to messaging while allowing only explicit admins to mutate managed runtimes.

**Files:**
- Modify: `gateway/run.py`
- Modify: `gateway/slash_commands.py`
- Modify: `gateway/slash_access.py` only if a generic explicit-admin helper belongs there
- Modify: `tests/gateway/test_agents_command_delegations.py`
- Create: `tests/gateway/test_managed_agent_commands.py`
- Modify: `tests/gateway/test_slash_access.py`
- Modify: `tests/gateway/test_slash_access_dispatch.py`
- Modify: `locales/en.yaml`

**Prerequisite blast radius:**

```bash
gbrain code-blast _handle_agents_command --depth 5
gbrain code-callers _handle_agents_command --limit 100
gbrain code-blast policy_for_source --depth 5
gbrain code-callers policy_for_source --limit 100
```

**Step 1: Write RED authorization tests**

Prove:

- read-only `/agents`, `/agent <id>`, `/agent events <id>` remain non-interrupting;
- non-admin mutation denied;
- mutation denied when slash gating is disabled and no explicit admin list exists;
- DM admin may mutate;
- group admin still denied by default;
- group admin + `allow_group_mutations: true` may mutate;
- prompt length/idempotency/confirm rules apply;
- cancel and stop require `confirm`.

**Step 2: Run RED tests**

```bash
uv run pytest -q \
  tests/gateway/test_managed_agent_commands.py \
  tests/gateway/test_slash_access.py \
  tests/gateway/test_slash_access_dispatch.py
```

**Step 3: Implement explicit-admin helper and dispatch**

Do not use backward-compatible `is_admin()` semantics without checking `policy.enabled`. Route mutations through the central service and inject actor/source identity.

**Step 4: Run GREEN and gateway regressions**

```bash
uv run pytest -q \
  tests/gateway/test_managed_agent_commands.py \
  tests/gateway/test_agents_command_delegations.py \
  tests/gateway/test_command_bypass_active_session.py \
  tests/gateway/test_slash_access.py \
  tests/gateway/test_slash_access_dispatch.py
```

**Step 5: Commit**

```bash
git add gateway/run.py gateway/slash_commands.py gateway/slash_access.py \
  tests/gateway locales/en.yaml
git commit -m "feat: manage external agents through gateway"
```

---

### Task 11: Extend TUI/Desktop RPC additively

**Objective:** Add versioned list/detail/events/control RPC methods while preserving legacy `agents.list.processes`.

**Files:**
- Modify: `tui_gateway/server.py`
- Modify: `tests/tui_gateway/test_agents_rpc.py`
- Modify: `tests/test_tui_gateway_server.py`
- Modify: `apps/desktop/src/app/session/hooks/use-prompt-actions/utils.ts`
- Modify: `apps/desktop/src/app/session/hooks/use-prompt-actions/utils.test.ts`

**Prerequisite blast radius:**

```bash
gbrain code-blast agents.list --depth 4
gbrain code-refs 'agents.list' --limit 100
```

**Step 1: Write RED RPC tests**

Cover:

- top-level `processes` unchanged;
- additive `agents` list;
- `agents.get` and `agents.events`;
- `agents.control` action enum/idempotency/confirmation;
- unsupported capability;
- RPC actor/source audit;
- no raw provider handle.

**Step 2: Run RED Python tests**

```bash
uv run pytest -q tests/tui_gateway/test_agents_rpc.py tests/test_tui_gateway_server.py -k 'agents or delegation'
```

**Step 3: Implement RPC methods**

Add `agents.get`, `agents.events`, `agents.control`; extend `agents.list` additively. Keep `process.list` and `process.kill` unchanged.

**Step 4: Update Desktop renderer**

Teach `renderRpcResult()` to render additive managed agent rows without breaking legacy process output. Do not switch Desktop `/agents` from `exec()` until parity is demonstrated.

**Step 5: Run GREEN tests**

```bash
uv run pytest -q tests/tui_gateway/test_agents_rpc.py tests/test_tui_gateway_server.py -k 'agents or delegation'
cd apps/desktop && npm test -- --run src/app/session/hooks/use-prompt-actions/utils.test.ts
```

**Step 6: Commit**

```bash
git add tui_gateway/server.py tests/tui_gateway/test_agents_rpc.py tests/test_tui_gateway_server.py \
  apps/desktop/src/app/session/hooks/use-prompt-actions/utils.ts \
  apps/desktop/src/app/session/hooks/use-prompt-actions/utils.test.ts
git commit -m "feat: expose managed agent RPC"
```

---

### Task 12: Add authenticated dashboard API

**Objective:** Expose managed agent list/detail/events/control through dedicated authenticated endpoints without putting sensitive rows into public `/api/status`.

**Files:**
- Modify: `hermes_cli/web_server.py`
- Create: `tests/hermes_cli/test_web_server_managed_agents.py`

**Prerequisite blast radius:**

```bash
gbrain code-blast _require_token --depth 5
gbrain code-callers _require_token --limit 100
gbrain code-blast auth_middleware --depth 5
gbrain code-callers auth_middleware --limit 100
```

**Step 1: Write RED API tests**

Cover:

- read endpoints require existing dashboard auth;
- routes are absent from `_PUBLIC_API_PATHS`;
- control accepts JSON only;
- session token or verified OAuth session required;
- idempotency key required;
- cancel/stop require `confirm: true`;
- form/simple CSRF request rejected;
- provider payloads redacted;
- source actor stored in events.

**Step 2: Run RED tests**

```bash
uv run pytest -q tests/hermes_cli/test_web_server_managed_agents.py
```

**Step 3: Add Pydantic DTOs and routes**

Implement:

```text
GET  /api/agents
GET  /api/agents/{agent_id}
GET  /api/agents/{agent_id}/events
POST /api/agents/{agent_id}/control
```

Call `_require_token(request)` at route entry and route mutations through the service.

**Step 4: Run GREEN and auth regressions**

```bash
uv run pytest -q \
  tests/hermes_cli/test_web_server_managed_agents.py \
  tests/hermes_cli/test_dashboard_auth_status_endpoint.py \
  tests/hermes_cli/test_dashboard_token_auth.py
```

Use exact existing auth test paths discovered in the repository.

**Step 5: Commit**

```bash
git add hermes_cli/web_server.py tests/hermes_cli/test_web_server_managed_agents.py
git commit -m "feat: add managed agent dashboard API"
```

---

### Task 13: Add the compact dashboard Agents page

**Objective:** Add a real operator UI for state, health, capabilities, events, and confirmed controls.

**Files:**
- Create: `web/src/pages/AgentsPage.tsx`
- Create: `web/src/lib/managed-agents.ts`
- Create: `web/src/lib/managed-agents.test.ts`
- Modify: `web/src/lib/api.ts`
- Modify: `web/src/lib/api.test.ts`
- Modify: `web/src/App.tsx`
- Modify: `web/src/lib/resolve-page-title.ts`
- Modify: `web/src/lib/resolve-page-title.test.ts`

**Step 1: Write RED client/state tests**

Cover:

- API DTO parsing;
- stable status/health mapping;
- controls disabled when capability absent;
- stale runtime cannot show healthy styling;
- cancel/stop require confirmation state;
- successful control refreshes detail/events;
- API error does not optimistically change runtime status;
- idempotency key generated per user action and reused only for retry of the same request.

**Step 2: Run RED web tests**

```bash
cd web && npm test -- --run src/lib/managed-agents.test.ts src/lib/api.test.ts src/lib/resolve-page-title.test.ts
```

**Step 3: Implement API client and page**

Add `/agents` lazy route and navigation item in `App.tsx`. The page shows:

- ID/name/provider;
- status/health/age;
- current action and phase/gate;
- capabilities;
- recent events;
- prompt/pause/resume/cancel/stop controls;
- explicit confirmation for cancel/stop;
- bounded polling using existing dashboard patterns.

Do not implement the 3D Office UI.

**Step 4: Run GREEN and web quality gates**

```bash
cd web && npm run check
```

Expected: typecheck, Vitest, and ESLint pass.

**Step 5: Commit**

```bash
git add web/src/pages/AgentsPage.tsx web/src/lib/managed-agents.ts \
  web/src/lib/managed-agents.test.ts web/src/lib/api.ts web/src/lib/api.test.ts \
  web/src/App.tsx web/src/lib/resolve-page-title.ts web/src/lib/resolve-page-title.test.ts
git commit -m "feat: add managed agent dashboard"
```

---

### Task 14: Add end-to-end fake-provider integration tests and docs

**Objective:** Prove the real plugin→store→service→surface path in a temp profile and document configuration/rollback.

**Files:**
- Create: `tests/integration/test_managed_runtime_e2e.py`
- Create: `website/docs/user-guide/features/managed-runtimes.md`
- Modify: `website/sidebars.ts`
- Modify: `website/docs/reference/slash-commands.md`
- Modify: `cli-config.yaml.example`

**Step 1: Write RED E2E test**

In a real temp `HERMES_HOME`:

1. enable managed runtime config;
2. load fake provider through `PluginContext`;
3. register/start a fake runtime;
4. restart service object;
5. list through shared AgentView;
6. prompt/pause/resume/cancel/stop;
7. verify events and idempotency;
8. expire heartbeat and verify stale;
9. disable feature and verify native `/agents` remains.

**Step 2: Run RED test**

```bash
uv run pytest -q tests/integration/test_managed_runtime_e2e.py
```

**Step 3: Complete missing wiring and docs**

Document:

- config schema;
- external plugin registration example;
- CLI/gateway/RPC/API controls;
- safety model;
- unknown-outcome semantics;
- rollback by disabling config;
- provider-author responsibilities;
- no core Codex adapter.

**Step 4: Run GREEN and docs validation**

```bash
uv run pytest -q tests/integration/test_managed_runtime_e2e.py
uv run ruff check agent/managed_runtime hermes_cli gateway tests
```

Run the documentation build:

```bash
cd website && npm run build
```

**Step 5: Commit**

```bash
git add tests/integration/test_managed_runtime_e2e.py website cli-config.yaml.example
git commit -m "docs: document managed local runtimes"
```

---

### Task 15: Build the standalone Codex Goal adapter plugin

**Objective:** Implement the concrete live use case outside Hermes core while conforming to the reviewed provider contract.

**Repository:** Create the separate repository/worktree `hermes-managed-runtime-codex`.

**Files:**
- Create: `pyproject.toml`
- Create: `hermes_managed_runtime_codex/__init__.py`
- Create: `hermes_managed_runtime_codex/plugin.py`
- Create: `hermes_managed_runtime_codex/adapter.py`
- Create: `hermes_managed_runtime_codex/config.py`
- Create: `hermes_managed_runtime_codex/redaction.py`
- Create: `tests/test_adapter_contract.py`
- Create: `tests/test_tmux_allowlist.py`
- Create: `tests/test_control_semantics.py`
- Create: `tests/test_failure_injection.py`
- Create: `README.md`

**Step 1: Create private/local repository and RED contract tests**

The plugin config allowlists named sessions and repositories. Chat/model input may reference only configured `agent_id`; it cannot supply raw tmux targets or commands.

Test:

- provider registration;
- allowlisted attach/start only;
- inspect uses live pane/process/watchdog/progress evidence, not stale scrollback alone;
- prompt uses structured tmux input safely;
- pause/resume capability semantics are honest;
- cancel current run differs from stop runtime;
- bounded escalation and no generic kill-9 fallback;
- redaction of pane output, prompts, paths, and secrets;
- provider timeout/failure injection.

**Step 2: Run RED tests**

```bash
uv run pytest -q
```

**Step 3: Implement minimal adapter**

Use argv-based subprocess calls with deadlines. Keep every Codex/tmux parser inside the plugin. Attach first; add start only if the current Codex Goal launch contract can be expressed without shell interpolation.

**Step 4: Run GREEN tests and isolated canary**

```bash
uv run pytest -q
uv run ruff check .
```

Create an isolated disposable tmux/Codex Goal and exercise inspect/prompt/pause/resume/cancel/stop. Do not use the live GBrain migration goal for first execution.

**Step 5: Preserve separate history and push**

Commit plugin work independently. Do not vendor it into `NousResearch/hermes-agent/plugins/`.

---

### Task 16: Run multi-agent review, security gate, and reality gate

**Objective:** Review the implemented diff independently before any live deployment.

**Files:**
- Create: `artifacts/managed-agent-runtime/reviews/manifest.json`
- Create: `artifacts/managed-agent-runtime/reviews/claude-ceo.md`
- Create: `artifacts/managed-agent-runtime/reviews/claude-eng.md`
- Create: `artifacts/managed-agent-runtime/reviews/claude-devex.md`
- Create: `artifacts/managed-agent-runtime/reviews/codex-ceo.md`
- Create: `artifacts/managed-agent-runtime/reviews/codex-eng.md`
- Create: `artifacts/managed-agent-runtime/reviews/codex-devex.md`
- Create: `artifacts/managed-agent-runtime/reviews/chair.md`
- Create: `artifacts/managed-agent-runtime/reviews/security.md`
- Create: `artifacts/managed-agent-runtime/reviews/reality-gate.md`

**Step 1: Build deterministic review bundle**

Hash:

- issue body;
- design;
- implementation plan;
- full diff against merge base;
- test manifest/results;
- provider/plugin diff;
- threat model and rollout plan.

**Step 2: Run independent provider reviews**

Use Claude Code CLI and OpenAI Codex CLI for CEO, Engineering, and DevEx lenses. Keep raw outputs and receipts distinct from normalized artifacts.

**Step 3: Run security and reality-gate review**

Required adversarial areas:

- authorization confusion;
- group mutation;
- shell/argv injection;
- lease races;
- idempotency races;
- outcome-unknown handling;
- stale health;
- dashboard CSRF;
- redaction leaks;
- restart and rollback.

**Step 4: Chair reconciliation**

A fresh chair must resolve source-supported P0/P1 findings. No implementation-ready or deploy-ready claim until the chair emits PASS and the deterministic receipt validator passes.

**Step 5: Fix findings and rerun affected tests**

Commit fixes in narrow commits; update review bundle hash after any canonical input changes.

---

### Task 17: Axiom deployment, canary, rollback rehearsal, and soak

**Objective:** Deploy safely to Polaris, verify every operator surface, and preserve a working fallback.

**Files outside source repository:**
- Update: `/root/repos/axiom-infra` graph/timeline/runtime snapshots
- Update: `/root/.hermes/config.yaml` only through approved config tooling
- Install: standalone Codex adapter plugin under the active profile
- Preserve: `/root/.hermes/scripts/codex_goal_watchdog.py` during soak

**Step 1: Run Axiom precheck**

- create/push a git restore point in the isolated source and infra worktrees;
- traverse gateway/watchdog/dashboard/plugin/config dependencies with GBrain when available;
- record PGLite lock limitation if unavailable;
- capture live gateway, cron, watchdog, dashboard/API, tmux goal, and config baselines;
- define exact rollback commands before mutation.

**Step 2: Deploy disabled**

Install reviewed core/plugin code with `managed_runtime.enabled: false`. Restart gateway/dashboard and verify native health unchanged.

**Step 3: Enable only isolated canary**

Configure one disposable allowlisted Codex Goal. Verify:

- CLI `/agents` and `/agent`;
- Telegram `/agents`, detail, and admin controls;
- `agents.list/get/events/control` RPC;
- dashboard `/agents` page and API;
- event-driven Telegram transition delivery;
- bounded heartbeat silence/noise policy;
- idempotency and lease behavior.

**Step 4: Rehearse failure and rollback**

- expire heartbeat;
- stop gateway while runtime continues;
- restart gateway and recover visibility;
- force notification failure;
- force provider mutation timeout and verify `outcome_unknown` without retry;
- disable feature and verify external runtime remains safely supervised by the existing watchdog.

**Step 5: Enable live GBrain goal after canary**

Attach the live goal only after the canary and chair pass. Keep the old supervisor through the soak period; de-duplicate notifications rather than removing the fallback immediately.

**Step 6: Final verification**

Run the full source test suite portions required by `AGENTS.md`, web `npm run check`, plugin tests, live probes, and watchdog. Record actual outputs and remaining constraints.

**Step 7: Update Axiom evidence**

Record typed graph links, timeline events, ports/processes, watchdog ownership, rollback state, and final health. Push verified infra evidence.

---

## Plan completion gate

The plan is complete only when:

- [ ] issue #72676 contains the agreed scope and maintainer-triage request;
- [ ] design and implementation plan are committed;
- [ ] GStack multi-provider autoplan review reaches a reconciled PASS;
- [ ] all P0/P1 findings are reflected in this plan;
- [ ] canonical review inputs and provider receipts validate deterministically;
- [ ] implementation begins in the isolated worktree, never the live `/opt/hermes-agent/live` tree.
