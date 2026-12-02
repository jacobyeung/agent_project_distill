# Lane: `spatial_v2_v11/nav_replan_after_six_arms` — re-plan navigation from six closed-loop read-outs, measure the noise floor, and start the data the next arm needs

Workspace: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/` (relative paths resolve here). You run on `trinity-2-18`. Record times with `TZ=America/New_York date`; write the zone as `EST` in status lines.

## Why

The campaign needs a closed-loop navigation result on R2R-CE (the unseen-environment split is the claim; nothing is measured or tuned on it until a recipe is fixed), and the user's standing instruction is to keep exploring navigation with a next experiment always built ahead. Since last night six 300-step fine-tunes of the step-1250 checkpoint have been read in closed loop on the same 84 held-out training-scene episodes:

| arm | what it adds | success | no-model walk rule on its own paths | oracle success | verdict |
|---|---|---|---|---|---|
| step 1250 | base | 18 | 18 | 37 | |
| v5 | on-policy data | 25 | 25 | 57 | stuck fixed; stopping and instruction use not |
| X2 | v5 + history window + keyframe weight | 30 | 33 | 53 | best arm; stop rule below the walk rule |
| X3 | X2's changes on recovery data, no on-policy data | 15 | 27 | 44 | worst arm |
| X5 | X2 + decision-frame weight | 21 | 28 | 45 | killed by its own rule |
| X6 | X2 + counterfactual-instruction move labels | 24 | 25 | 51 | learned "mismatch means turn", not the route |

X7 (X2 + instruction-conditional STOP labels) finished training; its traces are on the `general` queue and its read-out comes this afternoon (`logs/nav_x7/status.txt`, `reports/receipt_nav_x7_closed_loop_stop.md` with its reading rule). Receipts: `reports/receipt_nav_x2_x3_trace.md`, `reports/receipt_nav_x5_readout.md`, `reports/receipt_nav_x6_readout.md`, `reports/receipt_nav_x4_and_instruction_probe.md` (the probe and section C's ranked changes), `reports/nav_exploration_plan.md`, `reports/debug_nav_v4_closed_loop.md`.

Three things are wrong with how this line is being run, and this lane fixes them:

1. **No noise floor.** Every arm is one seed on 84 episodes; paired intervals are about ±9 episodes; X5 was dropped on −9 [−17, −1] and X6 judged on −6 [−16, +4]. Nobody knows how far two runs of the same recipe differ. Without that number the table above cannot rank anything except X3.
2. **The arms so far change labels and weights on the same small data.** All training uses a 10% subset (998 training episodes; 150 of them with on-policy shards). In X2, 31 of 54 failures never come within 3 m of the goal: the policy does not get there. The exploration plan's own rank 3 (the full training split: about 2.2 times the decision points, 76% of episodes have one) was never started because it needs data rendered. More routes is the standard lever for reaching and for instruction grounding, and it is the one thing not tried.
3. **Each arm was designed alone.** After X7 there will be seven read-outs and no synthesis of what a combined recipe keeps.

## What to produce

1. **The noise floor: X2 again with a second seed** (`X2b`), everything else byte-identical to X2 (`logs/nav_explore/bA_v6op/`, seed 17 → 18; say exactly which random streams the seed controls: data order, history-window draws, on-policy sampling, initialisation of anything new). A submit script in a new directory with a self-checking dry run and `--hold`, its traces and probe wired to start by themselves (copy the anchored X7 tooling, `stage/nav_x7/*_x7b.sh`), and the read-out rule stated now: the paired difference X2b − X2 on success, oracle success and the walk rule, with intervals; from it, the smallest difference between two arms that this protocol can call real. **Do not submit it**: the 4-GPU partition is committed until about 20:30 ET and is at its submit limit; write `X2B_READY <exact submit command>`; the orchestrator submits it when a place frees. Also say what a cheaper noise estimate exists already: two arms that are nearly the same recipe, or re-tracing one bundle twice (evaluation noise alone: is the simulator and decoding deterministic across runs? the parity checks suggest how close).
2. **Start the full-split data now.** Per the exploration plan and section C rank 3: render the remaining training-scene episodes of the R2R-CE training split through the training frame pipeline with the CPU collector on `trinity-2-28` (it handled about 22,500 states in 6 minutes), to node-local scratch, then upload to a new GCS prefix. Before starting: the exact episode list and its disjointness from the five held-out `train_cal_dev` scenes and from every unseen-environment split (the trainer's checks must still refuse those by construction); the expected size (the plan says about 520k frames, about 8 GB) and time; Trinity's limits (work on `/scratch/jjyeung` of the compute node, nothing recursive onto `/home` or `/data*`, uploads throttled to 8 MB/s, at most 4 ssh sessions to the node, no deletions; stop and report if a transfer hangs). If the size estimate exceeds 30 GB or anything needs the unseen splits, stop at the plan and report. Detached, with a status file and a death watch; status lines `FULLSPLIT_PLAN`, `FULLSPLIT_RENDER_STARTED`, `FULLSPLIT_DONE <GCS prefix, episodes, frames, sha256 manifest>`.
3. **The recipe for the full split**, fixed before X7's read-out is consulted for anything but the stop-label question: which base (retrain from the Stage-2 navigation parent on the full split, or fine-tune step 1250 on it; steps, hours on 4 GPUs at last night's measured rates; the exploration plan's "more routes against more draws at fixed updates" pilot), with X2's settings kept (on-policy data needs the policy: say whether on-policy shards are collected again on the new episodes and when), success and kill criteria stated now against X2's 30 / 53 and against the noise floor from item 1. Build its submit script with a self-checking dry run; do not submit.
4. **The synthesis, after X7's read-out exists** (if it has not landed when the rest is done, hand back and say so; a later lane adds it): one table of all seven arms with what each showed and what a combined recipe keeps or drops, and the two cheapest remaining single changes with their evidence (candidates named by the read-outs: other-scene-instruction items labelled with the episode's own move, so a mismatch alone no longer predicts a turn; a wider STOP label radius on the policy's own states, since 10 of X2's 15 late or never stops pass the goal at 1 to 3 m, inside the benchmark's 3 m success radius and outside the 1 m label).

## Limits
- You submit no GPU job. CPU rendering on `trinity-2-28` and CPU-only Orchard jobs on `preempt` are allowed for item 2. You hold, release, cancel or change no job (`174491` and `174492` are never touched).
- Nothing is measured, chosen or tuned on unseen-environment data; no file of an unseen split is read except by the disjointness check's episode-id comparison.
- Trinity: compute nodes only; no broad scans of `/home` or `/data*`; no recursive copies there; internet transfers at 8 MB/s or less; if a job, copy or ssh session dies or hangs, stop without retry loops and report.
- If the permission classifier refuses a command, do not try another route and do not ask anyone to run it: record the exact command and carry on.
- `ssh -o BatchMode=yes -o ConnectTimeout=45` under `timeout 90` for Orchard; plain `ssh orchard`, at most 2 sessions, one poll a minute. GCS only through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`, new prefixes only; no weight downloads to Trinity.
- No Git. No deletions of any kind, by you or by scripts you run. Write any file whose text contains deletion command words with the Write tool, not a shell heredoc. No edits to existing workspace files and none under `/scratch/jjyeung/repo_distill_push`; new files under `stage/nav_replan/`, `logs/nav_replan/`, new directories under `logs/nav_explore/`, and `reports/`.
- You may be made to hand back after a stretch of waiting: everything that waits is a detached process with a status file and anchored waits; your report carries the exact remaining steps.

## Cross-check
When the full-split recipe and the X2b script exist: a hostile read by another model family (Codex `gpt-6.2-astra`, high effort, read-only, wrapped with `lanemsg`; if the Codex CLI is at its usage limit, the same model once through `/home/jjyeung/agent_project/agent/scripts/nv_agent.sh --read-only --model astra-6.2 --effort high`): can held-out or unseen-environment episodes reach the new data; is X2b really X2 with one seed changed; is "more data" confounded with "more steps" in the recipe; what would make the full-split result uninterpretable.

## Status file
`logs/nav_replan/status.txt`, one line per event, ET time first. Keywords: `STARTED`, `X2B_READY`, `FULLSPLIT_PLAN`, `FULLSPLIT_RENDER_STARTED`, `FULLSPLIT_DONE`, `FULLSPLIT_RECIPE <one line>`, `SYNTHESIS <one line>`, `BLOCKED`.

## Deliverable
`reports/nav_replan_after_six_arms.md`: the noise-floor design and what exists already; the full-split data (list, checks, size, where it is); the recipe with cost and criteria; the synthesis table; rejected options; risks; the decisive next test. Copy it to `/data2/jjyeung/agent_project_data/distill_design/NAV_REPLAN_20261202.md` (plain `cp`) and append one line to that directory's `INDEX.md` in the style of the existing lines.

## Report (at most 20 lines)
The X2b submit command and what the seed controls; whether evaluation alone is deterministic; the full-split data's state (episodes, frames, size, prefix or ETA); the recipe in four lines with its cost; what a combined recipe keeps and drops; the cross-check's main objection and your answer.
