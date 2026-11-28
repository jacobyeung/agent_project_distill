"""Diagnostic & receipt generator for fp32 / bf16 numerical parity across prefix, masked, and KV-cached modes."""

from __future__ import annotations

import json
from pathlib import Path
import torch

from spatial_v2.arm_c_loader import DEFAULT_DA3_DIR
from work_bs3_fast_causal.causal_arm_c import CausalArmCTrunk, build_arm_c_trunk_safe

STEP1K_CKPT = "/scratch/jjyeung/orch_home_distill/spatial_v2/runs/kt6_s1a_arm_c_v1/ckpt_step_001000.pt"


def main() -> None:
    dev = torch.device("cuda:0")
    base = build_arm_c_trunk_safe(
        da3_path=DEFAULT_DA3_DIR,
        delta_ckpt=STEP1K_CKPT,
        trunk_mode="last4",
        rope_max_coord=27,
        include_metric_teacher=False,
        compute_file_hashes=False,
    )
    m = CausalArmCTrunk(base_trunk=base, use_token_pooling=False).to(dev).eval()
    gen = torch.Generator(device="cpu").manual_seed(101)
    rgb4 = torch.randn(1, 4, 3, 280, 280, generator=gen).to(dev)
    rgb8 = torch.randn(1, 8, 3, 280, 280, generator=gen).to(dev)

    fields = ("patch_tokens", "cam_tokens", "r_base", "t_base", "z_rel", "log_fx_w_base")
    receipt = {}

    torch.backends.cuda.matmul.allow_tf32 = False
    torch.backends.cudnn.allow_tf32 = False
    with torch.no_grad():
        for tag, use_math in [("fp32_math_sdpa_w4", True), ("fp32_default_sdpa_w4", False)]:
            ctx = (
                torch.nn.attention.sdpa_kernel(torch.nn.attention.SDPBackend.MATH)
                if use_math
                else torch.nn.attention.sdpa_kernel(
                    [
                        torch.nn.attention.SDPBackend.FLASH_ATTENTION,
                        torch.nn.attention.SDPBackend.EFFICIENT_ATTENTION,
                        torch.nn.attention.SDPBackend.MATH,
                    ]
                )
            )
            with ctx:
                o_ref = m.forward_reference_prefix(rgb4, autocast_bf16=False)
                o_msk = m(rgb4, streaming_causal=True, autocast_bf16=False)
                c = m.create_cache(8)
                st = [m.forward_step(rgb4[:, t : t + 1], c, autocast_bf16=False) for t in range(4)]
            rows = {}
            print(f"=== {tag} ===")
            for f in fields:
                a = getattr(o_ref, f)
                b = getattr(o_msk, f)
                k = torch.cat([getattr(s, f) for s in st], dim=1)
                scale = float(a.abs().max())
                rm_max = float((a - b).abs().max())
                rm_mean = float((a - b).abs().mean())
                rk_max = float((a - k).abs().max())
                mk_max = float((b - k).abs().max())
                rows[f] = {
                    "scale_max": scale,
                    "ref_vs_mask_max": rm_max,
                    "ref_vs_mask_mean": rm_mean,
                    "ref_vs_kv_max": rk_max,
                    "mask_vs_kv_max": mk_max,
                }
                print(
                    f"  {f:14s} scale={scale:8.2f} | ref-msk max={rm_max:.3e} mean={rm_mean:.3e} | "
                    f"ref-kv max={rk_max:.3e} | msk-kv max={mk_max:.3e}"
                )
            receipt[tag] = rows

        # BF16 W=8
        o_ref = m.forward_reference_prefix(rgb8, autocast_bf16=True)
        o_msk = m(rgb8, streaming_causal=True, autocast_bf16=True)
        c8 = m.create_cache(8)
        st8 = [m.forward_step(rgb8[:, t : t + 1], c8, autocast_bf16=True) for t in range(8)]
        rows_bf = {}
        print("=== bf16_w8 ===")
        for f in fields:
            a = getattr(o_ref, f)
            b = getattr(o_msk, f)
            k = torch.cat([getattr(s, f) for s in st8], dim=1)
            scale = float(a.abs().max())
            rm_max = float((a - b).abs().max())
            rm_mean = float((a - b).abs().mean())
            rk_max = float((a - k).abs().max())
            rk_mean = float((a - k).abs().mean())
            mk_max = float((b - k).abs().max())
            mk_mean = float((b - k).abs().mean())
            rows_bf[f] = {
                "scale_max": scale,
                "ref_vs_mask_max": rm_max,
                "ref_vs_mask_mean": rm_mean,
                "ref_vs_kv_max": rk_max,
                "ref_vs_kv_mean": rk_mean,
                "mask_vs_kv_max": mk_max,
                "mask_vs_kv_mean": mk_mean,
            }
            print(
                f"  {f:14s} scale={scale:8.2f} | ref-msk max={rm_max:.3e} mean={rm_mean:.3e} | "
                f"ref-kv max={rk_max:.3e} mean={rk_mean:.3e} | msk-kv max={mk_max:.3e} mean={mk_mean:.3e}"
            )
        receipt["bf16_w8"] = rows_bf

    out_p = Path("/scratch/jjyeung/orch_home_distill/work_bs3_fast_causal/parity_receipt.json")
    out_p.write_text(json.dumps(receipt, indent=2) + "\n")
    print(f"Saved {out_p}")


if __name__ == "__main__":
    main()
