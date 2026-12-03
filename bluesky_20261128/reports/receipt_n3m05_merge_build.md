# Receipt: lane `spatial_v2_v11/n3m05_merge_build` (2026-12-03, trinity-2-18)

Under `N3M05_DEV_RULING`, this lane built the merged checkpoint n3m05 and two dose points, checked them, and built and dry-ran their development readings. It submitted one CPU job and no GPU job. Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Status lines are in `logs/n3m05/status.txt`.

## Merge job 180128 (CPU only)
- **Command.** `timeout 150 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'MODE=submit FM_MEMBERS="n3m05=interp:0.5 n3m025=interp:0.25 n3m075=interp:0.75" FM_TAG=A bash -s' < stage/diag_dir_medium/merge/merge_job_n3_submit.sh`. The script is unchanged (sha256 `8d0db53d…`).
- **Queue.** `preempt`/`preempt_qos`, 16 CPUs, 128G, no `--gres` and no GPU. The dry run passed beforehand (`logs/n3m05/merge_dry_A3.out`).
- **Dose points.** `MERGE_PLAN` (17:14:55 EST, before submission) declared n3m025 and n3m075 as dose points for the same rule. The job merged and uploaded n3m05 first.
- **Run.** Submitted 17:15 EST and started at once on orchard-flame-13. It finished COMPLETED in 00:16:50 with `F1FAM_DONE ok=True`. The live log copy is `logs/n3m05/live_180128.log`.
- **Death watch.** `stage/n3m05/watch_merge.sh` (pid 2245539) polled every minute (`logs/n3m05/watch_merge.txt`) and ended with `WATCH_END` once the job completed.
- **Pre-check.** The safetensors header of N3 equals v1.2b's: 2,262 keys, 427 LM keys, no shape or offset differences. The tool's fail-closed key map, proven on v1.2b, therefore held for N3. It mapped 427/427.

| member | alpha | bundle | weights sha256 | l2 change from N3 |
|---|---|---|---|---|
| **n3m05** | 0.5 | `gs://cmu-gpucloud-jjyeung/spatial_v2/diag_dir_medium_20261203/merge_n3/n3m05/consolidated_bundle` | `3c1d7039b7b026219d8d42d60a3caa86027a5ab5d8211f78186364cc3c0cb129` | 2.751568 |
| n3m025 | 0.25 | `…/merge_n3/n3m025/consolidated_bundle` | `f8abf0e9d3055e99a7339f43b42e061f1586a5d03b19ce52a44267e116b52f17` | 1.375784 |
| n3m075 | 0.75 | `…/merge_n3/n3m075/consolidated_bundle` | `b7c31daa8743c2849850f57674bab1ad442f0bba6d550fafd13f6f33c6230070` | 4.127352 |

## Evidence that each bundle is the stated interpolation (`MERGE_CHECK OK`, 25 checks per member; `stage/n3m05/merge_check.py`)
The records are in `logs/n3m05/merge_check/<member>/`. No weights came to Trinity.

**Pinned inputs (job log).**
- N3's bundle: file sha256 = manifest = pin `e58af63c…`.
- The control's export tar: stream sha256 = sidecar = pin `1aaaf5c3…`.
- The tool: sha256 `18815588…`.
- The reproduction step is skipped by design, because its pin belongs to v1.2b.

**LM tensors.**
- Spec and coefficients: `MERGE_START spec=interp:a coef geo (a,0) top (a,0) lm_tensors=427 in_sha=e58af63c`.
- `MERGE_DONE`: written 427/427 and changed 427. All 8,953,803,264 LM parameters moved.
- The tool recomputes three written LM tensors from the inputs (the first, middle and last by name) and requires bit equality; otherwise it exits with `MERGE_FAIL`.
- Dose: the l2 change is exactly proportional to alpha (1.375784 × 2 = 2.751568; × 3 = 4.127352), as θ_N3 + a(θ_c − θ_N3) requires.
- Limit of this evidence: no per-tensor recomputation of all 427 tensors exists outside the tool's run.

**Every other tensor.**
- 1,835 non-LM tensors (7,466,115,248 bytes) are byte-identical to N3's. Their digest, `a14f13bf…`, is the same in all three members.
- The header is identical, and the file size (43,281,614,608) equals N3's.

**Config.**
- `model_config.json` is byte-identical to N3's. `check_bundle_meta.py` reports vis_layout placement user_turn, markers true, mrope native.
- `dtype_manifest.json` and `manifest.json` equal N3's except for the weights sha and the merge record (source = N3).

**sha256.**
- The sidecar, the `dtype_manifest` weights_sha256 and the job's logged sha are all equal.
- The uploaded object's size equals the local file's.
- The GCS object itself was not re-hashed; that would need a 43 GB read.

## Readings (all dry-run; none submitted)

| reading | exact command | queue, hours |
|---|---|---|
| DevDir-98 n3m05 (pack form = 1-GPU form) | `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < stage/n3m05/dd98/n3m05/dd98_n3m05_native_submit.sh`, or as a body of `read_pack.sh build` | `general` 1 GPU `--nice=50`, limit 02:30, ~1.81 h; in a pack: 1 GPU |
| R0-dev n3m05 | `timeout 120 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < stage/n3m05/eval_v2/filled/3c1d7039b7b02621_20261203T222811Z/r0dev_n3m05_native_submit.sh` | `general` 1 GPU `--nice=50`, ~0.6 h |
| native slot check | `bash stage/n3m05/eval_v2/filled/3c1d7039b7b02621_20261203T222811Z/slot_n3m05_submit.sh` | `general` 1 GPU `--nice=50`, ~0.6 h |
| wrong-scene control | `timeout 120 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < stage/n3m05/eval_v2/filled/3c1d7039b7b02621_20261203T222811Z/r0dev_n3m05_native_wrongscene_submit.sh` | `general` 1 GPU `--nice=50`, ~0.8 h |
| DevDir-98 n3m025, n3m075 (2-shard forms) | `stage/n3m05/dd98/n3m0{25,75}_2s/dd98_n3m0{25,75}_native2s_submit.sh` | pack bodies, 2 GPUs each, ~0.92 h |

- **DevDir-98.**
  - `stage/n3m05/make_dd98_n3m.py` derives these scripts from N3's filled scripts, which are pinned. N3's protocol is unchanged.
  - Changes: the bundle URI and sha, the vis_layout attestation (written after reading the member's config), RUN_ID, the prefixes `…/diag_dir_medium_20261203/eval_devdir98/<member>_native`, the job name, `--nice=50` and one guard.
  - The guard refuses N3's sha, N2's sha and any sha other than the member's. A local self-test refuses N3 and N2 and accepts only the member's sha.
  - The builder also refuses N3's, N2's, v1.2b's and the control's shas. It requires the member's URI and sha to match the job's `F1FAM_UPLOADED` line.
  - Dry runs: `DRYRUN_CHECK PASS` with `QNR_GUARD` attested and `N3M_GUARD ok`. A stand-in test on N3's bundle also passed (`stage/n3m05/dd98/TEST_standin_*`).
  - `READY dd98_n3m05_pack` was written at 17:27:12 EST. Lane pack2 took it at 17:27:39 EST.
- **R0-dev, slot and wrong scene.**
  - `stage/n3m05/make_n3m05_evals.py` derives these from qa_native_retrain's 13 pinned files. It applies one map, `stage/n3m05/eval_v2/DERIVATION.txt`: names, outputs, directories, and the queue moved from `advanced` to `general` with `--nice=50`.
  - Fill refuses N3, N2 and any sha but `3c1d7039`.
  - Dry runs (`logs/n3m05/fill_eval_v2.out`): `EVAL_DRY_PASS` ×3.
  - Outputs: `…/eval_r0dev/n3m05_native`, `…/eval_r0dev/n3m05_native_wrongscene` and `…/slot_diag/n3m05_native/slot`.
  - `stage/n3m05/eval/` (v1) is superseded: its slot dry check failed because v1 put `--nice=50` on the `--no-requeue` line (`eval/SUPERSEDED.txt`).

## Read-out `stage/n3m05/readout_n3m05.sh`
- **Usage.** `bash stage/n3m05/readout_n3m05.sh OUTDIR <n3m05 dd98 preds> <N3 dd98 preds> <B1' primary dd98 preds> <R0-dev dir|-> <slot dir|-> 3c1d7039b7b026219d8d42d60a3caa86027a5ab5d8211f78186364cc3c0cb129`.
- **Output.** It prints `N3M05_RULE <ADVANCE|NOT_THIS|INCONCLUSIVE|DEFER>` with the precondition, C1 and C2 (from `fix_rule.py`), and C3 to C5 (from `readout_n3.py r0`/`slot`, run unchanged and pinned).
- **Missing readings.** It refuses any sha without an OK `MERGE_CHECK`. With the R0-dev readings unread, it never prints ADVANCE.
- **Stand-in tests** (`logs/n3m05/readout_test/`):
  - Synthetic DevDir-98 readings with N3's own R0-dev and slot readings gave ADVANCE, and reproduced N3_R0DEV (+1.5577) and N3_SLOT (+1.20 PASS).
  - Two cases gave NOT_THIS, as expected.
  - One case gave DEFER, as expected.
  - One case gave INCONCLUSIVE with the R0-dev readings unread, as expected.
  - An unchecked sha was refused.

## Proposed pack `dd98_p3` (not submitted)
- **Bodies.** `dd98_n3m025_native2s` (2 GPUs) and `dd98_n3m075_native2s` (2 GPUs): 4 GPUs on `advanced`, held, limit 01:15, about 0.92 h.
- **Dry run.** `read_pack dry PASS` at 17:33:20 EST.
- **Submit (orchestrator only).** `bash stage/dir_causal/read/read_pack.sh submit dd98_p3`.
- **Why these bodies.**
  - The two dose points turn n3m05's single medium reading into a dose curve under the same rule.
  - n3m05 is left out because pack2 carries it.
  - N3 with its slots shuffled is not derivable on DevDir-98, whose evaluator has no slot switch (pack2's `FOURTH_BODY` line).

## Limits kept
- One CPU job (180128). No GPU or training job, and nothing submitted to `advanced` or `general` (only `--test-only` dry runs).
- No job of another lane was touched, including 174491 and 174492.
- Development data only: no R1-dev file or quarantine path was opened, and no verdict tool was run.
- No Git, no deletions, no edits to other lanes' files.
- New files are under `stage/n3m05/`, `logs/n3m05/` and `reports/`, plus `stage/dir_causal/read/packs/dd98_p3/`, which the pack tool wrote. No weights came to Trinity.
