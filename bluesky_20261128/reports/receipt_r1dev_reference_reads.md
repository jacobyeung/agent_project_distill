# Receipt: R1-dev reference readings v1.1 and v1.2b (lane spatial_v2_v11/r1dev_reference_reads, 2026-12-02, trinity-2-18)

**Two 1-GPU `advanced` jobs read v1.1 and v1.2b on R1-dev. At 06:59 EST both were PENDING `QOSMaxNodePerUserLimit`.** Nobody has scored or opened their predictions.

| Arm | Job | Script | Output prefix (new) |
|---|---|---|---|
| v1.1 (9d0dbf45) | **179160** `a15_r1_v11_adv` | `stage/r1dev/eval_v2/v11_9d0dbf45_adv_submit.sh` | `gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r1dev_20261202/v11_9d0dbf45_adv/` |
| v1.2b (c0cb4050) | **179161** `a15_r1_v12b_adv` | `stage/r1dev/eval_v2/v12b_c0cb4050_adv_submit.sh` | `gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r1dev_20261202/v12b_c0cb4050_adv/` |

Live logs are under `.../eval_r1dev_20261202/live_logs/<arm>_adv/`.

## 1. Scripts
- **Generator.** `stage/r1dev/eval_v2/make_r1ref_adv.sh` copies the holdout lane's dry-run-passing `<arm>_{dry,submit}.sh`, pinned by sha256. It changes only what `stage/qa_eval_pack/RECIPE.md` prescribes:
  - `-p general -q general_qos` becomes `-p advanced -q adv_4gpu_qos`, in SBATCH_EXTRA and in the dry script's test-only line;
  - the job name gets the suffix `_adv`, also in the `squeue | grep` line;
  - the arm token becomes `<arm>_adv`, which gives new RUN_ID, output and live-log prefixes;
  - the line-1 comment.

  Each change is in `<arm>_adv_{dry,submit}.vs_general.diff`.
- **Unchanged:** bundle URI and sha pin, code tar 87ae2da1, `r1_dev`, 32 tokens, 1 shard, `--gpus-per-node=1 -c 16 --mem=256G --time=03:00:00 --no-requeue`.
  - The brief wrote the GPU request as `--gres=gpu:1`. The recipe keeps `--gpus-per-node=1`, which overrides the helper's built-in `--gpus-per-node=4`; adding `--gres=gpu:1` would only duplicate it. I followed the recipe, and squeue shows `gres/gpu:1`.
  - `--hold` is not added, because the brief asked for jobs that are not held.
- **Dry runs** (`logs/r1dev/ref_reads/dry_<arm>_adv.out`): both printed `DRYRUN_CHECK PASS <arm>_adv` with 0 unfilled pins. The sbatch line ends `-J a15_r1_<x>_adv -A mt01 -p advanced -q adv_4gpu_qos --gpus-per-node=1 -c 16 --mem=256G --time=03:00:00 --no-requeue`. The test-only line showed "to start at".
- **Prefixes:** all four new prefixes printed "matched no objects" before submission.

## 2. Submission
One submission per arm, with the count taken in the same SSH session. Before the v1.1 submission our `advanced` count was 9; before the v1.2b submission it was 10; after both it was 11 (`logs/r1dev/ref_reads/submit_<arm>_adv.out`).

**Queue at 06:59 EST:**
- Our node limit pins all our `advanced` jobs to `orchard-community-2`. On that node, 179093 and 179122 are running (1 GPU each).
- 179150 and 179152 (the F1 diagnostics, estimated to start about 08:11 and 08:17) wait for the same node, and so do 179160 and 179161. `squeue --start` gives N/A.
- 179094 (4 GPUs) is held. If it is released, it competes for the same 4 GPUs.

At about 2.2 to 2.4 h per reading, the readings finish about 2.5 h after each one starts. I held, released, cancelled and changed no job; ordering is the orchestrator's call.

## 3. Detached processes
Both were started with `setsid nohup` and leave a pid file in `logs/r1dev/ref_reads/`.

- **Watchdog** `stage/r1dev/eval_v2/watch_r1ref.sh`, pid 4046697.
  - **Polling:** one `sacct` + `squeue` poll a minute in one SSH session.
  - **Files:** current states go to `logs/r1dev/ref_reads/states.txt` and changes to `watch_status.txt`; the first RUNNING writes `R1REF_STARTED`.
  - **SSH failures:** after 5 consecutive failed polls it writes `R1REF_WATCH_DEGRADED` and slows to one poll every 10 min, but it never exits while a job is pending or running.
  - **Exit:** it ends with `WATCH_EXIT` / `R1REF_WATCH_EXIT` once both jobs are terminal.
- **Finisher** `stage/r1dev/eval_v2/finish_r1ref.sh`, pid 4046783.
  - **Input:** it reads `states.txt` and does not poll Orchard.
  - **On `COMPLETED 0:0`:**
    1. It lists the output prefix and requires the receipts tar to be there.
    2. It streams `merged_receipt.json` into memory (`gcloud storage cat`; no local copy) and passes it to `check_r1ref_receipt.py`.
    3. The checker requires the following:
       - `n_items`, `output_health.n` and r1_dev `n_raw`/`n_eval` all equal 10,446, with 0 lineage exclusions;
       - 0 error rows (`truncation_unknown_count` 0; the evaluator has no other per-row failure state, and any item failure fails the job);
       - benchmark `r1_dev` only, manifest sha 0d233c9a and evaluator item-set sha 62322fdf;
       - bundle and model-identity sha equal to the script's pin, with `model_source` bundle;
       - greedy decoding with 32 tokens, 1 shard and zero tool calls.
    4. It appends `R1REF_DONE <arm> <jobid> rows=10446 <prefix>`, with parse-none and truncated counts as health figures.
  - **On any other state:** it appends `R1REF_FAILED <arm> <cause>`. The cause is the last FATAL or Error line of the live log, read in memory with score-bearing lines filtered out. It does not resubmit.
  - **Exit:** it ends with `R1REF_FINISH_EXIT`, or with `R1REF_FINISHER_ORPHANED` if the watchdog dies without `WATCH_EXIT`.
  - **Tests:** the checker returns CHECK_FAIL on v1.2b's R0-dev receipt and on a wrong pin, and CHECK_OK on a synthetic R1-shaped receipt.
- **Where the scores are.** The job's own outputs carry scores, and nothing of this lane reads them:
  - `merged_receipt.json` holds a `tables` block, which the checker never touches;
  - `merged_tables.md` holds scores;
  - the job's live log `job_<id>.out` holds them too, because the launcher prints `merged_tables.md`;
  - the receipts tar `eval7_receipts_r1dev_<arm>_adv_20261202.tar` holds the per-item predictions.

  All of these stay on GCS. The finisher fetches no prediction file to Trinity and computes no score. Scoring belongs to the frozen gate tool (`logs/gate_v3/`).

## 4. Remaining reference readings (holdout lane's scripts, unchanged; not submitted by this lane)
Run each from `cd /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/r1dev/eval_v2`.

| Reading | Dry run | Submit | Resources |
|---|---|---|---|
| B0 prefill-32 | `timeout 120 ssh orchard 'bash -s' < b0_prefill32_dry.sh` | `timeout 120 ssh orchard 'bash -s' < b0_prefill32_submit.sh` | `-p general -q general_qos`, 4 GPUs, `-c 32`, 256G, 2.5 h limit, about 1.9 h, `NUM_SHARDS=4` |
| B1′ chosen pair, if lr1e-5 | `... < b1p_lr1e-5_primary_filled_dry.sh`, `... < b1p_lr1e-5_secondary_filled_dry.sh` | `timeout 120 ssh orchard 'bash -s' < b1p_lr1e-5_primary_filled_submit.sh`, `... < b1p_lr1e-5_secondary_filled_submit.sh` | same as B0 (4 GPUs, 2.5 h, about 1.9 h); export pin 265c5fd8 filled |
| B1′ chosen pair, if lr2e-6 | `... < b1p_lr2e-6_{primary,secondary}_dry.sh` | `... < b1p_lr2e-6_{primary,secondary}_submit.sh` | same |

- **Which B1′ pair.** Only the pair named on the `PAIR_CHOSEN` line of `logs/b1prime/accept_status.txt` is read. At 06:59 EST that line did not exist yet.
- **Partition.** These scripts are still on `general`. To run them on `advanced` instead, the same `make_r1ref_adv.sh` pattern applies (partition/QOS, `_adv` job name and prefix). On `advanced`, though, a 4-GPU job takes our whole per-user quota (4 GPUs on one node). It therefore cannot start while any of our 1-GPU jobs runs there.
- **Can each run as four 1-GPU shards?** Not with the current code tar. `orchard_eval_qa_launch.sh` runs all `NUM_SHARDS` shard processes inside one job (it requires `NGPU >= NUM_SHARDS`), then merges and uploads only the merged receipt. Splitting would take three things:
  1. A launcher option to run one shard index (`--shard-idx k --num-shards 4`) and upload that shard's preds and receipt to GCS.
  2. A fifth, CPU-only job (or a step on any node) that pulls the four shard outputs on Orchard and runs `python -m spatial_v2.eval_7bench_qa merge --num-shards 4`, then uploads the merged files.
  3. A new code tar. This changes the code sha the declaration lists (87ae2da1) and B1′'s `B1P_EXPECT_CODE_SHA256` pin, so it needs an orchestrator ruling that the protocol is unchanged. The items per shard and greedy decoding would be identical to the 4-shard job.

  A no-code alternative is one 1-GPU job with `NUM_SHARDS=1` (the protocol v1.1 and v1.2b use). It would take roughly 4 × 1.9 h, about 7 to 8 h, with the time limit raised to about 9 h. That is a change of SBATCH flags only. B1′ stages its tar under `B1P_STAGE_DIR=/tmp/b1p_eval`, a fixed path. Under Slurm's per-job private `/tmp` this does not collide, but check it before running several on one node. None of this is built.

## 5. Limits kept
- Two jobs were submitted (179160 and 179161), on `advanced`, not held. No other job was touched; 174491 and 174492 were not touched.
- Nothing was scored, no prediction or per-item ground truth was opened or fetched, and nothing was read from `stage/diag_v12b*/`.
- There was no Git and nothing was deleted.
- New files only, under `stage/r1dev/eval_v2/` (`*_adv_*`, `make_r1ref_adv.sh`, `watch_r1ref.sh`, `finish_r1ref.sh`, `check_r1ref_receipt.py`), `logs/r1dev/ref_reads/` and this receipt. Of `logs/r1dev/status.txt`, only appends.
- Orchard access used plain `ssh -o BatchMode=yes -o ConnectTimeout=45` under `timeout 90`/`150`, one session at a time. GCS access went through `gcloud_orchard.sh`, with `ls`/`cat` on the new prefixes only.
