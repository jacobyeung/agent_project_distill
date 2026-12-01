Hostile review of a policy-free navigation data collection that will feed a fine-tune. Default to skeptical; cite file:line for every claim; end with one line `VERDICT: OK` or `VERDICT: BLOCKER` followed by the blockers.

Working directory: /scratch/jjyeung/orch_home_distill/bluesky_20261128 (all paths below are relative to it).

What was built and run:
- `stage/nav_explore/code_v6d/work_nav_e2e_vla/` is the collector code. `eval_nav_closed_loop.py` contains a DART mode (search `NAVX_DART_EPS`): the shortest-path follower drives, with probability eps a perturbation burst (1-4 turns one way, then 0-4 forwards) starts, and after the follower says STOP (agent within 0.5 m) the agent wanders until the 150-step cap. Every visited state is recorded with the follower's action as the label, the geodesic distance, and a STOP target (`nav_v5_onpolicy.py`, `OnPolicyRecorder`). Diffs: `stage/nav_explore/nav_e2e_code_v6b_histfix_dart_vs_v5b.diff`, `stage/nav_explore/nav_e2e_code_v6c_histfix_dart_vs_v6b.diff`, `stage/nav_explore/nav_e2e_code_v6d_histfix_dart_vs_v6c.diff`.
- Because no GPU was free, the collection ran on a CPU node through `stage/nav_explore/trinity_dart/run_dart_collect_cpu.py` (launcher `stage/nav_explore/trinity_dart/run_slice.sh`), which calls the unchanged `evaluate_closed_loop` but replaces the policy worker with a stand-in and the parity check's training side with the same stand-in on stored frames.
- Checks: `stage/nav_explore/localtest/dart_habitat/test_dart_collect_habitat.py` (CPU Habitat test with replay of executed actions), `stage/nav_explore/check_dart_collect_v2.py`, outputs in `logs/nav_explore/dart_cpu_test/check_v2.txt`, `logs/nav_explore/dart_trinity_smoke2/check_v2.txt`, `logs/nav_explore/dart_trinity/t{0,1,2}/check_v2.txt`, `logs/nav_explore/dart_trinity/verify_collection.txt`, run logs `logs/nav_explore/dart_trinity/t*/run.out`.
- The trainer that will read the shards: `stage/nav_explore/code_v6d/work_nav_e2e_vla/nav_dataset.py` (on-policy shard loading, `onpolicy_stop_targets`) and `orchard_train_nav_vla.sh` (staging checks).

Questions to answer:
1. Is each stored label (follower action, geodesic distance, STOP target) attached to the state whose frame is stored with it? Look for off-by-one errors between `rec.add_state`, the DART action choice, `env.step`, and `distances`.
2. Can the stand-in policy or the stand-in parity side change anything the trainer reads (frames, proprio, labels, masks)? Does the CPU collection differ from what the GPU job would have written in any field the trainer uses?
3. Can any held-out (train_cal_dev) scene or episode, or any unseen-environment data, reach these shards?
4. Is the frame-equality evidence (PSNR against stored training frames) sufficient to say the frames match the training frame pipeline?
5. Anything in the DART logic that makes the labels wrong or the state mix degenerate (e.g. the burst RNG, STOP never executed, wander policy, blank-frame guard)?
