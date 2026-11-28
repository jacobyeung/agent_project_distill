"""Real-weights GPU-4 G0 admission receipt:
  1. Real 40-block Arm C (`da3nested-giant-large` + `ckpt_step_001000.pt`) in BF16 on CUDA
     + live NativeMetricDepthHead + NativePoseScaleGravityHead + GeoControlSlots + VLA heads
     (qwen_oft, flow_expert, nav_head), ZERO `da3_metric` ViT.
  2. `action_loss`-only gradient flow into EVERY component:
     Arm C blocks[36..39], Arm C vit.norm, CameraDec, NativeMetricDepthHead (depth + s_cam + flow),
     NativePoseScaleGravityHead, GeoControlSlots (mask sampler + cross-attn + FiLM), and VLA head.
  3. Central finite-difference verification on live pose/depth/scale/mask/slots/Arm C weights.
  4. Real-RGB (K1-heldout capture) + real AdamW training step peak VRAM & latency +
     batch=1 RGB -> geometry -> slots -> action latency (N=1, 4, 8, 16 views).
"""

from __future__ import annotations

import json
import math
import time
from pathlib import Path
from typing import Dict, List

import numpy as np
import torch
import torch.nn as nn
import torch.nn.functional as F

from spatial_v2.arm_c_loader import DEFAULT_DA3_DIR, ArmCPretrainedTrunk
from spatial_v2.config import FlowExpertConfig, GeoControlSlotsConfig, NativeDepthConfig, VLAActionHeadConfig
from spatial_v2.data_k1_local import LocalK1CaptureDataset
from spatial_v2.native_depth import NativeMetricDepthHead, NativePoseScaleGravityHead
from spatial_v2.native_slots import GeoControlSlots
from spatial_v2.vla_expert import FlowExpert, NavActionHead, QwenOFTHead

DELTA_CKPT = "/scratch/jjyeung/orch_home_distill/spatial_v2/runs/kt6_s1a_arm_c_v1/ckpt_step_001000.pt"
OUT_JSON = "/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/gpu4_real_arm_c_admission.json"


class RealArmCE2EVLAProbe(nn.Module):
    """Real 40-block Arm C + live native depth/pose/scale/flow + GeoControlSlots + VLA action head."""

    def __init__(self, vla_mode: str = "qwen_oft", d_lm: int = 512) -> None:
        super().__init__()
        self.vla_mode = vla_mode
        self.trunk = ArmCPretrainedTrunk(
            da3_path=DEFAULT_DA3_DIR,
            delta_ckpt=DELTA_CKPT,
            trunk_mode="last4",
            rope_max_coord=27,
            include_metric_teacher=False,
            compute_file_hashes=False,
        )
        d_in = self.trunk.d_cat  # 3072
        self.depth_cfg = NativeDepthConfig(
            d_in=d_in, d_hidden=256, flow_horizons=(-1, 1, 4, 16), depth_fov_norm=True, use_scale_anchor=True
        )
        self.depth_head = NativeMetricDepthHead(self.depth_cfg)
        self.pose_head = NativePoseScaleGravityHead(self.depth_cfg)
        self.slots_cfg = GeoControlSlotsConfig(
            num_slots=32, slot_dim=256, stem_dim=64, mask_size=28, num_heads=8,
            multiscale_grid_sizes=(2, 4, 8), flow_horizons=(-1, 1, 4, 16),
        )
        self.geo_slots = GeoControlSlots(self.slots_cfg, d_patch_in=d_in, d_text_in=d_lm)
        self.slot_to_lm = nn.Linear(self.slots_cfg.slot_dim, d_lm)
        self.geo_to_lm = nn.Linear(7, d_lm)

        vla_cfg = VLAActionHeadConfig(
            vla_head_mode=vla_mode, d_model=256, num_heads=8, chunk_size=16,
            action_dim=7, proprio_dim=14, tap_layers=(12, 16, 24), detach_backbone=False,
        )
        if vla_mode == "qwen_oft":
            self.vla_head = QwenOFTHead(vla_cfg, lm_hidden_size=d_lm)
        elif vla_mode == "nav_head":
            self.vla_head = NavActionHead(vla_cfg, lm_hidden_size=d_lm)
        else:
            fe_cfg = FlowExpertConfig(
                tap_layers=(12, 16, 24), d_model=256, num_layers=2, num_heads=8,
                action_dim=7, chunk_size=16, proprio_dim=14, detach_backbone=False, ca_gate_init=0.1,
            )
            self.vla_head = FlowExpert(fe_cfg, lm_hidden_size=d_lm)

    def forward_action_loss(
        self,
        rgb: torch.Tensor,
        proprio: torch.Tensor,
        target_actions: torch.Tensor,
        target_nav_discrete: torch.Tensor,
        target_polar: torch.Tensor,
    ) -> Dict[str, torch.Tensor]:
        tout = self.trunk(rgb)
        geo = self.pose_head(tout, self.depth_head)
        slots = self.geo_slots(rgb=rgb, patch_tokens=tout.patch_tokens, geo_out=geo)
        # Live differentiable slot + geometric W(geometry) -> LM tap representation (zero .detach())
        slot_h = self.slot_to_lm(slots.slot_tokens.float())  # [B, K, d_lm]
        pmap = geo.pmap_world.float()  # [B, N, H, W, 3]
        flow0 = geo.depth_out.delta_p_obj[:, :, :, :, 0, :].float()  # [B, N, H, W, 3]
        pstat = geo.depth_out.p_stat.float().unsqueeze(-1)  # [B, N, H, W, 1]
        geo_toks = torch.cat([pmap, flow0, pstat], dim=-1)  # [B, N, H, W, 7]
        geo_h = self.geo_to_lm(geo_toks.mean(dim=(2, 3)))  # [B, N, d_lm]
        lm_h = torch.cat([slot_h, geo_h], dim=1)  # [B, K+N, d_lm]
        taps = {12: lm_h, 16: lm_h, 24: lm_h}

        if self.vla_mode == "qwen_oft":
            loss, out = self.vla_head.compute_loss(
                actions_gt=target_actions.float(),
                backbone_taps=taps,
                proprio=proprio.float(),
                detach_backbone=False,
            )
            pred = out.actions_mean
        elif self.vla_mode == "nav_head":
            loss, out = self.vla_head.compute_loss(
                nav_action_gt=target_nav_discrete,
                backbone_taps=taps,
                polar_subgoal_gt=target_polar.float(),
                detach_backbone=False,
            )
            pred = out.nav_logits
        else:
            loss = self.vla_head.compute_loss(
                target_actions.float(), proprio.float(), taps, geo_tokens=geo_toks, detach_backbone=False
            )
            pred = target_actions
        return {"loss": loss, "pred": pred, "geo": geo, "slots": slots}


def _grad_norm(mod: nn.Module) -> float:
    sq = 0.0
    for p in mod.parameters():
        if p.grad is not None:
            g = p.grad.detach().float()
            assert torch.isfinite(g).all().item(), "Non-finite gradient detected!"
            sq += float(g.pow(2).sum().item())
    return math.sqrt(sq)


def main() -> None:
    assert torch.cuda.is_available(), "CUDA required on GPU 4"
    device = torch.device("cuda:0")
    torch.manual_seed(42)
    torch.cuda.manual_seed_all(42)

    # Load 1 real K1-heldout clip (16 views, 280x280 ImageNet-normalized)
    val_ds = LocalK1CaptureDataset(split="val", num_views=16, grid_h=20, grid_w=20, random_subsample=False)
    real_sample = val_ds[0]
    rgb_16 = real_sample["rgb_da3"].unsqueeze(0).to(device)  # [1, 16, 3, 280, 280]
    capture_id = str(real_sample["capture_id"])

    proprio = torch.randn(1, 14, device=device)
    target_actions = torch.randn(1, 16, 7, device=device) * 0.2
    target_nav_discrete = torch.tensor([1], dtype=torch.long, device=device)
    target_waypoints = torch.randn(1, 3, device=device) * 0.5

    receipt: Dict[str, object] = {
        "gpu_name": torch.cuda.get_device_name(device),
        "capture_id": capture_id,
        "rgb_shape": list(rgb_16.shape),
        "da3_metric_exported": False,
        "action_loss_only_grad_norms": {},
        "finite_diff_checks": {},
        "train_step_profile_bf16_16views": {},
        "inference_latency_batch1_ms": {},
    }

    # 1. Verify action_loss-only gradient flow across ALL 3 VLA head modes on real Arm C (4 views for speed)
    rgb_4 = rgb_16[:, :4].contiguous()
    for mode in ("qwen_oft", "flow_expert", "nav_head"):
        torch.cuda.empty_cache()
        model = RealArmCE2EVLAProbe(vla_mode=mode).to(device)
        assert model.trunk.da3_metric is None, "da3_metric must NOT be instantiated!"
        model.train()
        model.zero_grad(set_to_none=True)
        res = model.forward_action_loss(rgb_4, proprio, target_actions, target_nav_discrete, target_waypoints)
        loss = res["loss"]
        assert torch.isfinite(loss).item()
        loss.backward()

        vit = model.trunk.da3.backbone.pretrained
        gnorms = {
            "arm_c_block36": _grad_norm(vit.blocks[36]),
            "arm_c_block39": _grad_norm(vit.blocks[39]),
            "arm_c_vit_norm": _grad_norm(vit.norm),
            "arm_c_cam_dec": _grad_norm(model.trunk.da3.cam_dec),
            "native_depth_head": _grad_norm(model.depth_head),
            "native_pose_scale_gravity_head": _grad_norm(model.pose_head),
            "geo_slots_rgb_stem": _grad_norm(model.geo_slots.rgb_stem),
            "geo_slots_box_head": _grad_norm(model.geo_slots.box_head),
            "geo_slots_masklet_conv": _grad_norm(model.geo_slots.masklet_conv),
            "geo_slots_all": _grad_norm(model.geo_slots),
            "vla_head": _grad_norm(model.vla_head),
        }
        for k, v in gnorms.items():
            assert v > 0.0, f"[{mode}] Zero gradient on {k}!"
        receipt["action_loss_only_grad_norms"][mode] = {k: round(v, 6) for k, v in gnorms.items()}

        # 2. Central finite-difference verification on qwen_oft (live pose, depth/scale, mask sampler, Arm C cam_dec)
        if mode == "qwen_oft":
            model.eval()
            eps = 1e-3
            fd_targets = [
                ("arm_c_cam_dec_fc_t", model.trunk.da3.cam_dec.fc_t.bias, 0),
                ("native_depth_scene_scale", model.depth_head.scene_scale_head[-1].bias, 0),
                ("native_depth_flow_head", model.depth_head.flow_head.bias, 0),
                ("native_pose_delta_xi", model.pose_head.delta_xi_head.bias, 0),
                ("geo_slots_box_head", model.geo_slots.box_head[-1].bias, 0),
                ("geo_slots_masklet_conv", model.geo_slots.masklet_conv[-1].bias, 0),
            ]
            # Recompute autograd in eval mode for exact deterministic match
            model.zero_grad(set_to_none=True)
            loss_eval = model.forward_action_loss(
                rgb_4, proprio, target_actions, target_nav_discrete, target_waypoints
            )["loss"]
            loss_eval.backward()
            fd_report = {}
            for name, param, idx in fd_targets:
                ag = float(param.grad.detach().float().view(-1)[idx].item())
                with torch.no_grad():
                    orig = float(param.data.view(-1)[idx].item())
                    param.data.view(-1)[idx] = orig + eps
                    lp = float(
                        model.forward_action_loss(
                            rgb_4, proprio, target_actions, target_nav_discrete, target_waypoints
                        )["loss"].item()
                    )
                    param.data.view(-1)[idx] = orig - eps
                    lm = float(
                        model.forward_action_loss(
                            rgb_4, proprio, target_actions, target_nav_discrete, target_waypoints
                        )["loss"].item()
                    )
                    param.data.view(-1)[idx] = orig
                num_g = (lp - lm) / (2.0 * eps)
                rel_err = abs(ag - num_g) / max(abs(ag), abs(num_g), 1e-4)
                sign_match = (ag == 0.0 and num_g == 0.0) or (ag * num_g > 0.0) or (abs(ag - num_g) < 1e-4)
                fd_report[name] = {
                    "autograd": round(ag, 6),
                    "finite_diff": round(num_g, 6),
                    "abs_err": round(abs(ag - num_g), 6),
                    "rel_err": round(rel_err, 4),
                    "sign_match": bool(sign_match),
                }
            receipt["finite_diff_checks"] = fd_report

        del model
        torch.cuda.empty_cache()

    # 3. Real-RGB (16 views) + real Arm C BF16 + real AdamW training step VRAM & latency + inference latency
    torch.cuda.empty_cache()
    torch.cuda.reset_peak_memory_stats(device)
    model = RealArmCE2EVLAProbe(vla_mode="qwen_oft").to(device)
    trainable = [p for p in model.parameters() if p.requires_grad]
    opt = torch.optim.AdamW(trainable, lr=1e-4, weight_decay=0.01)

    step_times_ms: List[float] = []
    for step_i in range(3):
        opt.zero_grad(set_to_none=True)
        torch.cuda.synchronize(device)
        t0 = time.monotonic()
        res = model.forward_action_loss(rgb_16, proprio, target_actions, target_nav_discrete, target_waypoints)
        res["loss"].backward()
        torch.nn.utils.clip_grad_norm_(trainable, 1.0)
        opt.step()
        torch.cuda.synchronize(device)
        step_times_ms.append((time.monotonic() - t0) * 1000.0)

    train_peak_gib = float(torch.cuda.max_memory_allocated(device)) / (1024.0**3)
    receipt["train_step_profile_bf16_16views"] = {
        "trainable_params": int(sum(p.numel() for p in trainable)),
        "total_params": int(sum(p.numel() for p in model.parameters())),
        "peak_vram_gib": round(train_peak_gib, 3),
        "step_times_ms": [round(x, 2) for x in step_times_ms],
        "steady_step_ms": round(float(np.mean(step_times_ms[1:])), 2),
        "final_loss": round(float(res["loss"].item()), 5),
    }

    # 4. Batch=1 RGB -> geometry -> slots -> action latency (N=1, 4, 8, 16)
    model.eval()
    with torch.no_grad():
        for nv in (1, 4, 8, 16):
            rgb_n = rgb_16[:, :nv].contiguous()
            torch.cuda.reset_peak_memory_stats(device)
            # Warmup
            for _ in range(2):
                _ = model.forward_action_loss(rgb_n, proprio, target_actions, target_nav_discrete, target_waypoints)
            torch.cuda.synchronize(device)
            lats = []
            for _ in range(8):
                t0 = time.monotonic()
                _ = model.forward_action_loss(rgb_n, proprio, target_actions, target_nav_discrete, target_waypoints)
                torch.cuda.synchronize(device)
                lats.append((time.monotonic() - t0) * 1000.0)
            arr = np.asarray(lats, dtype=np.float64)
            receipt["inference_latency_batch1_ms"][f"N{nv}"] = {
                "p50": round(float(np.percentile(arr, 50)), 2),
                "p95": round(float(np.percentile(arr, 95)), 2),
                "mean": round(float(np.mean(arr)), 2),
                "peak_vram_gib": round(float(torch.cuda.max_memory_allocated(device)) / (1024.0**3), 3),
            }

    Path(OUT_JSON).parent.mkdir(parents=True, exist_ok=True)
    Path(OUT_JSON).write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt, indent=2), flush=True)


if __name__ == "__main__":
    main()
