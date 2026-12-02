# Receipt: Stage-3 v1.2b (`s3_v12b_cov`) acceptance and gate v2.1 verdict (lane `spatial_v2_v11/s3_v12b_accept_and_gate`, trinity-2-18)

Written 2026-12-01 about 20:50 ET. **Outcome 3: do not seal.** The bundle was accepted. Only T3 failed, on one statistic: the counting {3-4} share was 13.51% against a band of 14.4-44.4. T4(i), T4(ii), T4(iii) and T4(iv) passed, and no flag was raised. v1.1 stays the reference. The six-benchmark evaluation is built and dry-run, and it was not submitted. Outcome 3 does not allow its submission.

## 1. Acceptance (runbook sections 0-1)
- `logs/s3_v12b_cov_watch_status.txt`: `WATCH_EXIT 2026-12-01 18:54:35 EST sacct_state=COMPLETED exit=0:0 elapsed=04:54:19 last_step=1000`.
- `accept_bundle.sh` returned `ACCEPT_PASS` with 15/15 checks passing. Output: `stage/s3_v12b_launch/accept_s3_v12b_cov.out`; receipts: `logs/s3_v12b_cov/`. The checks:
  - sacct `COMPLETED|0:0|04:54:19` (13:59:50-18:54:09 ET, orchard-community-2);
  - 1,000 distinct steps, all finite;
  - **weights_sha256 `c0cb4050368be98e8660fe850b6b7899e53c8f683245c8dd25ddee03ebb2970e`**, identical across dtype_manifest, sidecar, cold reload, manifest.json, run_summary.export and run_summary.manifest;
  - GCS object 43,281,614,608 B, equal to the launcher's `Verified GCS upload` size and sha;
  - completion line present;
  - 72/72 FP32 GDN tensors in both the manifest and the cold reload, and no da3_metric tensor;
  - cold reload ok, with digest match true;
  - parent sha `4311adb4…c17e`, 1,000 parent optimizer steps;
  - base-vision sha match true;
  - T1 data line: qa 7,289, 0 rejected, replay fraction 0.2500.

## 2. Jobs (all on `general`/`general_qos`; the queue was checked before each submission: 0, then 1 of 5)
| check | job | label / arm | dry run | submitted (ET) | ran (ET) | state | wall |
|---|---|---|---|---|---|---|---|
| R0-dev | 178824 `a15_r0_v12b` | `v12b_c0cb4050` | `DRYRUN_CHECK PASS v12b_c0cb4050` (`stage/s3_v12b_launch/r0dev_v12b_c0cb4050_dry.out`) | 18:56 | 19:18:26-19:58:03, orchard-community-4 | COMPLETED 0:0 | 00:39:37 |
| geometry | 178826 `a15_gv21_geom_v12b_c0cb405` | `v12b_c0cb4050` | `DRYRUN_CHECK_PASS` (`logs/gate_v2/dryruns_v2_1/dry_geom_v12b_c0cb4050_20261201T235640Z.out`) | 18:57:10 | 19:58-20:06, orchard-community-4 | COMPLETED 0:0 | 00:08:28 |
| slot | 178830 `a15_gv21_slot_v12b_c0cb405` | `v12b_c0cb4050` | `DRYRUN_CHECK_PASS` (`…/dry_slot_v12b_c0cb4050_20261201T235730Z.out`) | 18:58:00 | 20:06:30-20:44, orchard-community-4 | COMPLETED 0:0 | 00:37:42 |

- **R0-dev:** the launcher logged `Bundle SHA-256 verified: c0cb4050…970e`. The shard ran with `--expected-bundle-sha256 c0cb4050`, `--max-new-tokens 32` and the runtime guard on. Its output prefix holds exactly one `eval7_receipts_r0dev_v12b_c0cb4050_20261201.tar`. I read the object names only.
- **Geometry and slot:** both ended `EXIT rc=0`. Outputs are under `gs://cmu-gpucloud-jjyeung/spatial_v2/gate_v2/v12b_c0cb4050/{geom_v2_1,slot}/`. Status files: `logs/gate_v2/watch_178826_status.txt` and `watch_178830_status.txt`.

## 3. Verdict
`bash stage/gate_v2/gate_verdict_v2_1.sh v12b_c0cb4050 c0cb4050…970e gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261201/v12b_c0cb4050` ran once. Output: **`logs/gate_v2/verdict_v2_1_v12b_c0cb4050/20261202T014741Z/verdict.md`**; console log: `stage/s3_v12b_launch/verdict_run_v12b_c0cb4050.out`.

**R0-dev score.** Candidate micro **50.55**, macro **49.53**. For comparison: v1.1 43.20/44.71, B0 44.08/44.39, B1 50.35/50.47. Every arm scored 0 re-score mismatches; the candidate left 0 answers unparsed.

| check | number | bar | result |
|---|---|---|---|
| T3(a) count {1} | 14.55% | 0-15 | PASS |
| T3(a) count {2} | 55.84% | 39-69 | PASS |
| **T3(a) count {3-4}** | **13.51%** (52/385; gold 29.4%) | **14.4-44.4** | **FAIL (below)** |
| T3(a) count ≥5 | 16.10% | 1.6-31.6 | PASS |
| T3(a) count in no stratum | 0.00% | 0-15 | PASS |
| T3(b) letter A / B / C / D | 30.92 / 30.37 / 23.84 / 14.87% | 25.8-35.8 / 25.8-35.8 / 17.1-27.1 / 11.3-21.3 | PASS ×4 |
| T3(b) letters not offered | 0.00% | 0-1 | PASS |
| T3(c) room size | 10.12 m² | exempt | EXEMPT |
| T3(d) size median / <25 cm / ≥2 m | 47.70 cm / 14.68% / 19.11% | 26-104 / 6.8-36.8 / 1-31 | PASS ×3 |
| T3(e) hard front-left+front-right | 63.54% | 41.3-71.3 | PASS |
| T3(e) medium "back" | 22.16% | 13.9-43.9 | PASS |
| T3(f) abs. distance median | 1.79 m | 1.09-4.36 | PASS |
| T4(i) macro gain over v1.1 | +4.82 (49.53 − 44.71) | ≥ +1.0 (macro ≥ 45.71) | PASS |
| T4(ii) per-family floors vs v1.1 and B0 | lowest vs v1.1: medium −6.19 (a 8.71), hard −3.12 (a 8.08); B0 floors all pass (room size reported only) | a = min(max(m, 2·SE), 9) | PASS (9/9) |
| T4(iii) geometry vs v1.1 | worse by: K1 rot −0.17°, absrel −0.0012, delta1 −0.0015; Hab90 absrel +0.0028, delta1 +0.0037 | a 0.5° / 0.005 / 0.005 / 0.005 / 0.0090 | PASS |
| T4(iv) slot drop | 1.78 pp (v1.1 1.72) | ≥ v1.1 − 2.0 = −0.28 | PASS |
| Flag (micro vs B0) | +6.47 | raised if < +3.0 | no flag |

**Outcome (A3.1).** `OUTCOME: 3 DO NOT SEAL: habit or score: T3, T4(i) or T4(ii) fails while neither T4(iii) nor T4(iv) fails (failed: ['T3 (count_3to4 below)'])`. The old parent (5529a5a3) fails the same statistic in the same direction (diagnostic only, A3.3). The one failing statistic is 0.9 pp below its band. Clearing it would need 4 more {3-4} answers of 385 (56 rather than 52). The rule has no tolerance, and a valid FAIL stands.

## 4. Attempts ledger (`logs/gate_v2/reservations_v2_1/`)
- `sha_c0cb4050368be98e__geom/attempt1` = `v12b_c0cb4050` (reserved 18:57:08 ET). Verdict: PASS.
- `sha_c0cb4050368be98e__slot/attempt1` = `v12b_c0cb4050` (reserved 18:57:57 ET). Verdict: PASS.
- R0-dev: one evaluation (178824), read once by `gate_verdict_v2_1.sh`.
- No second attempt was made or needed. One attempt per check remains unused.

## 5. Six-benchmark evaluation (built, dry-run, not submitted)
- **Files** (`stage/s3_v12b_launch/eval6/`):
  - `eval6_v12b_c0cb4050_{dry,submit}.sh`, with diffs against the R0-dev reference arm in `.diff`;
  - the generator `make_eval6_v12b.sh`, which refuses any change other than the listed ones;
  - `README.md`, which gives the submit commands and timing.
- **Settings:** the same as v1.1's six-benchmark job 178317:
  - benchmarks vsi5130, revsi999, vsti450, dsi, egoexo4d_2ab and dev_twins (8,865 items), zero tools;
  - MAX_NEW_TOKENS 32, NUM_SHARDS 1;
  - code tar `spatial_v2_code_s3_v11.tar.zst` (GCS sidecar `159e269e…ef0b`), helper fd431f55;
  - general, 1 GPU, 16 CPU, 256G, 12:00:00, `--no-requeue`, job name `a15_v12b_ev6`.
- **Outputs:** `gs://…/spatial_v2/eval7/s3_v12b_c0cb4050_eval6/` and live log `gs://…/orchard_live_logs/s3_v12b_c0cb4050_eval6/`. Both prefixes were empty at build time.
- **Dry run:** `eval6_v12b_c0cb4050_dry.out` printed `DRYRUN_CHECK PASS eval6_v12b_c0cb4050`. `--test-only` was accepted and no new job appeared.
- **Why this template:** I used the bundle-mode R0-dev arm, not the B1′ HF-tar wrapper in `stage/b1prime/eval_b1p/`, because the candidate is a consolidated bundle, as v1.1 was.
- **Expected time:** about 2.2 h of running plus queue wait (v1.1 took 2 h 10 min). This breaks down as staging 6 min, vsi5130 72, revsi999 14, vsti450 6, dsi 14, egoexo4d_2ab 3 and dev_twins 15.

## 6. Departures from the runbook and notes
- **Watchdog ALERTs.** `watchdog_v2_1` raised "no new log output for 2 checks" twice on the geometry job, during its two bundle cold loads (at 4:55 and 8:12). v1.1's reference job 178441 shows the same gap at the same point, so I took no action.
- **R0-dev progress probe.** I read R0-dev progress from the job's shard log through `srun --jobid=178824 --overlap -n1 -c1 --mem=1G`, as v1.1's evaluation watchdog did. This is a read-only step inside my own job.
- **Polling scripts:** `stage/s3_v12b_launch/poll_gate3_v12b.sh` (1 min) and `status_5min_v12b.sh` (5 min). Both are read-only. Poll log: `logs/gate_v2/v12b_poll.log`.
- No Git, no deletions, no edits to existing files, and no other job was touched.
