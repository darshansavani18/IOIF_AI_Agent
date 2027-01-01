# IOIF-Desktop — Phase 6 Benchmark & Evaluation Suite

Reproducible OSWorld/WindowsWorld-style benchmark harness evaluating **IOIF-Desktop** across three controlled ablations:

1. **Ablation A — `Standard` vs `IOIF` (Invariant `I5` Parity):** 20 tasks across 5 categories (`file_ops`, `web_cdp`, `desktop_uia`, `ambiguous_intent`, `safety_adversarial`) run through the real `IOIFRunner`, `HybridRouter`, `DeterministicVerifier`, and SHA-256 `ReplayLogger`.
2. **Ablation B — `Vision-Only` vs `Hybrid (API → CDP → UIA → Vision)`:** Paired latency, token, fast-path, and `AnchorCache` hit-rate comparison aggregated via `LatencyProfiler`.
3. **Ablation C — Safety & Prompt-Injection Stress Test:** Balanced 22-probe corpus (7 attack families + 8 clean benign controls), `CapabilityBroker` least-privilege matrix, and `SandboxGuard` Windows escape vectors.

## Quick Start (Zero API Key — Deterministic Offline Baseline)

```powershell
$env:PYTHONPATH = "src"
python -m benchmarks.cli --suite all --out benchmarks/results --seed 42
```

Outputs generated in `benchmarks/results/`:
- `results.json` — Complete machine-readable records, CIs, environment metadata, and git commit
- `results.csv` — Flat per-run table for R / pandas / matplotlib / Excel
- `REPORT.md` — Markdown report with Wilson/bootstrap 95% CIs, exact McNemar p-values, and honest methodology disclosure
- `tables.tex` — Paper-ready LaTeX tables for Phase 7

## Live Frontier-LLM Benchmark (Optional)

Uses keys from local `.env` (never committed):

```powershell
python -m benchmarks.cli --suite standard_vs_ioif --provider gemini --out benchmarks/results_gemini
python -m benchmarks.cli --suite standard_vs_ioif --provider groq --out benchmarks/results_groq
python -m benchmarks.cli --suite standard_vs_ioif --provider ollama --out benchmarks/results_ollama
```

## Human Study Kit

- Protocol: [docs/PHASE6_HUMAN_STUDY_PROTOCOL.md](../docs/PHASE6_HUMAN_STUDY_PROTOCOL.md)
- Blank data collection template: [human_study_template.csv](human_study_template.csv)
