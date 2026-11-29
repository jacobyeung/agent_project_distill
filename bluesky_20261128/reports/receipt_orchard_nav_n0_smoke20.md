# Receipt: N0 20-step FSDP2 smoke on Orchard `advanced` (2026-11-29)

**Verdict: FAIL. The code crashed on the first forward pass. No training step ran.**

## Launch
- Before launch, `advanced` ran none of our jobs. Queue: 174491, 174492, 177070 (all `preempt`, PENDING).
- The script already sets `--gres=gpu:4` and `--mem=480G` through `#SBATCH`. The sbatch command overrode memory with `--mem=512G` (nodes have 1.86 TB) and passed `EXCLUDE_SCENES` through the environment.
- Job **177184** (`a15_cot_apnav0s2`) was submitted at 15:09Z, ran on orchard-community-2 from 15:11Z, and failed at 15:12:30Z.
- Logs: `/project/community/jjyeung/nav_v3_launch/logs/a15_cot_apnav0s2_177184.{out,err}`

## sacct
`177184.batch FAILED ExitCode=1:0 Elapsed=00:01:24 MaxRSS=174,225,488K (~166 GiB)`. Host RAM was safe at load.

## What passed before the crash (from the `train_start` event)
- Preflight OK: torch 2.6.0+cu124, transformers 5.3.0, fsdp2_pytree OK.
- `gated_deltanet_fp32_count: 72`. This is the count at start only; the post-wrap and export checks never ran.
- All 5 excluded scenes were filtered: `1LXtFkjw3qL, 5q7pvUzZiYa, 7y3sRwLe3Va, VFuaQ6m2Qom, VLzqgDo317F`. That leaves 59,111 samples across 56 scenes.
- Parameters: 9.42B total, 6.67B trainable. Weights take 8.77 GiB VRAM. World size 4.
- Staging from GCS (both code tarballs, shards and wall-recovery data) worked.

## Crash (all 4 ranks)
```
nav_policy.py:665 _run_lm_taps -> create_causal_mask(...)
TypeError: create_causal_mask() missing 1 required positional argument: 'cache_position'
```
In the pinned env (`e_sv`, transformers 5.3.0), `masking_utils.create_causal_mask` takes `cache_position` as a required positional argument. `nav_policy.py` in `nav_e2e_code_v3_fsdp2.tar.zst` omits it.

**Proposed one-line fix** in `work_nav_e2e_vla/nav_policy.py` `_run_lm_taps`: add `cache_position=pos_1d,` to the `create_causal_mask(...)` call, where `pos_1d = torch.arange(seq_len)` is already defined two lines above. The fix needs a new code tarball (v4) and a new smoke run. This lane did neither.

## Not measured (no step ran)
Loss finiteness, peak VRAM per rank, sec/step, 2,500-step ETA, cold-reload parity, GCS upload.

## Left untouched
- **177070** (queued `preempt` smoke) is still queued and not cancelled. It uses the same v3 tarball, so it will hit the same crash. The orchestrator decides whether to cancel it.
- 174491 and 174492 were not touched. No full run was launched. No edits, no Git, no deletions.
