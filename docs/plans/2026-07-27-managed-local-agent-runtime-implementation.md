# Managed Local Agent Runtime Implementation Plan

> **Execution rule:** use TDD and isolated worktrees. No production implementation until the fresh-chair autoplan gate passes. Do not edit the live `/opt/hermes-agent/live` tree.

**Goal:** Add a durable provider-neutral control plane for trusted local external agents across CLI, gateway, RPC/Desktop, and dashboard, while keeping Codex-specific behavior in a standalone plugin.

**Canonical design:** `docs/plans/2026-07-27-managed-local-agent-runtime-design.md`
**Tracked issue:** [#72676](https://github.com/NousResearch/hermes-agent/issues/72676), upstream truth `P3` + `needs-decision`
**Source baseline:** `origin/main` at `d71033a4077a6dfdcdb42c9e9eeab4c41e4a7012`
**Historical credit:** `d71537c138537438cc272fbf20229d0538c2efc7` / PR #18493; salvage store/lease/test ideas only and preserve authorship where code is reused

## Non-negotiable contracts

- No model-facing tool or stable-prompt mutation.
- No core Codex/tmux parser or special case.
- No chat/model-supplied executable, PID, path, workdir, tmux target, or shell text.
- State axes remain independent: runtime, run, health, control.
- V1 has one current runtime per logical agent.
- Managed mutation requires a host-derived actor, explicit scoped admin where messaging is used, and a separate group opt-in.
- Destructive actions use a single-use target-bound challenge; never generic `confirm: true`, a trailing word, or “always approve.”
- Idempotency reservation, confirmation consumption, lease/fence claim, and requested event are one atomic DB transaction.
- `outcome_unknown` fences later mutation until provider evidence or separately confirmed rescue resolves it.
- One reconciliation owner writes provider observations/heartbeat; stale detection is active, not query-triggered.
- Provider registration is owner/generation-scoped and rollback-safe.
- Provider/SQLite waits never block gateway, API, or RPC reader loops.
- Private handles and public sanitized DTOs are separate.
- Legacy native `/agents` and `agents.list.processes` remain compatible.
- Feature disable stops managed reconciliation/control without stopping external runtimes or deleting state.
- P0/P1 below describe readiness, not GitHub issue priority.

## Repository-real gates

Use the project environment. Targeted development may run `python -m pytest -q ...` and path-scoped Ruff. Final gates use current repository scripts:

```bash
./scripts/run_tests.sh --files <changed-python-files>
python -m ruff check <changed-python-paths>
cd apps/desktop && npx vitest run <target-tests>
cd web && npm run check
cd website && npm run build
```

Before editing a named existing symbol, run `gbrain code-blast` and `gbrain code-callers` when PGLite is available. If unavailable, preserve the failed receipt and use source/tests without claiming graph coverage.

---

## Task 0: Freeze upstream decision state and review provenance

**Files:**
- Modify: this plan and canonical design
- Create: `artifacts/managed-agent-runtime/reviews/input-manifest.json`
- Reference: issue #72676

**Requirements:**
- Record actual `P3` + `needs-decision`, exact issue body hash, base/design/plan commits, file hashes, provider CLI versions/models, and review failures/timeouts.
- Do not claim maintainer acceptance.
- List unresolved decisions explicitly: structured provider transport, onboarding/bootstrap, target invariant, uncertainty rescue.

**Verification:** deterministic manifest validator checks every hash and required receipt.

---

## Task 1: Lock current compatibility and reproduce the gap (RED)

**Files:**
- Create: `tests/agent/test_agent_view_contract.py`
- Create: `tests/cli/test_cli_agents_command.py`
- Create: `tests/tui_gateway/test_agents_rpc.py`
- Modify: `tests/gateway/test_agents_command_delegations.py`

**Tests:**
- Current collectors cannot represent an external runtime.
- CLI/gateway native sections remain unchanged.
- `/agents` remains non-interrupting during a running turn.
- `agents.list.processes` retains `session_id`, `command`, `status`, `uptime`.
- New managed contract expects independent state axes, capabilities, provenance, and control affordances.

```bash
python -m pytest -q tests/agent/test_agent_view_contract.py tests/cli/test_cli_agents_command.py tests/gateway/test_agents_command_delegations.py tests/tui_gateway/test_agents_rpc.py
```

Expected: new contracts RED; legacy contracts GREEN. Commit the RED contract separately.

---

## Task 2: Add types, state/action matrix, provider API version, and fake adapter

**Files:**
- Create: `agent/managed_runtime/{__init__,types,provider,fake_provider}.py`
- Create: `tests/agent/test_managed_runtime_provider.py`
- Reference: `acp_adapter/session.py`, `acp_adapter/events.py`

**Implement:**
- `RuntimeStatus`, `RunStatus`, `RuntimeHealth`, `ControlState`, `ControlOperationStatus`.
- `RuntimeTarget(runtime_id, runtime_version, active_run_id)`.
- Immutable request/outcome/event/provider types and separate private/public provider references.
- `MANAGED_RUNTIME_API_VERSION`; adapters declare compatible API/Hermes ranges.
- Explicit state/action matrix; never infer one axis from another.
- Fake adapter with deterministic operations, operation IDs, cursored events, injected delays/errors, and call counters.
- `start` capability optional; attach-only providers fail closed.
- Document ACP compatibility check without implementing ACP.

**Tests:** unsupported capability, cancel versus stop, unknown outcome, private/public separation, compatibility ranges, deterministic continued-side-effect timeout.

---

## Task 3: Add disabled config, provider/agent schema, setup integration, and doctor preflight

**Files:**
- Modify: `hermes_cli/config.py`, `cli.py`, `cli-config.yaml.example`
- Create: `tests/hermes_cli/test_managed_runtime_config.py`
- Create: `tests/hermes_cli/test_managed_runtime_setup_doctor.py`

**Config:**

```yaml
managed_runtime:
  enabled: false
  providers: {}
  agents: {}
  reconciliation:
    inspect_interval_seconds: 10
    stale_after_missed_intervals: 3
    claim_ttl_seconds: 30
  gateway:
    allow_group_mutations: false
  control:
    prompt_max_chars: 8000
    inspect_timeout_seconds: 3
    mutation_timeout_seconds: 10
    lease_ttl_seconds: 30
    reconciliation_grace_seconds: 5
    read_retry_attempts: 2
    rate_limit_window_seconds: 60
    rate_limit_max_mutations: 10
```

Validate `lease_ttl >= mutation_timeout + reconciliation_grace`. No `HERMES_MANAGED_*` user-facing behavior variables.

Integrate discovery/toggle with existing `hermes setup`, `hermes tools`, and `hermes doctor` patterns. Doctor works while disabled and checks config, provider/API compatibility, schema, explicit DM/group admin setup, reconciler ownership, heartbeat age, and fences. Explicit-admin instructions use `/whoami` and never expose configured admin IDs.

---

## Task 4: Implement versioned profile store and migrations

**Files:**
- Create: `agent/managed_runtime/store.py`
- Create: `tests/agent/test_managed_runtime_store.py`
- Reference: `cron/executions.py`, `hermes_state.py::apply_wal_with_fallback`, `hermes_cli/sqlite_safe_read.py`

**DB:** `<HERMES_HOME>/runtime/managed_runtimes.db`

Tables: agents, runtime handles, runs, events, control operations, confirmation challenges, idempotency records, reconciliation claims, durable rate limits, schema metadata.

Required invariants:
- partial unique index for one current runtime per agent;
- canonical request fingerprint and unique `(scope, key)`;
- CAS runtime version/fence generation;
- append-only monotonic events and stable cursors;
- private provider reference never enters public projection;
- migrations under `BEGIN IMMEDIATE`, backup/restore point, WAL fallback, `synchronous=FULL`, busy timeout, explicit connection close;
- newer schema → `SCHEMA_TOO_NEW`; corrupt/migration failure disables managed feature without crashing native Hermes;
- no destructive downgrade.

**Tests:** empty/every historical version, interrupted and duplicate migration, unsupported newer schema, corruption, profile isolation, multi-connection races, index-backed pagination, close-on-exception.

---

## Task 5: Implement atomic confirmation, idempotency, lease, and fencing primitives

**Files:**
- Modify: `agent/managed_runtime/store.py`
- Create: `tests/agent/test_managed_runtime_control_primitives.py`

**Protocol:**
- `prepare_control()` creates random expiring single-use challenge bound to actor, surface, target/runtime version/active run, action, and payload fingerprint.
- In one `BEGIN IMMEDIATE`: consume challenge when required; reserve idempotency; reject fingerprint mismatch; acquire mutation lease/fence; append requested event; commit.
- Provider call occurs after commit; only claim/fence owner records result.
- Timeout or owner loss records unknown outcome, retains fence, sets degraded/uncertain, and rejects later mutation.
- `reconcile_control(operation_id)` clears or retains fence from provider evidence; ambiguous rescue requires a separate confirmation.
- Use DB time for lease comparisons.

**Tests:** replay, expiry, actor/target/action/payload mismatch, same key/same request concurrency invokes once, same key/different request conflicts, second control after unknown rejected, timeout side effect continues, rescue challenge.

---

## Task 6: Implement ownership-safe provider registry and PluginContext hook

**Files:**
- Create: `agent/managed_runtime/registry.py`
- Modify: `hermes_cli/plugins.py`
- Create: `tests/agent/test_managed_runtime_registry.py`
- Create: `tests/hermes_cli/test_managed_runtime_plugin_registration.py`

**Implement:** owner plugin ID + generation, registration token, API/version compatibility preflight, duplicate semantics, partial-load rollback, disable/unload/force-reload/test-reset cleanup. Provider disappearance marks handles provider-missing/unavailable; never delete/stop.

**Tests:** same-owner idempotent registration, cross-owner duplicate reject, malformed/incompatible adapter, partial registration failure, force rediscovery, diagnostics redaction, missing provider after restart.

---

## Task 7: Implement declarative onboarding, bootstrap, and reconciliation ownership

**Files:**
- Create: `agent/managed_runtime/reconciler.py`
- Create/modify CLI command modules following current `hermes` subcommand patterns
- Create: `tests/agent/test_managed_runtime_reconciler.py`
- Create: `tests/hermes_cli/test_managed_runtime_commands.py`

**Commands:**

```text
hermes runtimes providers|add|attach|start|list|get|events|doctor|reconcile|enable|disable
```

JSON mode where automation matters. No destructive remove in V1.

**Reconciler:** materializes configured agents, validates logical ID/provider alias, starts/attaches through capabilities, owns per-runtime reconciliation claim, performs startup sweep and periodic bounded inspect, CAS takeover by process identity/generation, marks stale after threshold without rewriting nominal state, recovers orphaned claims, and stops cleanly when feature disabled.

**Tests:** no-query stale transition, owner takeover, gateway/service restart, provider missing/incompatible, disabled state, add/attach validation, no raw target input.

---

## Task 8: Implement async-safe read/control services, redaction projections, stable errors, and support bundle

**Files:**
- Create: `agent/managed_runtime/{service,redaction,errors,support}.py`
- Create: `tests/agent/test_managed_runtime_service_read.py`
- Create: `tests/agent/test_managed_runtime_service_control.py`
- Create: `tests/agent/test_managed_runtime_support.py`

**Implement:**
- list/get/inspect/events/prepare_control/control/reconcile/rescue;
- bounded read retries only; no automatic write retry;
- executor/`asyncio.to_thread` seam for blocking DB/provider calls;
- host-owned `ControlActor` and stable errors with code, safe message, recovery, retryable, correlation/operation ID, retry-after;
- capability/control-affordance resolver;
- public DTO freshness/provenance fields;
- redacted `doctor --json` and `support-bundle` excluding handles, prompts, transcript, paths, env, admins, tokens, exceptions.

**Tests:** sanitizer, restart private-handle usability, event-loop responsiveness during hung provider, stable error projections, disabled/provider-missing/uncertain behavior, support-bundle leak scan.

---

## Task 9: Build one shared AgentView and rendering contract

**Files:**
- Create: `agent/managed_runtime/views.py`
- Modify: `tests/agent/test_agent_view_contract.py`
- Create: `tests/agent/test_agent_view_native_sources.py`

**Contract:** pure collectors accept native source data as inputs. Overview groups Native Hermes and Managed External. Deterministic field hierarchy, sort order, truncation, detail, provenance, and affordances follow the canonical design. Keep legacy process projection unchanged.

**Tests:** every native source, managed state matrix, duplicate-looking IDs remain distinct, same fake view produces semantically equivalent CLI/gateway/RPC/dashboard projections, partial managed failure does not hide native work.

---

## Task 10: Extend CLI `/agents`, add `/agent`, and wire operator commands

**Files:**
- Modify: `hermes_cli/commands.py`, `cli.py`, `hermes_cli/cli_commands_mixin.py`
- Create/modify: `tests/cli/test_cli_{agents,agent}_command.py`

Read commands remain non-interrupting. Mutation uses typed actor, prepare-confirm, idempotency, and service only. Destructive interactive default is cancel; non-interactive requires an issued challenge, never boolean confirmation. `/stop` native behavior remains unchanged.

---

## Task 11: Extend gateway with explicit-admin and group-safe controls

**Files:**
- Modify: `gateway/run.py`, `gateway/slash_commands.py`, `gateway/slash_access.py`, `locales/en.yaml`
- Create: `tests/gateway/test_managed_agent_commands.py`
- Modify existing `/agents`, slash access, and bypass tests

Add generic explicit-admin helper that returns false when gating is disabled. Add `/agent` read bypass. Derive actor from `SessionSource`; group mutation needs scoped group admin + config opt-in. Use issued confirmation challenge; never reuse “always approve.” Denials do not lease/call provider and return stable recovery guidance.

---

## Task 12: Extend RPC and migrate Desktop routing after parity

**Files:**
- Modify: `tui_gateway/server.py`
- Modify: `apps/desktop/src/lib/desktop-slash-commands.ts`
- Modify: `apps/desktop/src/app/session/hooks/use-prompt-actions/utils.ts`
- Add corresponding Python/TypeScript tests

Add `agents.list|get|events|prepare_control|control`. Put blocking managed methods on RPC pool. Preserve `processes`. Add `/agent` to Desktop command table. After parity, route typed methods; fallback to `slash.exec` only when older backend returns method-not-found. No optimistic state mutation. Desktop destructive confirmation uses the same challenge protocol.

---

## Task 13: Add authenticated API and compact accessible dashboard

**Files:**
- Modify: `hermes_cli/web_server.py`
- Create: `tests/hermes_cli/test_web_server_managed_agents.py`
- Create: `web/src/pages/AgentsPage.tsx`, `web/src/lib/managed-agents.ts` and tests
- Modify: `web/src/App.tsx`, API/title modules/tests, `web/src/components/ConfirmDialog.tsx`

API: authenticated list/get/events/prepare-control/control; JSON-only; actor from verified principal; origin/CSRF checks for cookie auth; stable 401/403; single-use confirmation.

UI: responsive list/detail; all disabled/empty/loading/refreshing/refresh-failed/stale/provider-missing/auth/error/uncertain states; last-known-data banner; freshness/provenance; capability reasons; no color-only status; Cancel-first trapped destructive dialog; no dismissal while submitting; action-specific pending labels; `aria-live`; keyboard/screen-reader/narrow viewport tests.

```bash
cd web && npm run check
```

---

## Task 14: Wire durable lifecycle delivery and complete fake-provider E2E/docs

**Files:**
- Create: lifecycle subscriber module/tests at the existing notification integration seam selected after blast-radius inspection
- Create: `tests/integration/test_managed_runtime_e2e.py`
- Create: operator and provider-author docs; update slash/config references and sidebars

Append durable event before fanout; delivery failures append separate evidence and do not roll back control. Implement bounded transition/heartbeat delivery with no healthy tick spam.

E2E temp profile: plugin registration, add/attach, restart, reconcile owner, no-query stale, every state axis, controls/confirmation/idempotency/fence, event delivery failure, feature disable, legacy `/agents`.

Docs: quickstart, profile/config/admin setup, operator commands/errors, uncertainty rescue, migrations/rollback, troubleshooting/support bundle, provider API/version/ownership/redaction, standalone plugin template.

---

## Task 15: Build standalone structured Codex adapter repository

**Repository:** separate `hermes-managed-runtime-codex`; never vendor under Hermes core `plugins/`.

**Requirements:**
- provider API/Hermes compatibility metadata;
- logical aliases and operator allowlists only;
- structured sidecar/provider lifecycle events and operation IDs;
- bounded argv-based operations; no shell interpolation;
- tmux may supervise or accept bounded typed input, but pane/scrollback/prompt-marker/terminal-text parsing is never canonical state or outcome;
- honest capabilities; unavailable pause/cancel/stop remains false;
- strict redaction and failure injection;
- separate install/upgrade/rollback docs and test matrix across oldest/newest supported core API.

Canary uses a disposable runtime, not the live GBrain goal.

---

## Task 16: Run implementation review, CSO/security, and reality gate

Create deterministic artifacts under `artifacts/managed-agent-runtime/reviews/`: manifest, raw provider receipts, normalized findings, chair, security, reality gate. Distinguish raw model result bytes from wrapper/artifact bytes.

Adversarial tests: actor confusion, group gate, confirmation replay/mismatch, idempotency/lease races, timeout side effect continues, fence loss, provider unload, heartbeat takeover, event-loop stall, CSRF, redaction/support leaks, schema failure, rollback.

Fresh chair must emit PASS before deployment.

---

## Task 17: Axiom disabled deployment, canary, rollback, and soak

**Infra:** `/root/repos/axiom-infra`, active profile config via approved tooling, standalone plugin install, existing supervisor preserved.

Axiom ritual: git restore points; GBrain dependency traversal when available; blast radius; live gateway/cron/watchdog/dashboard/config baselines; exact rollback commands before mutation; typed graph/timeline evidence afterward.

Deploy exact reviewed versions disabled. Run doctor/support bundle and native probes. Enable one disposable agent. Verify CLI, Telegram, RPC/Desktop, API/dashboard, event delivery, idempotency, fencing, and ownership.

Failure injection: plugin disappears, stale heartbeat, gateway death/restart, duplicate confirmation, concurrent key, notification failure, timeout that keeps running, schema already migrated, feature disable. Rollback must leave runtime alive under fallback.

Soak at least 24 hours unless chair explicitly approves shorter evidence. Old supervisor may notify but cannot issue competing controls. Measure stale duration, reconciliation gaps, unknown outcomes, control latency, notification duplication, and recovery time. Live GBrain attach only after all gates pass.

---

## Task 18: Final verification and PR decomposition

Run repository-real Python/web/Desktop/docs/plugin gates and record exact outputs. Split delivery into independently green changes:

1. contracts/config/review provenance;
2. store/migrations/control primitives;
3. provider API/registry/fake;
4. onboarding/bootstrap/reconciler/services;
5. shared read surfaces;
6. controls/auth/RPC/API;
7. dashboard/docs/support/delivery;
8. standalone adapter;
9. Axiom evidence/deployment.

Each PR preserves native behavior. Production completion requires issue scope truth, deterministic receipts, implementation/security/reality/chair PASS, canary/rollback/soak evidence, and no remaining unaccepted P0/P1.
