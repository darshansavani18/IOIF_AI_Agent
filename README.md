# IOIF-Desktop (Windows-First, Solo Flagship Roadmap)

An open, model-agnostic, interruptible **hybrid desktop automation runtime** for **Windows 10/11**, with the **Intent-to-Outcome Interaction Framework (IOIF)** built natively into the execution kernel.

> **Core Thesis:** Rather than training a new frontier model from scratch, this project builds a **Skydive-class, low-latency, hybrid Windows agent runtime** (Programmatic/API + Windows UI Automation + Vision/HID fallback) governed by a formal **IOIF state-machine & DAG verification kernel** — enabling both real-world task delegation and controlled empirical comparisons (`Standard` vs. `IOIF` on the exact same model).

---

## Target Architecture (Windows-First, Solo-Friendly)

To keep a solo build genuinely shippable without drowning in low-level boilerplate too early, the project uses a **Python-first core** (fast iteration, rich AI/data ecosystem) with a **thin native overlay later** (Tauri/Rust or PySide6):

```text
Layer 1  Overlay & Voice HUD        (Phase 4: Tauri + React OR PySide6, streaming ASR + VAD, kill-switch)
Layer 2  IOIF Runtime Kernel        (Phase 1 & 3: Formal FSM + Action-Graph DAG + Steering + Verifier)
Layer 3  Dual-Speed Router          (Phase 3: Fast path UIA/API/cached anchors  |  Slow path VLM planner)
Layer 4  Windows Perception/Action  (Phase 2: Playwright/CDP + Office/FS/Shell + Win UIA + DXGI/HID)
Layer 5  Safety & Replay Engine     (Phase 1 & 5: Windows Sandbox/VM + Shadow Undo + JSONL/Video Replay)
```

---

## Current Status — Phase 1 Foundation

- [x] `docs/ARCHITECTURE_WINDOWS_SOLO.md` — Windows-first solo engineering decisions & realistic 12-month pacing
- [x] `docs/IOIF_FORMAL_SPEC.md` — Formal IOIF finite-state machine, DAG execution & verification contract
- [x] `schemas/ioif_state.schema.json` — Machine-validated JSON Schema for Tasks, Plans, Steering & Verdicts
- [x] `src/ioif/` (`models.py`, `fsm.py`, `errors.py`) — Strict Pydantic v2 models + async 14-state IOIF FSM enforcing invariants `I1`–`I5`
- [x] `src/safety/sandbox.py` — Canonical Windows-safe `SandboxGuard` (traversal, sibling prefix, device/UNC, NTFS ADS, symlink/junction escape checks)
- [x] `src/replay/logger.py` — Async-safe, SHA-256 hash-chained JSONL `ReplayLogger` + `verify_chain()` tamper detector
- [x] `src/providers/` (`base.py`, `gemini.py`) — Model-agnostic `ModelProvider` protocol + async `GeminiProvider` adapter
- [x] `tests/` — `pytest` suite covering schema validation, FSM matrix, invariants `I1`–`I5`, sandbox escapes, replay tampering, and Gemini mock transport
- [x] `src/actions/` (`base.py`, `api_fs.py`) — Unified `ActionBackend` protocol + sandboxed programmatic FS/JSON/CSV backend
- [x] `src/router/hybrid.py` — `HybridRouter` (`API -> CDP -> UIA -> Vision` priority + fallback + steering-preemptible DAG runner)
- [x] `src/ioif/verifier.py` — Tier-1 `DeterministicVerifier` (`exists`, `size`, `extension`, `contains`, `not_contains`, `regex`, `json_keys`, `csv_columns`, `min_csv_rows`)
- [x] `src/ioif/` (`planner.py`, `runner.py`, `cli.py`) — Model-agnostic JSON interpreter/DAG planner, end-to-end `standard` vs `ioif` runner (with clarification, approval, and verify-repair loops), and side-by-side CLI demo (`--dry-run` or live Gemini)
- [x] `src/actions/` (`cdp.py`, `uia.py`, `vision_hid.py`) + `src/perception/diff.py` — Full 4-tier Hybrid Action Bus (`API -> CDP -> UIA -> Vision`) with host/window allowlists, live-input safety gate, and UIA/frame diff helpers
- [x] `src/actions/` (`live_cdp.py`, `live_uia.py`, `live_vision_hid.py`) — Lazy live Windows adapters (Playwright session, `pywinauto` UIA COM bridge, `mss` capture, zero-dep Win32 `SendInput` via `ctypes`)
- [x] Phase 3 — `src/ioif/semantic_verifier.py` (Tier-2 rubric verifier + `TwoTierVerifier`), `src/router/anchor_cache.py` (Dual-Speed UIA anchor cache), and `src/ioif/steering.py` (`apply_redirect` mid-flight DAG repatching)
- [x] Phase 4 — `src/overlay/` (`hud_state.py`, `voice.py`, `hotkey.py`, `pyside_hud.py`, `web_gui.py`, `web_ui.html`) — Interactive localhost Browser Control Center GUI, UI-agnostic HUD snapshot + highlight box, streaming voice barge-in steering, global kill-switch (`Ctrl+Shift+Esc`), and lazy PySide6 overlay
- [x] Phase 5 — `src/safety/capabilities.py` (HMAC-SHA256 `CapabilityBroker` & least-privilege tokens), `src/safety/injection_guard.py` (prompt-injection scanner, Unicode smuggling stripper & untrusted-data quarantine), and `src/router/profiler.py` (`LatencyProfiler` per-backend p50/p95/fast-path metrics)
- [x] Phase 6 — `src/benchmarks/` (`tasks.py`, `fixtures.py`, `stats.py`, `harness.py`, `report.py`, `cli.py`) + `benchmarks/` (`README.md`, `human_study_template.csv`, `results/`) + `docs/PHASE6_HUMAN_STUDY_PROTOCOL.md` — 20-task OSWorld/WindowsWorld-style suite, `Standard vs IOIF` (Invariant `I5` parity), `Vision vs Hybrid`, safety/prompt-injection stress test, Wilson/bootstrap CIs, exact McNemar test, Markdown/LaTeX/CSV/JSON exports (`ioif-bench`)
- [ ] Next: Phase 7 — Live frontier-LLM runs, human study execution, public GitHub release & arXiv paper

---

## Project Layout (Planned Full Structure)

```text
ioif-desktop-os/
  docs/
    ARCHITECTURE_WINDOWS_SOLO.md   # Windows-first solo stack & milestones
    IOIF_FORMAL_SPEC.md            # Formal FSM, risk tiers, steering & verification rules
  schemas/
    ioif_state.schema.json         # JSON Schema (Draft 2020-12) runtime contract
  src/
    ioif/                          # FSM kernel, DAG scheduler, ambiguity gate, verifier
    perception/                    # Windows UIA reader, DXGI/mss capture, diffing
    actions/                       # Playwright/CDP, FS/Office/Shell, Win32 HID fallback
    router/                        # Hybrid API -> UIA -> Vision + dual-speed routing
    safety/                        # Sandbox boundary guard, capability tokens, rollback
    replay/                        # Structured event/trace logger & video recorder
    overlay/                       # Floating always-on-top HUD + voice steering
  benchmarks/                      # Containerized/VM Windows task suites & rubrics
  tests/                           # pytest unit, safety & state-machine tests
  README.md
```

---

## Safety Rule
Never test autonomous file, shell, or GUI actions directly on personal accounts, emails, passwords, or critical folders. Always run inside **Windows Sandbox / Hyper-V VM** or a strict staging directory with synthetic dummy data.
