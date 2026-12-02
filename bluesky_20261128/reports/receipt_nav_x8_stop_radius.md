# Receipt: X8, a 2.5 m STOP label on the policy's own states (built, cross-checked, queued HELD)

Lane `spatial_v2_v11/nav_x8_stop_radius`, trinity-2-18, 2026-12-02 15:17 to 15:40 EST. Paths are relative to
`/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Events: `logs/nav_x8/status.txt`. No unseen-environment file was
read; every number comes from training files or the 84 held-out training-scene episodes (`train_cal_dev`).

## Status
- **X8 is job `179488`** (`a15_navx_bA_v6opsr25`), `advanced`, 4 GPUs, limit 2:20:00, verified `PENDING JobHeldUser`.
  This lane did not release it. Release: `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release 179488'`.
- **X8b (2.0 m)** is built and dry-checked (`logs/nav_explore/bA_v6opsr20/`, dry PASS 15:27 EST), not submitted, no tooling armed.
- Base: X2's. FS1 has not read out.

## 1. The radius (`stage/nav_x8/radius_table.py`, `logs/nav_x8/radius_table.{txt,json}`)
| radius | on-policy STOP states (episodes) | batch STOP share | X2 / X7 near passes covered (of 10) | training-only near passes covered (of 24) | positives facing > 45 deg off / detour >= 2 m / both | trace states just outside the label that fail as a stop |
|---|---|---|---|---|---|---|
| 1 m (X2) | 452 (45) | 4.1% | 0 / 0 | 0 | 27% / 38% / 22% | 0% |
| 1.5 m | 1,157 (53) | 5.7% | 1 / 1 | 8 | 39% / 64% / 35% | 0% |
| 2 m | 2,001 (56) | 7.6% | 4 / 3 | 11 | 40% / 71% / 34% | 0% |
| **2.5 m** | **2,568 (64)** | **8.9%** | **8 / 8** | **19** | 41% / 72% / 34% | 0% |
| 3 m | 3,211 (69) | 10.3% | 10 / 10 | 24 | 44% / 72% / 36% | 100% |

- "Episodes entering the radius and later leaving it" on X2's traces: 36 / 40 / 44 / 50 / 53 (1 to 3 m). On X7's: 29 / 34 / 37 / 43 / 45.
- **Choice: 2.5 m.** It covers 8 of 10 near passes in both arms (2 m: 4 and 3). The training-only analogue agrees (19 of 24 against 11).
  The share is 8.9%, against X3's over-firing 18%. It keeps a 0.5 m margin inside the success edge. 3 m was rejected because
  its label edge is the success edge.
- The view-shortcut share among positives (both cues off: about 34-36%) does not grow from 1.5 to 3 m.
- **Contamination, stated plainly:** the choice saw X2's and X7's held-out traces on the same 84 episodes that score X8.
  X8's result there is therefore exploratory (rule amendment v2).

## 2. What differs from X2
- **Code:** `nav_e2e_code_v6sr.tar.zst`, sha256 `30341cf5...654f`, at `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/nav_x8/code/`.
  It is uploaded create-only and hashed back identical. It is X2's tar (`c29f33b9...`) plus three files
  (`stage/nav_x8/x8_code_vs_v6_histfix.diff`):
  - `nav_dataset.py`: `onpolicy_stop_radius_m`. The stored labels are still checked against the 1 m rule, then relabelled.
  - `train_nav_vla.py`: `--onpolicy-stop-radius-m`; the radius is recorded in `run_summary`.
  - Launcher: `ONPOLICY_STOP_RADIUS_M`.
  - Unset, the launcher command line is X2's.
- **Job** (`logs/nav_explore/bA_v6opsr25/`): `env.sh` is X2's with substitutions only (code tar, run id, job name,
  `--time=02:20:00 --hold`) plus one line, `export ONPOLICY_STOP_RADIUS_M=2.5`. The dry check reverses them byte for byte
  (PASS 15:26 and 15:35 EST).
  - Same as X2: init `7bf83fe6...`, v5 shards at 0.5, keyframe 4, window 60 / 0.5, seed 17, 300 steps.
  - Output prefix new and empty.
- **Tests, all PASS:**
  - `logs/nav_x8/tests/test_x8_local_run1.log`, real shards:
    - Relabelled counts equal the table: 1,157, 2,001, 2,568 and 3,211.
    - At radius 1.0 and with the feature unset, samples, STOP flags and 5,525 items are byte-identical to X2's.
    - The sampler streams (4 ranks x 302 steps) equal X2's at 2.5. On a 150-episode demonstration subset, the 48 batches
      differ only in `stop_target` of on-policy items.
  - `test_x8_cli_run1.log`: tiny trainer, 2 ranks.
  - `test_x8_launcher_block_run1.log`: the launcher minus the block equals X2's.
  - `test_x8_grad_run1.log`: the STOP-logit gradient of a relabelled item reverses sign. The move, polar and distance
    losses are identical.

## 3. Reading rule (`stage/nav_x8/x8_reading_rule.txt` sha256 98a47011..., amended by `x8_reading_rule_v2.txt` ffb60105..., both before submission)
- **KILL if any holds:**
  - own <= 27;
  - too-early stops >= 16;
  - oracle <= 50.
- **SUCCESS if all hold:**
  - s1: own minus walk >= +5;
  - s2: own >= 33;
  - s3: AUROC (p_stop against goal < 1 m) >= 0.80;
  - s4: at most 3 late or never-stopping failures pass the goal at 1-3 m;
  - s5: nested LOSO stop rule >= 39 and >= walk + 5;
  - s6: no SHORTCUT flag;
  - s7: the complete probe is present.
- **Otherwise INCONCLUSIVE.**
- **SHORTCUT flag:** any one of the following raises it.
  - Far firing in any walked band reaches X2's + 0.05.
  - Firing at 3-5 m reaches X2's + 0.05.
  - Probe far firing with another scene's instruction exceeds 0.02.
  - Recognition with the own instruction minus with a swapped one falls below 20 episodes.
- **Seed gap from X2b** (`logs/nav_replan/x2b_noise_floor.json`, as FS1), checked in this order:
  - pending;
  - withdrawn;
  - near (within 2 of MRD_own): X8 seed 18 first;
  - beyond or within.
- **SUCCESS only makes 2.5 m a candidate.** X8 seed 18 runs before adoption, and a fresh confirmation comes before any claim.
- **Next steps by verdict:**
  - over-firing: X8b (2 m);
  - near passes still above 3 and clean: 3 m.

## 4. Cross-check (Astra 6.2, NV gateway, high, read-only)
Codex was at its usage limit until 16:31 ET. The prompt is `stage/nav_x8/codex_read/prompt_x8_v1.md`; the answer is
`final_x8_astra_v1.md`. Verdict: **FIX-FIRST**.

| # | finding | answer |
|---|---|---|
| 1 | BLOCKER: the 84 episodes picked the radius, so they cannot confirm it | Accepted as a label, not as a stop. The brief permits one pre-stated choice among four radii. X8 is marked exploratory, and no verdict adopts the label on this run (seed 18 plus a fresh confirmation first). |
| 2 | NOTE: one intended change; the walltime and hold differ, the shared weights still move | Agreed; as X2b. |
| 3 | MAJOR: a wrong-goal or instruction-blind shortcut can pass; a missing probe vetoes nothing | Fixed: the probe is required for SUCCESS, and the own-against-swapped recognition gap on the same near-goal frames enters the SHORTCUT flag. Too-early stops are listed with step, distance walked and goal distance. |
| 4 | MAJOR: a pass can vanish by not reaching; the bars can reward the wrong behaviour | Fixed as reports: where X2's 10 pass episodes went, first-stop success given reaching, firing at 2-3 m and 3-4 m, and the LOSO family per scene. The < 1 m AUROC bar is kept as the synthesis fixed it. |
| 5 | MAJOR: near-bar and adopt could both print; the INCONCLUSIVE text assumed which bar failed | Fixed: explicit precedence, and the explanation names the failed bars. |
| 6 | MAJOR: the tests did not show that the optimizer used the relabel | Fixed: gradient test PASS. The sampler claim is now worded as a subset replay. |
| 7 | NOTE: float32 boundary at 1 m; rounded pass distances; CLI `nan` falls to the default; weak receipt guards | Guards fixed (`nonfinite_steps` must be 0, and the digest must be hex). The rest is rejected: the stored-label check passes on the pinned shards, no pass distance lies within 0.03 m of a radius, and the launcher's regex refuses `nan` before the CLI. |

**Main objection:** the radius was chosen on the scoring episodes. **Answer:** X8 reads as exploratory evidence about
whether the radius binds. Adoption waits for seed 18 and fresh episodes.

## 5. Detached processes (started 15:35:28 EST, all keyed on job `179488` / name `a15_navx_bA_v6opsr25` and the GCS marker; none releases, cancels or changes a job)
| pid | script | writes |
|---|---|---|
| 514755 | `stage/nav_x8/x8/watch_x8.sh 179488` (death watch) | `logs/nav_x8/x8_watch_status.txt`; `JOB_RUNNING`, `TRAIN_COMPLETE` or `TRAIN_FAILED` in `logs/nav_x8/x8_events.txt` |
| 514756 | `submit_queue_x8.sh` | after the marker, three 1-GPU `general` traces `nav_x8t_p{0,1,2}_gen` (fewer than 5 of our general jobs); the trace watch |
| 514757 | `probe_queue_x8.sh` | the instruction probe `a15_rpip_x8` (outputs under `gs://.../nav_e2e_vla/nav_x8/instrprobe/x8/`) |
| 514758 | `finish_probes_x8.sh` | `PROBE_RESULT x8` |
| 514759 | `finish_x8.sh` | `X8_READOUT` in `logs/nav_x8/status.txt` (and `X8_READOUT_FINAL` once X2b's seed gap exists) |

The tooling is copied from FS1's by exact substitutions (`stage/nav_x8/x8/COPY_SUBSTITUTIONS.txt`). The trace jobs equal
X2's up to names. A gated-demo dry run of p0 passed at 15:31 EST.

Verdict code dry-tested with X7 as stand-in (`logs/nav_x8/tests/verdict_dry/`): it reproduces X7's 20/23/45, AUROC 0.746,
10 near passes, 7 too-early stops, recognition 52/18 and the probe's 0.0062. Its verdict is KILL.

## Files
- `stage/nav_x8/`: radius table, code trees, tar and diff, tests, job builder, dry check, comparer, reading rules, `x8/` tooling, `codex_read/`.
- `logs/nav_x8/`, `logs/nav_explore/bA_v6opsr25/`, `logs/nav_explore/bA_v6opsr20/`.
- On trinity-2-28: `/scratch/jjyeung/nav_x8_tests_20261202/` (CLI and gradient tests).
- Nothing was deleted. No job besides `179488` was submitted, held, released or changed.
