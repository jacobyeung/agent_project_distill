# Lane: `spatial_v2_v11/build_stage3_eval` — Build Ahead `G3` Gate Evaluator & Official 7-Benchmark Zero-Tool Spatial QA Harness

## Context
Orchard `4x H100` Stage-2 (`JOB_ID=177075`, `1,000` steps) is training right now (~3.85 hr). Parallel lane `build_stage3_core` is implementing `generate_zero_tool()`, `slot_intervention_mode=("none","shuffle","zero")`, `AuxSlotReadout`, and `train_stage3.py` in `spatial_v2/{config,native_slots,stage2_model,stage3_data,train_stage3}.py`. You are building the evaluation harnesses cleanly in NEW files with ZERO file overlap!

## Strict File Scope (Zero Overlap With `build_stage3_core`!)
ONLY create/edit these NEW files inside `/scratch/jjyeung/orch_home_distill/spatial_v2/`:
- `spatial_v2/eval_g3_gate.py`
- `spatial_v2/eval_7bench_qa.py`
- `spatial_v2/orchard_eval_qa_launch.sh`
- `spatial_v2/tests/test_stage3_eval.py`
- `bluesky_20261128/reports/inventory_7bench_eval_assets.md` (concise asset path inventory)
- NEVER edit `config.py`, `native_slots.py`, `stage2_model.py`, `train_stage2.py`, `train_stage3.py`, `stage3_data.py`, `work_nav_e2e_vla/`, or `work_vla_libero_s2/`!

## Exact Deliverables
1. **7-Benchmark & `R0-dev` / `dev_twins` Asset Path Inventory (Zero Broad NFS Scans!):**
   - Inspect ONLY exact known files/docs (`SPATIAL_V2_FINDINGS_AND_WINNERS.md`, `spatial_v2/dynamic_4d_schema.py`, `spatial_v2/fast_eval.py`, `work_bs4_counterfactual_slots/`, `/home/jjyeung/agent_project/AGENTS.md` or exact benchmark manifest paths referenced there, and `gcloud_orchard.sh storage ls` on known GCS prefixes) to locate exact paths on Trinity/Orchard/GCS for:
     - `R0-dev` QA split & `dev_twins` unseen counterfactual twins (28 rooms from `work_bs4_counterfactual_slots/`),
     - `VSI-5130`, `ReVSI-999`, `VSTI-450`, lineage-clean `ReSTI`, `DSI`, `Ego-Exo4D 2A/2B`, `HD-EPIC`.
   - Record exact paths, question counts, and any asset that needs GCS staging before Orchard 7-bench eval in `/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/inventory_7bench_eval_assets.md`.
2. **`spatial_v2/eval_g3_gate.py` (Single-Command `G3` Gate Evaluator):**
   - Cold-loads ONE sealed consolidated bundle (`--bundle-dir`, verifying `model_consolidated.safetensors` SHA-256, `da3_metric_exported == False`, `72/72` FP32 GDN, `WholeVisMask == 0.0` at eval, zero external tool calls).
   - Evaluates via `model.generate_zero_tool(..., slot_intervention_mode=...)` (with clean adapter fallback if running on a mock/tiny model in unit tests):
     1. **`R0-dev` direct zero-tool QA accuracy** (canonical MCQ exact-letter & numerical MRA scoring, paired delta vs `--baseline-preds-jsonl` for `B0`, gate `>= +3.0 pp`);
     2. **Unseen `dev_twins` counterfactual twins** (`both_twins_correct >= 80%`, `correct_flip`, `ordinary_non_twin` drop `<= 1 pp`);
     3. **Paired `slot_shuffle_drop`** (exact same questions evaluated with `slot_intervention_mode="none"` vs `"shuffle"`, gate `>= 10.0 pp`);
     4. **Optional geometry non-regression call-through** (`--run-geom-eval` calling `fast_eval.py` on `K1-heldout` + `Hab90`) and batch-1 p95 latency check (`<= 150 ms`).
   - Emits per-question JSONL predictions + one machine-readable `g3_gate_receipt.json` with exact `PASS`/`FAIL` per sub-gate and sealed bundle SHA-256.
3. **`spatial_v2/eval_7bench_qa.py` + `spatial_v2/orchard_eval_qa_launch.sh`:**
   - Single-checkpoint, zero-tool official evaluator supporting all 7 benchmarks (`vsi5130`, `revsi999`, `vsti450`, `resti_clean`, `dsi`, `egoexo4d_2ab`, `hd_epic`), with `--benchmarks all|comma_list`, `--shard-idx`/`--num-shards` for clean multi-GPU parallel eval across `4x H100` on Orchard, plus a `--merge-shards` subcommand emitting exact combined per-benchmark & per-category tables!
   - Implements canonical answer extraction & scoring:
     - Multiple-choice (`A`/`B`/`C`/`D`/etc., strict canonical parser without leaking gold);
     - Numerical QA (standard VSIBench **Mean Relative Accuracy (MRA)** over `C = {0.50, 0.55, ..., 0.95}` thresholds, matching official VSIBench scoring!);
     - Strict zero-tool assertion (fails if output or harness invokes external tools or `<tool_obs>`), immutable sealed bundle SHA-256 header in every shard & merged receipt, and lineage-clean exclusion enforcement for `ReSTI` / all benchmarks!
   - `orchard_eval_qa_launch.sh`: `4x H100` Orchard launcher running 4 parallel GPU shards (`CUDA_VISIBLE_DEVICES=0..3`) over a sealed consolidated bundle staged on `/tmp`, merging shards, and uploading receipts to GCS (fail-closed, `bash -n` PASS!).
4. **Tests & Verification (`trinity-2-28.ib`, `CUDA_VISIBLE_DEVICES=""`):**
   - Write `spatial_v2/tests/test_stage3_eval.py` covering:
     - Canonical MCQ parser & VSIBench MRA numerical scorer (edge cases: ties, decimals, percentages, refusals, malformed outputs -> 0);
     - `eval_g3_gate.py` end-to-end on synthetic `R0-dev` + `dev_twins` + `slot_shuffle_drop` with a mock `generate_zero_tool` model verifying exact `PASS` & `FAIL` threshold logic;
     - `eval_7bench_qa.py` 2-shard split + `--merge-shards` exact equivalence with 1-shard run, bundle SHA-256 mismatch fail-closed check, and zero-tool assertion;
     - `bash -n /scratch/jjyeung/orch_home_distill/spatial_v2/orchard_eval_qa_launch.sh`.
   - Sync ONLY your 4 new files in `spatial_v2/` to `trinity-2-28.ib` via `.ib` tar pipe and run `/scratch/jjyeung/envs/p1cpu/bin/python -m pytest -q /scratch/jjyeung/orch_home_distill/spatial_v2/tests/test_stage3_eval.py` (`CUDA_VISIBLE_DEVICES=""`) until 100% PASS.
   - Report back in <= 15 lines with created files, pytest pass count, and the key gaps from `inventory_7bench_eval_assets.md`.

## Hard Constraints
- NEVER run `find`, `du`, `ls -R`, `grep -r`, or bare `rg` over `/home` or `/data*` (exact paths or `-maxdepth 1..2` inside one named subdir only!).
- NEVER edit `config.py`, `native_slots.py`, `stage2_model.py`, `train_stage2.py`, `train_stage3.py`, `stage3_data.py`, `work_nav_e2e_vla/`, or `work_vla_libero_s2/`.
- NEVER run `rm`, `rmdir`, `unlink`, or any file deletion.
- NEVER run Git commands.
- NEVER touch GPUs on `trinity-2-28`.
