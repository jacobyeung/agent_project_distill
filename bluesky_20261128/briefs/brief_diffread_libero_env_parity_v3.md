# Diff read: fixes to the LIBERO environment-parity jobs, v1 to v3 (read-only)

You are an independent reviewer from a different model family than the builder. You have Read, Grep and Glob only. Review one diff and its receipt. Do not praise, do not suggest style changes, and do not re-open rulings listed as settled.

## Why this exists

Two 1-GPU Slurm jobs re-run banked robot-manipulation baseline evaluations (LIBERO-Spatial 500 episodes, camera-shift `+Cam` 376 episodes, policies `B0` and `B1`) in a rebuilt cluster environment, to learn whether the environment alone moves the scores. A first hostile read (`reports/audit_libero_env_parity_build_neon.md`) found seven defects; the orchestrator ruled on each, and a builder implemented the rulings as `code_v3`, plus one further fix it found with a throwaway setup job. The jobs are queued in the held state and start in about seven hours. The setup path (network probe, environment build, imports, dataset-mixture registration, simulator imports and a rendered frame, companion-file checks) has run once on a real cluster node and passed. Nothing on the GPU path has run: the weights download, the policy server, the rollouts, and the new timeout, stall and termination handling.

The worst outcome is a comparison that looks valid but is not: a fix that changes what is evaluated (weights, episodes, seeds, worker split, preprocessing) relative to the banked runs. The second worst is a new guard that kills a healthy evaluation (a timeout or stall rule that fires during normal operation), wasting hours on the only GPU of its kind this account gets, or a hang the guards still miss.

## Read exactly these (paths relative to your working directory)

- `stage/libero_env_parity/code_v3_vs_v1.diff` : the change under review (about 570 lines)
- `stage/libero_env_parity/code_v3/libero_env_parity/libero_parity_launch.sh` : the result
- `stage/libero_env_parity/orchard_submit_parity_v3.sh`, `stage/libero_env_parity/watch_parity_v3.sh`
- `reports/receipt_libero_env_parity_fix1.md` : the builder's account (claims, not facts)
- `reports/audit_libero_env_parity_build_neon.md` : the findings the rulings answer
- `briefs/brief_fix1_libero_env_parity.md` : the rulings
- `logs/libero_env_parity/compare.py`
- the preserved evaluation kit under `stage/libero_env_parity/` as needed (`eval_ckpt.sh`, `vl_eval.py`, `vl_server.py`, the websocket client)

## Questions

1. For each of rulings 1, 2, 3, 4, 6, 7 and the extra fix 8 (`VLA_LOG_DIR`): is it implemented correctly? File and line.
2. Timeouts and stall rules. The banked runs took roughly 2 hours for both suites on a 4-GPU node with 15 simulator workers; these jobs run the suites one after the other on one GPU with a 6-hour limit. Using the banked per-episode timings recorded in the receipts or logs, can the per-cell `timeout` (100 minutes for `+Cam`, 150 minutes for LIBERO-Spatial), the 22-minute server-start rule or the 20-minute no-progress rule fire during a healthy run? Consider model load time for a 19 GB checkpoint, the first episode of each worker, and the slowest episodes (220 steps without success). What happens to a cell's results when its timeout fires: are finished episodes uploaded, and is the job's exit state distinguishable from success?
3. How is "a new episode finished" detected by the no-progress rule, and can that signal be absent during healthy operation (buffered logs, results written only at cell end)?
4. Does any fix change the evaluation relative to the banked runs: the worker count and split, seeds, episode order within a worker, environment variables seen by the simulator or the policy server, the package versions on the action path (the added `setuptools` pin, anything else newly installed), or the files the policy server loads?
5. The termination trap: on `TERM` from Slurm at the time limit, what runs, in what order, and how long can it take compared with Slurm's kill grace period? Can it upload partial results into a prefix in a way that a later complete run or the comparison script would mistake for complete results?
6. Companion-file checks: are the pinned checksums taken from a trustworthy record of the banked files, or from the same objects that are being checked (which would make the check circular)?
7. Anything in the diff that changes behaviour outside these jobs, or that could write into banked results.

## Output (at most 40 lines)

First line: `VERDICT: PASS`, `VERDICT: PASS-WITH-FIXES` or `VERDICT: FAIL`. Use FAIL only for a path to an invalid comparison, a guard that will fire on a healthy run, or a multi-hour hang, each following from the code as written.
Then one line per question. Then findings, most severe first, each with file and line, the concrete sequence of events, the cost, the smallest fix, and `CONFIRMED` or `PLAUSIBLE`. End with what you checked and found sound and what you could not check.
