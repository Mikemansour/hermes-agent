# Managed Local Agent Runtime Design

**Date:** 2026-07-27
**Status:** Revised after GStack CEO → Design → Engineering → DevEx review; awaiting fresh-chair PASS
**Target:** Hermes Agent current `main`
**Tracked issue:** [#72676](https://github.com/NousResearch/hermes-agent/issues/72676)
**Upstream truth:** `P3` + `needs-decision`; this document does not claim maintainer approval or priority

## 1. Problem

Hermes `/agents` surfaces inspect state owned by the current Hermes process: `process_registry`, active gateway turns, background jobs, and delegations. A trusted external runtime may be healthy and productive while remaining invisible because Hermes has no typed identity, lifecycle, control, or audit record for it.

The live GBrain Codex Goal demonstrates the gap: an external persistent controller, tmux supervisor, watchdog, progress artifact, and Telegram intervention loop exist, but Hermes cannot reliably inspect, prompt, pause, resume, cancel, or stop that runtime through one control plane.

This is not a request to scrape tmux into `/agents`. It is a provider-neutral managed-runtime contract. Hermes owns durable identity, state, authorization, operation fencing, audit, aggregation, and operator projections. Providers own transport-specific evidence and controls.

## 2. Related work and boundary

This is a scoped child of `#26675`, `#18420`, `#18493`, `#24380`, `#5394`, `#58725`, and `#53769`. It salvages useful durable-handle, lease, and test ideas from closed PR `#18493` while excluding its model-facing `agent_control` tool.

V1 does not replace `delegate_task` or `process_registry`; add workflow DAGs; route threads directly to runtimes; discover arbitrary executables/PIDs/tmux targets/workdirs; add a model-facing tool; implement remote ACP transport; enable group mutation by default; or add a 3D Office UI.

## 3. Principles

1. **One control plane, many providers.** Hermes owns durable truth; adapters own provider transport.
2. **Narrow core.** Core ships contracts, store, service, projections, and fake provider only. The Codex adapter is a standalone plugin repository.
3. **Prompt-cache neutral.** Runtime state is queried on demand and never injected into stable prompt bytes.
4. **Structured controls.** Chat/model input cannot become a shell command, raw target, PID, path, or tmux selector.
5. **Capability fail-closed.** Unsupported or unproven controls are unavailable.
6. **Observation differs from mutation.** Reads may retry; ambiguous writes never auto-retry.
7. **Uncertainty is durable state.** An unknown outcome fences later mutation until reconciled.
8. **Operator identity is host-derived.** Request bodies cannot choose actor/source.
9. **Lifecycle truth is structured evidence.** Tmux may supervise a provider process or accept bounded typed input in the external plugin, but pane text, scrollback, prompt markers, and terminal liveness are never canonical lifecycle or outcome evidence.
10. **Upstream labels are authoritative.** P0/P1 below describe implementation readiness, not issue priority.

## 4. Domain model

### 4.1 Vocabulary

- **Agent:** stable logical identity configured by the operator.
- **Runtime:** one provider-owned external session for an agent.
- **Run:** bounded objective/turn executed by a runtime.
- **Operation:** one requested control action.

V1 permits exactly one current runtime per agent. Historical handles remain for audit. All mutation resolves `agent_id` to one current `runtime_id` transactionally; zero or multiple targets fail closed.

### 4.2 Independent state axes

The axes are stored and rendered independently.

```text
runtime_status: registered | starting | running | paused | stopped
run_status:     idle | queued | running | blocked | completed | failed | cancelled | outcome_unknown
health:         unknown | healthy | degraded | stale | unavailable | provider_missing
control_state:  ready | busy | unsupported | unauthorized | disabled | group_denied | control_uncertain
```

- `cancelled` applies to a run; `stopped` applies to a runtime.
- Stale retains the last known runtime/run state and changes only health.
- Missing/incompatible provider retains persisted state, sets health unavailable/provider_missing, and disables control.
- `outcome_unknown` sets `control_uncertain`; all mutations are rejected until provider evidence or a separately confirmed operator rescue clears the fence.

### 4.3 Entities

**ManagedAgent**
- `agent_id`, `display_name`, `provider_name`, `provider_alias`, `profile`
- `enabled`, `created_at`, `created_by`
- sanitized labels/metadata

**RuntimeHandle**
- `runtime_id`, `agent_id`, private provider reference, public provider metadata
- `runtime_status`, `health`, `control_state`, capabilities
- `runtime_version`, `provider_generation`, `active_run_id`
- `started_at`, `updated_at`, `observed_at`, `persisted_at`, `last_inspected_at`, `heartbeat_at`, `last_reconciled_at`
- `reconciler_owner`, `reconciler_generation`, `reconciler_expires_at`
- `mutation_owner`, `mutation_fence_token`, `mutation_lease_expires_at`
- `control_uncertain_since`, last unknown operation
- sanitized action, phase/gate, next action, and block reason

**ManagedRun**
- `run_id`, `runtime_id`, objective, `run_status`
- requested/started/ended timestamps
- sanitized result/error metadata

**ControlOperation**
- `operation_id`, runtime/run target, action, normalized payload hash
- host-derived actor/source, idempotency scope/key/fingerprint
- confirmation challenge ID, fence token, control status
- requested/started/finished timestamps and sanitized outcome

**RuntimeEvent**
- monotonic event ID; agent/runtime/run/operation identity
- event type, host-derived actor/source, timestamp
- sanitized payload and outcome

## 5. Provider contract and compatibility

Core publishes `MANAGED_RUNTIME_API_VERSION`. A plugin declares plugin version, supported API range, and compatible Hermes range before registration. Incompatible plugins fail closed, do not crash startup, appear in `hermes runtimes providers/doctor`, and cannot control agents.

```python
class ManagedRuntimeAdapter(Protocol):
    name: str
    api_version_range: str

    def capabilities(self) -> RuntimeCapabilities: ...
    def start(self, spec: StartSpec) -> ProviderHandle: ...
    def attach(self, spec: AttachSpec) -> ProviderHandle: ...
    def inspect(self, handle: ProviderHandle) -> RuntimeSnapshot: ...
    def prompt(self, handle: ProviderHandle, request: PromptRequest) -> ControlOutcome: ...
    def pause(self, handle: ProviderHandle, request: ControlRequest) -> ControlOutcome: ...
    def resume(self, handle: ProviderHandle, request: ControlRequest) -> ControlOutcome: ...
    def cancel(self, handle: ProviderHandle, request: ControlRequest) -> ControlOutcome: ...
    def stop(self, handle: ProviderHandle, request: StopRequest) -> ControlOutcome: ...
    def events(self, handle: ProviderHandle, cursor: str | None) -> ProviderEventPage: ...
```

`start` is optional/capability-gated; attach-only providers report unsupported. Provider registration is owner-scoped and generation-scoped. Partial plugin load failure, disable, unload, force reload, and test reset remove only that owner’s registrations. Existing handles become provider-missing; they are never deleted or stopped.

Private reconnect handles are validated and encrypted/protected as appropriate for local profile storage; public DTOs receive separately sanitized metadata. Private handles, raw transcripts, prompts, terminal output, environment values, secrets, unrestricted paths, and raw provider exceptions never reach operator projections or support bundles.

## 6. Store, migrations, and atomic operations

The profile-scoped SQLite DB lives under `HERMES_HOME/runtime/managed_runtimes.db` and uses tracked connections, busy timeout, WAL fallback, `synchronous=FULL`, foreign keys, short transactions, explicit close, and versioned forward-only migrations.

Required tables include agents, runtime handles, runs, events, control operations, confirmation challenges, idempotency records, reconciliation claims, rate-limit records if durable rate limiting is claimed, and schema metadata.

Migration behavior:
- transactional migration under `BEGIN IMMEDIATE`;
- preflight restore point/backup;
- unsupported newer schema fails closed as `SCHEMA_TOO_NEW`;
- disabling/rolling back code never destructively downgrades or deletes the DB;
- corruption/migration failure disables managed controls without crashing native Hermes and is surfaced by doctor.

### 6.1 Confirmation and idempotency transaction

Destructive controls use `prepare_control`, which emits a random short-lived single-use challenge bound to:

```text
actor + source surface + runtime_id + runtime_version + active_run_id + action + normalized payload fingerprint
```

Confirmation has confirm/cancel only; no persistent “always approve.” In one `BEGIN IMMEDIATE` transaction, Hermes:
1. consumes and validates the confirmation when required;
2. inserts/reserves a unique idempotency claim with canonical request fingerprint;
3. rejects same key/different fingerprint;
4. acquires mutation lease/fence token;
5. appends `control.requested`;
6. commits before provider invocation.

The provider call runs outside the transaction. Only the reservation/fence owner may persist the outcome. Concurrent identical requests return pending or recorded outcome and invoke the provider once.

### 6.2 Unknown outcomes

`mutation_lease_ttl >= provider_timeout + persistence/reconciliation margin`. Lease expiry never clears uncertainty. If a call times out or owner identity is lost:
- persist `outcome_unknown`;
- retain/increment fence generation;
- set health degraded and control state uncertain;
- reject later mutation;
- reconcile by provider operation ID/evidence;
- require a separately confirmed rescue if evidence cannot resolve it.

## 7. Bootstrap, reconciliation, and heartbeat ownership

Configuration names logical agents and provider-owned aliases. No chat or model input supplies raw process/session targets.

`ManagedRuntimeReconciler` materializes configured agents, starts/attaches only through capabilities, and owns periodic inspection. Per-runtime reconciliation claims use process identity, generation, expiry, and CAS takeover. Reconciliation leases are separate from mutation leases.

- Startup compares config, store, provider registry, and live provider evidence.
- One owner writes observations and heartbeat.
- Read surfaces may request refresh but do not spawn competing loops.
- Missed inspections transition health to stale after configured threshold without rewriting nominal runtime/run state.
- Provider unload marks unavailable/provider-missing.
- Feature disable stops reconciliation and rejects new control but does not stop the runtime or erase state.

## 8. Authorization and actor derivation

- Messaging mutation requires an explicit configured platform admin: slash gating must be enabled and authenticated user must be in the scoped admin list.
- Legacy unrestricted slash mode is insufficient.
- Group mutation additionally requires scoped group admin and `managed_runtime.gateway.allow_group_mutations: true`.
- Dashboard/API actor comes from verified session/token principal.
- RPC actor comes from authenticated transport/session context.
- CLI actor is a deterministic local profile/operator principal.
- Missing principal fails closed.
- JSON/request payload actor fields are ignored.

Read-only `/agents`, `/agent`, and events remain non-interrupting during active turns.

## 9. Shared operator contract

A versioned `AgentView` aggregates native processes, active turns, background tasks, delegations, existing workers, and managed runtimes. Legacy `agents.list.processes` stays byte-shape compatible.

Overview groups **Native Hermes** and **Managed External**. Managed rows show name/short ID, provider, runtime status, run status, health, control state, age, and current action. Detail order is identity → state axes/provenance → action/block reason → controls → events.

Sort priority: control uncertain → provider missing/unavailable → stale → blocked/failed → running/starting → paused → completed/stopped. Bounded fields have deterministic truncation; full safe detail is available through `/agent`.

Every action exposes supported/enabled/disabled reason/requires confirmation/danger level. Stale, provider-missing, and uncertain records retain read-only inspect/events but disable mutation.

### 9.1 Stable errors

Every transport projects a stable symbolic code, safe message, recovery, retryability, correlation/operation ID, and optional retry-after. Required codes include:

`FEATURE_DISABLED`, `PROVIDER_NOT_FOUND`, `PROVIDER_INCOMPATIBLE`, `AGENT_NOT_CONFIGURED`, `TARGET_AMBIGUOUS`, `CAPABILITY_UNSUPPORTED`, `EXPLICIT_ADMIN_REQUIRED`, `GROUP_MUTATION_DISABLED`, `CONFIRMATION_REQUIRED`, `CONFIRMATION_EXPIRED`, `CONFIRMATION_MISMATCH`, `CONFIRMATION_CONSUMED`, `IDEMPOTENCY_CONFLICT`, `CONTROL_BUSY`, `OUTCOME_UNKNOWN`, `RUNTIME_STALE`, `PROVIDER_UNAVAILABLE`, `SCHEMA_TOO_NEW`, `RATE_LIMITED`.

## 10. Interfaces and operator journey

Operator CLI:

```text
hermes runtimes providers [--json]
hermes runtimes add --id ID --provider NAME --alias ALIAS
hermes runtimes attach ID
hermes runtimes start ID
hermes runtimes list|get|events|doctor [ID] [--json]
hermes runtimes reconcile ID
hermes runtimes enable|disable ID
hermes runtimes support-bundle --output PATH
```

`doctor` works while feature/provider is disabled and checks config, provider/API compatibility, schema/migrations, explicit-admin setup, reconciler/heartbeat, fences, and redaction.

Session/gateway commands remain `/agents`, `/agent <id>`, `/agent events`, and capability-aware prompt/pause/resume/cancel/stop. CLI/gateway/Desktop/dashboard use the same prepare-confirm protocol.

RPC remains additive: `agents.list|get|events|prepare_control|control`. Dashboard exposes authenticated equivalent APIs. Desktop migrates to typed RPC after parity, with legacy `slash.exec` fallback only for older backends returning method-not-found.

Dashboard uses responsive list/detail layout; differentiates disabled, empty, loading, refreshing, refresh-failed last-known-data, stale, provider missing, unauthorized, group denied, and backend error states. Destructive dialogs focus Cancel first, trap focus, prevent dismissal while submitting, use no color-only meaning, and announce meaningful transitions via `aria-live`.

Freshness/provenance includes provider, observed/persisted/inspected/heartbeat/event times, data age, stale threshold, and live/cached/refreshing/reconciling/refresh-failed state.

## 11. Event delivery and fallback ownership

Core appends durable lifecycle/control events before fanout. Delivery is outside adapters. Delivery failure appends separate sanitized evidence and never rolls back a confirmed control result.

During Polaris soak, the old supervisor remains the fallback observer/notifier, but exactly one system owns mutation. Duplicate notification is tolerable temporarily; competing control ownership is not. Healthy ticks remain silent; transitions and bounded active heartbeat are delivered.

## 12. Testing and rollout

Tests include contract/state invariants, migration/crash/corruption, multi-connection races, confirmation replay/expiry/mismatch, idempotency fingerprint races, timeout-that-continues, fence/reconcile/rescue, heartbeat owner takeover, plugin partial-load/unload, explicit admin/group gates, event-loop responsiveness, redaction/support bundle, legacy projection compatibility, degraded UI/accessibility, Desktop old-backend fallback, and real temp `HERMES_HOME` E2E.

The standalone Codex adapter uses structured sidecar/provider events and operation IDs. Tmux may supervise or accept bounded typed input inside the plugin, but not provide canonical state from pane/scrollback inference. Unsupported pause/cancel/stop capabilities remain false.

Rollout:
1. land reviewed core contracts disabled;
2. deploy exact core/plugin versions disabled;
3. run doctor/support bundle and native regression probes;
4. enable one disposable agent;
5. inject failures and rehearse rollback;
6. soak for at least 24 hours unless the chair explicitly approves a shorter evidence window;
7. attach the live goal only after security/reality/chair PASS and Axiom precheck;
8. preserve fallback until evidence supports retirement.

Rollback disables reconciliation/control, preserves DB and external runtime, marks missing provider unavailable, and restores legacy operator behavior. Schema is never destructively downgraded.

## 13. Acceptance and review gate

Implementation may begin only when a fresh chair confirms all source-supported P0/P1 findings are represented here and in the implementation plan, deterministic receipts validate, and unresolved upstream decisions are honestly labeled.

Acceptance requires:
- visibility across process restarts without query-triggered health;
- identical identity/state axes across all surfaces;
- capability-only controls with trusted actors and single-use confirmations;
- atomic idempotency/lease/fence behavior and uncertainty rescue;
- ownership-safe plugin lifecycle and compatibility diagnostics;
- no prompt-cache mutation, core Codex special case, raw target injection, or lifecycle screen scraping;
- native `/agents` and legacy RPC compatibility;
- fake-provider E2E, external plugin canary, security/reality review, rollback rehearsal, and Axiom evidence;
- disabling the feature leaves the external runtime alive and recoverable.
