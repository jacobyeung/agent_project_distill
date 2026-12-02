# Receipt: F1 merge geometry and slot diagnostics (lane spatial_v2_v11/f1_merge_geometry_slot, 2026-12-02, trinity-2-18)

Bundle: `gs://cmu-gpucloud-jjyeung/spatial_v2/diag_v12b_b1p_merge_interp_05/consolidated_bundle`, weights sha256 `037070de9adaea63e7c5e4cf3b314e8e61ad868eed8845961f75156c8781d739` (40.31 GiB; files: dtype_manifest.json, manifest.json, merge_receipt.json, model_config.json, model_consolidated.safetensors(+.sha256), tokenizer/).

## 1. Jobs (diagnostics, not gate attempts)
- **Geometry T4(iii): job 179150** (`a15_gv21_geom_merge_interp_f1`), submitted 06:47:39 EST, not held. Output: `gs://cmu-gpucloud-jjyeung/spatial_v2/f1_merge_gate_diag/merge_interp05_f1/geom_v2_1/`.
- **Slot T4(iv): job 179152** (`a15_gv21_slot_merge_interp_f1`), submitted 06:47:52 EST, not held. Output: `.../f1_merge_gate_diag/merge_interp05_f1/slot/`.
- Both on `-p advanced -q adv_4gpu_qos`, `--gpus-per-node=1 -c 16 --mem=256G --no-requeue`, 00:30:00 / 01:30:00 (the gate's own requests). The job body is the gate's `stage/gate_v2/gate_job_body_v2_1.sh`, sha256-pinned and unchanged.
- Before submitting: 7 and then 8 of our jobs were on `advanced`. Both self-checking dry runs printed `DRYRUN_CHECK_PASS` (`logs/f1_merge_gate_diag/dryrun_checks.log`).
- No entry was written to `logs/gate_v2/reservations_v2_1/`, and no gate watchdog was used.
- **Neither job had started at 06:50 EST.** Both were PENDING `QOSMaxNodePerUserLimit`:
  - `adv_4gpu_qos` pins all our advanced jobs to one node. That node, `orchard-community-2`, had 8 of 8 GPUs allocated, 2 of them ours (179093, 179122).
  - Our quota had 2 GPUs free, but the node had none. The 06:50 premise that 2 or 3 GPUs were free does not hold at the node level.
  - `sbatch --test-only` estimated starts at about 08:11 and 08:17 ET. 179094 is PENDING `QOSMaxGRESPerUser`, estimated 08:43 ET.
  - These diagnostic jobs may compete with 179094 for our 4-GPU quota once 179093 and 179122 end. I held, released and cancelled nothing; any re-ordering is the orchestrator's call.

## 2. Finisher (detached)
- Script: `stage/f1_merge/finish_f1.sh 179150 179152 merge_interp05_f1`, started at 06:49 EST with pid 4032667 (pid file `logs/f1_merge_gate_diag/finish.pid`).
- **Polling:** one `sacct` poll a minute. State changes go to `logs/f1_merge_gate_diag/finish_watch.txt`; the first RUNNING state also writes `F1_JOB_STARTED`.
- **Read-out on COMPLETED:**
  - It downloads the small result files only, never weights, into `logs/f1_merge_gate_diag/readout_<UTC>/`.
  - It runs the gate's own `geom_compare_v2_1.py`, with tolerances read from `eval_g3_gate.py` (rot 0.5 deg, absrel 0.005, delta1 0.005, allowance rule A1.1).
  - It runs the gate's own `slot_compare.py`, whose rule requires the candidate's drop to be at least v1.1's drop minus 2.0.
  - The reference files are the ones v1.2b's verdict used: `logs/gate_v2/verdict_v2_1_v12b_c0cb4050/20261202T014741Z/` (`geom_v11/`, `geom_parent/`, `v11_slot_summary.json`, `parent_slot_summary.json`).
- **Lines it appends to `logs/f1_merge_gate_diag/status.txt`:**
  - `F1_GEOM_RESULT <PASS|FAIL> <metric: merge, v1.2b, v1.1, worse_by (v1.2b), tol, allowance, verdict | ...>`
  - `F1_SLOT_RESULT <PASS|FAIL> drop=<x> (v1.2b 1.78; bar as in the gate: drop >= v1.1 drop 1.72 - 2.0 = -0.28)`
  - On a non-COMPLETED state or a missing summary: `F1_GEOM_FAILED` / `F1_SLOT_FAILED <state and FATAL lines from the job log>`. There is no resubmission.
  - At the end: `F1_FINISH_EXIT`. It also exits after 5 failed polls or after 36 h.
- **Expected timing:** geometry about 9 min after its start and slot about 38 min after its start. On the test-only estimates, that is about 08:20 and 08:55 ET.
- **Test:** on v1.2b's own files, the same calls reproduce PASS/PASS and the v1.2b values.

## 3. R1-dev reading (built, NOT submitted)
**CONDITION: NOT to be submitted before `GATE_FIXED` appears in `logs/gate_v3/status.txt` AND the orchestrator says so.** Line 1 of both scripts carries the same condition.
- **Scripts:**
  - Dry: `stage/f1_merge/r1dev_merge_interp05_f1_adv_dry.sh`
  - Submit (held): `stage/f1_merge/r1dev_merge_interp05_f1_adv_submit.sh`
  - Generator: `stage/f1_merge/make_f1_r1dev.sh`. It works from v1.2b's R1-dev scripts, pinned by sha256; the diffs sit beside the outputs.
- **What changes from v1.2b's scripts:** the URI and pin, arm `merge_interp05_f1_adv`, job name `a15_r1_f1m_adv`, `-p advanced -q adv_4gpu_qos`, and `--hold`.
- **What stays as v1.2b's:** the code tar, `r1_dev`, 32 tokens, 1 shard, 1 GPU, 16 CPUs, 256G, 3 h and `--no-requeue`.
- **Dry run at 06:50 EST:**
  - It printed `DRYRUN_CHECK PASS merge_interp05_f1_adv`.
  - The sbatch line ends `-p advanced -q adv_4gpu_qos ... --no-requeue --hold`.
  - The test-only line shows "to start at" (`stage/f1_merge/r1dev_merge_interp05_f1_adv_dry.out`).
- **Prefixes:** both `eval_r1dev_20261202/{,live_logs/}merge_interp05_f1_adv/` are empty.
- **Run:**
  - `timeout 150 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < stage/f1_merge/r1dev_merge_interp05_f1_adv_submit.sh`
  - Then confirm `JobHeldUser`. The orchestrator releases the job.

## 4. What does not transfer from the gate tooling to a merged bundle
- **The attempts ledger and `gate_verdict_v2_1.sh`:**
  - The verdict script reads only `gs://.../gate_v2/<label>/` and the ledger `logs/gate_v2/reservations_v2_1/sha_037070de9adaea63__*`.
  - These diagnostics are in neither, by design.
  - A PASS here is therefore not a gate verdict. Sealing F1 needs a real gate attempt for sha `037070de…`, or a ruling that these runs count.
- **The acceptance script `stage/s3_v12b_launch/accept_bundle.sh` (15 checks):**
  - It reads `config_summary.json` and checks training steps, the qa count and the parent. The merged bundle has no `config_summary.json`; it has `merge_receipt.json` instead.
  - A merge therefore needs its own acceptance checks (the merge receipt, unchanged geometry tensors and the LM interpolation), not v1.2b's.
- **The node premise:** `adv_4gpu_qos` uses a 1-node-per-user limit, so free quota GPUs mean nothing when our node is full (§1).
- **Everything else transfers unchanged:** the job body loads the bundle by URI and sha256, and `geom_compare` reports `heads_trained` without gating on it.

## 5. Limits kept
- Two jobs were submitted (179150 and 179152), on `advanced` only and not held. No other job was touched.
- There was no Git and nothing was deleted.
- New files only, under `stage/f1_merge/`, `logs/f1_merge_gate_diag/` and `reports/`. All GCS writes go to new prefixes.
- Orchard access used plain `ssh -o BatchMode=yes -o ConnectTimeout=45` under `timeout 90`/`150`, one session at a time.
