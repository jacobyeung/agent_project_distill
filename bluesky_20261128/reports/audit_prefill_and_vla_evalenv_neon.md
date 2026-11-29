# Independent Cross-Check Audit #3 (Checkpoint #42)

## Summary Verdicts
| Area | Verdict | Headline |
|---|---|---|
| 1. `--hf-prefill-answer` & Truncation Telemetry | **CONDITIONAL** | 1 verified P0 parse-failure bug on repeated `<answer>` tags (`B0-direct` MCQ bias) + P1 BPE/telemetry edge cases |
| 2. Stage-4a LIBERO Split-Env (`e_lb`/`e_sv`) & `EVAL_ONLY_BUNDLE_GCS` | **PASS** | 0 P0s; split-env isolation, IPC, `dt=1` parity, and byte verification are sound; 4 minor P1 hardenings |
| 3. Stage-4b Nav Metadata Polish | **PASS** | 0 P0s; `FREEZE_QWEN_VISION=1`, `lora_a`/`lora_b` casing, and export/cold-reload metadata verified; 2 minor P1 hardenings |

---

## Area 1 — `--hf-prefill-answer` & Truncation Telemetry (`CONDITIONAL`)

- **P0 — Repeated `<answer>` tag under `--hf-prefill-answer` breaks `parse_mcq_letter` (`spatial_v2/eval_7bench_qa.py:227, 241-248, 274-298, 880-883, 1066`):**
  `HF_FORMAT_INSTRUCTION` (default ON with `--hf-prefill-answer`) tells Qwen3.5 to emit `<answer>A</answer>` while `render_chat` already prefills `<answer>` (`eval_7bench_qa.py:994-995`). If the model emits `<answer>B</answer>` (or preamble + `<answer>B</answer>`), line 1066 builds `text = "<answer><answer>B</answer>"`. `_TAG_RE` (`<(?:MCQ_)?answer>(.*?)</(?:MCQ_)?answer>`, line 227) matches from index 0 to the first `</answer>`, returning `seg = "<answer>B"`. In `parse_mcq_letter` (lines 274-298), `marker` rejects `>` between `answer` and `B`, `^\(?([A-Za-z])\)?` rejects leading `<`, and option-text matching sees `"answer b"` -> returns `None` (score `0.0`), silently biasing `B0-direct` downward on MCQ. Fix: match innermost `<(?:MCQ_)?answer>` or strip nested opening tags in `_answer_segment`.
- **P1 — Truncated mid-closing-tag (`<answer>B</ans`) breaks `parse_mcq_letter` / open-label `parse_label` (`spatial_v2/eval_7bench_qa.py:248, 281, 339-341`):**
  When generation hits `max_new_tokens` mid-tag, `_TAG_RE` misses, line 248 returns `"B</ans"`, and `parse_mcq_letter`'s lookahead `(?=[\.\):,;]|\s|$)` rejects `<` (`None`). Non-prefill runs are unaffected by line 248 (anchored at `^`).
- **P1 — Qwen3.5 BPE pre-tokenizer boundary split (`spatial_v2/eval_7bench_qa.py:994-995`):**
  Qwen's byte-level BPE regex (`[^\r\n\p{L}\p{N}]?\p{L}+`) attaches `>` to following letters in free-form `<answer>A` (`["<answer", ">A"]` / `>word`), whereas prefilling `<answer>` forces a standalone `>` token before generation. Digits (`\p{N}`) are unaffected, but letter/label continuations sit on an off-distribution boundary (which also increases the chance of a leading space or repeated `<answer>`). Verify tokenization on the target Qwen3.5 snapshot.
- **P1 — `stop_strings` silent fallback & EOS-on-last-token truncation telemetry (`spatial_v2/eval_7bench_qa.py:795, 1050-1053, 1068-1071, 1463-1473, 1531-1558`):**
  - HF `StopStringCriteria` stops inclusive of `</answer>`, so `"</answer>" in decoded_new.lower()` (line 1068) is accurate when `stop_strings` is active. However, `except TypeError:` (line 1052) silently drops `stop_strings` without flagging the receipt.
  - `ZeroToolAdapter` (line 795) computes `n_new >= max_new_tokens` and ignores `out.get("finished")` from `stage2_model.py:4591`, falsely marking an EOS on token `max_new_tokens` as truncated (same for non-prefill HF at line 1071). Bundle receipts (lines 1531-1558) also omit `max_new_tokens`.
  - `_validate_model_args` (lines 1463-1473) silently ignores `--hf-prefill-answer` with `--bundle-dir` on direct CLI runs (`orchard_eval_qa_launch.sh:212` does fail closed).
- **Fairness (`B0-direct` vs `Spatial-V2`):** Media, 32-anchor grid, 16 views, 320×320 resize, greedy decoding, `max_new_tokens=32`, guard, and scorer match. Adding `HF_FORMAT_INSTRUCTION` + `nothink` + `<answer>` prefill is fair/conservative toward B0 **once** the double-`<answer>` MCQ parser bug is fixed.

---

## Area 2 — Stage-4a LIBERO Split-Env (`e_lb`/`e_sv`) & `EVAL_ONLY_BUNDLE_GCS` (`PASS`)

- **Verified Clean:**
  - `e_lb` imports & CUDA: `eval_spatial_v2_libero.py:56-62` and `libero_contact_dataset.py:19-31` import only stdlib + `numpy`/`torch` at top level; model/HF imports stay lazy inside `SpatialV2LiberoPolicy`. In `--policy-python` mode (`eval_spatial_v2_libero.py:1266-1280`), `e_lb` forwards `--device auto` verbatim without touching `torch.cuda`, and `libero_policy_worker.py:120` resolves `"cuda"` inside `e_sv`.
  - `PYTHONPATH` & zero `/project`/`/home` writes: `e_lb` gets `${CELL_ROOT}:${KIT_SHIMS}:${CODE_ROOT}:${SCRIPT_DIR}` (no DA3 deps) while `e_sv` gets `${CODE_ROOT}:${SCRIPT_DIR}:${DA3_SRC_DIR}:${DA3_DEPS_DIR}` (`orchard_vla_libero_s2_launch.sh:231, 485-491, 523`); `HOME="${EVAL_HOME}"`, `LIBERO_CONFIG_PATH`, GL shader caches, and `PYTHONDONTWRITEBYTECODE=1` keep all writes on `/tmp`.
  - IPC / deadlock / noise / `dt=1` parity: `_claim_protocol_stdout()` (`libero_policy_worker.py:44-50`) dups fd 1 and redirects fd 1 + `sys.stdout` to stderr before imports; client drains stdout in `_pump()` with `stderr=None` and lockstep stdin RPC (`eval_spatial_v2_libero.py:515-526, 573-575`). `RemoteSpatialV2LiberoPolicy` inherits `step_env_action()` (`eval_spatial_v2_libero.py:373-394`), stepping `AdjacentFrameVelocityTracker` every sim step and passing `gripper_vel` explicitly over IPC with lossless uint8 RGB base64 (exact `dt=1` and chunk parity).
  - `EVAL_ONLY_BUNDLE_GCS` & `--plus-camera-ids` & multi-cell merge: `gcloud storage du -s "${EVAL_ONLY_BUNDLE_GCS}/"` returns `<bytes>  <uri>` on one line; `awk '{print $1}'` matches GNU `find -type f -printf '%s\n'` (exact up to 9 PB) and fails closed on mismatch (`orchard_vla_libero_s2_launch.sh:262-265`), followed by full SHA-256 checks on both safetensors files inside `load_libero_policy_bundle`. `--plus-camera-ids` fails closed in both launcher (lines 475-480) and Python (lines 909-916, 1316-1317); `merge_eval_summary` (lines 1192-1221) merges per-installation cells safely and recomputes `paired_cam_drop_pp`.
- **P1 Hardening Notes (non-blocking):**
  1. `work_vla_libero_s2/libero_policy_worker.py:76`: `"metric" in n.lower()` is broader than `eval_7bench_qa.py:631` / `train_stage2.py:540` (`"da3_metric" in k`); any future tensor named `geometric`/`symmetric` would false-positive (0 matches today).
  2. `work_vla_libero_s2/libero_policy_worker.py:114-128`: `verify_single_checkpoint_bundle` runs before model load but does not raise immediately on `not ckpt["single_checkpoint_verified"]`, wasting ~30s loading 43 GB before the client rejects at `eval_spatial_v2_libero.py:539`.
  3. `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh:445, 492`: if `${ORCHARD_PROJECT}/st/gl` exists as a 0-byte file, `ORCH_GL_DEFAULT` becomes empty (`${ORCH_GL_DEFAULT:-egl}` guards it); in `EVAL_ONLY=1`, the `e_lb` preflight (line 492) runs after the 43 GB download rather than in Section 2b.
  4. `work_vla_libero_s2/orchard_vla_libero_s2_launch.sh:538`: `gcloud storage cp -r "${EVAL_DIR}" "${GCS_OUT_PREFIX}/"` would double-nest `eval/eval/` if a user manually overrides `GCS_OUT_PREFIX` to a prefix that already has `eval/` (safe with default `JOB_TAG`-unique `GCS_OUT_PREFIX`).

---

## Area 3 — Stage-4b Nav Metadata Polish (`PASS`)

- **Verified Clean:**
  - `FREEZE_QWEN_VISION` defaults to `1` (`work_nav_e2e_vla/orchard_nav_s2_launch.sh:41, 268-270`), and `spatial_v2_nav_bridge.py:707-709, 995-1002` enforces the freeze if either CLI or bundle sets it.
  - LoRA attribute casing is exact: `lm.model.visual` only ever receives `QwenVisionLoRALinear` (`spatial_v2/qwen_vision_features.py:63-70`, lowercase `lora_a`/`lora_b`), matching `_apply_freeze_qwen_vision_preserve_lora` (`spatial_v2_nav_bridge.py:616-626`) and `top_taps` (lines 1039-1042). `stage2_model.py:588-589`'s uppercase `LoRALinear` (`lora_A`/`lora_B`) is only injected into `DA3NestedBridge` (`stage2_model.py:916, 945`), and `set_trainable_scope("full")` (`spatial_v2_nav_bridge.py:1009`) handles both casings when freezing `mod.base`.
  - `stamp_export_metadata` (`spatial_v2_nav_bridge.py:1340-1410`) and cold-reload receipt (`train_nav_vla.py:1300-1332`) consistently distinguish `weight_storage_dtype` (+ counts) from `compute_dtype` (keeping legacy `export_dtype`), and added keys in `model_config.json` / `nav_bridge_config.json` are safely ignored/filtered on reload (`spatial_v2_nav_bridge.py:337-412, 822-823`).
- **P1 Hardening Notes (non-blocking):**
  1. `work_nav_e2e_vla/spatial_v2_nav_bridge.py:1398-1403`: `stamp_export_metadata` hardcodes `"da3_metric_exported": False` without checking tensor keys in the safetensors header it already parses (safe during export/reload due to `train_stage2.py:540` and `spatial_v2_nav_bridge.py:456`, but not self-verifying if called standalone).
  2. `work_nav_e2e_vla/orchard_nav_s2_launch.sh:41, 268`: does not validate `FREEZE_QWEN_VISION` is `0|1` (a value like `true` silently skips `--freeze-qwen-vision` unless the bundle itself sets `freeze_qwen_vision=true`).
