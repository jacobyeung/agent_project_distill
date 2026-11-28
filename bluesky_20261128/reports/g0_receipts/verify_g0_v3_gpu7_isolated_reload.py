"""Isolated Fresh-Subprocess Offline Cold-Reload Verifier for G0-v3 GPU-7 10.7B Consolidated Bundle.

Launched in a brand-new Python process with `HF_HUB_OFFLINE=1` & `TRANSFORMERS_OFFLINE=1`
AFTER the training process has freed GPU 7 and destroyed its process group.
"""

from __future__ import annotations

import gc
import json
import os
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, "/scratch/jjyeung/orch_home_distill")
sys.path.append("/scratch/jjyeung/envs/p1cpu/lib/python3.12/site-packages")

os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"

import numpy as np
import torch

from spatial_v2.fast_eval import eval_habitat_e0_fov
from spatial_v2.stage2_model import ArmCNativeFrontend, verify_gated_deltanet_fp32
from spatial_v2.train_stage2 import cold_load_consolidated_bundle

FP32_SENTINEL = 1.0001


def main() -> None:
    bundle_dir = Path(sys.argv[1])
    ref_pt = Path(sys.argv[2])
    out_json = Path(sys.argv[3])

    assert torch.cuda.is_available(), "CUDA required for GPU-7 isolated cold-reload verifier"
    device = torch.device("cuda:0")
    torch.cuda.set_device(device)

    cfg_text = (bundle_dir / "model_config.json").read_text(encoding="utf-8")
    trinity_path_free = (
        ("trinity" not in cfg_text.lower())
        and ("/scratch/" not in cfg_text)
        and ("/home/" not in cfg_text)
        and ("da3_metric" not in cfg_text.lower())
    )
    assert trinity_path_free, "Forbidden path or da3_metric found in exported model_config.json!"

    t0 = time.monotonic()
    reloaded, rel_meta = cold_load_consolidated_bundle(
        bundle_dir,
        device=device,
        dtype=torch.bfloat16,
        offline=True,
        verify_sha256=True,
    )
    reload_sec = time.monotonic() - t0
    assert rel_meta["verified_fp32_count"] == 72
    assert int(rel_meta["model_config"].get("optimizer_steps", 0)) == 1
    verify_gated_deltanet_fp32(reloaded, expected_count=72)

    rot_text = reloaded.lm.model.language_model.rotary_emb
    rot_vis = reloaded.lm.model.visual.rotary_pos_emb
    text_inv_freq_dtype = str(rot_text.inv_freq.dtype)
    text_orig_inv_freq_dtype = str(rot_text.original_inv_freq.dtype)
    vis_inv_freq_dtype = str(rot_vis.inv_freq.dtype)
    assert text_inv_freq_dtype == "torch.float32"
    assert text_orig_inv_freq_dtype == "torch.float32"
    assert vis_inv_freq_dtype == "torch.float32"

    # Hook ALL 24 linear_attn layers inside forward() to verify 72/72 FP32 + exact 1.0001 sentinel on layer 0!
    la_seen = {}
    handles = []
    for mod_name, mod in reloaded.lm.named_modules():
        if mod_name.endswith("linear_attn"):
            def _mk(mn: str):
                def _hk(m, inp, out):
                    for pname in ("A_log", "dt_bias"):
                        p = getattr(m, pname, None)
                        if p is not None:
                            la_seen[f"{mn}.{pname}"] = {
                                "dtype": str(p.dtype),
                                "first_val": float(p.data.flatten()[0].item()),
                            }
                    if hasattr(m, "norm") and hasattr(m.norm, "weight"):
                        la_seen[f"{mn}.norm.weight"] = {
                            "dtype": str(m.norm.weight.dtype),
                            "first_val": float(m.norm.weight.data.flatten()[0].item()),
                        }
                return _hk
            handles.append(mod.register_forward_hook(_mk(mod_name)))

    ref_data = torch.load(str(ref_pt), map_location="cpu", weights_only=False)
    batch_gpu = {k: v.to(device) for k, v in ref_data["inputs"].items()}
    reloaded.eval()
    with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
        rel_out = reloaded(
            rgb_qwen=batch_gpu["rgb_qwen"],
            rgb_da3=batch_gpu["rgb_da3"],
            input_ids=batch_gpu["input_ids"],
            attention_mask=batch_gpu["attention_mask"],
            prompt_attention_mask=batch_gpu["prompt_attention_mask"],
            timestamps=batch_gpu["timestamps"],
            view_mask=batch_gpu["view_mask"],
            proprio=batch_gpu["proprio"],
            return_logits=True,
            return_action_distribution=True,
        )
    for h in handles:
        h.remove()

    assert len(la_seen) == 72
    assert all(v["dtype"] == "torch.float32" for v in la_seen.values())
    la0_vals = {k: v["first_val"] for k, v in la_seen.items() if ".layers.0.linear_attn." in k}
    assert len(la0_vals) == 3
    for k, val in la0_vals.items():
        assert abs(val - FP32_SENTINEL) < 1e-6, f"Cold reload truncated {k} to {val}"

    parity = {
        "logits_max_abs_diff": float((rel_out.logits.detach().float().cpu() - ref_data["ref_logits"]).abs().max().item()),
        "z_final_max_abs_diff": float((rel_out.geometry.z_final.detach().float().cpu() - ref_data["ref_z"]).abs().max().item()),
        "actions_mean_max_abs_diff": float((rel_out.action_distribution.actions_mean.detach().float().cpu() - ref_data["ref_act"]).abs().max().item()),
    }
    assert parity["z_final_max_abs_diff"] <= 1e-4, f"z_final parity drift: {parity}"
    assert parity["logits_max_abs_diff"] <= 0.25, f"logits parity drift: {parity}"
    assert parity["actions_mean_max_abs_diff"] <= 5e-2, f"actions_mean parity drift: {parity}"

    # Verify fast_eval reports heads_trained=True and optimizer_steps=1 directly on this exported bundle!
    del reloaded, rel_out, rot_text, rot_vis, batch_gpu
    gc.collect()
    torch.cuda.empty_cache()
    with tempfile.TemporaryDirectory() as tmpdir:
        hab_npz = Path(tmpdir) / "hab_smoke.npz"
        np.savez(
            hab_npz,
            rgb=np.random.randint(0, 255, size=(2, 64, 64, 3), dtype=np.uint8),
            gt_depth=np.full((2, 64, 64), 2.5, dtype=np.float32),
            episode_ids=np.array([0, 0], dtype=np.int64),
            hfov_deg=np.array(90.0, dtype=np.float32),
        )
        fe_res = eval_habitat_e0_fov(
            device=device,
            npz_path=hab_npz,
            bundle_dir=bundle_dir,
            grid_size=12,
            max_episodes=1,
            offline=True,
        )
    assert fe_res["heads_trained"] is True
    assert fe_res["optimizer_steps"] == 1
    assert fe_res["da3_metric_exported"] is False

    payload = {
        "status": "PASS",
        "isolated_subprocess_pid": os.getpid(),
        "reload_sec": round(reload_sec, 2),
        "verified_fp32_count": int(rel_meta["verified_fp32_count"]),
        "optimizer_steps": int(rel_meta["model_config"]["optimizer_steps"]),
        "trinity_path_free": trinity_path_free,
        "rotary_dtypes": {
            "text_inv_freq": text_inv_freq_dtype,
            "text_original_inv_freq": text_orig_inv_freq_dtype,
            "vision_inv_freq": vis_inv_freq_dtype,
        },
        "sentinel_inside_cold_reloaded_forward": la0_vals,
        "parity": parity,
        "fast_eval_heads_trained": bool(fe_res["heads_trained"]),
        "fast_eval_optimizer_steps": int(fe_res["optimizer_steps"]),
    }
    out_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"[GPU-7 ISOLATED SUBPROCESS] PASS | parity={parity} | heads_trained={fe_res['heads_trained']}", flush=True)


if __name__ == "__main__":
    main()
