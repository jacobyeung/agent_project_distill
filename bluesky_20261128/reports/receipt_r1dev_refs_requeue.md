# Receipt: R1-dev reference readings v1.1 and B0 requeued HELD on `advanced` (lane spatial_v2_v11/r1dev_refs_requeue, 2026-12-02, trinity-2-18)

**Two held jobs are queued on `advanced` and write to the prefixes the frozen gate reads: v1.1 is job 179202, B0 is job 179203. At 07:38 EST both were PENDING `JobHeldUser`.** Nobody has scored or opened their predictions.

| Arm | Job | Script | Result prefix (`gs://cmu-gpucloud-jjyeung/spatial_v2/…`) | Release |
|---|---|---|---|---|
| v1.1 (9d0dbf45) | **179202** `a15_r1_v11_adv2`, 1 GPU, 3:00 | `stage/r1dev/eval_v2/v11_9d0dbf45_adv2_submit.sh` | `eval_r1dev_20261202/v11_9d0dbf45` (live log `…/live_logs/v11_9d0dbf45`) | `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release 179202'` |
| B0 prefill-32 | **179203** `a15_r1_b0_adv`, 4 GPUs, 4 shards, 3:00 | `stage/r1dev/eval_v2/b0_prefill32_adv_submit.sh` | `eval_r1dev_20261202/b0_prefill32` (live log `…/live_logs/b0_prefill32`) | `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release 179203'` |

## 1. How the gate binds a reference reading, and the prefix choice
- **The verdict is never given a reference prefix.** `stage/gate_v3/gate_verdict_v3.sh` (frozen) hard-codes each reference's declared prefix from the GATE_V3.md V1.2 table:
  - v1.1: `eval_r1dev_20261202/v11_9d0dbf45`, live log `eval_r1dev_20261202/live_logs/v11_9d0dbf45`;
  - B0: `eval_r1dev_20261202/b0_prefill32`, live log `…/live_logs/b0_prefill32`;
  - v1.2b: `eval_r1dev_20261202/v12b_c0cb4050`.

  The shell passes these to `select_inputs_v3.py attempt`. With no ledger row, a reference's attempt 1 is its declared prefix (V5.2 rule 2). A ledger row is accepted only if its attempt 1 is the declared prefix; attempt 2 counts only after attempt 1 is marked INFRA_FAILED. A reference reading is bound by its single `eval7_receipts_*.tar` under that prefix, with its merged receipt. Job-log binding applies only to the candidate and B1′.
- **So a `_adv` or `_adv2` prefix is never read.** For v1.1 or B0, such a prefix has no ledger route without a false row: attempt 1 would have to be marked INFRA_FAILED at a declared prefix where nothing ran.
- **What I did.** I used the declared prefixes, which no job had ever written (all four printed "matched no objects" at 07:33 EST), instead of the `_adv2` prefixes the brief named. The script and job names carry `_adv2`. Under the frozen tool, v1.1 and B0 then bind as attempt 1 with no ledger row and no ruling. If the orchestrator prefers `_adv2` prefixes, a ruling is needed before the verdict can read them.
- **The prefix for v1.1** is `gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r1dev_20261202/v11_9d0dbf45`. The frozen shell finds it on its own and takes no argument for it.

## 2. The cancelled attempt (job 179160)
- **Cancellation.** The orchestrator cancelled job 179160 (`a15_r1_v11_adv`, 9d0dbf45, from `v11_9d0dbf45_adv_submit.sh`) at 07:31 EST (sacct: CANCELLED 0:0, start 07:19:30, end 07:31:23, 11:53 elapsed) to regain a four-GPU block. This was a scheduling cancellation, not a failed reading.
- **What it left** (listing only; nothing opened). There is no `merged_receipt.json`, no receipts tar and no predictions.
  - Under `…/eval_r1dev_20261202/v11_9d0dbf45_adv/`: `fail_logs/job_179160_shard_logs.tar` (10,240 B).
  - Under `…/live_logs/v11_9d0dbf45_adv/`: `job_179160.out` (745 B), `job_179160.err` (11,957 B) and `job_179160_shard_logs.tar` (10,240 B).
- **Why the gate is not confused.** The frozen tool never lists `v11_9d0dbf45_adv`, so the cancelled attempt cannot be counted or collide with the new one.
- **No ledger line.** The cancelled attempt needs no line in `logs/gate_v3/r1dev_attempts.tsv`, and none was added; the file does not exist. A row naming `v11_9d0dbf45_adv` as v1.1's attempt 1 would make the selector return `ERROR attempt 1 for v11 must be the declared prefix` and leave v1.1 unread. Nobody should add one.
- **Status file.** The previous lane's finisher (pid 4046783) wrote `R1REF_FAILED v11_9d0dbf45 job 179160 CANCELLED 0:0` at 07:31:56. My `R1REF_NOTE` line (07:37:25) records it as the orchestrator's cancellation and names 179202 as the replacement.

## 3. Scripts (`stage/r1dev/eval_v2/make_r1ref_requeue.sh`; sources pinned by sha256; diffs in `*.vs_src.diff`)
- **`v11_9d0dbf45_adv2_{dry,submit}.sh`** is copied from `v11_9d0dbf45_adv_*`, the pair 179160 ran from. It changes the following and nothing else:
  - the output and live-log prefixes, which become the declared ones;
  - the job name, `a15_r1_v11_adv2`, also in the `squeue | grep` line;
  - `--hold` appended to SBATCH_EXTRA;
  - the line-1 comment and the DRYRUN_CHECK label.

  RUN_ID stays `r1dev_v11_9d0dbf45_adv_20261202`. It names only the receipts tar, and the gate accepts any single `eval7_receipts_*.tar`. Unchanged: bundle and pin, code tar 87ae2da1, `r1_dev`, 32 tokens, 1 shard, `--gpus-per-node=1 -c 16 --mem=256G --time=03:00:00 --no-requeue`.
- **`b0_prefill32_adv_{dry,submit}.sh`** is copied from `b0_prefill32_*`, which was never submitted. It changes the following and nothing else:
  - `-p general -q general_qos` becomes `-p advanced -q adv_4gpu_qos`, in SBATCH_EXTRA and in the dry test-only line;
  - the time limit, 02:30:00 to 03:00:00;
  - the job name, `a15_r1_b0_adv`;
  - `--hold`;
  - the line-1 comment and the DRYRUN_CHECK label.

  The prefixes stay the declared ones, which were fresh and empty. Unchanged: the HF snapshot, `nothink`, the format instruction, prefill, the image-only processor, 32 tokens, `NUM_SHARDS=4`, `--gpus-per-node=4 -c 32 --mem=256G`, `--no-requeue` and RUN_ID.
- **B0 time limit.** The holdout lane's estimate (`PLAN_EVAL.json`, `stage/r1dev/gen_r1_eval.py`) is 1.87 h. It is 0.35 h of staging, model load and merge plus 10,446 items × 2.1 s per item per GPU ÷ 4 shards (1.52 h). The 2.1 s rate is described there as measured on R0-dev and the benchmarks, and conservative. The new 3:00 limit leaves 1.13 h to spare; the old 2:30 left 0.63 h, under the 45 minutes required.
- **Dry runs** (`logs/r1dev/ref_reads2/dry_*.out`). Both printed `DRYRUN_CHECK PASS` with 0 unfilled pins, and the sbatch line ends `… --no-requeue --hold`. `sbatch --test-only` gave v1.1 "to start at 08:04" and B0 "to start at 09:13", both on orchard-community-2.
- **Submission** (`logs/r1dev/ref_reads2/submit_*.out`). Each submission was preceded, in the same SSH session, by a guard that refused when our `advanced` count was 11 or more. The count was 9 before v1.1 and 10 before B0. squeue then showed 179202 and 179203 PENDING `(JobHeldUser)`.

## 4. Detached processes (`setsid nohup`; pid files in `logs/r1dev/ref_reads2/`)
- **Watchdog** `stage/r1dev/eval_v2/watch_r1ref2.sh`, pid 4109722.
  - **Polling:** one `sacct`+`squeue` poll a minute while a job runs, and one every 3 min while both are pending, because the previous lane's watchdog 4046697 still polls once a minute for 179161.
  - **Held jobs:** a held job counts as PENDING, never as failed, and a job sacct does not list yet is waited on.
  - **Files:** current states go to `states.txt` and changes to `watch_status.txt`; the first RUNNING writes `R1REF_STARTED <arm> job <id>`.
  - **SSH failures:** after 5 failed polls it writes `R1REF_WATCH_DEGRADED` and polls every 10 min.
  - **Exit:** it exits only when both jobs are terminal.
- **Finisher** `stage/r1dev/eval_v2/finish_r1ref2.sh`, pid 4109723.
  - **Input:** it reads `states.txt` and does not poll Orchard.
  - **On `COMPLETED 0:0`:**
    1. It lists the prefix and requires `merged_receipt.json` and exactly one `eval7_receipts_<RUN_ID>.tar`.
    2. It streams the receipt into `check_r1ref_receipt_v2.py`.
    3. The checker requires:
       - 10,446 rows (`n_items`, `output_health.n`, r1_dev `n_raw` = `n_eval`) with 0 lineage exclusions;
       - 0 error rows;
       - manifest 0d233c9a and item set 62322fdf;
       - the arm's identity and shard count;
       - the fixed protocol: v1.1 is bundle 9d0dbf45, greedy 32 tokens, 1 shard; B0 is hf_baseline 017d6fcd in the secondary protocol of V1.2 exactly, with `hf_stop_strings` 10,446 requested, 0 fallback, and 4 shards;
       - zero tool calls.
    4. It appends `R1REF_DONE <arm> <jobid> rows=<n> <prefix>`.
  - **On any other terminal state:** it appends `R1REF_FAILED <arm> <cause>`.
  - **What it never reads:** it never reads `tables`, never fetches predictions or the tar, and never resubmits.
  - **Tests:** the checker returned CHECK_OK on synthetic R1-shaped bundle and HF receipts. It returned CHECK_FAIL on a fallback stop or a wrong shard count, and on the real R0-dev B0 receipt, where only the R0/R1 set fields and the shard count failed. Its HF field names (`hf_generation`, processor, dtype, `hf_stop_strings`) all matched that receipt.

## 5. Gate binding items not yet done
1. **v1.2b (179161, held) writes to `…/v12b_c0cb4050_adv`.** The frozen tool reads v1.2b only at `…/v12b_c0cb4050`, so this reading would not enter the verdict. It is a reference row and not required. Before 179161 is released, the orchestrator can cancel it and submit a held copy with the declared prefixes, which `make_r1ref_requeue.sh` shows how to build, or it can rule. I did not touch it.
2. **B1′ readings must keep their declared prefixes.** These are `b1prime_v1/eval_r1dev/r1dev_<lr>_<protocol>`, with live log `…/live_logs/r1dev_<lr>_<protocol>`, and they need the V1.3 job-log binding. Moving the B1′ scripts to `advanced` with the `make_r1ref_adv.sh` pattern would rename those prefixes to `_adv`, and the readings would go unread. Copy them as B0 was copied here: partition and QOS only.
3. **Nothing for the candidate yet.** The candidate's V2.0 attestation and its `r1dev_attempts.tsv` registration are its launching lane's work.

## 6. Limits kept
- **Jobs:** two jobs were submitted on `advanced`, held, and none was released. No other job was held, released, cancelled or changed; 174491 and 174492 were not touched. Nothing went to `general`.
- **Data:** no scoring, no prediction or per-item ground truth opened or fetched, nothing read from `stage/diag_v12b*/`, and no benchmark data.
- **Access:** Orchard access used plain `ssh -o BatchMode=yes -o ConnectTimeout=45` under `timeout 90`, one session at a time. GCS was used only for listings and for one receipt `cat` through `gcloud_orchard.sh`.
- **Files:** no Git and no deletions. New files only: the four scripts and their diffs, `make_r1ref_requeue.sh`, `check_r1ref_receipt_v2.py`, `watch_r1ref2.sh`, `finish_r1ref2.sh`, `logs/r1dev/ref_reads2/` and this receipt. `logs/r1dev/status.txt` received appends only, and the gate ledger was not written.
