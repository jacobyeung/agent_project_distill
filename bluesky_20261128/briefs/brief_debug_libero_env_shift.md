# Lane: `spatial_v2_v11/debug_libero_env_shift` — why does the banked `B0` policy score 8 points lower on `+Cam` in the rebuilt environment, and what restores it?

Workspace: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/` (relative paths resolve here). You run on `trinity-2-18`. Record times with `TZ=America/New_York date`.

## Why this matters

The campaign's manipulation claim compares a new model with two banked baselines on LIBERO-Spatial (500 episodes) and the camera-shift suite `+Cam` (376 episodes). The baselines were evaluated three weeks ago in a cluster environment that was deleted and rebuilt on 2026-11-30. Tonight the SAME `B0` checkpoint, with the same episodes, seeds and 15-worker split, was run in the rebuilt environment on `+Cam` until a 35-minute limit (Orchard job `178271`). On the 286 episodes both runs finished:

- banked 232 successes (81.12%), rebuilt 209 (73.08%): −8.04 points
- 37 episodes went success→failure, 14 failure→success; exact McNemar p = 0.0018
- flips are clean reversals: in 9 of 10 listed success→failure flips the rebuilt run ran to the 220-step limit where the banked run finished in 86–134 steps

The new model will be evaluated in the rebuilt environment in about 40 hours. If the rebuilt environment degrades what a policy sees, every number measured in it is lower than it should be and cannot be set beside the banked baselines or the literature. The goal is an environment in which the banked `B0` result reproduces, and an explanation, backed by a test, of what was different.

## What is known (treat every item as unverified until you have checked it yourself)

- Comparison receipt: `reports/receipt_libero_env_parity_smoke_compare.md`; raw files under `logs/libero_env_parity/smoke/`. Banked per-episode results: paths in `reports/receipt_libero_env_parity_build.md`.
- How the re-run is built: `reports/receipt_libero_env_parity_build.md`, `reports/receipt_libero_env_parity_fix1.md`, launcher `stage/libero_env_parity/code_v3/libero_env_parity/libero_parity_launch.sh`, the preserved evaluation kit beside it (`vl_eval.py` is the simulator client, `vl_server.py` the policy server).
- Recorded differences between the banked run and tonight's run:
  - Simulator side (rebuilt cluster environment `e_lb`): `opencv` 4.11 → 4.8.1, `scikit-image` 0.25.2 → 0.21.0, `future` 0.18.2 → 1.0.0; the software renderer OSMesa now comes from conda-forge `mesalib` 25.0.5 (the original OSMesa version is not recorded); a small module `wand` is a reconstructed stub. Details: `reports/receipt_orchard_restore_20261130.md`.
  - Policy side: the job builds the policy-server Python environment from the exact package list frozen on 2026-11-11, plus `setuptools`, minus `deepspeed`. Both arms load the base `Qwen3.5-9B` folder for configuration, tokenizer and image processor, where the banked runs used arm-specific folders that no longer exist.
  - Layout: one GPU and one suite at a time, where the banked job ran both suites side by side on a 4-GPU node. Video saving is off (no ffmpeg plugin in the rebuilt simulator environment).
- Two independent reviews found the episode list, initial states, seeds, worker split, step limit and success criterion identical in code. Each environment reset draws about 2 cm of fixture jitter from NumPy's random state; that state depends on the seed and on each worker's episode order.
- CPU-only jobs on Orchard's `preempt` partition start within about a minute and can render: job `178256` built the policy environment, imported the simulator and rendered frames with OSMesa on a CPU-only node in 2 minutes (`logs/libero_env_parity/fix1/`).

Nobody knows yet whether the cause is pixels, physics, the policy stack, or ordinary run-to-run variation that happens to be this large. The asymmetry of the flips argues against pure noise, but no rerun in the ORIGINAL environment exists to say how many episodes flip between two identical runs.

## How to work

Order the tests by cost, cheapest decisive test first, and write each hypothesis down with the observation that would refute it BEFORE running the test. Suggested ladder; change it if you find a better one:

1. **Files only (minutes).** What do the per-episode records already say? For episodes that succeed in both runs, compare step counts: identical counts in most episodes would mean the policy saw the same inputs and the two runs diverge only occasionally; different counts nearly everywhere would mean the inputs differ systematically. Look at how the differences distribute over tasks, camera variants, workers and position in each worker's sequence (a drift that grows along a worker's sequence points at random-state or ordering effects, a per-camera pattern points at rendering). Check whether the banked results on GCS include saved videos or frames from the original environment.
2. **Reference pixels (a CPU-only `preempt` job, minutes).** Render the first observation of a few dozen `+Cam` and LIBERO-Spatial episodes in the rebuilt environment exactly as `vl_eval.py` produces it (same cameras, size, flips, initial state, seed, wait steps) and save PNGs to a new GCS prefix. Compare with ground truth from the original pipeline: first frames of banked videos if they exist; otherwise the LIBERO demonstration dataset the policies were trained on (the kit's data is under `gs://cmu-gpucloud-jjyeung/orchard_runtime/libero_kit_data/`), comparing a render of a demonstration's initial state with the frame stored in the dataset. Report per-pixel statistics and look at the images yourself (difference images help): brightness or gamma, anti-aliasing, shadows, texture filtering, orientation, crop, a shifted camera.
3. **Bisect (CPU-only jobs).** In a job-local environment under `/tmp` (never change the installed environment on `/project`), restore the original versions one component at a time (`opencv`, `scikit-image`, `future`, then other `mesalib`/OSMesa builds) and re-render. Find which component moves the pixels and which combination matches the reference.
4. **If pixels match the reference already,** the cause is elsewhere: compare the policy server's preprocessing configuration with what the banked run used, check the image-processor and chat-template files of the base folder against anything recorded from the arm folders, and consider whether the jitter sequence can differ between the runs.
5. **Confirmation needs a GPU and is not yours to run.** When you have a candidate fix, prepare (do not submit) the exact command for a 1-GPU `general` job that re-runs `B0` on all 376 `+Cam` episodes with the fix applied job-locally, writing to a new GCS prefix; the orchestrator schedules it behind tonight's QA evaluation. A fix counts as confirmed when the paired comparison with the banked run shows no significant difference and roughly symmetric flips.

## Resources and limits
- Allowed cluster use: CPU-only jobs on `preempt`, no GPU, at most 45 minutes each, at most 2 queued or running at a time. Nothing on `general` or `advanced`. If a `preempt` job is preempted, resubmit once.
- New GCS prefix for everything you write: `gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/debug_env_shift/`. Never write into banked prefixes or into `b0/`, `b1/`, `b0_smoke/`.
- Trinity: small files only under `logs/libero_env_parity/debug_env_shift/`; `/scratch` on this node has about 30 GB free, so download no checkpoints and no dataset archives larger than 2 GB (fetch single demonstration files, or read them inside the Orchard job).
- No Git. No deletions of any kind (queue a `- [ ]` row in `/home/jjyeung/agent_project/agent/PENDING_USER_COMMANDS.md`). No edits to existing files under `stage/`, `watch/`, or `/scratch/jjyeung/repo_distill_push`; new files go under `stage/libero_env_parity/debug_env_shift/`. Zero writes on Orchard `/project` or `/home`. Plain `ssh orchard` (no custom ControlPath), at most 2 sessions, one poll a minute. GCS only through `/scratch/jjyeung/gcloud_local/gcloud_orchard.sh`.
- Never touch any job you did not submit. The held jobs `178265`/`178266`, the running training and evaluation jobs and the navigation jobs belong to other lanes.
- If the orchestrator messages you mid-run, answer and continue. If two attempts at the same step fail for the same reason, stop that step, record it, and move to the next test rather than repeating it.

## Deliverable
`reports/debug_libero_env_shift.md`, written as you go so a partial run still leaves a record: the question; each hypothesis with its refuting observation, the test run, and the result; the images or statistics that decided it (paths); rejected explanations and why; the proposed fix with the exact change; the prepared confirmation command; what remains uncertain. Keep claims to what a test showed, and mark inference as inference.

## Report (at most 20 lines)
The cause as far as tests establish it (or the hypotheses still standing, ranked, with what each predicts); the decisive evidence with file paths; the proposed fix and whether pixels confirm it; the prepared GPU confirmation command; jobs you ran; what you could not test.
