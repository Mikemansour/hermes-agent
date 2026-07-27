# Managed Local Agent Runtime Design

**Date:** 2026-07-27
**Status:** Approved for GStack issue/spec/autoplan review
**Target:** Hermes Agent current `main`
**Issue type:** P2 feature / observability and control gap

## 1. Problem

Hermes exposes `/agents` as the canonical operator view for active work, but its current implementations only inspect state owned inside the current Hermes process:

- CLI `/agents` reads `process_registry` plus asynchronous `delegate_task` state.
- Gateway `/agents` reads gateway-local process and delegation state.
- TUI/Desktop RPC `agents.list` reads `process_registry`.

A persistent external runtime can therefore be healthy, supervised, and productive while being absent from every Hermes agent surface. The live Codex Goal used for the GBrain CLI migration demonstrates the gap: a tmux-hosted Codex process, durable goal, watchdog, Git progress, and Telegram intervention loop all exist, but Hermes has no typed lifecycle record for that runtime.

This is not only a display defect. Because external runtimes have no first-class control contract, operators cannot reliably inspect, prompt, pause, resume, cancel, or stop them through Hermes. Bespoke supervisors become hidden parallel control planes.

## 2. Context and related work

This design is a scoped implementation child of existing upstream direction:

- `#26675` — Managed Agent Runtime contracts on top of `agent_control`, Kanban, and SessionDB.
- `#18420` — named persistent specialist profiles with runtime integrity and observability.
- `#18493` — closed `agent_control` implementation that introduced durable handles, runs, and leases, but is absent from current main and intentionally omitted reliable cancellation.
- `#24380` — explicit external-agent routing from messaging gateways.
- `#5394` — thread-bound external runtimes.
- `#58725` — dashboard Office view for active agents.
- `#53769` — extension surface for external-process runtime drivers.

The proposal does not add workflow DAG execution, replace `delegate_task`, or bind messaging threads directly to an external runtime. It establishes the missing durable runtime/control substrate those features can later consume.

## 3. Design principles

1. **One control plane, multiple providers.** Hermes owns lifecycle truth, leases, audit history, authorization, and operator rendering. Providers own transport-specific behavior.
2. **Durable across gateway restarts.** Managed runtime visibility cannot depend on an in-memory registry.
3. **Capability-based control.** Unsupported operations fail closed; no provider is assumed to implement every action.
4. **Observation and mutation are distinct.** Read-only inspection may retry safely; ambiguous mutations must not auto-retry.
5. **Narrow core.** No new model-facing tool is added in V1. The feature appears through CLI/gateway commands, RPC/API surfaces, and a plugin ABC.
6. **Provider adapters stay at the edge.** Hermes core ships the generic contract and a deterministic fake adapter. Codex-specific behavior ships as a standalone external plugin.
7. **Prompt-cache neutral.** Runtime state is queried on demand and is never injected into the stable system prompt.
8. **No shell-shaped control API.** Chat text never becomes an executable command line.

## 4. Architecture

### 4.1 Core entities

#### ManagedAgent

A stable logical identity visible to operators.

Fields:

- `agent_id`
- `display_name`
- `provider`
- `profile`
- `created_at`
- `created_by`
- `enabled`
- redacted labels/metadata

#### RuntimeHandle

A provider-owned external session attached to an agent.

Fields:

- `runtime_id`
- `agent_id`
- `provider_handle`
- `status`
- `capabilities`
- `started_at`
- `updated_at`
- `heartbeat_at`
- `lease_owner`
- `lease_expires_at`
- sanitized current action, phase/gate, next action, and block reason

#### ManagedRun

A bounded objective or turn executed by a runtime.

Fields:

- `run_id`
- `runtime_id`
- `objective`
- `status`
- `requested_at`, `started_at`, `ended_at`
- `idempotency_key`
- sanitized result/error metadata

#### RuntimeEvent

An append-only audit and lifecycle record.

Fields:

- monotonically ordered `event_id`
- agent/runtime/run identity
- event type
- actor and source surface
- timestamp
- sanitized payload
- command outcome

### 4.2 Canonical states

```text
registered -> starting -> running <-> paused
                          |-> blocked
                          |-> completed
                          |-> failed
                          |-> cancelled
                          |-> stopped

Any nominally live state -> stale when its lease/heartbeat expires.
```

`cancelled` means the current run/turn was cancelled. `stopped` means the external runtime itself was terminated. They are not aliases.

### 4.3 Provider adapter ABC

The core defines an abstract provider contract with typed inputs and outcomes:

```python
class ManagedRuntimeAdapter(Protocol):
    name: str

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

Providers register through a generic plugin-context hook. Registration rejects duplicate names and validates protocol compliance. The adapter receives structured values only; it does not receive raw gateway events or arbitrary command strings.

### 4.4 Core service

A `ManagedRuntimeService` owns:

- provider lookup;
- durable SQLite persistence;
- lease acquisition and compare-and-swap updates;
- idempotency enforcement;
- capability checks;
- bounded adapter calls;
- stale detection;
- event append and pagination;
- redaction;
- aggregation with native Hermes work;
- rendering DTOs for CLI, gateway, RPC, and dashboard.

The service is profile-scoped under `HERMES_HOME` and uses the same home/config resolution rules as the rest of Hermes.

### 4.5 Aggregated agent view

A shared query function returns a versioned `AgentView` union for:

- native background processes;
- Hermes `/background` tasks;
- asynchronous delegations;
- Kanban workers where already available;
- managed external runtimes.

Existing fields remain backward-compatible. New records expose `source`, `kind`, `status`, `health`, `capabilities`, and optional managed-runtime detail.

## 5. Operator interfaces

### 5.1 Slash commands

- `/agents` — aggregate native and managed activity.
- `/agent <id>` — detailed status, capabilities, current action, last event, and stale/blocked reason.
- `/agent prompt <id> <message>` — send one structured prompt/steer request.
- `/agent pause <id>`
- `/agent resume <id>`
- `/agent cancel <id>` — cancel current run.
- `/agent stop <id>` — terminate runtime, subject to provider capability and policy.
- `/agent events <id>` — bounded recent audit events.

Read-only commands never interrupt the current Hermes turn. Mutating commands are gateway-admin-only and pass through the same centralized authorization path.

### 5.2 RPC/API

Versioned methods:

- `agents.list`
- `agents.get`
- `agents.events`
- `agents.control`

The existing `agents.list` response remains compatible while adding managed records. Control requests use an action enum, structured payload, and idempotency key.

### 5.3 Dashboard

V1 adds a compact managed-agent surface rather than the full Office vision:

- agent cards/list;
- state and health;
- current action and phase/gate;
- last event and update age;
- supported control buttons;
- confirmation for stop/cancel;
- auto-refresh through the existing RPC transport.

### 5.4 Notifications

The core emits local lifecycle events. Delivery policy remains outside the provider adapter.

For the Polaris deployment, the existing no-agent Codex supervisor consumes runtime transitions and sends:

- immediate state/gate/commit/block/recovery/completion events;
- immediate delivery failures as separate evidence;
- bounded heartbeat while active;
- no healthy-tick spam.

## 6. V1 provider boundary

V1 supports **trusted local runtimes**. The core ships only:

- the provider ABC and registry;
- the control service/store;
- a deterministic fake adapter used by tests and local demos.

The concrete Codex Goal adapter ships as a standalone plugin outside the Hermes core repository. It may start or attach to explicitly allowlisted local sessions and translate typed control actions into Codex/tmux operations. Tmux parsing and terminal semantics never leak into the core service.

ACP runtimes are intentionally deferred. The ABC must not preclude ACP, but V1 acceptance does not require an ACP adapter.

## 7. Safety and authorization

1. Managed runtimes are disabled by default in `config.yaml`.
2. Local providers and controllable agents are explicitly allowlisted out-of-band.
3. Non-secret behavior belongs in `config.yaml`, not new `HERMES_*` variables.
4. The model/chat cannot register arbitrary executables, PIDs, tmux sessions, or workdirs.
5. Mutating messaging commands require gateway admin authorization.
6. Group-chat mutation is disabled by default.
7. Provider calls receive structured argv/identifiers; no shell expansion.
8. `prompt` payload length and control-action rate are bounded.
9. Every mutation records actor, source surface, idempotency key, request, and outcome.
10. Raw transcripts, environment variables, secrets, and unrestricted paths are never returned by list/status/event DTOs.
11. Provider timeouts on mutation are marked `outcome_unknown`; Hermes does not automatically retry.
12. Stop escalation is provider policy, not a generic `kill -9` fallback.

## 8. Reliability and failure semantics

- Read-only inspection uses bounded timeout, retry, and backoff.
- Lease acquisition prevents two operators/surfaces from mutating the same runtime concurrently.
- Duplicate idempotency keys return the recorded outcome.
- A lost heartbeat becomes `stale`; it does not become `failed` without evidence.
- Gateway restart preserves store state and recovers inspection.
- External runtime loss is detected independently of gateway health.
- Notification failure does not roll back a successful control action.
- Adapter exceptions are sanitized before persistence or display.
- The existing supervisor remains the deployment fallback when managed runtimes are disabled or rolled back.

## 9. Testing strategy

### Contract and store

- provider protocol-compliance tests;
- state-machine invariant tests;
- lease concurrency and expiry tests;
- idempotency tests;
- event ordering and pagination tests;
- profile-home isolation tests;
- redaction tests.

### Surface integration

- CLI `/agents` backward compatibility;
- gateway read-only bypass behavior;
- admin authorization for mutations;
- TUI/Desktop RPC compatibility;
- dashboard control confirmation and disabled-capability behavior.

### Failure injection

- adapter read timeout and recovery;
- mutation timeout with unknown outcome;
- duplicate command from two surfaces;
- stale heartbeat;
- runtime disappears;
- gateway restart during live runtime;
- notification delivery failure.

### Real canary

- standalone Codex adapter plugin against an isolated allowlisted tmux Goal;
- attach, inspect, prompt, pause/resume, cancel where supported, and stop;
- live Telegram `/agents` and `/agent` verification;
- dashboard/API verification;
- rollback rehearsal proving the existing supervisor continues safely.

## 10. Rollout

1. Land core schema/service/ABC behind disabled config.
2. Extend query-only agent surfaces.
3. Add authorized control surfaces.
4. Build and test the standalone Codex adapter plugin.
5. Canary against an isolated Codex Goal.
6. Enable for the live GBrain Goal only after the canary and Axiom pre-check pass.
7. Preserve the existing watchdog until soak completes.
8. Remove duplicate supervisor logic only after evidence shows the managed runtime is stable.

## 11. Non-goals

V1 does not include:

- remote ACP runtime implementation;
- workflow DAG/pipeline execution;
- artifact-contract orchestration;
- thread-bound direct-agent routing;
- arbitrary executable discovery;
- model-facing managed-runtime tools;
- group-chat mutation by default;
- destructive automatic escalation;
- a 3D Office dashboard.

## 12. Acceptance criteria

1. A configured local external agent remains visible across gateway restarts.
2. `/agents`, gateway messaging, RPC/Desktop, and dashboard report the same managed runtime identity and state.
3. Operators can inspect and invoke only provider-declared controls.
4. Mutating controls are admin-gated, idempotent, lease-protected, bounded, and audited.
5. Stale/lost runtimes cannot appear healthy indefinitely.
6. Existing native `/agents` records remain compatible.
7. No prompt-cache mutation or new always-injected model tool is introduced.
8. The Codex adapter contains no core Codex/tmux special case.
9. Fake-adapter tests and real Codex canary pass.
10. Disabling the feature restores the previous `/agents` and supervisor behavior without losing the external runtime.

## 13. Review gate

The canonical issue, this design, and the implementation plan must be reviewed independently by:

- Claude Code CLI: CEO, Engineering, DevEx;
- OpenAI Codex CLI: CEO, Engineering, DevEx;
- a fresh chair that reconciles disagreements and emits a terminal verdict.

Implementation begins only after all source-supported P0/P1 findings are resolved or explicitly accepted by the chair with rationale.
