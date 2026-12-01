# Receipt: N1_v4 m544-from-GCS wrapper, fix 2 (lane n1_v4_m544_from_gcs_fix2, 2026-11-30, trinity-2-18)

Tags: [V] verified this session by a direct read or run; [I] inferred. Nothing touched Orchard, no sbatch, no git, no deletions. GCS reads: about 0.35 MB (the 342,211 B `spatial_v2_code_v11.tar.zst` once for its hash, two sidecars, three `ls` of empty destinations). Hugging Face: two API JSON listings plus 23 MB of small files from `Qwen/Qwen3.5-9B@c2022362...` (no token was demanded). Disk added under `stage/n1_v4_m544_from_gcs/`: about 460 MB (mostly three self-test runs).

## Deliverables
- Wrapper v3: `/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/n1_v4_m544_from_gcs/orchard_submit_gcs_m544_v3.sh`, **sha256 `1c0c7b20d4df4ec9d5bcda8823b975afd0541993ce1574b3b37c43ca5752592b`** [V], 958 lines.
- Diff against v2: `.../orchard_submit_gcs_m544_v3_vs_v2.diff`, **393 lines (53 removed, 174 added; 13 of the added lines are the base-pin block)** [V]. v1 (`688d689b...`) and v2 (`833f7f24...`) are unchanged [V].
- Sources: `v3_parts/{m544_stage.py,payload_n1.sh,submit_n1.sh}` built by `scripts/build_submit_helper_v3.py` (still pure insertion into the original helper `fd431f55...`); a rebuild is byte-identical [V].
- Base-pin evidence: `base_pins_hf/tree.json` (HF API tree at the revision), `base_pins_hf/files/` (downloaded files), `base_pins_hf/verify.txt`.
- Self-test: `selftest_v3/run_all_v3.sh`; outputs `selftest_v3/run_all_v3_latest.txt` (Python 3.11.15) and `selftest_v3/run_all_v3_py36_latest.txt` (3.6.8).
- Brief diffs: `brief_edits_fix2_n1_new.diff`, `brief_edits_fix2_ruleE_n0.diff`, `brief_edits_fix2_ruleE_s2.diff`; pre-edit copies `brief_*_before_fix2.md` (all in `stage/n1_v4_m544_from_gcs/`).

## A. Base config and tokenizer: pinned, copied private, exported
**Trace [V by code read].** `BASE_HF_DIR` appears only in the launcher: `orchard_train_nav_vla.sh:355` (default snapshot path), `:367` (N0 copies every entry), `:371-374` (N1 copies every non-dot entry except `model*.safetensors*`, with `cp -L`). The trainer, `nav_policy.py` and `nav_dataset.py` never read it (no match). The trainer gets only `--init-ckpt ${STAGE_ROOT}/backbone_N1` (`launcher:361,473`) and loads it at `nav_policy.py:673-681`: `Qwen3_5ForConditionalGeneration.from_pretrained(INIT_CKPT)` (base `config.json`; weights through the m544 `model.safetensors.index.json`, which names only the 5 m544 shards, since the base index matches the skip pattern) and `AutoTokenizer.from_pretrained(INIT_CKPT)`. Nothing reads `chat_template`, a processor or `preprocessor_config.json` (no match in the three modules). **So a base directory without weight shards is sufficient for N1**; the base shards are skipped by name and never opened.
**Design (smallest safe).** The job copies exactly the pinned files from the source snapshot into a new job-private `/tmp/orch_<job>/base_hf/` (files 0444, dir 0555), hashes each copy as it is written, refuses on any mismatch or a missing required file, and exports that directory as `BASE_HF_DIR` to the launcher. Nothing unpinned is copied, so extra entries cannot reach `INIT_CKPT`; the shared-directory re-read race also closes. `basecheck` still refuses weight-like or adapter extras in the source (defence in depth; keeps n17a-d). Files: `v3:222-236` (pins), `v3:296` (`M544_BASE_COPY`), `v3:601-635` (`cmd_basecopy`), `v3:801` (call), `v3:920` (export `BASE_HF_DIR`), `v3:921` (handoff line).
**Pinned files** (source: `https://huggingface.co/api/models/Qwen/Qwen3.5-9B/tree/c202236235762e1c871ad0ccb60c8ee5ba337b9a`; every download matched its size and git blob sha1, or its LFS sha256 for `tokenizer.json`; `selftest_v3/prod_pins_check_v3.py basepins` re-checks this) [V]:

| file | role | sha256 |
|---|---|---|
| chat_template.jinja | required | a4aee8afcf2e0711942cf848899be66016f8d14a889ff9ede07bca099c28f715 |
| config.json | required | d0883072e01861ed0b2d47be3c16c36a8e81c224c7ffaa310c6558fb3f932b05 |
| merges.txt | required | a9d356d7bdf1ef4949e3e748e95b8e10ad9d4e2e838eddc38a0a7b6b94d1db8d |
| tokenizer.json | required | 5f9e4d4901a92b997e463c1f46055088b6cca5ca61a6522d1b9f64c4bb81cb42 |
| tokenizer_config.json | required | 316230d6a809701f4db5ea8f8fc862bc3a6f3229c937c174e674ff3ca0a64ac8 |
| vocab.json | required | ce99b4cb2983d118806ce0a8b777a35b093e2000a503ebde25853284c9dfa003 |
| LICENSE | optional | bbedc3fda3305820b977265f01b8619d87570a6739de3a5582c3464840f1e57a |
| README.md | optional | c5f5a8c2dddab69cfbf05279235aa5fddb137939a06539c4c7637aa900fef6d0 |
| preprocessor_config.json | optional | 27225450ac9c6529872ee1924fcb0962ff5634834f817040f444118116f4e516 |
| video_preprocessor_config.json | optional | 7768af27c1fafa9cc9011c1dc20067e03f8915e03b63504550e11d5066986d13 |

These 10 are every non-dot file of the revision that the launcher would copy (the repo also holds `.gitattributes`, 4 shards and the index, all skipped) [V]. Required = what a config or tokenizer load can read; optional = files the N1 trainer never reads, copied when present so `INIT_CKPT` matches a full snapshot [I: transformers' exact tokenizer file set on e_sv was not run]. The repo has no `generation_config.json` [V].

## B. One deadline from payload entry, bounded flush
The payload's first line prints `M544_PAYLOAD_START <UTC>` (`v3:160`); bash `SECONDS` counts from there. Everything that can stall (gcloud config copy from `/project`, code fetch, probes, base read and copy, staging) moved into `m544_prelaunch` (`v3:884-895`), started under `set -m` so it has its own process group (`v3:896-899`). The parent polls; past `M544_C_PRELAUNCH_DEADLINE_S=3600` + `M544_C_KILL_GRACE_S=30` (`v3:245-246`) it prints `M544_STAGE_REFUSED: pre-launch deadline ...`, sends TERM then KILL to the group (`v3:900-906`) and exits 5 (`v3:907-908`). Every staging step budget now ends at the same absolute deadline (`v3:302`). The EXIT-trap flush is bounded: each `gcloud storage cp` runs under `timeout -k 10 60` (`v3:178,181`). Worst case a refused job exits about 3,780 s (63 min) after `M544_PAYLOAD_START` [V by test with short constants; I for production timings]. `timeout`-wrapped children sit in their own process groups and can outlive the kill by at most their own `-k` grace; Slurm's step teardown reaps them [I]. **Monitoring marker:** the brief times the hang rule from `M544_PAYLOAD_START`: no `Starting Nav E2E VLA` and no `M544_STAGE_REFUSED` 65 min after it means a hang.

## E. Monitoring wording (before -> after)
- New N1 brief L51 -> L73. Before: `Verify at step 250: ... "pointer_ok": true, AND GCS holds .../best_snapshots/step_250_<uid>/BEST_BUNDLE_READY.json ... and .../best_bundle_pointer.json with "step": 250. ...` After: `Verify at step 250: the [val step=250] line logs finite metrics with "is_best": true; judge the step-250 best_bundle_gcs_sync event ("snapshot_ok": true, and "pointer_ok": true because the destination was empty at submit) and the immutable .../best_snapshots/step_250_<uid>/BEST_BUNDLE_READY.json (<uid> = the event's attempt_uid). Do not judge .../best_bundle_pointer.json by its step: it moves only when a later validation is better, so it legitimately stays at an earlier step when a later validation is not better, and it may already name a later step when read late. "pointer_regression_refused": true means the destination was not empty at submit; the snapshot stays valid and training continues; report it. .../best_bundle/ is published only at completion ...` Added L13: confirm `gs://.../nav_e2e_N1_v4_10pct_s17_k2500/` matches no objects before submit.
- N0 brief L30 -> L31. Before: `... and exports best_bundle/ locally; on GCS the best_bundle_gcs_sync event for step 250 reports "snapshot_ok": true and "pointer_ok": true, and .../step_250_<uid>/BEST_BUNDLE_READY.json ... plus .../best_bundle_pointer.json with "step": 250 exist. ...` After: the same three-point wording as N1 (judge event + immutable READY; `"pointer_ok": true` when the destination was empty at submit; pointer may legitimately stay or advance; `pointer_regression_refused` = destination not empty, report). Added L13: destination must be empty before submit.
- S2 brief L28 -> L29. Before: `At step 250: the best_bundle_gcs_sync event reports "snapshot_ok": true and "pointer_ok": true, and .../step_250_<uid>/BEST_BUNDLE_READY.json ... plus .../best_bundle_pointer.json with "step": 250 exist; ...` After: the same three-point wording. Added L12: destination must be empty before submit.
- Trainer basis [V]: `train_nav_vla.py:375-391` (`pointer_update_refusal`), `:509-555` (`pointer_regression_refused`, snapshot kept, training continues), `:1997-2020` (sync only on `is_best`). All three destinations matched no objects at about 22:15Z today [V].

## G. Preflight mode and earlier probes
- `ORCH_SUBMIT_PREFLIGHT=1` (train_nav N1 only; any other job is refused at submit, `v3:128-130`): after every submit-side refusal, the submit host runs the N1 payload itself as job id `preflight<UTC>p<pid>` in a new 0700 `/tmp/orch_<id>` (`v3:925-934`). It runs the gcloud config copy, code fetch and pin, tool probes, 512 B range read, the launcher's import preflight, the base-snapshot check and pinned copy against the real HF-cache layout (symlinks into `blobs/`), the work-root check, the launcher's `df -BG` parse and GCS metadata of the 4 parts, then stops (`v3:826`, `v3:909-912`): no weight download, no launcher, no sbatch; the space check is skipped there and printed. The live-log mirror does not start in preflight (`v3:184-187`). A real Slurm job id is numeric, so a job never runs in preflight mode (`v3:161`).
- In the job, before the download: the launcher's exact import preflight (same imports, `PYTHONPATH` order, offline env, caches in the probe dir), with `spatial_v2` from the default tar the launcher itself fetches, whose sha256 is logged (`v3:779-797`, own 600 s cap `v3:244`); and the launcher's own `df -BG /tmp | awk ...` read, which must parse to an integer and leave >= 250 GiB after the tar lands (`v3:808-813`).
- Order fix: `cmd_basecheck` applies the launcher's `model*.safetensors*` skip before anything else and no longer opens or stats entries; only pinned names are opened (`v3:587-598`). Dangling shard and index links pass (tests v02, v03).
- The brief runs the preflight before the dry run (N1 brief L16-33).

## H. N1 with no code URI
Submit refuses any `GCS_CODE_TAR` other than `gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v4_fsdp2.tar.zst` for train_nav N1 (`v3:141-142`); omitting it gives the v3 default, which is refused (test v08). The job's code-tar sha pin is unchanged.

## C. Recipe environment (brief only)
All three N1 command blocks start with the same `unset` of 62 names (N1 brief L18, L36, L54): every `${VAR:-...}` override the launcher reads (57) minus those the command sets (`ARM STEPS SEED NAV_RECIPE RUN_ID GCS_DST GCS_LIVE_LOG_URI`) and payload-internal ones, plus `PYTHONPATH`, `GCLOUD_BIN`, `ORCH_BUCKET`, `ORCH_SUBMIT_PREFLIGHT` (test n29b checks coverage against the launcher). Step-30 check (L72): the job log's effective recipe must equal N0_v4's in the launcher `Starting Nav E2E VLA` line (`sharding= steps= seed= exclude_scenes=`), the `NAV_RECIPE=v4 quota=... v4_flags=[...]` line (except the `--gcs-best-dst` prefix), the `"event": "train_start"` fields `sharding, trainable_scope, freeze_qwen_vision, dataset_samples, dataset_scenes, excluded_scenes, history_mode, drop_prev_action, proprio_mode, factorized_stop_head, subgoal_cond_move, balanced_quota, stop_oversample, action_class_weights, nav_recipe_v4, val_every, val_samples, world_size, crash_and_sharing`, and `lr_head` in steps 1..30. `LM_LR`, `BATCH_SIZE`, `GRAD_ACCUM`, `IMAGE_SIZE`, `HISTORY_FRAMES`, `AUX_POLAR_WEIGHT`, `ACTION_WEIGHT_CAP` are not logged before completion [V: `train_nav_vla.py:1708-1746,1956-1973`]; step 3 compares `run_summary.json` fields with N0_v4's.

## I. FSDP2 dependency tar (brief only)
N1 brief L12: before submit, the sidecar of `spatial_v2_code_v11.tar.zst` must start with `f22c174eeef273070134e4a19a2e1eb451942ee4035eb773a24f0b0f8442d7b6` and the object's own sha256 must equal it; both recorded. Today both equal it [V]. The pre-step-1 check also requires the in-job probe line `launcher spatial_v2 code tar sha256 f22c174e...` (recorded by v3, not enforced).

## Rebutted
None. Every ruled finding was confirmed in v2 before the fix: deadline set inside `m544_stage` after the code fetch (`v2:281`), unbounded flush (`v2:169,172`), dangling-link check before the skip (`v2:577-582`), v3 default code tar for N1 (`v2:43,53,58`), unpinned base files (`v2:566-588`; `launcher:371-374`).

## Accepted by the orchestrator (not changed)
- Arm disagreement through `SBATCH_EXTRA` export tricks (the documented command cannot trigger it).
- A same-user writer renaming the job-private directory; hashing of the final checkpoint directory before training.
- The 0555 directory mode on job-private scratch (v3 also makes `base_hf/` 0555; about 25 MB).
- Not ruled, left as is: the old N1 brief `brief_orchard_nav_n1_v4_full2500.md` (the new brief now says it replaces it; the old file was not edited); `cleancheck` still refuses a pre-existing non-empty launcher work root.

## Tests
`selftest_v3/run_all_v3.sh` with `TEST_PY=/home/jjyeung/.local/share/uv/python/cpython-3.11.15-linux-x86_64-gnu/bin/python3.11` (3.11.15, the closest to e_sv 3.10 on this node; it also has 3.6.8 and 3.12.13): **75 PASS, 0 FAIL** [V]. Same suite with `/usr/bin/python3.6` (3.6.8): **75 PASS, 0 FAIL** [V]. The payload runs the interpreter behind `selftest_v3/fakebin/pyshim`, which stands in for the torch import preflight (the test python has no torch) and can stall one helper command.
- The 58 v2 cases all pass unchanged in intent (n29 now also requires `M544_BASE_PINS_BEGIN`; n17a-d still refuse shadow files).
- New (17): v01 config one byte off -> refused (rc 5), launcher not started; v02/v02b HF-cache snapshot with config/tokenizer + dangling shard and index links -> accepted, `INIT_CKPT` holds exactly the pinned base files + m544 files; v03/v03b real files with production pins, required-only snapshot -> accepted, `INIT_CKPT/config.json` = pin; v04 deadline fires during the base copy (10 s deadline, 2 s grace; exit 5 at 13 s, stalled process killed); v05 deadline fires during the code fetch; v06/v06b preflight on a fixture -> `M544_PREFLIGHT_OK`, no m544 download, no sbatch, no launcher, dir 0700; v07 preflight refuses a bad base; v08 N1 with no code URI -> refused at submit; v09 preflight for a non-N1 job -> refused; v10 import-probe failure and v11 wrapped `df` output -> refused before any download; v12 production base pins = HF revision; v13 N1 dry run; n29b brief blocks parse and their `unset` list covers the launcher.
```
PASSED=75 FAILED=0   (3.11.15, selftest_v3/runs_20261130T221809Z)
PASSED=75 FAILED=0   (3.6.8,   selftest_v3/runs_20261130T221947Z)
```
Not tested here [I]: the real e_sv import, real Orchard `df`, gcloud on the Orchard login node, and production timings.

## What the launch lane does differently
Use v3 (`1c0c7b20...`) and the edited N1 brief. Before submitting: check the S2 dependency sidecar and object hash (`f22c174e...`), check that the destination is empty, run the **preflight** block (it needs `gcloud` on the login node's PATH and leaves a 0700 `/tmp/orch_preflight<UTC>p<pid>` holding about 25 MB and a gcloud-config copy; report its path for removal), then the dry run, then submit once. Every block carries the `unset` list. Time the hang rule from `M544_PAYLOAD_START` (65 min). At step 30, compare the recipe fields with N0_v4's. At step 250, judge the sync event and the immutable READY marker, not the pointer's step.

## Housekeeping
- Removable later (no deletion done): `selftest_v3/runs_20261130T221239Z/` (first run, one test-expectation bug since fixed), the two later runs once read, and `selftest_v3/_rebuild_check.sh`.
- `/scratch` 7-day cleaner: if the launch slips past about 2026-12-07, copy v3 to `/data2` with a throttled copy and re-check its sha256 first.
- One `sleep 600` seen during the stray check belongs to someone else's `/scratch/jjyeung/ff2_r3692/code/attic_loop.sh` (started 2026-11-27); left untouched.

## fix3 (v3b)
- New wrapper `stage/n1_v4_m544_from_gcs/orchard_submit_gcs_m544_v3b.sh`, sha256 `2de113172297888200c0ac97c44a528f4ce9ab1895c4059744603457da237037`; `bash -n` OK. v1, v2, v3 untouched.
- Diff vs v3 (`orchard_submit_gcs_m544_v3b_vs_v3.diff`, 3 hunks, 3 changed lines): `m544_budget tb "${M544_C_PROBE_TIMEOUT_S}"` before `head512` (line 775); `M544_C_DL_TIMEOUT_S` 1800 -> 2700 (`m544_budget` still caps the download at the time left of the 3600 s deadline); EXIT trap flushes only when `M544_PF = 0`.
- Tests: `selftest_v3/run_all_v3b.sh` (copy of run_all_v3.sh pointed at v3b, plus v14 failed preflight uploads nothing, via `selftest_v3/fakebin_upl/gcloud` logging gs:// uploads; v15 static check that the budget line directly precedes `head512`). 77/77 PASS on Python 3.11.15 (`run_all_v3b_latest.txt`) and on 3.6.8 (`run_all_v3b_py36_latest.txt`). Control run of the same suite against v3: v14 and v15 fail, as intended. No test encoded 1800 (test copies override the policy block). v15 is static, not behavioral.
- Brief: v3 path and sha256 replaced by v3b (lines 5, 14, 31, 49, 67); "30-min cap" -> "45-min cap" (line 5); new line 80 compares `image_size` and `history_frames` from `best_bundle/nav_policy_config.json` with N0_v4. Finding 4 not acted on.
