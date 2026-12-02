# Receipt: lane `spatial_v2_v11/qa_n3_smoke_fsdp2` (trinity-2-18, 2026-12-02, 17:02–17:15 EST)

Relative paths resolve under `/scratch/jjyeung/orch_home_distill/bluesky_20261128/`. Status lines in `logs/qa_native_retrain/status.txt`.

## Held smoke
- **Job 179552** (`a15_s3_f5nst3`), PENDING `JobHeldUser`, `advanced` / `adv_4gpu_qos`, gres/gpu=4, cpu=32, mem=512G, 45 min, Requeue=0. Submitted 17:09:51 EST with 7 of our jobs on `advanced`.
- **Release** (the orchestrator's chain; this lane never releases): `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release 179552'`.
- Script `stage/qa_native_retrain/smoke/submit_s3_f5nn_start3_fsdp4_adv.sh` (`6fa28a5b…`). It differs from the previous lane's `submit_s3_f5nn_start3_fsdp2_general.sh` (`aa38afb5…`) in only these settings: `-p advanced -q adv_4gpu_qos`, `--hold`, `--gpus-per-node=4`, `NGPUS=4`, the prefixes `…/qa_native_retrain_20261202/{smoke_e2e,live_logs}/s3_f5nn_start3adv` (both empty before submission) and the header comment. Generators: `make_smoke_n3_fsdp2_adv.py`, then `make_smoke_n3_fsdp4_adv.py`. Diff: `submit_s3_f5nn_start3_fsdp4_adv.vs_general.diff`. The dry run `selfcheck_dry_n3_fsdp4_adv.sh` printed `SELFCHECK_PASS`. Submitter: `submit_n3_fsdp4_adv_held_once.sh`.
- **Orchestrator instruction at 17:10:** the lane first submitted the 2-GPU version as 179544 (held). It cancelled 179544 while it was still held, so the job never started and wrote nothing. 179552 replaces it with 4 GPUs. The run uses **production N3's process layout**: four FSDP2 ranks with FP32 masters. NGPUS=4 is the launcher's default, and N3 uses that default. No other setting had to change, so the smoke does not keep a 2-rank layout inside the 4-GPU allocation.
- What the smoke runs: one Stage-3 step from the SMOKE_E2E bundle `8cee5c84…`, pinned as parent, with QA labels (GRAD_ACCUM 4). Then the FP32 export, the FP32 `--verify-bundle` with the live-digest check and the fixed probe, the upload and the completion marker. Expected time is about 30 minutes.
- Where the smoke still differs from N3: the pinned smoke parent, STEPS=1, the new prefixes, the 45-minute limit, and the state-free optimizer overlay. The overlay replaces AdamW with SGD at lr 0, so AdamW on FSDP2 is not exercised; v1.2b's Stage 3 ran AdamW on FSDP2 with the raw layout.

## Finisher
- **pid 597662** runs `stage/qa_native_retrain/smoke/watch_n3fsdp4_adv.sh 179552`; its polls go to `logs/qa_native_retrain/n3fsdp2_watch.txt`.
- It polls the job's state every 5 minutes while the job is held and every minute while it runs. When the job ends, it waits up to 5 minutes for the completion marker in the mirrored log, then fetches the receipt, the manifests, the sidecar and the live digest.
- It writes one line, `SMOKE_N3_FSDP2 <PASS|FAIL> job …`, with these checks: parent pinned and loaded, 4x launch and 4 ranks, step finite with QA labels, trainer done, VERIFY OK, fixed probe reached with KV parity below 1e-4, FP32 live digest equal across receipt, manifest and live file, receipt ok, all shas equal, upload verified, completion marker, native vis_layout exported, no traceback. The line also gives phase times.
- Its checker was tested on 179530's log (FAIL; it reports the drift error). Its field names were tested on v1.2b's real Stage-3 outputs: digest, shas and KV parity all parse.

## Second smoke's failure (179530), settled
- **Which check failed:** `verify_stage3_bundle`'s live-digest check (`train_stage3.py:324-329`). The digest hashes each tensor's name, shape, dtype and bytes (`:127-135`).
- **Why it failed:** with `SHARDING=none`, run_stage3 loads the parent in bf16 (`:574`). `enable_aux_slot_readout` then attaches a fresh AuxSlotReadout in default FP32 (`stage2_model.py:2425-2459`). The live state and the export therefore carry 24 FP32 aux tensors. The bf16 verify reload casts the whole model to bf16 before `load_state_dict` (`train_stage2.py:765-770`), so those tensors come back in bf16.
- **Decisive test:** `stage/qa_native_retrain/unit_check_n3_digest.py` on the v4 production functions, run on tiny native-layout models. Log: `logs/qa_native_retrain/unit_n3_digest/run1.log`, `N3_DIGEST_UNIT_CHECK PASS 5/5`.

| configuration | result |
|---|---|
| 179530's: bf16 load, fresh aux head, bf16 verify | the same "export drift" error; exactly the 24 aux tensors differ |
| bf16 load, no aux head, bf16 verify | digests match |
| 179527's: bf16 load, FP32 verify | 796 tensors differ |
| production: FP32 load, fresh aux head, FP32 verify, native layout | digests match bit-exactly; ok, KV parity 5.7e-07 |

- **Why production N3 cannot hit it:** N3's launcher defaults to `fsdp2`, so N3 loads FP32 masters, gathers them for the digest and the export, and verifies in FP32. v1.2b's own Stage 3 ran that path with the same fresh aux head. Its receipt (`gs://…/spatial_v2/s3_v12b_cov/cold_reload_receipt.json`) shows `strict_minus_new_aux_head`, `state_digest_match_live` true, ok true and KV parity 2.96e-05. The native layout adds no tensor to the state dict.
- **Verdict:** safe. No new tar; N3 keeps `f5native_v4qnr` `98315bb2…`, and the chain waiter (pid 576452, alive) is unchanged.

## Doubts about N3 completing
- Two things remain unproven at 9B, and smoke 179552 tests both:
  - The native-layout KV-cache parity must stay below 1e-4 in FP32. v1.2b's raw-layout value was 2.96e-05, a 3.4x margin, and native M-RoPE changes the decode positions.
  - The four-rank FSDP2 gather has not run on a native model.
- If the smoke fails either one, N3 would fail at its end, about 08:00 EST, and the fix must land before N3 is submitted at about 05:00.
- AdamW on FSDP2 with the native layout is not covered by any smoke; the overlay replaces it.
