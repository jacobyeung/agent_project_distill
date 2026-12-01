# Receipt: libero_env_parity smoke compare (B0, +Cam, job 178271, rebuilt env vs banked)

Collected and compared only; nothing submitted, no job touched. Results: `logs/libero_env_parity/smoke/results/` (unedited download). Outputs: `logs/libero_env_parity/smoke/compare_smoke.txt`, `compare_smoke.json` (compare.py `--cells plus_camera --allow-partial --list-flips`), `extra.py` / `extra.txt` (flip steps, per-task table, unreached rate).

## Files
- Source `gs://cmu-gpucloud-jjyeung/vla_libero/eval_env_parity_20261130/b0_smoke/`: 15 `w*.jsonl` and `w*.log`, `unit_plus_camera.log` (0 bytes in GCS), `server.log` (14.6 KB, not downloaded; not needed), all 19 `logs/` objects.
- 286 episodes, 209 successes; `logs/final_counts.txt` reads `plus_camera_libero_spatial 209/286`. Matches expectation.
- Every `w*.jsonl` ends in a newline and every line parses: no truncated last line, no copy needed. 0 duplicate keys, 0 task-name mismatches, 0 smoke keys absent from banked.
- Episodes per worker: w0 20, w1 21, w2 18, w3 21, w4 19, w5 19, w6 19, w7 20, w8 18, w9 19, w10 19, w11 19, w12 17, w13 18, w14 19.
- Key: (task_id, trial); in +Cam trial is always 0 and task_id (LIBERO-Plus index) fixes the camera variant. Step limit is 220 in both runs.

## Paired comparison (banked B0 vs smoke, same 286 episodes)
| quantity | value |
|---|---|
| paired episodes | 286 (banked-only 90, smoke-only 0) |
| banked successes on them | 232/286 = 81.12% |
| smoke successes | 209/286 = 73.08% |
| difference | -8.04 pp (-23 episodes) |
| banked ok -> smoke fail | 37 |
| banked fail -> smoke ok | 14 |
| both ok / both fail | 195 / 40 |
| exact McNemar p (two-sided) | 0.001769 |

Banked rate on the 90 unreached episodes: 81/90 = 90.00%. Banked full suite 313/376 = 83.24% = 232/286 (reached) + 81/90 (unreached). The 286 reached episodes are harder for banked B0 (81.12%) than the 90 unreached (90.00%), so 73.1% against 83.24% mixes two effects; the paired figure is 81.12% against 73.08%.

## Per base task (+Cam has 8 distinct base instructions; task_id is one camera variant per episode, so a per-task_id table would be 286 rows of 1 episode each, see `compare_smoke.json` flips for keys)
| base instruction (shortened) | paired | banked | smoke | diff |
|---|---|---|---|---|
| black bowl next to the ramekin | 37 | 33 | 28 | -5 |
| black bowl on the cookie box | 49 | 43 | 38 | -5 |
| black bowl in the top drawer of the wooden cabinet | 48 | 24 | 20 | -4 |
| black bowl next to the cookie box | 42 | 39 | 35 | -4 |
| black bowl on the ramekin | 46 | 31 | 28 | -3 |
| black bowl on the stove | 23 | 21 | 19 | -2 |
| black bowl between the plate and the ramekin | 6 | 6 | 6 | 0 |
| black bowl from table center | 35 | 35 | 35 | 0 |
(all: "pick up the black bowl ... and place it on the plate")

## Flips, first 10 per direction (steps: banked / smoke; limit 220)
Banked ok -> smoke fail (smoke ran to the 220 limit in each of these 10):
619: 134/220; 640: 112/220; 641: 208/220; 647: 119/220; 648: 132/220; 705: 91/220; 706: 93/220; 714: 86/220; 717: 92/220; 718: 94/220.
Banked fail -> smoke ok (banked ran to 220 in each of these 10):
724: 220/94; 725: 220/93; 738: 220/129; 758: 220/135; 766: 220/126; 774: 220/131; 776: 220/134; 788: 220/87; 790: 220/97; 791: 220/99.
Only one of these 20 is near the step limit (641, banked finished at 208); the others are clean reversals (success well before 220 in one run, timeout in the other). All trial 0. Full key list: `compare_smoke.txt`.

## Summary
On the 286 paired episodes the smoke run succeeded on 23 fewer episodes than banked B0 (73.08% vs 81.12%); 51 episodes changed outcome, 37 toward failure and 14 toward success, exact McNemar p = 0.0018, so the difference is distinguishable from zero at this sample size. The paired difference has a standard error of about 2.5 pp (approximate 95% interval -12.8 to -3.2 pp). A paired difference of -8.04 pp applied to all 376 episodes corresponds to about 30 fewer successes (about 75.2% against 83.24%), with a wide range because the 90 unreached episodes are unmeasured; this is a single B0 smoke run at one seed, partial, with the full re-run still needed.
