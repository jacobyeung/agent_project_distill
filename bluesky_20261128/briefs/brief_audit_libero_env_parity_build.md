# Hostile read: re-run of two banked LIBERO baseline evaluations in a rebuilt environment (read-only)

You are an independent reviewer from a different model family than the builder. You have Read, Grep and Glob only. Do not praise and do not suggest style changes. Report defects with file and line, and say plainly when something is sound.

## Why this exists

Two baseline robot-manipulation policies, `B0` and `B1`, were evaluated on the LIBERO simulator three weeks ago: LIBERO-Spatial (500 episodes) and a camera-shift suite called `+Cam` (376 episodes). Banked results: `B0` 87.20% / 83.24%, `B1` 85.00% / 53.46%. The cluster software environment those runs used was deleted on 2026-11-30 and rebuilt with a different software renderer (OSMesa from mesalib 25.0) and several changed packages. A new model will soon be evaluated in the rebuilt environment and compared with these baselines. To learn whether the environment alone moves the scores, a builder prepared two 1-GPU Slurm jobs that re-run the banked `B0` and `B1` evaluations in the rebuilt environment, plus a script that compares results episode by episode. The jobs are queued in the held state and will start in about eight hours, so defects you find can still be fixed.

The worst outcome is a comparison that looks valid but is not: the re-run differs from the banked run in something other than the environment under test (other weights, other episodes, other seeds, other preprocessing, another policy-side library version), so a score change is blamed on, or hidden by, the wrong cause. The second worst is a job that hangs: the single GPU it holds is needed by other work, and the time limit is 6 hours.

## Read these (paths relative to your working directory unless absolute)

- `reports/receipt_libero_env_parity_build.md` : the builder's account (claims, not facts)
- `briefs/brief_orchard_libero_env_parity_b0_b1.md` : what the builder was asked to do
- `stage/libero_env_parity/` : everything in it, especially `code_v1/libero_env_parity/libero_parity_launch.sh`, `orchard_submit_parity.sh`, `watch_parity.sh`, and the evaluation code the launcher runs (`vl_server.py`, `vl_eval.py`, `eval_ckpt.sh` or their copies)
- `logs/libero_env_parity/compare.py` and any self-test output beside it
- `reports/receipt_orchard_restore_20261130.md` : how the environment was rebuilt and what changed
- `briefs/brief_orchard_eval_vla_libero_s2_full876.md` : the evaluation the new model will get
- `/scratch/jjyeung/repo_distill_push/vla_libero` or the directory the previous brief names for the new model's evaluation code (read only what question 7 needs)

## Questions

1. **Same weights.** Which exact objects does each job load as the policy checkpoint, and how is their identity verified inside the job (hash, size, CRC, nothing)? The receipt says both arms load a base-model folder instead of the arm-specific folders the banked runs used, and that all weights come from the checkpoint by strict loading. Verify that from the code: which tensors, configuration files, tokenizer files, image-processor files and chat templates come from the base folder, and could any of them differ between `B0`'s and `B1`'s original folders in a way that changes actions?
2. **Same episodes.** Trace how the episode list, initial states, seeds, camera perturbations, maximum steps and success criterion are fixed, for both suites. Name anything that differs from the banked run, including worker count and the order suites run in, and say whether it can change per-episode outcomes.
3. **Is the environment under test the one being tested?** The job builds a second Python environment in `/tmp` for the policy server from package indexes. Which process uses which environment? Does the simulator and renderer process use the rebuilt cluster environment (the thing we want to measure), or the freshly built one? Are the freshly built environment's versions pinned exactly, or can any package resolve to a newer version than the original run had? List unpinned or source-built packages that sit on the action path (model forward pass, image preprocessing, action decoding).
4. **Failure behaviour.** If compute nodes have no internet access, or a source build fails, or the policy server never comes up, does the job exit within minutes with a clear message, or can it wait until the 6-hour limit? Give the longest wait you can construct from the code.
5. **Results safety.** Can any path in the job write into the banked baseline results on GCS or onto `/project` or `/home` on the cluster? If the job times out after the first suite, do that suite's per-episode results reach GCS?
6. **`compare.py`.** Is the episode key enough to pair runs correctly? Does it stop loudly on missing, extra or duplicate episodes? Is the exact McNemar p-value computed correctly from the discordant counts?
7. **Comparability with the new model's evaluation.** The receipt says the new model's evaluation code cannot load `B0`/`B1`, so the baselines are scored by older evaluation code. Compare the simulator-side settings of the two code paths (episode set, seeds, initial states, maximum steps, success criterion, image size and preprocessing, camera perturbation set, action chunking or execution horizon). List every difference; these would confound the final comparison no matter what this re-run shows.

## Output (at most 50 lines)

First line: `VERDICT: PASS`, `VERDICT: PASS-WITH-FIXES` or `VERDICT: FAIL`. Use FAIL only for a path to an invalid comparison or a multi-hour hang that follows from the code as written.
Then one line per question 1–7. Then findings, most severe first, each with file and line, the concrete sequence of events, the cost, the smallest fix, and `CONFIRMED` or `PLAUSIBLE`. End with what you checked and found sound, and what you could not check from the files available.
