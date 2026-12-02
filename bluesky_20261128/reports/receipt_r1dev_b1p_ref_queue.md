# Receipt: B1′ R1-dev reference reading (LR 2e-6, primary) built for `advanced`; submit BLOCKED by the job-count limit (lane spatial_v2_v11/r1dev_b1p_ref_queue, 2026-12-02, trinity-2-18)

**Nothing was submitted. At 08:58 EST we already had 11 jobs on `advanced`, so the guard refused (`BLOCKED submit-limit`).** The held copy is built and its dry run passes. One command submits it once, checks that it is held, writes the status line and starts its watch and finish:

```
bash /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/r1dev/eval_v2/submit_b1p_adv_held.sh
```

The raw submit, without the guard or the watch, is `cd /scratch/jjyeung/orch_home_distill/bluesky_20261128 && timeout 120 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'bash -s' < stage/r1dev/eval_v2/b1p_lr2e-6_primary_adv_submit.sh`. Once the job exists, it is released with `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release <jobid>'`.

## 1. What the gate requires for this reading (GATE_V3.md §1 V1.2–V1.3, §2 V2.1, §5 V5.2, §6)
- **Prefix.** The verdict reads B1′ only at its declared prefixes: result `gs://cmu-gpucloud-jjyeung/spatial_v2/b1prime_v1/eval_r1dev/r1dev_lr2e-6_primary` and live log `…/eval_r1dev/live_logs/r1dev_lr2e-6_primary`. The copy keeps both unchanged. At 08:58 EST both prefixes, and their parent `b1prime_v1/eval_r1dev/`, matched no objects.
- **Job log (V1.3).** Exactly one job log under the live-log prefix must carry `[<UTC>] DONE: <result prefix>/merged_receipt.json (hf_baseline …)` and exactly one `B1P_STAGE_OK <UTC> elapsed_s=<n> sha256=1aaaf5c3…92be89`. The tar's receipt must also be byte-identical to the standalone `merged_receipt.json`, and the receipt must name `hf_model_id` `B1prime/b1prime_v1_lr2e-6` and the primary protocol.
  - The script and the launcher produce these lines. The export pin is unchanged.
  - Two job logs under the prefix would make the reading INVALID. This is why the job is submitted once and why the runner refuses a second submit.
- **Order (V2.1, V6 order 3).** The B1′ reading may be submitted only after the pair choice. That choice was made at 08:56:31 EST (`PAIR_CHOSEN lr2e-6 primary`), and this lane's guard ran at 08:58 EST. The tool does not check this order (AC-4), so any later submission is also after the choice.
  - Because the chosen pair is a primary reading, B1′-CR equals B1′-LL. This is the only B1′ reading required.
- **Registration.** None is required. `logs/gate_v3/r1dev_attempts.tsv` registration and the attestation (V2.0, V5.2 rule 1) apply only to the candidate. A reference's attempt 1 is its declared prefix with no ledger row, so I wrote no ledger row. The ledger file does not exist.

## 2. Scripts (`stage/r1dev/eval_v2/make_r1ref_b1p_adv.sh`; sources pinned by sha256; diffs in `b1p_lr2e-6_primary_adv_*.vs_src.diff`)
- **The copy.** `b1p_lr2e-6_primary_adv_{dry,submit}.sh` is copied from `b1p_lr2e-6_primary_{dry,submit}.sh` (sha `6145fef2…`, `cb10cfde…`). It changes these lines and no others (4 lines in the dry script, 3 in the submit script):
  - SBATCH_EXTRA: `-p general -q general_qos` → `-p advanced -q adv_4gpu_qos`, `--time=02:30:00` → `03:00:00`, `-J a15_b1pe_r12p` → `a15_b1pe_r12p_adv`, and `--hold` appended;
  - the dry run's `sbatch --test-only` line (the same partition, QOS and time);
  - the `squeue | grep` line in the submit script;
  - header line 1 and the DRYRUN_CHECK label.
- **What stays byte-identical.** The generator checks these fields against the source: RUN_ID, every `B1P_*` (export URI, pin `1aaaf5c3…`, code pin `87ae2da1…`), HF settings (strip, no format instruction, no prefill, image_only, 320, model id, identity `2ecaebab…`), MAX_NEW_TOKENS 32, NUM_SHARDS 4, BENCHMARKS r1_dev, the code tar, GCS_OUT_URI and GCS_LIVE_LOG_URI.
- **Hashes.** dry `5dc05dff…`, submit `6d185cf4…`.
- **Time limit: 3:00.**
  - The holdout lane's estimate is 1.87 h (`PLAN_EVAL.json`, `gen_r1_eval.py`): 0.35 h for staging, model load and merge, plus 10,446 items × 2.1 s per item per GPU ÷ 4 shards (1.52 h). The 2.1 s rate is the conservative HF rate.
  - 3:00 leaves 1.13 h to spare, more than the 45 minutes required. The old 2:30 limit left 0.63 h.
  - Measured runs support the estimate. The R0-dev primary reading of the same export (job 178989, 1 GPU, 2,169 items) took 59:34 elapsed, with a receipt p50 latency of 1.38 s per item. At that rate one of four shards (about 2,612 items) runs for about 1.0 h plus staging.
- **Dry run** (`logs/r1dev/ref_reads3/dry_b1p_lr2e-6_primary_adv.out`). It printed `DRYRUN_CHECK PASS b1p_lr2e-6_primary_adv`, `unfilled pins: [none]` and 1 staging call line, and the sbatch line ends `… --time=03:00:00 --no-requeue --hold`. `sbatch --test-only` reported "to start at 11:09:36 on orchard-community-2, partition advanced". No job was created.
- **Submit attempt** (`logs/r1dev/ref_reads3/submit_b1p_lr2e-6_primary_adv.out`). The guard counted `ADV_COUNT_BEFORE=11` and exited with `BLOCKED submit-limit advanced count=11` before the submit script ran.
  - Our `advanced` jobs at 08:59 EST:
    - 3 × `a15_r0_f5_adv`;
    - `a15_r1_v11_adv2` 179202;
    - `a15_gv21_slot_ta065_fam`;
    - 2 × `a15_r0_f1fam_adv`;
    - `a15_b1pe_r0p1_adv`;
    - `a15_r1_b0_adv` 179203 (held);
    - `a15_s3_v12c` 179094 (held);
    - `a15_navx_bA_v7sp` 179133 (running).
  - The status line `BLOCKED submit-limit …` was appended to `logs/r1dev/status.txt` at 09:00:52 EST.

## 3. Watch and finish (built and tested; not started, because there is no job)
- **Why successors.** `watch_r1ref2.sh` (pid 4109722) reads its job list once at start, so it cannot pick up a new job. `finish_r1ref2.sh` (pid 4109723) handles only the v11 and b0 arms. Both are left running.
- **Successors**, under new names and the new directory `logs/r1dev/ref_reads3/`:
  - **`watch_r1ref3.sh`** is `watch_r1ref2.sh` with only its paths and labels changed.
  - **`finish_r1ref3.sh`** handles only `b1p_lr2e-6_primary`. On `COMPLETED 0:0` it checks the following:
    - the prefix lists `merged_receipt.json` and exactly one `eval7_receipts_b1prime_v1_eval_r1dev_lr2e-6_primary.tar`;
    - the receipt, streamed into the new `check_r1ref_receipt_v3.py hf_primary`, shows 10,446 rows, 0 error rows, manifest `0d233c9a`, item set `62322fdf`, identity `2ecaebab`, `hf_model_id` `B1prime/b1prime_v1_lr2e-6`, 4 shards, zero tools, and the primary protocol exactly (strip, no format instruction or prefill, stop telemetry `[]` with 0 requested and 0 fallback, 32 tokens, greedy, one beam, 16 × 320², image-only processor, bf16);
    - the job's live log, from which it counts only the `B1P_STAGE_OK` lines with the pinned sha and the `DONE:` lines for this prefix.
  - **What it appends.** `R1REF_DONE` or `R1REF_FAILED`. It never reads `tables`, never fetches predictions or the tar, and never resubmits.
- **Checker tests.**
  - On synthetic R1-shaped receipts it returned CHECK_OK. It returned CHECK_FAIL for each of: `nothink`, a fallback stop, model id lr1e-5, 2 error rows, and a wrong shard count.
  - On the real R0-dev primary receipt, only the R0/R1 set fields and the shard count failed, so every protocol field name and value matched.
- **Starting them.** `submit_b1p_adv_held.sh` starts both detached after it writes `jobs.txt`.

## 4. Limits kept
- **Jobs.** No job was submitted, held, released, cancelled or changed; 174491 and 174492 were not touched. The `lr1e-5` and `secondary` scripts were not touched, dry-run or copied.
- **Data.** No scoring, and no R1-dev prediction or ground truth was opened. From the R0-dev B1′ primary receipt I read only its non-`tables` fields, to match field names. Nothing under `stage/diag_v12b*/` and no benchmark data was read.
- **Access.** Orchard was reached through plain `ssh -o BatchMode=yes -o ConnectTimeout=45` under `timeout 90/120`, one session at a time (dry run, guarded submit, one squeue). GCS was used only for listings, through `gcloud_orchard.sh`.
- **Files.** No Git and no deletions. The new files are:
  - `make_r1ref_b1p_adv.sh`, the script pair and its diffs, `check_r1ref_receipt_v3.py`, `watch_r1ref3.sh`, `finish_r1ref3.sh` and `submit_b1p_adv_held.sh`, all in `stage/r1dev/eval_v2/`;
  - `logs/r1dev/ref_reads3/`;
  - this receipt.

  `logs/r1dev/status.txt` received one appended line.
