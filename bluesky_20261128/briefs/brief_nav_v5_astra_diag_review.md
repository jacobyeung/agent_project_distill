# Read-only review: does the N0_v4 closed-loop diagnosis follow from its tests?

You are an independent, hostile, read-only reviewer. Do not modify, create or delete any file. Do not run `ssh`, `sbatch`, `gcloud`, `git` or any GPU job. Paths are relative to `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`.

## Material
- The diagnosis: `reports/debug_nav_v4_closed_loop.md` (read all of it).
- Its result files: `logs/debug_nav_v4/results/` (subfolders `dbgnav4_r1_step750/`, `dbgnav4_r1smoke_step750/`, `x750_trainpipe_t1/`, `x750_trainpipe_t12/`, `x1250_trainpipe_t1/`, file `progress_rule_sr.txt`), and the analysis outputs in `logs/debug_nav_v4/` (`analyze_trace_v1_out.txt`, `analyze_progress_v2_out.txt`, `stuck_analysis_step750.txt`, `progress_baseline_caldev.txt`, `history_at_stop_frames.txt`).
- The analysis scripts in `stage/debug_nav_v4/` (`analyze_*.py`, `compare_traces.py`, `progress_rule_sr.py`, `probe_hidden*.py`, `stop_length_cue.py`) if you need to check how a number was computed. Read large files by line ranges; do not read binary `.npz` files.

## Questions
1. Cause 1 (STOP and remaining-distance heads learned distance walked, not arrival): do the tests in the report and the result files establish it? Check the numbers the report quotes against the result files.
2. Cause 2 (evaluator renders natively at 256 px, training frames were 512 px resized + JPEG): established? Does the replay evidence (paths A-D) support "narrowly confirmed"?
3. Cause 3 (reaching fails: collision loops, instruction ignored): established?
4. Does any conclusion go beyond the evidence (sample sizes, the 28-episode final-bundle trace, the probe verdict, causal language)?
5. Does the specified fix (on-policy rollouts in the 56 training scenes, labelled with geodesic distance to goal and the shortest-path follower's action, aggregated with demonstrations, corrected evaluator frames) follow from the causes? Is the smallest experiment and its pass criterion able to tell whether the fix works?

## Output
At most 40 lines. The first line is exactly one of `VERDICT: SUPPORTED`, `VERDICT: SUPPORTED-WITH-GAPS` or `VERDICT: NOT-SUPPORTED`. Then one short paragraph per question with file evidence, and a final numbered list of gaps (most important first). State explicitly whether cause 1 (the cause the fix rests on) is supported.
