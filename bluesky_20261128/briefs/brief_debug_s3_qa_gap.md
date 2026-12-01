# Lane: `spatial_v2_v11/debug_s3_qa_gap` — why does the sealed Spatial-V2 checkpoint answer spatial questions like the plain backbone, and what would fix it?

Workspace: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/` (relative paths resolve here). You run on `trinity-2-18`. Record times with `TZ=America/New_York date`.

## Why this matters

The campaign's goal is ONE checkpoint, "Spatial-V2 v1.1", that beats two baselines on six zero-tool spatial question-answering benchmarks and is then fine-tuned for robot manipulation and navigation. `B0` is the plain Qwen3.5-9B backbone. `B1` is a naive spatial-QA fine-tune of the same backbone (called `m544`, a step-544 export). The checkpoint was sealed tonight after its third training stage and evaluated. It does not meet the goal:

| Benchmark (questions) | New | `B0` bar | vs `B0` | `B1` bar | vs `B1` |
|---|---|---|---|---|---|
| `vsi5130` (5,130) | 51.11 | 51.05 | tie | 63.57 | −12.46, loss |
| `revsi999` (999) | 44.46 | 44.59 | tie | 44.93 | tie |
| `vsti450` (450) | 59.82 | 58.29 | tie | 52.16 | +7.66, win |
| `dsi` (1,000) | 39.36 | 44.10 | −4.74, loss | 41.80 | tie |
| `egoexo4d_2ab` (205) | 30.06 | 25.59 | tie (wide interval) | 26.93 | tie |
| `dev_twins` (1,081) | 53.59 | 26.97 | +26.62, win | 29.66 | +23.93, win |

Bars are the higher of each baseline's banked and rebuilt-environment reading; labels come from paired bootstrap intervals (`reports/receipt_orchard_eval_s3_v11_6bench.md`, tables in `logs/s3_v11_final_eval6/analysis_out.md`). In short: on the largest benchmark the new model sits exactly at the plain backbone while the naive fine-tune gains 12.5 points; it loses 4.7 points to the plain backbone on `dsi`; its one clear gain is on `dev_twins`, a development set whose 30 scenes were excluded from the last stage's QA data but were seen by an earlier stage's geometry training.

About 30 GPU-hours of fine-tuning (navigation 7 h, manipulation 22 h) are queued on this checkpoint, and the campaign's rule is that every claim uses the same single checkpoint. If the QA shortfall has a fixable cause, the last training stage will be redone and those fine-tunes must start from the new checkpoint, so they are on hold until you report. The 4-GPU slot is busy with baseline runs for about the next 12 hours; that is your window.

## What is known (verify before relying on it)

- Stage-3, the last training stage (Orchard job `178221`, receipt `reports/receipt_orchard_s3_v11_final.md`, small files in `logs/s3_v11_final/`, launcher `orchard_stage3_launch.sh` and trainer `train_stage3.py`, data code `stage3_data.py` under `/scratch/jjyeung/repo_distill_push/spatial_v2/`): 600 steps, 30 warmup steps, base vision frozen with a small vision LoRA (857,088 parameters), 4,641 QA rows (the "E05" set with the 30 `dev_twins` scenes removed) plus 1,547 geometry-replay samples (25%), an auxiliary slot read-out, whole-visual-input masking at rate 0.25. Loss 50-step means 2.91 → 2.33 → 2.35: it fell in the first half and stayed flat in the second. Parent: the Stage-2 bundle (`reports/receipt_orchard_s2_v11_full1000.md`).
- Evaluation (`reports/receipt_orchard_eval_s3_v11_6bench.md`, launcher mode `eval_qa`, code `eval_7bench_qa.py`): the bundle builds its own prompts and answers directly, greedy, at most 32 new tokens; 435 multiple-choice answers hit the 32-token limit (311 on `vsi5130`) and were still parsed to a letter; 159 answers on `dev_twins` did not parse; no empty answers. `B0` was evaluated with the standard chat template and a prefilled answer tag at 32 tokens; `B1` free-form at up to 256 tokens.
- `B1`/`m544`: what survives about how it was trained is in `reports/m544_recovery_read_20261130.md`, the design record `/data2/jjyeung/agent_project_data/distill_design/SPATIAL_V2_FINDINGS_AND_WINNERS.md` (search it with `rg -n`; do not read it end to end) and the `m544/artifact.json` member of its GCS export.
- Per-question predictions for all arms are on disk: new model under `logs/s3_v11_final_eval6/`; baselines as listed in the scoring receipt.

Nobody has looked at why. Candidate explanations, none tested: the last stage's QA training barely changed the language model's behaviour (too few steps, too low a learning rate, too few trainable parameters, the QA loss swamped by other terms); the prompt or answer format at evaluation differs from the format the stage trained on, so what it learned does not show; the QA data or its targets differ from what `m544` used; masking or replay settings hurt; the earlier geometry stage moved the model away from the backbone in a way that costs `dsi`. The `dev_twins` gain may be real geometric skill, familiarity with those 30 scenes, or both.

## How to work

Write each hypothesis down with the observation that would refute it BEFORE testing it, and order tests by cost.

1. **Files only (no cluster).**
   - Per-category tables for `B0`, `B1` and the new model on each benchmark: where does `B1`'s `vsi5130` gain live, and what does the new model do in those categories? Where does the `dsi` loss live?
   - Agreement: on each benchmark, how often is the new model's answer identical to `B0`'s, and to `B1`'s? Near-identity with `B0` on `vsi5130` would mean the last stage changed little there. Compare answer distributions (letter frequencies, numeric magnitudes and units, typical length, what the 435 truncated answers look like before parsing).
   - The Stage-3 training log (`train_log.jsonl`, `run_summary.json`): each loss term over time, the learning-rate schedule, which parameter groups were trainable and their sizes, samples seen per QA row (effective epochs), gradient norms. Set these beside what is recorded for `m544`.
   - Training format versus evaluation format: reconstruct from `stage3_data.py` exactly how a QA training sample is rendered (system text, question wording, image and slot tokens, answer target) and from `eval_7bench_qa.py` exactly what the bundle is asked at evaluation. List every difference. Do the same for how `m544` was trained and evaluated as far as records allow.
   - `dev_twins`: split the gain by category and by whether a question's scene was among those seen by the geometry stage, if the files allow it; note the category where the new model gets 0% (`motion_yaw_reversal` both-twins).
2. **Tests that need a GPU are not yours to run.** For each one that would decide between surviving hypotheses, prepare the exact 1-GPU `general` job (at most 1 hour, new GCS prefix under `gs://cmu-gpucloud-jjyeung/spatial_v2/eval7/debug_s3_qa_gap/`), with a self-checking dry run, and say what each outcome would mean. Examples: the Stage-2 bundle on a fixed slice of `vsi5130` (did the last stage move QA at all?); the sealed checkpoint under the training-time prompt format, if that differs. The orchestrator schedules them.
3. **Propose the fix.** If the cause is in training, specify the changed Stage-3 run exactly (settings, expected duration on 4 H100s at the measured 13.9 s/step, what its log should show by step 100 if the change works). If it is in evaluation format, specify the change and why it is the correct format rather than the better-scoring one.

## Rules for any proposed change
- No setting may be chosen because it scores better on these six benchmarks. Justify changes by consistency between training and evaluation, by parity with how the baselines were trained, or by training-side evidence; where a choice between options needs data, name a development check that does not use the six benchmarks' answers (the repository has a 100-question `R0-dev` set referenced by `spatial_v2/eval_g3_gate.py`; say whether its items and a `B0` reference exist).
- Do not answer, re-answer or hand-grade any benchmark question. Analyse the stored predictions with the official scorer only.

## Resources and limits
- No GPU jobs and nothing on `general` or `advanced`. CPU-only `preempt` jobs of at most 30 minutes are allowed if a check needs the cluster environment (at most 2 at a time).
- No Git. No deletions of any kind (queue a `- [ ]` row in `/home/jjyeung/agent_project/agent/PENDING_USER_COMMANDS.md`). No edits under `/scratch/jjyeung/repo_distill_push` or to existing workspace files; new files under `logs/debug_s3_qa_gap/` and `stage/debug_s3_qa_gap/`. Zero writes on Orchard `/project` or `/home`. Plain `ssh orchard` (no custom ControlPath), at most 2 sessions, one poll a minute. GCS only through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`; no weight downloads to Trinity (`/scratch` here has about 30 GB free).
- Never touch any job you did not submit.
- If the orchestrator messages you mid-run, answer and continue. If two attempts at the same step fail for the same reason, record it and move on.

## Deliverable
`reports/debug_s3_qa_gap.md`, written as you go so a partial run still leaves a record: question; each hypothesis with its refuting observation, the test and the result; the tables that decided it (paths); rejected explanations and why; the proposed fix with exact settings; the prepared GPU tests with commands; risks; what remains uncertain. When done, copy it to `/data2/jjyeung/agent_project_data/distill_design/DEBUG_S3_QA_GAP_20261201.md` (one small file, plain `cp`) and append one line for it to `/data2/jjyeung/agent_project_data/distill_design/INDEX.md` in the style of the lines already there.

## Report (at most 20 lines)
The cause as far as the files establish it, or the surviving hypotheses ranked with what each predicts; the decisive evidence with paths; the proposed fix (exact change, cost) and what would confirm it early; the prepared GPU tests; what you could not determine.
