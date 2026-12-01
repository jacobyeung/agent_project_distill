You are an independent, hostile reviewer of a small code change and a read-out script. Read-only: do not modify, create or delete any file, and do not run anything that writes outside /tmp. Do not run any `ssh`, `sbatch`, `scancel`, `gcloud`, `git` or GPU command. You may run Python with `-I -B` on the files below to check computations (`/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python` has numpy; the system python3 is too old).

## Question
1. Do the two code changes alter any episode's trace or score other than as the ruling below states?
2. Does the read-out compute each pass criterion as written in the pass-criteria file?
End with `VERDICT: OK` or `VERDICT: ISSUES`, then a numbered list of concrete issues (file, line, what is wrong, what would change in a score). Separate confirmed defects from risks.

## Context
A navigation policy (R2R-CE, Habitat 0.2.4) is traced closed-loop on 84 held-out training episodes (`train_cal_dev`, STOP suppressed, 200 steps, greedy). Each trace row records per step `[step, p_stop, predicted remaining distance, goal distance, path walked]` (`stop_trace`). Scores are computed offline from the trace: the bundle's own rule stops at the first step with p_stop >= 0.5 (success if goal distance there < 3 m); the no-model rule stops at the first step with >= 8.76 m walked. Each evaluation job first runs a frame-parity check that stops the job if the evaluator's frames do not match the training frames.

Ruling for the two changes (made before any result of the policy being traced exists):
- (a) Parity: the move-agreement bar becomes 0.92 (was 0.97); every other parity criterion unchanged.
- (b) Trace mode only: an all-black frame after an action ends that episode's trace at the last valid step; the blank frame is never shown to the policy and never stored; the episode is kept and scored on its trace so far by the same rules as any other (if no stop was issued under the rule being read out, it is a failure); the episode is flagged and the count is reported in every summary; more than 5 such episodes in one job, or a blank frame at an episode's first frame, still aborts the job. Non-trace modes (plain evaluation, collection) are unchanged.

## Files
- Diff of the change: /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_v5_trace/nav_v5t_vs_v5b.diff
- Patched tree: /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_v5_trace/build/new/work_nav_e2e_vla/ (`eval_nav_closed_loop.py`, `nav_v5_onpolicy.py`; the job launcher `orchard_eval_nav_launch.sh` runs the evaluator as worker 0 of 1 and then `--merge-only`)
- Unpatched tree: /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_v5_trace/build/orig/work_nav_e2e_vla/
- CPU tests and their logs: /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_v5_trace/tests/ (`trace_case.py`, `check_trace.py`, `parity_bar_test.py`, `run_tests_2_28.sh`) and /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_v5_trace/tests/ (`check.log` and per-case logs)
- Pass criteria (fixed this morning): /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_v5/pass_criteria.txt
- Existing read-out (computes every number): /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_v5/readout/nav_v5_readout.py
- New wrapper read-out: /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_v5_trace/readout_v5t.py (also: paired comparison against the step-1250 reference, paired bootstrap 95% interval with 10,000 resamples, seed 0)
- Its self-test output (step-1250 reference traces standing in for the candidate): /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_v5_trace/readout_selftest/
- Reference trace files: /scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/nav_explore/results/x1250_pos0_55/episodes_union.jsonl and the two per-job files beside it / under logs/debug_nav_v4/results/x1250_trainpipe_t1/

Check in particular: whether any unaffected episode's trace, actions or row can differ from the unpatched evaluator's; whether a blank-ended episode's earlier steps, its success under either rule, the AUROC / Spearman pools, the median STOP distance, the blocked share and the walk rule are computed as the ruling says; the merge path (shards -> summary) for the blank-end count; whether 0.92 is applied with `<` vs `<=` as intended; and, in the read-out, each of the six criteria and the fail rule against the wording of pass_criteria.txt (thresholds, strict vs non-strict inequalities, denominators, which steps are pooled, what happens with missing fields).
