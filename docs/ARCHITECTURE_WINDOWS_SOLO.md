# Windows-First Solo Engineering Architecture

This document locks in practical engineering decisions so a **single developer on Windows 10/11** can realistically ship a **Skydive-class, IOIF-native desktop agent** without stalling on cross-platform abstractions or premature rewrites.

---

## 1. Strategic Solo Rules

1. **Windows 10/11 Only (First):** Drop macOS AX and Linux AT-SPI until the Windows runtime, IOIF kernel, and benchmark results are finished and published.
2. **Python Core First, Native HUD Later:** Write the FSM, router, UIA bridge, Playwright bridge, verifier, and replay engine in **Python 3.11+**. Only add a native **Tauri/Rust** floating overlay in Phase 4 (and rewrite *only* hot capture/UIA paths in Rust if profiling proves Python is the bottleneck).
3. **One Contract Between Everything:** Every planner, executor, UI widget, logger, and benchmark evaluator speaks **`schemas/ioif_state.schema.json`**.
4. **Always Keep a Baseline Switch (`mode = standard | ioif`):** Every capability you build must remain cleanly testable with IOIF turned off (same base model, same tools, same PC) for scientifically valid comparisons.

---

## 2. Recommended Windows Tech Stack

| Layer | Solo-Recommended Choice | Why (Windows + Solo) |
|---|---|---|
| **Core Language** | Python `3.11+` + `pydantic` v2 | Fast iteration, strict typed contracts, best AI SDK support |
| **Semantic OS Tree** | `pywinauto` (`uia` backend) / `uiautomation` (COM) | Direct Windows UI Automation tree — exact controls, names, bounding boxes |
| **Screen Capture** | `dxcam` (DXGI Desktop Duplication) or `mss` fallback | Low-latency GPU-friendly Windows frame capture |
| **HID Input Fallback** | `pywin32` / `SendInput` (via `ctypes` or `pydirectinput`) | Reliable native Windows mouse/keyboard events |
| **Browser Automation** | `playwright` (Chromium / Edge via CDP) | Fast, DOM-accurate, far less fragile than pixel clicking |
| **Office / File / Shell** | `openpyxl`, `python-docx`, `pypdf`, `pandas`, PowerShell/COM | Exact programmatic reads/writes (used when hybrid router selects API path) |
| **Model Interface** | Pluggable adapter (`OpenAI` / `Gemini` / `Claude` / local `Ollama` / `vLLM`) | Swappable fast grounding model + slow reasoning planner |
| **Isolation & Undo** | Windows Sandbox / Hyper-V VM snapshots + shadow staging dir | Instant clean-state reset between benchmark runs |
| **Overlay HUD (Phase 4)** | `PySide6` (fastest solo) or `Tauri` (React + Rust, lighter/slicker) | Transparent always-on-top bar, bounding-box preview, global kill-switch |
| **Streaming Voice (Phase 4)** | `faster-whisper` + `silero-vad` (local) or streaming cloud ASR | Barge-in speech interruption (*"Wait, use Q2 instead!"*) |
| **Testing & Replay** | `pytest`, JSONL structured traces, `ruff`, `mypy` | Reproducible debugging & paper-grade experiment logs |

---

## 3. Hybrid Action Routing Priority

To achieve **Skydive-class speed and reliability**, the executor routes every sub-goal using the highest-reliability backend available:

1. **Programmatic / File / API / MCP Backend** *(fastest, ~5–100 ms, exact)* — file ops, PDF/CSV/Excel/DOCX, PowerShell, structured APIs.
2. **Browser CDP / Playwright Backend** *(fast, ~50–300 ms, DOM-accurate)* — web apps, forms, downloads, tab navigation.
3. **Windows UI Automation (UIA) Backend** *(medium, ~150–600 ms, semantic)* — native desktop apps (Notepad, Explorer, Office UI, settings, legacy tools).
4. **Vision + Coordinate Grounding + HID Fallback** *(slowest, ~1–4 s, universal)* — custom canvas apps, unlabelled icons, remote windows, fallback when UIA fails.

*Every action records which backend executed, latency in ms, token cost, and success/retry status.*

---

## 4. Dual-Speed Cognitive Loop (Latency Reduction)

Instead of calling a large slow VLM for every single click:

- **Slow Path (Planner VLM):** Invoked at task start, during clarification, on screen mismatch/error, or on mid-flight user steering. Produces a typed **Action-Graph DAG** with expected post-conditions.
- **Fast Path (Deterministic + Small Grounding Model):** Executes consecutive known steps, caches UIA control locators, batches micro-actions, and sends **state diffs** (only changed controls/regions) instead of full trees/screenshots.

---

## 5. Solo 12-Month Milestone Map

| Phase | Months | Deliverable Gate ("Done" Criteria) |
|---|---|---|
| **P1: Spec & Harness** | M1–M2 | Formal IOIF spec + JSON Schema + Python FSM + Replay logger + VM snapshot runner |
| **P2: Hybrid Bus** | M3–M4 | Unified tool bus (FS/Office + Playwright + Win UIA + DXGI/HID) + Hybrid Router |
| **P3: Dual-Speed + IOIF** | M5–M6 | Action DAG, ambiguity gate, risk-tier approvals, mid-flight steering, post-condition verifier |
| **P4: Overlay & Voice** | M7–M8 | Always-on-top HUD, element highlight box, voice barge-in (`VAD + ASR`), rollback/undo, kill-switch |
| **P5: Speed & Security** | M9–M10 | Grounding optimization (optional LoRA fine-tune on open VLM), capability broker, prompt-injection tests |
| **P6: Benchmarks & Study** | M11 | OSWorld/WindowsWorld-style suite + ablation (`Vision vs Hybrid`, `Standard vs IOIF`) + human study |
| **P7: Release & Paper** | M12 | Public GitHub + installer + demo video + empirical paper (arXiv / CHI / UIST / NeurIPS D&B) |

---

## 6. Windows Hardware Notes (Solo Realistic Setup)

- **Recommended Dev PC:** 16–32 GB RAM (32 GB makes Hyper-V/VMs much smoother), modern multi-core CPU, SSD (100+ GB free for VM images & replay videos).
- **No expensive GPU required early on:** Run cloud VLM APIs for Phases 1–4. Rent cloud GPU hours only in Phase 5 if you decide to LoRA fine-tune a compact grounding model (e.g., 3B–7B vision model).
