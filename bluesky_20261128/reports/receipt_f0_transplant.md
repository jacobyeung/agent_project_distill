# Receipt: F0 transplant parity test (lane `spatial_v2_v11/f0_transplant_layout_test`, trinity-2-18, 2026-12-02)

Status file: `logs/f0_transplant/status.txt`. Follower log: `logs/f0_transplant/follow_status.txt`.

## Jobs
- **Transplant `179118`** (`a15_diag_lmtx`, `preempt`, CPU 16c/128G/3 h). Submitted once at 04:36 ET from the unchanged `stage/diag_v12b_b1p/transplant/transplant_job_submit.sh` (sha256 `fa30edf0…`, equal to `MANIFEST.txt`; tool `48c22e74…`, payload `82d0a3df…`). Before submitting: the dry check printed `DRYRUN_CHECK PASS diag_lmtx` (`logs/f0_transplant/transplant_dry.out`), the prefix `gs://cmu-gpucloud-jjyeung/spatial_v2/diag_v12b_b1p_transplant_b1pshell/` matched no objects, and no `a15_diag_lmtx` job was queued. It started at 04:37 ET. Output: `…/diag_v12b_b1p_transplant_b1pshell/consolidated_bundle`; live log `gs://cmu-gpucloud-jjyeung/orchard_live_logs/diag_v12b_b1p/transplant/job_179118.log`.
  It completed at 04:43 ET (COMPLETED 0:0): bundle weights sha256 `3b821cc76d829ea30b680ebd20822bc7ca836c92a64a4b812868e789dfeb050e`, 427 LM tensors transplanted, slot gates 0.25 → 0, fusion gate and vision LoRA B already 0, nothing forced (log `logs/f0_transplant/transplant_job_179118.log`).
- **R0-dev evaluation `179122`** (arm `diag_b1pshell_3b821cc7_adv`, `a15_r0_diag_adv`, `advanced`, 1 GPU, HELD). Submitted once at 04:46 ET with 10 of our jobs on `advanced` before it; squeue shows `PENDING JobHeldUser`. Release (not done by this lane): `timeout 90 ssh -o BatchMode=yes -o ConnectTimeout=45 orchard 'scontrol release 179122'`.

## How the geometry and slot paths are off, and how that is verified
The evaluator has no runtime switch for these paths: `orchard_eval_qa_launch.sh` runs `eval_7bench_qa run` with `slot_intervention_mode` at its default `none`, and only `EVAL_EXTRA_ARGS` could add flags. The paths are switched off in the bundle weights, as the diagnosis report specifies for F0 (§3 rank 2, §5):
- `frontend.fusion_gate` = 0: the geometry delta added to the visual tokens is zero;
- `slot_cross_attns.16.slot_gate` and `slot_cross_attns.24.slot_gate` = 0: slot injection at L16/L24 is exactly zero (`native_slots.py`:745-806);
- every vision LoRA B (`lm.model.visual.*lora_b*`, 10 tensors) = 0: the vision tower runs as the pretrained one;
- every LM tensor = B1′'s (transplant tool, hash-pinned control export `1aaaf5c3…`).

Verification, all done by the detached follower before submitting, each failure stopping the submission. All four passed at 04:44–04:45 ET (`logs/f0_transplant/follow_status.txt`):
1. `stage/qa_eval_pack/bundle_check.py` against the B0 shell the bundle was built from (`lb_shell_b0_s2step0`; the v1.2b reference used by the merge lane differs by design: the shell lacks Stage 3's `aux_slot_readout` heads).
2. `stage/f0_transplant/f0_gate_check.py`: ranged GCS reads of exactly those tensors; prints `GATE_CHECK PASS` only if all are exactly 0. Negative test on the shell bundle: FAIL on both slot gates (0.25), fusion gate and vision LoRA B already 0.
3. Script parity: after substituting bundle URI, hash and arm token, the F0 dry and submit scripts are byte-identical to the B0-shell evaluation `179093`'s (`stage/qa_eval_pack/r0dev_diag_shellb0_75a3ed66_adv_{dry,submit}.sh`); checked on a test build, re-checked live (`logs/f0_transplant/parity_vs_b0shell_*.diff`). Same R0-dev items, code tar `spatial_v2_code_s3_v11_r0dev.tar.zst`, trained prompt, greedy, `MAX_NEW_TOKENS=32`, `NUM_SHARDS=1`, bundle path.
4. Dry-run payload: `SELFCHECK_PASS` (sbatch line `-p advanced -q adv_4gpu_qos --gpus-per-node=1 -c 16 --mem=256G --time=02:00:00 --no-requeue --hold`, test-only "to start at", RUN_ID) and zero `EVAL_*`/`SLOT*`/`GEOM*`/`DA3_*` variables in its env block (the script unsets all of them first).

GPU request: `--gpus-per-node=1`, as `stage/qa_eval_pack/RECIPE.md` §2 and jobs `179092`/`179093` use; it is the flag that overrides the helper's built-in 4 GPUs, and adding `--gres=gpu:1` would only duplicate it.

## Files (new, this lane)
- `stage/f0_transplant/make_adv_f0.sh`, `adv_lib_f0.sh`: copies of `stage/qa_eval_pack/make_adv.sh` and `adv_lib.sh`; only the output directories, comments and the submit-detail log line differ (`diff` them).
- `stage/f0_transplant/f0_gate_check.py`, `f0_follow.sh` (detached follower; pid in `logs/f0_transplant/follow.pid`).
- Built after the transplant: `stage/f0_transplant/r0dev_diag_b1pshell_<sha8>_adv_{dry,submit}.sh`; arm `diag_b1pshell_<sha8>_adv`, output `gs://cmu-gpucloud-jjyeung/spatial_v2/eval_r0dev_20261202/diag_b1pshell_<sha8>_adv`.

## Read-out (detached, same follower)
When the evaluation completes, the follower fetches its receipt tar, checks 2169 unique qids equal to v1.2b's, the bundle hash and zero tool calls, runs `stage/b1prime/readout_b1p_r0dev.py` twice with refs v1.2b, B0 and B1′ primary (paired against v1.2b, then against B1′ primary) and appends `F0_RESULT micro macro paired-vs-B1p-primary paired-vs-v1.2b` (F0 minus ref, macro, bootstrap 95% CI) to the status file; tables in `logs/f0_transplant/readout/`. Readings: within 1.0 macro of 52.60 means the layout and path are transparent for B1′'s weights; 3 or more below means they cost QA in themselves.

## Notes
- A read-only `rg` over `transplant_lm.py` with a pattern containing the text `rm ` tripped `rm_guard`, which queued a row in `/home/jjyeung/agent_project/agent/PENDING_USER_COMMANDS.md`. That row is a false positive: it deletes nothing and should be struck.
