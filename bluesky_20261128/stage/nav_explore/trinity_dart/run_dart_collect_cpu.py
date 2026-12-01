"""Lane nav_explore_followup: policy-free DART collection on a Trinity CPU node (real habitat_sim 0.2.4, Mesa llvmpipe
software rendering at 512 px, the evaluator's own training frame pipeline), for when no Orchard GPU is free.

It calls the v6d tar's unchanged `eval_nav_closed_loop.evaluate_closed_loop` in collection mode (NAVX_DART_EPS=0.15,
NAVX_DART_POSTGOAL=150, 150 steps, train_onpolicy_v5 split, training scenes only; the function's own guards apply). Two
pieces are replaced because DART does not use the policy and no model weights are on Trinity:
  * the policy worker is an in-process stand-in (`FakeClient`): it returns fixed-form outputs computed from the frame it is
    shown (the shards' p_stop / pred_rem_m diagnostics therefore carry stand-in values; the trainer never reads them);
  * the parity check's training-side pass runs the same stand-in function on the STORED training-shard frames, so the
    parity record compares rendered frames with stored ones (PSNR, pose error, and the stand-in's outputs on both sides).
Everything the trainer reads (frames, proprio, follower labels, geodesic distance, STOP targets, train mask) comes from
the unchanged collection code. Writes COLLECT_COMPLETE in the launcher's format after the shard's DONE.json hashes verify.

Usage (relocated nav_habitat024 python, Mesa EGL env):
  python -B run_dart_collect_cpu.py <code_dir> <navrun_root> <train_shard_subset_dir> <out_dir> <slice a:b>
"""
import hashlib
import json
import math
import os
import sys
import time
from pathlib import Path

import numpy as np

code_dir, navrun_root, shards, out = Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]), Path(sys.argv[4])
os.environ["NAV_EPISODE_SLICE"] = sys.argv[5]
os.environ["NAVX_DART_EPS"] = "0.15"
os.environ["NAVX_DART_POSTGOAL"] = "150"
sys.path.insert(0, navrun_root)
sys.path.insert(0, str(code_dir))
import eval_nav_closed_loop as evm  # noqa: E402
import nav_v5_onpolicy as v5  # noqa: E402
from nav_dataset import decode_rgb_jpeg  # noqa: E402


def standin(rgb):
    m = rgb.astype(np.float32).mean() / 255.0
    s = rgb[::7, ::5].astype(np.float32).std() / 255.0
    return {"stop_logit": float(5 * m - 2.6 + s), "move": [float(m), float(s), float(0.5 * m + s * 0.1)],
            "rem": float(10 * m + s)}


class FakeClient:
    def __init__(self, **kw):
        self.ready_info = {"ready": True, "standin_policy": "trinity_cpu_dart (no model; DART ignores the policy)",
                           "suppress_stop": kw.get("suppress_stop")}
        self.pid = 0

    def reset(self, episode_id, instruction):
        pass

    def step(self, rgb_hwc, proprio, temperature=0.0):
        o = standin(rgb_hwc)
        p = 1.0 / (1.0 + math.exp(-o["stop_logit"]))
        return {"action_id": 1 + int(np.argmax(o["move"])), "stop_prob": p, "action_probs": [p] + [(1 - p) / 3] * 3,
                "action_logits": [o["stop_logit"]] + o["move"], "aux_polar": [0.0, 0.0, 1.0],
                "pred_rem_dist_m": o["rem"], "policy_ms": 0.0}

    def close(self, timeout_s=0):
        pass


def standin_trainside(bundle_dir, worker_python, worker_pythonpath, cvd, shard_dir, episode_ids, allowed_scenes, out_path,
                      timeout_s=900.0):
    idx = json.loads((Path(shard_dir) / "index.json").read_text())
    by = {str(e["episode_id"]): e for e in idx["episodes"]}
    with open(out_path, "w") as f:
        for eid in episode_ids:
            with np.load(Path(shard_dir) / by[str(eid)]["shard_relpath"]) as z:
                jb, off, acts = z["jpeg_bytes"], z["jpeg_offsets"], z["actions"]
            for t in range(len(acts)):
                o = standin(decode_rgb_jpeg(jb[off[t]:off[t + 1]].tobytes(), image_size=256))
                f.write(json.dumps({"episode_id": str(eid), "step": t, "stop_logit": o["stop_logit"],
                                    "move_argmax": 1 + int(np.argmax(o["move"])), "pred_rem_m": o["rem"]}) + "\n")


evm.PolicyIPCClient = FakeClient
evm.validate_eval_bundle_for_closed_loop = lambda *a, **k: None
v5.run_parity_trainside = standin_trainside

man_path = code_dir / "manifests" / "r2rce_train_onpolicy_v5_manifest.json"
t0 = time.time()
shard_out = out / "onpolicy_shard"
meta = evm.evaluate_closed_loop(
    bundle_dir=str(out / "no_bundle_standin"), split_key=v5.COLLECT_SPLIT_KEY, split_manifest_path=man_path,
    max_steps=150, image_size=256, worker_idx=0, num_workers=1, out_dir=out, collect_onpolicy_dir=shard_out,
    parity_shard_dir=shards, parity_episodes=2, habitat_gpu_device_id=-1, habitat_gpu_mode="mesa", temperature=0.0)
pc = meta["parity_check"]
print("PARITY", json.dumps({k: pc.get(k) for k in ("pass", "frames", "episodes", "psnr_median_db", "pos_err_max_m",
                                                   "abs_dstop_logit_median", "move_agreement", "episode_ids", "failed")}))
idx = json.loads((shard_out / "index.json").read_text())
done = json.loads((shard_out / "DONE.json").read_text())
assert done["status"] == "DONE" and done["index_sha256"] == hashlib.sha256((shard_out / "index.json").read_bytes()).hexdigest()
for rel, h in done["files_sha256"].items():
    assert hashlib.sha256((shard_out / rel).read_bytes()).hexdigest() == h, rel
(out / "w0_meta.json").write_text(json.dumps(meta, indent=1, default=str) + "\n")
(out / "COLLECT_COMPLETE").write_text(json.dumps({"status": "COLLECT_COMPLETE", "episodes": len(done["files_sha256"]),
                                                   "utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                                                   "collector": "trinity_cpu_dart run_dart_collect_cpu.py"}) + "\n")
print(f"COLLECT_DONE episodes={idx['num_episodes']} states={idx['total_steps']} elapsed_s={time.time() - t0:.0f}")
