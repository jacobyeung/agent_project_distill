"""nav_v5 parity check, training side: the training validation input path on stored shard frames.

Runs in the PyTorch worker env BEFORE the evaluator's policy worker loads (one model on the GPU at a time). Loads the
bundle exactly as nav_policy_worker.py does (bf16 params on CUDA), builds `R2RCETrajectoryDataset` exactly as the
trainer's held-out validation does (hybrid history, the bundle's history settings), restricted to the given episode ids
and scenes, and runs `policy(...)` under bf16 autocast with all frames of one episode batched in fours (no instruction
padding). Writes one JSON line per frame: stop_logit, move_argmax, pred_rem_m.
"""
from __future__ import annotations

import argparse
import json
import time

import torch

from nav_dataset import R2RCETrajectoryDataset, nav_collate_fn
from nav_policy import load_nav_policy_bundle


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--bundle-dir", required=True)
    ap.add_argument("--shard-dir", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--episode-ids", required=True)
    ap.add_argument("--allowed-scenes", required=True)
    ap.add_argument("--device", default="cuda")
    args = ap.parse_args()
    t0 = time.time()
    device = torch.device(args.device if (args.device == "cuda" and torch.cuda.is_available()) else "cpu")
    param_dtype = torch.bfloat16 if device.type == "cuda" else torch.float32
    policy, _meta = load_nav_policy_bundle(args.bundle_dir, device=device, param_dtype=param_dtype)
    policy.eval()
    cfg = policy.cfg
    keep = [x.strip() for x in args.episode_ids.split(",") if x.strip()]
    scenes = [x.strip() for x in args.allowed_scenes.split(",") if x.strip()]
    ds = R2RCETrajectoryDataset(
        shard_dir=args.shard_dir, history_frames=cfg.history_frames, image_size=cfg.image_size,
        history_mode=cfg.history_mode, allowed_scenes=scenes, blocked_scenes=None, extra_shard_dirs=None,
        load_action_labels=True, stop_radius_m=float(cfg.stop_radius_m),
    )
    by_ep = {}
    for i, (e_local, t) in enumerate(ds.samples):
        eid = str(ds.episodes[e_local]["episode_id"])
        if eid in keep:
            by_ep.setdefault(eid, []).append(i)
    if sorted(by_ep) != sorted(keep):
        raise SystemExit(f"parity episodes missing from the shards: {sorted(set(keep) - set(by_ep))}")
    n = 0
    with open(args.out, "w", encoding="utf-8") as f, torch.no_grad(), torch.autocast(
        device_type=device.type, dtype=torch.bfloat16, enabled=(device.type == "cuda")
    ):
        for eid in keep:
            idxs = by_ep[eid]
            for b in range(0, len(idxs), 4):
                chunk = idxs[b : b + 4]
                batch = nav_collate_fn([ds[i] for i in chunk])
                out = policy(rgb_history=batch["rgb_history"], frame_mask=batch["frame_mask"],
                             instructions=batch["instructions"], proprio=batch["proprio"])
                sl = out["stop_logit"].detach().float().cpu()
                ml = out["move_logits"].detach().float().cpu()
                rem = out.get("pred_rem_dist_m")
                rem = rem.detach().float().cpu() if rem is not None else None
                for j, i in enumerate(chunk):
                    f.write(json.dumps({"episode_id": eid, "step": int(ds.samples[i][1]), "stop_logit": float(sl[j]),
                                        "move_argmax": 1 + int(torch.argmax(ml[j])),
                                        "pred_rem_m": float(rem[j]) if rem is not None else None}) + "\n")
                    n += 1
    print(f"[parity-train] {n} frames over {len(keep)} episodes in {time.time() - t0:.1f}s", flush=True)


if __name__ == "__main__":
    main()
