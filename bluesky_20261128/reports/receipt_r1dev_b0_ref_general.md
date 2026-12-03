# Receipt: B0 R1-dev reference reading as one shard on one `general` GPU, held (lane spatial_v2_v11/r1dev_b0_ref_general, 2026-12-02, trinity-2-18)

**Job 179640 (`a15_r1_b0_gen1`, `general`, 1 GPU, 1 shard, limit 8:00) was PENDING `JobHeldUser` at 18:08 EST. It writes to B0's declared prefixes, which were empty at 18:06 EST.** The orchestrator cancels 179203 first and then releases this job:

`timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release 179640'`

Nobody has opened a score or a prediction. Job 179203 was not touched; at 18:06 it was PENDING (Priority) with an expected start of 23:54. It is no longer held.

**Start-time warning.** At 18:08, `sbatch --test-only` on `general` estimated a start of **21:31 EST** on orchard-community-4. At that moment every one of the 40 GPUs on community-[0-4], the node set `general` shares with `advanced`, was allocated. Slurm's estimate is a worst case, and a 1-GPU job can backfill as soon as one GPU frees. At that estimate the reading ends at about **03:10 EST**, later than 179203's worst case (start 23:54, end about 01:25). If the job starts on release (about 18:15), it ends at about **23:55 EST**.

## 1. What the verdict checks about the B0 reading, and why one shard passes each check
These checks come from `GATE_V3.md` V1.2 and V5.2, the frozen `gate_verdict_v3.sh`, `select_inputs_v3.py` and `gate_readout_v3.py`, and the derived `stage/v12b_native/gate_v3n/gate_verdict_v3n.sh` and `gate_readout_v3n.py`. B0's code paths in the derived files are the same as in the frozen ones.

| Check (code) | B0 requirement | One shard |
|---|---|---|
| Prefix (`gate_verdict_v3n.sh:374`, `sel` → `select_inputs_v3.py attempt`) | The prefix is hard-coded as `eval_r1dev_20261202/b0_prefill32`, with live log `live_logs/b0_prefill32`. The ledger has no `b0` row, so attempt 1 is the declared prefix. | Same prefixes in the script. |
| Tar (`one_tar`) | Exactly one `eval7_receipts_*.tar` under the prefix. | One tar, `eval7_receipts_r1dev_b0_prefill32_20261202.tar` (RUN_ID unchanged). |
| Tar binding (`load_tar`) | The merged receipt's `shard_receipts` must equal the tar's `receipt_shard*of*.json` members, **at least one**. `num_shards` must equal their count. Names must be `receipt_shard{i:02d}of{n:02d}`, indices 0..n−1. Each shard must have kind `eval_7bench_qa_shard`, the merge's identity and item set, the runtime guard on, 16 views or none recorded, and its own `preds_shard..` file with a matching digest. The merged rows must equal the shards' rows. | n = 1 satisfies every condition. The gate never fixes n; V1.2 says "at least one, `num_shards` of them". |
| Receipt (`Arm._check_receipt`, protocol `secondary`) | Identity `017d6fcd…7aa4` (pinned `REF_SHA["b0"]`), source `hf_baseline`, `bundle_sha256` None. Item set 62322fdf with n_items 10,446. Kind merged, `r1_dev` only, 0 tool calls, manifest 0d233c9a with 10,446/10,446 items. `hf_generation` must be the secondary protocol exactly (nothink, format instruction, prefill, 32 tokens, greedy, 1 beam, 16 × 320×320), the `ImageOnlyVLProcessor`, bf16. `hf_stop_strings` must show 10,446 requests and 0 fallbacks. | The model, HF variables, code tar and items are unchanged. Stop counts are summed over shards by `_merge_stop_strings`, so one shard gives 10,446. |
| Predictions (`load_preds`) | One header, the manifest's 10,446 qids, finite stored scores that the scorer reproduces. | The merge writes one header and the rows sorted by qid, as before. |
| Not read for B0 | Job logs and `DONE` events (only the candidate and B1′), job name, partition, GPU count, time limit, `elapsed`, latencies. | — |

**The declaration and the gate do not fix the shard count.** `DECLARATION.md` names none. The GATE_V3 §6 entry "4 × 1.87 h" is a cost-planning row. Neither the verdict tool nor the selector reads it. The v1.1 reference the gate will read (179409, `…/v11_9d0dbf45_r2`) is itself a 1-shard reading, and the v3n tests bind 1-shard fixtures (`receipt_shard00of01.json`). No ruling is needed.

## 2. One shard gives the same outputs as four
These points come from `stage/r1dev/code/spatial_v2/eval_7bench_qa.py` in code tar 87ae2da1:
- **Partition only.** `select_shard` sorts the items by qid and keeps `i % num_shards == shard_idx`. With n = 1 it keeps the whole set.
- **No state crosses items.** `evaluate_items` makes one `adapter.generate` call per item, batch 1. The HF adapter's `generate` builds that item's inputs and calls `model.generate(do_sample=False, num_beams=1, max_new_tokens=32, stop_strings=["</answer>"])`. Between items it keeps only telemetry counters (stop requests and fallbacks, toolchain binaries) and `last_media_meta`. There is no KV or prefix cache and no batching, so an item's output does not depend on which items share its shard or on processing order. The processing order is scene-grouped within a shard.
- **The merge concatenates.** `cmd_merge` concatenates the shards' rows, checks that their union equals the full item set, and writes `merged_preds.jsonl` sorted by qid.
- **Hardware.** `general` runs on the same nodes as `advanced` (orchard-community-[0-4]). B0's development-set 1-GPU reading 178382 ran on `general` (community-2, 16 CPUs, 128G) and passed the gate's R0-dev read-outs. v1.1's 1-shard R1-dev reading 179409 passed the same integrity check this finisher runs.

**What differs in the written files.** The tar members are `receipt_shard00of01.json` and `preds_shard00of01.jsonl`, not `..of04`. The merged receipt has `num_shards` 1 and a one-entry `shard_receipts`. The shard receipt has `n_shard_items` 10,446. Timing fields (`elapsed_sec`, `latency_ms*`) also differ. The verdict reads `num_shards` and the shard names only for the internal-consistency checks above, and it reads no timing field.

## 3. Scripts (builder `stage/r1dev/eval_v2/make_r1ref_b0_gen1.sh`; sources pinned by sha256; diffs in `b0_prefill32_gen1_*.vs_src.diff`)
`b0_prefill32_gen1_{dry,submit}.sh` are copies of `b0_prefill32_adv_*`. They change only the following:
- `NUM_SHARDS` 4 → 1;
- `SBATCH_EXTRA` becomes `-J a15_r1_b0_gen1 -A mt01 -p general -q general_qos --gpus-per-node=1 -c 16 --mem=256G --time=08:00:00 --no-requeue --hold`. The source had `-J a15_r1_b0_adv … -p advanced -q adv_4gpu_qos --gpus-per-node=4 -c 32 --mem=256G --time=03:00:00`;
- the dry run's `--test-only` line, with the same resources;
- the `squeue | grep` name, line 1 and the DRYRUN_CHECK label.

The following are unchanged, and the builder checks each one byte for byte: RUN_ID, `HF_BASELINE_DIR`, every HF protocol variable, 32 tokens, `r1_dev`, the code tar, and `GCS_OUT_URI`/`GCS_LIVE_LOG_URI`, the declared prefixes. The helper's base line `--partition=advanced --qos=adv_4gpu_qos --mem=512G` is untouched, as it is in the source. `SBATCH_EXTRA` follows it on the sbatch line and wins; the dry run printed the full line.

**Limits.**
- `general_qos` allows one GPU, one node, 1 running job and 5 submitted per user.
- Partition MaxTime is 12:00.
- CPU and memory are unlimited apart from DefMemPerCPU.

**Time limit: 8:00.**
- The projection is 5:40: about 2 min staging, then 10,446 × 1.91 s per item (178382's rate from shard launch to DONE, which includes load and merge), then about 5 min to merge and upload.
- The limit leaves 2:20 to spare and holds up to about 2.7 s per item (+42%).

**Dry run** (`logs/r1dev/ref_reads5/dry_b0_prefill32_gen1.out`): `DRYRUN_CHECK PASS b0_prefill32_gen1`, no unfilled pins.

**Submission** (`logs/r1dev/ref_reads5/submit_b0_prefill32_gen1.{out,time}`): the guard in the same SSH session counted 0 of our jobs on `general`. Job 179640 then showed PENDING `(JobHeldUser)` with 8:00 and `gres/gpu:1`.

## 4. Detached watch and finish (`setsid nohup`; state in `logs/r1dev/ref_reads5/`)
- **Watchdog** `stage/r1dev/eval_v2/watch_r1ref5.sh`, **pid 638781**. It is a copy of `watch_r1ref4.sh`.
  - It polls every 3 min while the job is held or pending and every minute while it runs.
  - A held job counts as PENDING.
  - After 5 failed polls it writes `R1REF_WATCH_DEGRADED` and polls every 10 min. It never gives up.
  - It writes `R1REF_STARTED b0_prefill32 job 179640 …` on the first RUNNING state.
  - It exits only on a terminal state.
  - First poll, 18:09:16: `PENDING JobHeldUser`.
- **Finisher** `stage/r1dev/eval_v2/finish_r1ref5.sh`, **pid 638814**. It is a copy of `finish_r1ref4.sh` with arm `b0_prefill32` and B0's shard count 1.
  - **On `COMPLETED 0:0`:** it requires `merged_receipt.json` and exactly one `eval7_receipts_r1dev_b0_prefill32_20261202.tar` under the declared prefix. It streams the receipt into `check_r1ref_receipt_v2.py hf_secondary 017d6fcd… 1`, which checks 10,446 rows, 0 error rows, identity, manifest and item set, the secondary protocol with stop telemetry, 1 shard and 0 tool calls, and records health counts. It never reads scores. It then writes `R1REF_DONE b0_prefill32 179640 rows=10446 <prefix> (…)`.
  - **On any other terminal state:** it writes `R1REF_FAILED`.
  - **Test:** the checker gave `CHECK_OK` on a synthetic 1-shard B0 receipt and `CHECK_FAIL` on the same receipt with 4 shards expected.

## 5. Doubts
- **Start time (above).** The job may not start before about 21:31. In that case it ends after the 4-GPU job's worst-case end.
- **Cancel before release.** If 179203 started before the orchestrator cancels it, both jobs could write to the declared prefix. That would leave two tars, or a failed `one_tar`. Cancel 179203 first, then release 179640.

## 6. Limits kept
- **Jobs:** one job submitted, held, on `general`. No job was released, held, cancelled or changed; 179203, 179307, 174491 and 174492 were untouched.
- **Data:** no score, prediction or ground truth was opened. Nothing in `stage/gate_v3/`, `stage/v12b_native/` or `logs/gate_v3/` was edited.
- **Files:** no Git and no deletion. New files only: the builder, the two scripts and their diffs, `watch_r1ref5.sh`, `finish_r1ref5.sh`, `logs/r1dev/ref_reads5/` and this receipt. `logs/r1dev/status.txt` received appends only.
