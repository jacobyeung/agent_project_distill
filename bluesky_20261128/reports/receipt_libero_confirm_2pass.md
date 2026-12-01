# Receipt: LIBERO confirmation job (Orchard 178331), read-out of two identical 376-episode passes

Lane `spatial_v2_v11/libero_confirm_2pass_readout`, trinity-2-18, 2026-12-01. Collect and compare only; nothing submitted, nothing touched.
Data: `gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/debug_env_shift/confirm_b0_plus_2pass/eval` (small files, 1.1 MB), local copy `logs/libero_env_parity/debug_env_shift/readout/dl/`.
Episode key: (task_id, trial), cell `plus_camera`, as in `reports/receipt_libero_env_parity_smoke_compare.md`. compare.py fails closed on duplicate keys and task-name mismatch: none.

## Files
- Pass 1 (`step_10000_plus`) 376 rows, 307 successes. Pass 2 (`step_10000_plus_r2`) 376 rows, 293 successes. Both match their `summary.txt` and `EVAL_DONE ... client_fails=0`. **No episode is missing from pass 2**; the 375 seen by the watchdog was the in-flight count. 15 workers (w0 has 26 episodes, w1-w14 have 25); the worker and position of every episode is identical in pass 1, pass 2 and banked.
- Server logs contain no Triton autotune lines (the 136-line logs of pass 1 and 2 differ only in connection ports), so kernel choices cannot be compared.

## Decision rule (quoted from `readout_confirm_b0_plus_2pass.sh`, written 2026-12-01 before the run)
- "Rebuilt environment reproduces banked B0: banked-vs-pass McNemar p > 0.05 with roughly symmetric flips in both passes, and pass1-vs-pass2 discordance of the same order as banked-vs-pass discordance (the smoke gap was a draw of run-to-run variation)."
- "Systematic policy-side deficit: both passes significantly below banked (p < 0.05, flips skewed to success->failure) while pass1 vs pass2 is symmetric. Then compare new models only against B0/B1 re-run in the rebuilt environment (held jobs 178265/178266), not against the banked numbers, and pursue GPU-side numerics (server.log autotune lines)."
- "pass1 identical to pass2 (0 flips): the policy is deterministic per environment; any banked gap is a fixed numerics difference between the banked GPU/software stack and today's."

## Paired results (a -> b; flips = a-ok->b-fail / a-fail->b-ok; both-ok step-identical = same `steps` among episodes both succeed)
| pair | common n | successes a / b | flips | exact 2-sided McNemar p | changed | both-ok step counts identical |
|---|---|---|---|---|---|---|
| pass 1 vs pass 2 | 376 | 307 / 293 | 38 / 24 | 0.098 | 62 (16.5%) | 32/269 (11.9%) |
| banked vs pass 1 | 376 | 313 / 307 | 29 / 23 | 0.488 | 52 (13.8%) | 29/284 (10.2%) |
| banked vs pass 2 | 376 | 313 / 293 | 41 / 21 | 0.015 | 62 (16.5%) | 33/272 (12.1%) |
| smoke vs pass 1 | 286 | 209 / 224 | 20 / 35 | 0.058 | 55 (19.2%) | 20/189 (10.6%) |
| smoke vs pass 2 | 286 | 209 / 209 | 0 / 0 | 1.0 | 0 | **209/209 (100%)** |
| banked vs smoke (286) | 286 | 232 / 209 | 37 / 14 | 0.0018 | 51 (17.8%) | 22/195 (11.3%) |

Pass 2 reproduces the earlier partial re-run (job 178271) on all 286 shared episodes: every outcome and every step count equal (286/286). Pass 1 differs from both. Identical passes therefore are not always different: the 62 flips come from pass 1 against pass 2, not from every pair of fresh servers.

## Agreement structure
| runs | common | succeed in all | fail in all | vary |
|---|---|---|---|---|
| banked, pass 1, pass 2 | 376 | 258 | 30 | 88 |
| banked, pass 1, pass 2, smoke | 286 | 182 | 29 | 75 |
(smoke equals pass 2 on its 286, so the four-run row has three distinct runs.)

Per instruction (successes, +Cam, from `analyze.out`):
| n | banked | pass 1 | pass 2 | instruction |
|---|---|---|---|---|
| 6 | 6 | 5 | 6 | between the plate and the ramekin |
| 37 | 33 | 28 | 28 | next to the ramekin |
| 35 | 35 | 35 | 35 | from table center |
| 49 | 43 | 41 | 38 | on the cookie box |
| 48 | 24 | 25 | 20 | in the top drawer of the wooden cabinet |
| 46 | 31 | 29 | 28 | on the ramekin |
| 42 | 39 | 39 | 35 | next to the cookie box |
| 43 | 41 | 41 | 37 | on the stove |
| 33 | 32 | 32 | 32 | next to the plate |
| 37 | 29 | 32 | 34 | on the wooden cabinet |
(10 instruction strings appear in the files, not 8: "next to the plate" and "on the wooden cabinet" are two further ones.) Pass 2 is below banked on 7 of the 10 rows and level on 2; only "on the wooden cabinet" (29 / 32 / 34) goes the other way by a margin.

Flips by worker (pass 1 vs pass 2, flips of 25 each): w0 5, w1 3, w2 4, w3 3, w4 2, w5 4, w6 3, w7 4, w8 5, w9 5, w10 5, w11 5, w12 6, w13 4, w14 4. Evenly spread, no single worker. By sequence quartile of each worker (n 105/90/105/76): flips 11 / 28 / 17 / 6 (pass 1 vs 2); banked vs pass 1 8 / 22 / 15 / 7; banked vs pass 2 7 / 26 / 20 / 9. Flips peak in the second quartile (the hard instructions) and are fewest late. They do not concentrate late in the sequence.

## Verdict
Neither pre-written branch is met cleanly. Branch 1: the discordance clause holds (pass 1 vs 2 changes 62 episodes, banked vs passes 52 and 62, same order) and banked vs pass 1 is symmetric (p 0.49), but banked vs pass 2 fails "p > 0.05 with roughly symmetric flips" (41 / 21, p 0.015). Branch 2 fails: only pass 2 is significantly below banked, pass 1 is not (p 0.49), and pass 1 vs 2 is skewed 38 / 24 (p 0.098). Branch 3 fails (62 flips). Reading: run-to-run variation of about 60 changed episodes per pair of runs is real and as large as the banked gap; the banked run is the highest of the three (313 vs 307 and 293), a deficit of 6 and 20 episodes. The data do not show a deficit shared by both passes, so they do not support a fixed systematic offset; they also do not rule out a small one (mean of passes 300 vs banked 313, 13 episodes, 3.5 points).

Against the clean "chance" story: pass 2 equals the earlier smoke run episode for episode, step for step. Whatever varies is not fresh randomness per server start; the policy is deterministic under some conditions that pass 1 did not share (not identifiable from the logs). Passes under the same conditions can return identical outputs, so "repeat passes" may not average anything unless the conditions that differ are varied.

## What a single pass moves, and passes per arm (ESTIMATE)
- Between identical runs one 376-episode pass changes 52-62 episodes (14-16.5%); successes differed by 14 (3.7 points) between passes 1 and 2 and by 6-20 against banked. Observed range across the three runs: 77.9-83.2%.
- Assumptions: episodes are independent Bernoulli draws per pass, discordance d = 62/376 = 0.165 of identical-model pairs is pure noise, fixed 376-episode suite, paired test, alpha 0.05 two-sided, power 0.8. Then SE of the paired difference of two single passes = sqrt(62)/376 = 2.1 points, so a difference below about 5.9 points (2.8 SE) is not reliably shown by one pass each; one pass each has only about 67% power for a true 5-point gap. SE scales as 2.1/sqrt(k) for k passes per arm.
- Needed for a 5-point difference: **2 passes per arm** (SE 1.5, power about 0.9; k = 1.4 is the continuous solution). With d = 0.19 (smoke vs pass 1) still 2 (power about 0.88). If one run (banked at 83.2 vs pass 2 at 77.9) is the true spread, 3 per arm is the safe choice. Caveats: only one clean pair of random passes (n = 1 pair of noise samples, discordance 52-62 across all pairs), smoke == pass 2 shows the noise is not independent per run, and the estimate covers noise on these 376 episodes only, not a different episode sample.

## Commands
```
cd /scratch/jjyeung/orch_home_distill/bluesky_20261128
sed 's#^C=...L=.*#...L=logs/libero_env_parity/debug_env_shift/readout#' logs/libero_env_parity/debug_env_shift/readout_confirm_b0_plus_2pass.sh > logs/libero_env_parity/debug_env_shift/readout/readout_run.sh   # no deletion lines in the original; only the output dir changed
bash logs/libero_env_parity/debug_env_shift/readout/readout_run.sh      # gcloud_orchard.sh storage cp -r (1.1 MB) + 5 compare.py runs
/scratch/jjyeung/envs/sam3_capretry_native_v1/bin/python -B -I logs/libero_env_parity/debug_env_shift/readout/analyze.py > logs/libero_env_parity/debug_env_shift/readout/analyze.out
```
Outputs in `logs/libero_env_parity/debug_env_shift/readout/`: `banked_vs_pass1|pass2.txt/json`, `pass1_vs_pass2.*`, `smoke_vs_pass1|pass2.*`, `analyze.py`, `analyze.out`, `readout_run.out`.
