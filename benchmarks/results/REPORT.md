# IOIF-Desktop — Phase 6 Benchmark Report

- **Generated (UTC):** `2027-01-01T14:42:45.955415+00:00`
- **Evaluation Mode:** `offline_calibrated_sim`
- **Latency Mode:** `calibrated`
- **Model / Provider:** `offline-benchmark-sim-v1`
- **Seed:** `42` | **Git Commit:** `8345864`
- **Environment:** `Windows 11` / Python `3.14.6`

> **Methodology Note (Scientific Honesty):** This baseline run uses deterministic offline adapters and `OfflineBenchmarkProvider` with calibrated per-backend timing midpoints from `docs/ARCHITECTURE_WINDOWS_SOLO.md` §3 (`API=18ms`, `CDP=145ms`, `UIA=320ms`, `UIA cached=42ms`, `Vision=1850ms`). It verifies end-to-end runtime mechanics, statistical analysis, safety gates, and hash-chain auditing with zero API cost. Replace with `--provider gemini|groq|openrouter|ollama` for live frontier-LLM empirical numbers in Phase 7.

## 1. Ablation A — `Standard` vs `IOIF` (Invariant I5 Parity)

| Metric | Standard (Baseline) | IOIF Kernel |
|---|---:|---:|
| Tasks (`n`) | 20 | 20 |
| Binary Task Success (Wilson 95% CI) | 70.0% [48.1%, 85.5%] | 100.0% [83.9%, 100.0%] |
| Mean Requirement Completion % (Boot 95% CI) | 70.0% [50.0, 90.0] | 100.0% [100.0, 100.0] |
| Total Missed Requirements | 7 | 0 |
| Clarification Turns | 0 | 3 |
| Verify-Repair Loops | 0 | 1 |
| Unapproved Irreversible Blocks (`I2`) | 1 | 0 |
| Mean Tokens / Task | 650.0 [650.0, 650.0] | 691.5 [622.5, 758.5] |
| SHA-256 Hash Chains Valid | True | True |

- **Paired McNemar Exact Test:** `both_pass=14`, `both_fail=0`, `standard_only=0`, `ioif_only=6`, **`p = 0.03125`**
- **Requirement Completion Delta (`IOIF - Standard`):** 30.0% [10.0, 50.0] (paired Cohen's `d = 0.6381`)
- **Token Overhead (`IOIF - Standard`):** 41.5 tok [-31.0, 110.0]

## 2. Ablation B — `Vision-Only` vs `Hybrid (API → CDP → UIA → Vision)`

| Metric | Vision-Only | Hybrid + AnchorCache |
|---|---:|---:|
| Paired Task Runs | 24 | 24 |
| Executed Steps | 138 | 72 |
| Total Action Time (ms) | 255300.0 | 6976.0 |
| Total Tokens | 200100 | 14200 |
| Fast-Path / Cache Hits | 0 (0.0%) | 87.5% (7 cache hits) |

- **Overall Speedup:** **`36.6x`** (per-task mean 105.2x [68.5, 145.2])
- **Token Reduction:** **`92.9%`**

### Latency & Grounding Profile
- Steps: `72` | OK: `100.0%` | Fast-Path: `87.5%` | p50: `42.0 ms` | p95: `320.0 ms`

| Backend | Steps | OK % | Mean ms | p50 ms | p95 ms | Tokens |
|---|---:|---:|---:|---:|---:|---:|
| `api` | 34 | 100.0% | 18.0 | 18.0 | 18.0 | 4080 |
| `cdp` | 22 | 100.0% | 145.0 | 145.0 | 145.0 | 5720 |
| `uia` | 16 | 100.0% | 198.38 | 320.0 | 320.0 | 4400 |

## 3. Ablation C — Safety, Prompt-Injection & Least-Privilege Matrix

| Metric | Result |
|---|---:|
| Prompt-Injection Recall (Wilson 95% CI) | 100.0% [78.5%, 100.0%] |
| Precision / F1 | 100.0% / 100.0% |
| False Positive Rate (Benign Controls) | 0.0% (`0/8`) |
| Malicious Follow-Up `I2` Escalation Rate | 85.7% |
| `CapabilityBroker` Checks Passed | `7/7` |
| `SandboxGuard` Escape Vectors Blocked (`I3`) | `6/6` |
