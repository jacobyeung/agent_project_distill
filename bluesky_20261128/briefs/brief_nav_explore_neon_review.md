# Read-only review: is this ranking of next navigation experiments right?

You are reviewing, read-only, a ranked plan of experiments for a vision-and-language navigation policy (R2R-CE, Qwen3.5-9B backbone, fine-tuned end to end). Do not edit, create or run anything; read files only. Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`.

## Read
1. `reports/nav_exploration_plan.md` (the plan: findings F1-F8, the ranked table in section 2, the built-ahead experiments in section 5).
2. `reports/debug_nav_v4_closed_loop.md` (the diagnosis the plan builds on).
3. The evidence files the plan cites: `logs/nav_explore/an_copycat.txt`, `an_turnrank.txt`, `an_blocked.txt`, `an_polar.txt`, `an_randstart.txt`, `an_branch.txt`, `an_swap_position.txt`, `an_recovery_frames.txt`, and the scripts that produced them under `stage/nav_explore/an_*.py` (check that each number in the plan is what the file says and that each script measures what the plan claims).
4. Optional context: `briefs/brief_nav_v5_onpolicy_test.md` (another lane's fix, on-policy data; the plan must not duplicate it).

## Question
Which of these candidates is ranked too high or too low given the evidence files, and what is missing? In particular: does F1 (the move head copies the previous action) follow from the files, or could the turn-initiation numbers be explained another way (for example label noise in single 15-degree follower corrections, F6)? Does F5 (recovery shards rendered with a different image pipeline) follow from the code and the statistic, or is the texture comparison confounded? Is data scale (rank 7) dismissed on adequate evidence?

## Output (at most 40 lines, plain text)
- Line 1: `VERDICT: RANKING-SOUND`, `RANKING-NEEDS-CHANGES` or `RANKING-UNSUPPORTED`.
- Then one line per candidate you would move (which, up or down, why, the file and number that shows it).
- Then: numbers in the plan that do not match their files (file, plan value, file value).
- Then: what is missing (a candidate, a confound, a cheaper kill probe).
