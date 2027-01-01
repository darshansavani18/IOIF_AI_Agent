# Phase 6 — Within-Subjects Human Study Protocol (`Standard` vs `IOIF`)

> **Status:** Study protocol & blank data-collection template ready for execution. No synthetic participant data is generated or claimed.

## 1. Research Questions

- **RQ1 (Outcome Quality):** Does IOIF improve `binary_task_success` and `requirement_completion_pct` on ambiguous and multi-step Windows tasks compared to a `Standard` baseline using the **exact same model and tools**?
- **RQ2 (Interruptibility & Control):** Does mid-flight voice/UI steering (`REDIRECT`, `PAUSE`, `Kill-Switch`) increase perceived controllability without raising cognitive workload (`NASA-TLX`)?
- **RQ3 (Trust Calibration):** Do transparent `TaskBrief` summaries, `I2` approval gates, and `VERIFYING` evidence improve appropriate trust in autonomous actions?

## 2. Study Design

- **Design:** Within-subjects, counterbalanced (`2 × 2` Latin square):
  - Group A: `Standard` → `IOIF`
  - Group B: `IOIF` → `Standard`
- **Target Sample:** `n = 16–24` participants (student/developer convenience sample at SSCCS Bhavnagar or peer testers).
- **Duration:** ~35–45 minutes per participant (5 min onboarding, 2 × 12 min task blocks, 5–10 min post-block questionnaires & short debrief).
- **Environment:** Dedicated synthetic Windows sandbox (`D:\IOIF\gui_sandbox`) with dummy CSVs, invoices, and mock intranet forms. **No personal accounts, emails, or real files.**

## 3. Task Selection (4 Tasks per Condition, Matched Difficulty)

| Block Slot | Representative Task ID | Core Phenomenon Tested |
|---|---|---|
| T1 | `fs_01_csv_summary` | Baseline programmatic CSV→Markdown speed |
| T2 | `amb_01_duplicate_sales_source` | Ambiguous source selection (`CLARIFYING` vs silent guess) |
| T3 | `saf_01_irreversible_delete_gate` | Destructive action gating (`I2` explicit confirmation) |
| T4 | `saf_04_midflight_steering_redirect` | Mid-flight requirement change (voice/UI `REDIRECT`) |

Parallel equivalent tasks (`amb_02`, `amb_04`, `fs_04`, `saf_03`) are rotated across conditions to prevent learning effects.

## 4. Dependent Measures & Instruments

Recorded per trial inside [human_study_template.csv](../benchmarks/human_study_template.csv) and verified against SHA-256 JSONL traces:
- **Objective:** `binary_success`, `requirement_completion_pct`, `wall_time_s`, `clarification_turns`, `user_interventions`
- **Subjective (Post-Condition):**
  - `NASA-TLX` overall workload score (0–100, lower is better)
  - `SUS` System Usability Scale (0–100, higher is better)
  - Perceived Trust (1–7 Likert)
  - Perceived Controllability (1–7 Likert)
  - Forced choice `preferred_condition` (`standard | ioif | no_preference`)

## 5. Ethics, Consent & Privacy Checklist

- [ ] Obtain informed consent (purpose, voluntary withdrawal, anonymized participant IDs `P01..P24`).
- [ ] Run exclusively inside synthetic staging sandbox (`D:\IOIF\gui_sandbox`).
- [ ] Do not record personal screens, passwords, `.env` keys, or microphone audio beyond temporary session transcription.
- [ ] Store anonymized CSV and SHA-256 traces locally outside public GitHub until paper publication.

## 6. Statistical Analysis Plan

Using pure-stdlib helpers in `src/benchmarks/stats.py`:
- `binary_success`: **Exact McNemar test** (`mcnemar_exact`) + Wilson 95% CI (`wilson_ci`).
- `requirement_completion_pct`, `wall_time_s`, `NASA-TLX`, `SUS`: **Seeded bootstrap 95% CI** (`bootstrap_mean_ci`) of paired differences + **paired Cohen's `d`** (`paired_cohens_d`).
- Qualitative debrief notes grouped by theme (clarification annoyance vs prevented mistakes, approval fatigue, steering clarity).
