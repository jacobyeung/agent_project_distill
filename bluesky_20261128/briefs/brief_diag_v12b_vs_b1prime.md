# Lane: `spatial_v2_v11/diag_v12b_vs_b1prime` — why the matched control beats the Spatial-V2 candidate on the development set, and what fixes it

Workspace: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/` (relative paths resolve here). You run on `trinity-2-18`. Record times with `TZ=America/New_York date`.

## Why

The campaign's goal is one Spatial-V2 checkpoint (Qwen3.5-9B backbone, geometry trained in, no external perception at inference) that beats the plain backbone B0 and a naive spatial-QA fine-tune B1 on six question-answering benchmarks, and also acts (LIBERO, R2R-CE navigation). The matched control B1′ exists to answer one objection: "the question-answering gain comes from the 7,289 training rows, not from the geometry stages". B1′ is the plain backbone trained on the same rows with matched samples, frames, prompts and schedule.

Its first development-set reading came in at 03:32 ET today and it goes against us. Like with like (the trained prompt, greedy decoding, 32 tokens) on R0-dev, 2,169 questions:

| | micro | macro |
|---|---|---|
| Spatial-V2 candidate v1.2b (unsealed) | 50.55 | 49.53 |
| matched control B1′, primary protocol | 52.83 | 52.60 |
| plain backbone B0 (secondary protocol) | 44.08 | 44.39 |
| naive fine-tune B1 (free-form / prefill) | 50.35 / 49.84 | 50.47 / 49.87 |
| earlier Spatial-V2 checkpoint v1.1 | 43.20 | 44.71 |

Paired macro difference v1.2b − B1′ primary: −3.07, 95% interval [−5.08, −1.04]. B1′ leads most on room size (−9.08), appearance order (−7.32) and easy direction (−4.17); v1.2b leads only on counting (+1.66) and absolute distance (+0.52). Under B1′'s secondary protocol (48.85 / 48.32, 48 answers unparsed) the difference is +1.22 [−0.88, +3.25], but that pair crosses protocols. Full tables: `reports/receipt_b1prime_full_accept_r0dev.md` and `logs/b1prime/r0dev_readout/`.

So on the development set the geometry stages add nothing to question answering beyond the rows, and appear to cost three points. The user's standing rule for a result that hurts: start a why-and-fix lane at once; nothing that hurts is printed; the burden is to improve it. You are that lane. The higher-learning-rate twin B1′-hi (job `178987`) exports about 05:20 ET and will be read on R0-dev by another lane; it can only raise the control's score.

## Read first
`stage/b1prime/COMPARISON_RULE.md`; `reports/receipt_b1prime_full_queue.md`, `reports/receipt_b1prime_smoke.md`, `reports/receipt_b1prime_full_accept_r0dev.md`; the candidate's recipe and launch (`stage/s3_v12b_launch/`, the Stage-3 redo design under `/scratch/jjyeung/repo_distill_push/bluesky_20261128/design_s3_redo/` and `/data2/jjyeung/agent_project_data/distill_design/INDEX.md`, exact paths only, no directory scans on `/data2`); the gate verdict `logs/gate_v2/verdict_v2_1_v12b_c0cb4050/20261202T014741Z/verdict.md` and `reports/receipt_s3_v12b_gate.md`; yesterday's diagnosis of the same candidate `reports/diag_v12b_counting_habit.md` (it reopened R0-dev per item; its conclusion that a new recipe needs a fresh holdout stands).

## Questions, in this order

1. **Is the comparison fair?** Be hostile to our own side first, then to the control. A line-by-line table of what each run trained and what each evaluation fed the model: starting weights; trainable parameter groups and their learning rates; steps, batch, phases, warm-up; every loss term and its weight (does Stage 3 train anything besides the QA loss, and does anything stay frozen that B1′ trains); precision; frames per sample and how they are chosen; image resolution and visual-token budget; whether geometry tokens, slots or extra inputs enter the sequence at training or at inference; prompt text; decoding; answer parsing. List every difference and say for each whether it could plausibly move three points and in which direction. Write `FAIRNESS <one line>` to the status file within 45 minutes.
2. **Where is the loss?** From files that exist (both runs' training logs and both prediction files; no new GPU job is needed for this): did the candidate fit the same rows less well (final QA loss, per-family if logged); paired per-family and per-item analysis of v1.2b against B1′ primary (which items flip each way; answer-distribution habits; for the metric families the size and sign of the numeric error; for room size, where the candidate also trails B0 by 12.65, what it answers); whether the families where geometry ought to help (absolute distance, object size, room size, counting, relative direction and distance) show any sign of it.
3. **Which cause?** Rank these and add your own, each with the evidence for and against and the cheapest test that would separate it from the others: (a) Stage 2's geometry training moved the language model away from the plain backbone and cost question-answering ability that 2,000 Stage-3 steps do not recover (v1.1 against B0 points this way); (b) Stage 3 itself limits the QA fit (other loss terms, frozen or slow groups, a different effective learning rate); (c) the Spatial-V2 architecture changes what the language model sees at inference (token budget, frames displaced, geometry tokens); (d) the two evaluation paths differ in preprocessing. One artifact already separates architecture and evaluation path from training: `gs://cmu-gpucloud-jjyeung/spatial_v2/lb_shell_b0_s2step0/consolidated_bundle` (weights sha256 `75a3ed66d139f62b8dd925753c343fd53e6155b606b8cfeb690908c82b2c1d8f`) is the plain backbone inside the Spatial-V2 architecture with no Stage-2 or Stage-3 training.
4. **What fixes it?** Two or three candidates, ranked, each with its evidence, its cost in GPU-hours and which queue it needs, its cheapest kill test, and its success criterion stated before any test. Consider at least: a weight-space combination that needs no training (the control's QA change added to, or interpolated with, the candidate's language-model weights while the geometry modules stay, with a check that the geometry and slot gate checks still pass); Stage 3 run from the untrained shell bundle (which says whether Stage 2 is the cost); a Stage 2 that protects question answering (QA replay in Stage 2, a lower language-model learning rate there, adapters); a longer or higher-learning-rate Stage 3. For each say honestly which claim it could support: "adding geometry and action costs no question-answering accuracy against the matched control" or the stronger "geometry improves question answering", and what evidence the stronger claim would need.
5. **Build the cheapest fix** as scripts with a self-checking dry run. Do not submit a training job. If your next step needs the 4-GPU slot, write `SLOT_REQUEST <what, hours, why it should go before a 20-hour LIBERO baseline>` to the status file by 07:00 ET: the slot is taken until about 07:25 ET and the orchestrator decides then what follows.

## Rules for the development set and the holdout
- R0-dev has now been read by five arms and opened per item by two diagnoses. The orchestrator's ruling: from now on R0-dev is a development set for diagnosis and for choosing among fixes; no new recipe is sealed on it. The gate for any new recipe moves to a fresh holdout (R1-dev) that is declared before that recipe trains; another lane builds it. State in your report what R1-dev needs, given what you find (families, size for a one-point resolution, what it must be disjoint from).
- You do not read any of the six benchmarks or any prediction made on them, and nothing in a fix is derived from them.
- Per-item files that carry ground truth stay under `stage/diag_v12b_b1p/` and never reach a data-building lane or the repository. Do not write per-item content into the report; aggregate tables only.
- Diagnostic GPU jobs: at most two 1-GPU jobs on Orchard's `general` partition (for example the shell bundle through the bundle evaluation path on R0-dev), each with a self-checking dry run and a detached watchdog. That partition holds five of our jobs most of tonight (one running at a time), so count before submitting (`squeue -u jjyeung -h -p general`), expect hours of queue, and do not let your conclusion wait for them: report what the files show and say what the job would add.

## Cross-check
When the diagnosis exists in first version: a hostile read by another model family, Codex `gpt-6.2-astra`, high effort, read-only sandbox, wrapped with `lanemsg register spatial_v2_v11/diag_b1p_codex` and `lanemsg run … -- codex …` (`reports/review_diag_v12b_counting_codex.md` shows yesterday's; `stage/libero_3pass/codex_read/` holds a working invocation). Ask it: is the fairness table complete; does the evidence separate the causes or merely fit one; would the top fix survive a reviewer who says the checkpoint is the control plus dead weight. Fix what it confirms; record what you reject and why.

## Status file (the orchestrator watches it; one line per event, ET time first)
`logs/diag_v12b_b1p/status.txt`. Keywords at the start of the text after the time: `STARTED`, `FAIRNESS`, `CAUSE`, `FIX_BUILT`, `SLOT_REQUEST`, `DONE`, `BLOCKED`.

## Limits
- Nothing on `advanced`; you hold, release, cancel or change no job other than your own diagnostic jobs (`174491` and `174492` are never touched).
- No Git. No deletions of any kind, by you or by scripts you run. Write any file whose text contains deletion command words with the Write tool, not a shell heredoc. No edits to existing workspace files and none under `/scratch/jjyeung/repo_distill_push`; new files under `stage/diag_v12b_b1p/`, `logs/diag_v12b_b1p/` and `reports/`.
- `ssh -o BatchMode=yes -o ConnectTimeout=45` under `timeout 90`; plain `ssh orchard`, at most 2 sessions, one poll a minute. GCS only through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`; no weight downloads to Trinity (weight arithmetic runs in an Orchard job, built here and not submitted).
- If the permission classifier refuses a command, do not try another route and do not ask anyone to run it: record the exact command and carry on.
- You may be made to hand back after a stretch of waiting: anything that waits on a job is a detached process with a status file, and your report always carries the exact remaining steps.

## Deliverables
`reports/diag_v12b_vs_b1prime.md`: question, answer, the fairness table, the evidence for the cause with aggregate tables, rejected causes and why, the ranked fixes with cost, kill test and success criterion, risks, the decisive next test, status. Copy it to `/data2/jjyeung/agent_project_data/distill_design/DIAG_V12B_VS_B1PRIME_20261202.md` (plain `cp`) and append one line to `/data2/jjyeung/agent_project_data/distill_design/INDEX.md` in the style of the existing lines.

## Report (at most 20 lines)
Fair or not, and the differences that matter; where the three points are lost; the most likely cause with its strongest evidence and what would overturn it; the ranked fixes with cost and which claim each supports; what is built; whether you ask for the 4-GPU slot and for how long; the cross-check's main objection and your answer.
