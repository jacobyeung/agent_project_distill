"""Local CPU test of navx_headprobe.py (no transformers here): a stub nav_policy module whose head is the REAL
NavActionHead source (exec'd from the staged nav_policy.py) and whose backbone is a tiny deterministic stand-in that
returns taps whose content depends on the frames AND the instruction (so swap/truncation paths are exercised).
Usage: python -B test_headprobe_local.py <code_dir> <shard_dir> <out_dir>
"""
import re
import sys
import types
from types import SimpleNamespace
from typing import Dict, List, Optional, Sequence, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F

code_dir, shard_dir, out_dir = sys.argv[1], sys.argv[2], sys.argv[3]
sys.path.insert(0, code_dir)
src = open(f"{code_dir}/nav_policy.py").read()


def cut(start, end):
    i = src.index(start)
    j = src.index(end, i)
    return src[i:j]


ns = {"torch": torch, "nn": nn, "F": F, "Optional": Optional, "Dict": Dict, "List": List, "Sequence": Sequence,
      "Tuple": Tuple, "NUM_ACTIONS": 4, "PROPRIO_DIM": 8, "AUX_POLAR_DIM": 3, "DEFAULT_TAP_LAYERS": (16, 24)}
exec(cut("class RMSNorm", "def collect_fp32_dtype_manifest"), ns)
exec(cut("class _CrossAttentionBlock", "@dataclass"), ns)
exec(cut("class NavActionHead", "def resolve_spatial_v2_tokenizer_dir"), ns)
NavActionHead = ns["NavActionHead"]
D = 32
calls = {"n": 0, "valid_frames": []}


class StubPolicy(nn.Module):
    def __init__(self):
        super().__init__()
        self.cfg = SimpleNamespace(history_frames=8, history_mode="hybrid_4g4r", image_size=256, proprio_mode="none", tap_layers=(16, 24))
        self.proj = nn.Linear(3, D)
        self.nav_head = NavActionHead(lm_hidden_size=D, tap_layers=(16, 24), d_model=16, num_heads=4, num_layers=2,
                                      factorized_stop_head=True, subgoal_cond_move=True, stop_uses_polar_cond=False,
                                      use_rem_dist_head=True)

    def encode_frames_visual(self, frames):
        return torch.zeros(frames.shape[0], 1, D)

    def forward_taps(self, rgb_history, frame_mask, instructions):
        b, k = frame_mask.shape
        assert rgb_history.shape[1:] == (8, 3, 256, 256) and rgb_history.dtype == torch.uint8
        calls["n"] += 1
        calls["valid_frames"].extend(int(x) for x in frame_mask.sum(1))
        fr = rgb_history.float().mean(dim=(3, 4)) / 255.0  # [B, K, 3]
        vis = self.proj(fr) * frame_mask[..., None].float()  # [B, K, D] one token per frame
        txt = torch.tensor([[float(len(s) % 7), float(sum(map(ord, s)) % 11)] for s in instructions])
        tok = torch.zeros(b, 2, D)
        tok[:, :, 0] = txt
        seq = torch.cat([tok, vis], 1)
        mask = torch.cat([torch.ones(b, 2, dtype=torch.bool), frame_mask.bool()], 1)
        return {16: seq, 24: seq * 0.5}, mask


def load_nav_policy_bundle(bundle_dir, device=None, param_dtype=None):
    torch.manual_seed(0)
    return StubPolicy(), {}


stub = types.ModuleType("nav_policy")
stub.load_nav_policy_bundle = load_nav_policy_bundle
sys.modules["nav_policy"] = stub
import navx_headprobe  # noqa: E402

sys.argv = ["navx_headprobe.py", "--bundle-dir", "x", "--shard-dir", shard_dir, "--out-dir", out_dir, "--device", "cpu",
            "--train-steps", "6", "--num-workers", "2", "--eval-stride", "3", "--batch-size", "16"]
navx_headprobe.main()
import collections  # noqa: E402
print("forward_taps calls", calls["n"], "valid-frame histogram", sorted(collections.Counter(calls["valid_frames"]).items()))
import json, hashlib  # noqa: E402,E401
m = json.load(open(f"{out_dir}/navx_headprobe_metrics.json"))
for mode, st in m["streams"].items():
    for hn, info in st["head_files"].items():
        p = f"{out_dir}/{info['file']}"
        assert hashlib.sha256(open(p, "rb").read()).hexdigest() == info["sha256"]
        sd = torch.load(p, map_location="cpu")
        fresh = StubPolicy().nav_head.to(torch.bfloat16)
        fresh.load_state_dict({k: v.to(torch.bfloat16) for k, v in sd.items()}, strict=True)
print("saved heads load strictly into a fresh head:", sum(len(st["head_files"]) for st in m["streams"].values()))
