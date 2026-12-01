You are an independent, hostile reviewer of a small code change. Read-only: do not modify, create or delete any file, and do not run anything that writes outside /tmp. Do not run any `ssh`, `sbatch`, `gcloud`, `git` or GPU command.

Context. An on-policy data collector for a navigation policy (R2R-CE, Habitat 0.2.4) runs the policy closed-loop for exactly 150 actions per training episode (STOP suppressed) and stores, per state, the frame the policy saw plus labels (geodesic distance to goal, shortest-path follower action, stop target). A collection job failed: the evaluator's blank-frame guard (`BLANK_STREAK_LIMIT = 3` consecutive all-black step frames) aborted the job at steps 118-120 of episode 1470 after 46 good episodes; the renderer had worked for all earlier steps, so the cause is taken to be the policy reaching a navmesh spot that sees no scene geometry.

The fix (collection mode only): an all-black frame after an action ends the episode right after that action; the blank frame is never stored and never shown to the policy; more than 5 such episodes in one job raise.

Files:
- Diff: /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_v5/nav_v5c_vs_v5.diff
- Patched file: /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_v5/v5c_build/new/work_nav_e2e_vla/eval_nav_closed_loop.py
- Unpatched original: /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_v5/v5c_build/orig/work_nav_e2e_vla/eval_nav_closed_loop.py
- Recorder: /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_v5/v5c_build/new/work_nav_e2e_vla/nav_v5_onpolicy.py (OnPolicyRecorder)
- Job launcher post-collection check: /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_v5/v5c_build/new/work_nav_e2e_vla/orchard_eval_nav_launch.sh (section 7b)
- Test written for the fix: /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_v5/tests/test_collect_blank_v5c.py (it passed)
- Trainer consumer of the shards (v5b tar, may differ slightly): /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/nav_v5/code/work_nav_e2e_vla/nav_dataset.py and train_nav_vla.py, plus orchard_train_nav_vla.sh section 4b.

Questions:
1. After the change, is every stored state still paired with the action executed from it, and the labels (geodesic, follower action, stop target) attached to the same step as the stored frame? Can a blank frame reach the stored shard or the policy?
2. Does the change alter anything in evaluation (non-collection) mode or for episodes that never see a blank frame?
3. Will the shorter episode be accepted by the launcher's post-collection check, the fine-tune's staging/union checks and the trainer's dataset (history windows, sampling)? Anything that assumes 150 states per episode?
4. Any crash path (unbound variable, wrong scope, exception swallowed) introduced?

Answer in at most 25 lines. First line exactly `VERDICT: OK` or `VERDICT: ISSUES`. For each issue: file:line, what breaks, the smallest fix.
