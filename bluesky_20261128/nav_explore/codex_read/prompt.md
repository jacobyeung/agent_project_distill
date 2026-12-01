You are an independent, hostile reviewer of a ranked plan of navigation experiments. Read-only: do not modify, create or delete any file, and do not run anything that writes outside /tmp. Do not run any GPU job or any `ssh`/`sbatch`/`gcloud` command. Reading files and running read-only analysis commands (python reading the cited files) is fine.

All paths are under /scratch/jjyeung/orch_home_distill/bluesky_20261128/.

Context. A vision-and-language navigation policy (R2R-CE, Qwen3.5-9B backbone fine-tuned end to end, 10% training subset) fails in closed loop. A diagnosis (`reports/debug_nav_v4_closed_loop.md`) found that its STOP head learned distance walked, that the evaluator rendered frames differently from training (fixed in a debug build), that it gets stuck against obstacles, and that it ignores the instruction. Another lane is testing on-policy (DAgger-style) data tonight (`briefs/brief_nav_v5_onpolicy_test.md`). The plan under review ranks the other candidate changes.

Read:
1. `reports/nav_exploration_plan.md` (findings F1-F8, the ranked table in section 2, built-ahead experiments in section 5).
2. `reports/debug_nav_v4_closed_loop.md`.
3. The evidence files the plan cites: `logs/nav_explore/an_copycat.txt`, `an_turnrank.txt`, `an_blocked.txt`, `an_polar.txt`, `an_randstart.txt`, `an_branch.txt`, `an_swap_position.txt`, `an_recovery_frames.txt`, and the scripts that produced them, `stage/nav_explore/an_*.py`. Check that each number in the plan is what the file says and that each script measures what the plan claims.

Question: which of these candidates is ranked too high or too low given the evidence files, and what is missing? In particular: does F1 (the move head turns only when the recent frames already show a turn) follow from the files, or could the turn-initiation numbers be explained another way (for example label noise in single 15-degree follower corrections, F6)? Does F5 (recovery shards rendered with a different image pipeline) follow from the code and the statistic, or is the texture comparison confounded? Is data scale (rank 7) dismissed on adequate evidence?

Output, at most 40 lines of plain text:
- Line 1: `VERDICT: RANKING-SOUND`, `RANKING-NEEDS-CHANGES` or `RANKING-UNSUPPORTED`.
- Then one line per candidate you would move (which, up or down, why, the file and number that shows it).
- Then: numbers in the plan that do not match their files (file, plan value, file value).
- Then: what is missing (a candidate, a confound, a cheaper kill probe).
