# Receipt: lane `spatial_v2_v11/ac2_exact_counter_r1dev`

trinity-2-18, 2026-12-02, 19:08-20:12 EST. Workspace `/scratch/jjyeung/orch_home_distill/bluesky_20261128/` (relative paths below resolve there). Status lines: `logs/ac2_counter/status.txt`.

## Result
- **Tool built and fixed before the verdict:** `stage/ac2_counter/` (reading rule verbatim at the top of `README.md`). Its files, the pinned R1-dev scene digests and the frozen gate files are listed in `stage/ac2_counter/TOOL_MANIFEST.sha256`. That file's sha256 `b37c074d79e89b3e2b93eeb0b4116a8e1e12834a06a73151e06b7148163d8182` is the `AC2_TOOL_FIXED` line (20:10 EST). `run_r1dev.sh` refuses to run if either one differs.
- **Frame rule (`FRAME_RULE`):** every arm sees `stage3_data.select_zero_tool_eval_views(item, num_views=16, num_anchor_frames=32)`. On counting items this gives anchors [0,2,4,6,8,10,12,14,17,19,21,23,25,27,29,31], because those items have no contact frames, frame references, pins or transforms. The counter does not assume this list: it calls the evaluator's own loader and selector on each item and reads the frame index from each selected anchor's path, which must lie in the item's own room. `stage/ac2_counter/prove_frame_rule.py` (output `logs/ac2_counter/frame_rule.out`, `FRAME_RULE PROVEN`) shows the following:
  - The selector and every helper it reaches are byte-identical in the sealed, R0-dev, declared R1-dev and candidate f5 code tars.
  - The candidate's f5 `build_zero_tool_eval_inputs` differs from the declared one by insertions only, and none of them touches view selection or image loading.
  - `HFBaselineAdapter`, `ZeroToolAdapter`, `evaluate_items` and `load_selected_view_images` are byte-identical in the declared and f5 builds.
  - The launchers default `NUM_VIEWS` to 16.
  - All 31 R0-dev and R1-dev submit wrappers clear `NUM_*`, set no view, anchor or timestamp override and add no code overlay.
- **R0-dev reproduction (`AC2_R0DEV_REPRO PASS`):** the four rows equal `reports/diag_v12b_counting_habit.md` §2(b) and `logs/diag_v12b/vis_threshold_sweep.json` to 2 decimals:

  | row | {1} | {2} | {3-4} | >=5 | none |
  |---|---|---|---|---|---|
  | gold | 0.00 | 54.03 | 29.35 | 16.62 | 0.00 |
  | 8 px | 5.45 | 52.73 | 25.71 | 14.81 | 1.30 |
  | 20 px | 9.35 | 50.39 | 24.16 | 14.03 | 2.08 |
  | 64 px | 14.55 | 45.45 | 21.82 | 12.73 | 5.45 |

  Item-level checks:
  - All 385 items match the original per-item file: gold, the 8, 20 and 64 px counts and the per-instance maximum pixels.
  - Gold is reproduced on 385 of 385 items.
  - Instance-id sets equal the generator's on every single-category item.

  Run time: 98 rooms in 315 s on the remote node (16 workers on trinity-1-18) plus 2 s locally. Output is in `logs/ac2_counter/r0dev/20261203T010533Z/`; the first run, `20261203T001912Z`, gave the same result.
- **R1-dev staged, not run (`AC2_R1DEV_READY`):** the self-check passed (`logs/ac2_counter/r1dev_selfcheck_*.out`, latest after the fixes):
  - The declared files match `MANIFEST.sha256` (1f2e8459).
  - The evaluator item set has 10,446 items with hash 62322fdf.
  - The manifest has 58 rooms, equal to `scenes.txt`.
  - There are 1,212 counting items, equal to the gate's `COUNT_N`.
  - The T3(a) bands come from the frozen `gate_readout_v3.py` (3c3c9ed1). `GATE_V3.md` (3e9bcf63) equals the `GATE_FIXED` line, and `FROZEN_MANIFEST.sha256` is pinned at 5085a757.
  - On trinity-1-18 all 58 rooms' scene files are readable, and the r0lib and gen_questions hashes match.
  - The quarantine output directory and the table path are free.

  The 58 rooms' scene-file digests were recorded in `stage/ac2_counter/r1dev_scene_inputs.jsonl` without rendering anything.
- **Command (orchestrator only):** `bash /scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/ac2_counter/run_r1dev.sh go <logs/gate_v3/verdict_v3_<label>/<UTC>/verdict.md>`.
  - Runs on trinity-2-18 with one ssh session to trinity-1-18, CPU only. Expected time is about 5 min (allow 10).
  - It refuses unless the verdict file is a real verdict whose T3 table shows a candidate FAIL on a T3(a) band at the frozen bands.
  - It claims `logs/gate_v3/QUARANTINE_R1DEV_GOLD_EQUIVALENT_DO_NOT_OPEN/ac2_counter/` atomically, so it can run only once. The self-check log, the remote output and the per-item counts stay there.
  - It writes `logs/ac2_counter/r1dev_table.md` and its `.json` with exclusive creation. These hold four rows and five classes, each share with its band and a PASS/FAIL mark. The first line flags a perfect-reader FAIL at 8 or 20 px. The table also carries the reading-rule sentences with w copied from the verdict's T3(a) rows.

## Cross-check
Codex `gpt-6.2-astra`, high effort, read-only, wrapped in `lanemsg run spatial_v2_v11/ac2_counter_codex` (`stage/ac2_counter/codex_read/`). The review is in `reports/review_ac2_counter_codex.md`: **ISSUES (7)**. It confirmed the T3(a) classes, item set, denominator, bands, rounding, gold check and join.

Fixed:
1. `go` accepted any verdict file, or none. It now requires a real verdict with a candidate counting-band FAIL, validated before anything else is read. `stage/ac2_counter/test_verdict_parser.py` covers this with 8 cases, all passing, plus the real table format.
2. The self-check could print exception messages to public stderr. Under `go` its output is now kept in quarantine, and any exception message not written by the tool is withheld.
3. There was no pre-verdict digest. `AC2_TOOL_FIXED` now covers the tool manifest, `FROZEN_MANIFEST` is pinned, and extra files in `evalcode/` are refused.
4. The f5 proof checked only the call site. It now proves the f5 builder changes are insertions only and that the adapters are byte-identical.
5. Frame numbers were not bound to the room. Frame paths are now bound to the item's room, and the scene files are pinned by digest.
6. The output reservation was not exclusive. `go` now claims the directory atomically, checks for symlinks and creates the table exclusively.
7. Reversed anchor grids and pins were not handled. Reverse is now handled, and pins, camera endpoints and baked transforms are counted in the tally.

Rejected:
- Cryptographic authentication of the verdict file: the gate itself offers none; the path, label, structure and FAIL checks bind it as far as the gate allows.
- A checksum on the media tar: the evaluator's job, and the frames tar is pinned in `MANIFEST.sha256`. The counter never reads images.
- Room ids on the ssh command line: they are not per-item facts.

## Conduct
- No Orchard command, no GPU, no Git, no deletion. No edits to existing workspace files; new files only under `stage/ac2_counter/`, `logs/ac2_counter/` and `reports/`.
- Nothing from R1-dev was read or printed beyond counts and hashes: no prediction, score, item text or answer. The verdict tool and `go` were not run, and the quarantine directory was not opened.
- R0-dev per-item files under `stage/diag_v12b/` were read only by `repro_compare.py`. The R0 question file was copied to `stage/ac2_counter/r0dev_inputs/` only.
- trinity-1-18: seven ssh sessions in all, never more than two at once (two R0-dev runs, one digest run, one copy of the R0 question file, three checks), reading only and writing nothing there. Its `/scratch` is 100% full (9.3 GB free), so nothing may be written there.
- No classifier refusal.
