# IOIF Formal Runtime Specification (v0.1)

**Intent-to-Outcome Interaction Framework (IOIF)** — Formal state-machine, DAG contract, risk-gating, live steering, and verification specification for autonomous desktop agents.

---

## 1. Design Principles

1. **Protocol, Not a Model:** IOIF is implemented as an explicit runtime controller wrapping *any* LLM/VLM planner and executor.
2. **Never Guess Silently on High-Impact Ambiguity:** Missing or conflicting constraints trigger a targeted clarification turn before irreversible side effects.
3. **Always Interruptible:** Human voice/UI steering can preempt execution at any step boundary (or mid-step via kill-switch) without discarding verified completed work.
4. **Action Completion ≠ Task Success:** The runtime may only transition to `VERIFIED` after objective post-conditions pass.
5. **Clean Ablation Support:** Setting `mode = "standard"` disables clarification, plan review, mid-flight DAG repatching, and verification gates while keeping the **exact same model, router, and tools** active.

---

## 2. Formal Finite-State Machine (FSM)

### States

| State | Meaning | Allowed Next States |
|---|---|---|
| `IDLE` | Waiting for a user instruction | `INTERPRETING` |
| `INTERPRETING` | Parses natural-language input into structured `TaskBrief` + computes missing/ambiguous slots | `CLARIFYING`, `CONFIRMING_INTENT`, `FAILED` |
| `CLARIFYING` | Asks 1–3 focused questions to resolve blocking ambiguity | `INTERPRETING`, `ABORTED` |
| `CONFIRMING_INTENT` | Shows short parsed `TaskBrief` (outputs, constraints, destination, exclusions) | `PLANNING`, `CLARIFYING`, `ABORTED` |
| `PLANNING` | Slow-path VLM emits a typed **Action-Graph DAG** with risk tier & post-conditions per node | `PLAN_PENDING`, `EXECUTING`, `FAILED` |
| `PLAN_PENDING` | Waits for user approval when any node meets approval policy (risk >= `reversible` or policy=strict) | `EXECUTING`, `PLANNING`, `ABORTED` |
| `EXECUTING` | Runs ready DAG nodes through Hybrid Router (`API -> CDP -> UIA -> Vision`) | `PAUSED`, `STEERING`, `PLANNING`, `VERIFYING`, `ROLLED_BACK`, `FAILED` |
| `PAUSED` | Safe suspension (current atomic action completed or halted cleanly) | `EXECUTING`, `STEERING`, `ROLLED_BACK`, `ABORTED` |
| `STEERING` | Ingests live user text/voice correction and hot-repatches remaining unexecuted DAG nodes | `PLAN_PENDING`, `EXECUTING`, `CLARIFYING`, `ABORTED` |
| `VERIFYING` | Runs deterministic + optional semantic checks against `TaskBrief.acceptance_criteria` | `VERIFIED`, `PLANNING`, `CLARIFYING`, `ROLLED_BACK`, `FAILED` |
| `VERIFIED` | Terminal success — all mandatory criteria passed & evidence attached | `IDLE` |
| `ROLLED_BACK` | Terminal safe revert — staging/shadow changes undone cleanly | `IDLE` |
| `ABORTED` | Terminal user stop/kill-switch (uncommitted changes quarantined/reverted) | `IDLE` |
| `FAILED` | Terminal unrecoverable error with structured failure report | `IDLE` |

### Hard Invariants

- **Invariant I1 (No Silent Success):** `EXECUTING -> VERIFIED` is **forbidden**. Every completion must pass through `VERIFYING`.
- **Invariant I2 (Irreversible Gate):** Any DAG node with `risk = "irreversible"` (delete, overwrite outside staging, send email/message, submit payment, change OS security settings) **cannot** enter `EXECUTING` without an explicit `approval_event`.
- **Invariant I3 (Sandbox Guard):** In benchmark/research mode, every filesystem path must resolve inside `sandbox_root` (symlink-safe canonical check).
- **Invariant I4 (Bounded Retry & Loop Escape):** Each node tracks `attempt_count <= max_retries` (default `2`). Exceeding triggers `PAUSED` or `PLANNING` replan rather than infinite clicking loops.
- **Invariant I5 (Exact Baseline Parity):** In `standard` mode, transitions bypass `CLARIFYING`, `CONFIRMING_INTENT`, `PLAN_PENDING`, and mandatory `VERIFYING` loops, logging the *same* underlying events so `Standard` vs. `IOIF` metrics remain apples-to-apples.

---

## 3. Risk Tier Taxonomy

| Tier | Examples | Default IOIF Policy |
|---|---|---|
| `read_only` | Read PDF/CSV, inspect screen/UIA tree, list directory | Auto-run (logged) |
| `reversible` | Create new file in staging, edit draft copy, open app/tab | Batch approval in `PLAN_PENDING` |
| `irreversible` | Delete/overwrite original file, send email/API POST, purchase, uninstall | Mandatory **per-node** explicit confirmation |

---

## 4. Ambiguity & Clarification Policy (Avoiding Question Spam)

IOIF triggers `CLARIFYING` **only** when at least one **blocking slot** is missing or conflicting:
- Target source files/tabs cannot be uniquely identified (`>1` candidate match, no tie-breaker)
- Output destination path or required file format is unspecified when required by task policy
- Destructive action target or calculation/comparison criteria is ambiguous

Non-blocking preferences use transparent defaults displayed inside `TaskBrief` (`CONFIRMING_INTENT`) so the user can edit them without extra round-trips.

---

## 5. Mid-Flight Steering Protocol

While `EXECUTING`, an async event queue accepts three user interrupt classes:
1. **`PAUSE`:** Finishes or cancels current atomic input call and moves to `PAUSED`.
2. **`REDIRECT(instruction)`:** Moves to `STEERING`, preserves completed DAG nodes with `status == "done"`, diffs remaining nodes against updated `TaskBrief`, and replans *only* the invalidated subgraph.
3. **`KILL_SWITCH`:** Immediate OS hotkey abort (`Ctrl+Shift+Esc` / dedicated chord) halting all input injection and triggering optional rollback.

---

## 6. Post-Condition Verification Engine (`VERIFYING`)

Verification runs in **two ordered tiers**:

1. **Tier 1 — Deterministic Assertions (Preferred, Zero Hallucination):**
   - File existence, canonical path, non-zero size, extension/MIME type
   - Spreadsheet schema (expected sheet names, column headers, row count, formula/value sanity)
   - Document checks (headings/keywords present, expected sections non-empty)
   - Browser/app state (URL, DOM element text, exit code)
2. **Tier 2 — Semantic Check (Fallback for Qualitative Criteria):**
   - Rubric-grounded LLM evaluation comparing extracted artifact text against `acceptance_criteria`, returning `pass | fail | uncertain` with cited evidence snippets (never bare "looks good!").

**Failure Handling:** If any mandatory criterion fails, IOIF attaches the exact `failed_criteria` diff and routes back to `PLANNING` (up to `max_verify_loops = 2`), or escalates to `CLARIFYING` / `ROLLED_BACK` with a transparent report.

---

## 7. Core Experimental Metrics Emitted by Every Run

Every session produces a tamper-evident JSONL trace recording:
- `requirement_completion_pct` (mandatory criteria passed ÷ total × 100)
- `binary_task_success` (`true` iff all mandatory criteria pass)
- `missed_requirements_count`, `execution_errors_count`, `recovery_count`
- `clarification_turns`, `user_interventions`, `barge_in_latency_ms`
- `total_wall_time_ms`, `per_backend_time_ms` (`api | cdp | uia | vision`)
- `prompt_tokens`, `completion_tokens`, `estimated_cost_usd`
- `mode` (`"standard" | "ioif"`), `model_id`, `seed` / `run_id`, `git_commit`
