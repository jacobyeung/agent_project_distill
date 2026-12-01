"""nav_v5 CPU tests of the trainer side (p1cpu python: torch + transformers). Inputs come from
test_collect_pipeline.py (<tmp>/demo_shards and <tmp>/collect_out/onpolicy_shard).

1. A collected shard round-trips through R2RCETrajectoryDataset into a batch with the right targets: frames/history of
   that state, follower action label, remaining distance = geodesic distance, v4 STOP target, polar masked.
2. Refusals: tampered STOP targets, an on-policy episode in a non-training scene.
3. OnPolicyMixStepSampler: every micro-batch is exactly half on-policy; the demonstration half keeps the v4 quota.
4. The trainer CLI (tiny Qwen3.5, FSDP2 on 2 CPU ranks): --init-nav-bundle copies every tensor of a bundle, and a
   2-step fine-tune with --onpolicy-shard-dirs runs end to end and exports a final bundle.
Usage: PYTHONPATH=<code_dir>:<repo_root with spatial_v2> python -B test_dataset_trainer.py <code_dir> <tmp>
"""
import copy
import json
import os
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import numpy as np
import torch

code_dir, tmp = Path(sys.argv[1]), Path(sys.argv[2])
sys.path.insert(0, str(code_dir))
from nav_dataset import (  # noqa: E402
    R2RCETrajectoryDataset, decode_rgb_jpeg, nav_collate_fn, select_causal_history_indices,
)
import train_nav_vla as T  # noqa: E402

demo = tmp / "demo_shards"
onp = tmp / "collect_out" / "onpolicy_shard"
TRAIN56 = json.loads((code_dir / "manifests" / "r2rce_train_onpolicy_v5_manifest.json").read_text())
G4 = code_dir / "manifests" / "r2rce_g4_split_manifest.json"
blocked = T.get_blocked_eval_scenes(G4)
allowed, excl = T.filter_excluded_scenes(demo, "1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F")
ds = R2RCETrajectoryDataset(shard_dir=demo, history_frames=8, image_size=256, history_mode="hybrid_4g4r",
                            allowed_scenes=allowed, blocked_scenes=blocked, load_action_labels=True, stop_radius_m=1.0,
                            onpolicy_shard_dirs=[onp])
flags = ds.sample_is_onpolicy
n_onp = sum(flags)
n_demo = len(ds) - n_onp
assert n_onp > 0 and not any(flags[:n_demo]) and all(flags[n_demo:]), "on-policy samples must be the tail"
idx = json.loads((onp / "index.json").read_text())
assert n_onp == sum(int(e["train_states"]) for e in idx["episodes"])
checked = 0
for i in range(n_demo, len(ds)):
    e_local, t = ds.samples[i]
    ep = ds.episodes[e_local]
    with np.load(ep["_shard_abspath"]) as z:
        arr = {k: z[k] for k in z.files}
    it = ds[i]
    hist = select_causal_history_indices(t, 8, mode="hybrid_4g4r")
    for slot, ti in enumerate(hist):
        want = decode_rgb_jpeg(arr["jpeg_bytes"][arr["jpeg_offsets"][ti]:arr["jpeg_offsets"][ti + 1]].tobytes(), image_size=256)
        assert torch.equal(it["rgb_history"][slot].permute(1, 2, 0), torch.from_numpy(want)), (i, slot)
    assert bool(it["frame_mask"][: len(hist)].all()) and not bool(it["frame_mask"][len(hist):].any())
    assert int(it["action_gt"]) == int(arr["actions"][t])
    assert abs(float(it["rem_dist_m"]) - float(arr["geodesic_m"][t])) < 1e-5
    assert abs(float(it["rem_dist_gt"]) - float(np.log1p(arr["geodesic_m"][t]))) < 1e-5
    assert float(it["rem_dist_valid"]) == 1.0 and float(it["polar_valid"]) == 0.0
    want_stop = float(arr["geodesic_m"][t] <= 1.0 or int(arr["actions"][t]) == 0)
    assert float(it["stop_target"]) == want_stop == float(arr["stop_target"][t])
    assert ds.sample_stop_flags[i] == (want_stop > 0.5) and ds.sample_actions[i] == int(arr["actions"][t])
    assert torch.allclose(it["proprio"][len(hist) - 1], torch.from_numpy(arr["proprio"][t]))
    checked += 1
batch = nav_collate_fn([ds[0], ds[n_demo], ds[1], ds[n_demo + 5]])
assert batch["rgb_history"].shape == (4, 8, 3, 256, 256) and batch["rem_dist_valid"].tolist()[1] == 1.0
print(f"ROUNDTRIP_OK demo={n_demo} onpolicy={n_onp} checked={checked} batch_stop={batch['stop_target'].tolist()} "
      f"batch_rem={[round(x, 2) for x in batch['rem_dist_m'].tolist()]}")

# 2. refusals
bad = tmp / "bad_onp"
if not bad.exists():
    shutil.copytree(onp, bad)
f0 = bad / idx["episodes"][0]["shard_relpath"]
with np.load(f0) as z:
    arr = {k: z[k] for k in z.files}
arr["stop_target"] = 1.0 - arr["stop_target"]
np.savez(str(f0), **arr)
try:
    R2RCETrajectoryDataset(shard_dir=demo, history_frames=8, image_size=256, history_mode="hybrid_4g4r",
                           allowed_scenes=allowed, blocked_scenes=blocked, load_action_labels=True, stop_radius_m=1.0,
                           onpolicy_shard_dirs=[bad])
    raise SystemExit("FAIL: tampered stop_target accepted")
except ValueError as e:
    print("REFUSES_TAMPERED_STOP_OK", str(e)[-60:])
try:
    R2RCETrajectoryDataset(shard_dir=demo, history_frames=8, image_size=256, history_mode="hybrid_4g4r",
                           allowed_scenes=[s for s in allowed if s != idx["episodes"][0]["scene"]], blocked_scenes=blocked,
                           load_action_labels=True, stop_radius_m=1.0, onpolicy_shard_dirs=[onp])
    raise SystemExit("FAIL: on-policy episode in a non-allowed scene accepted")
except RuntimeError as e:
    print("REFUSES_NON_TRAINING_SCENE_OK", str(e)[:80])

# 3. sampler composition (rank 0 and 1)
quota = [1, 9, 3, 3]
for rank in (0, 1):
    base = T.BalancedQuotaStepSampler(sample_actions=ds.sample_actions[:n_demo], sample_is_recovery=ds.sample_is_recovery[:n_demo],
                                      quota=quota, num_steps=200, step_samples_per_rank=16, seed=17, rank=rank,
                                      sample_stop_flags=ds.sample_stop_flags[:n_demo])
    mix = T.OnPolicyMixStepSampler(base, list(range(n_demo, len(ds))), num_steps=300, batch_size=4, grad_accum=4, frac=0.5,
                                   seed=17, rank=rank)
    seq = list(iter(mix))
    assert len(seq) == len(mix) == 300 * 16
    for b in range(0, len(seq), 4):
        assert sum(1 for x in seq[b:b + 4] if x >= n_demo) == 2, "micro-batch is not half on-policy"
    demo_seq = [x for x in seq if x < n_demo]
    eff = [0 if ds.sample_stop_flags[x] else ds.sample_actions[x] for x in demo_seq]
    for blk in range(0, len(eff), 16):
        assert np.bincount(eff[blk:blk + 16], minlength=4).tolist() == quota, "demo half lost the v4 quota"
    assert seq == list(iter(mix)), "sampler not deterministic"
print("SAMPLER_OK every micro-batch 2 demo + 2 on-policy; demo half = exact 1:9:3:3 per 2 steps")


# 4. trainer CLI
def port():
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


EXCL = "1LXtFkjw3qL,5q7pvUzZiYa,7y3sRwLe3Va,VFuaQ6m2Qom,VLzqgDo317F"


def cli(out_dir, extra, nproc=2, expect_fail=False):
    cmd = [sys.executable, "-B", "-m", "torch.distributed.run", "--nproc_per_node", str(nproc), f"--master_port={port()}",
           str(code_dir / "train_nav_vla.py"), "--arm", "N0", "--backbone-type", "qwen35", "--sharding", "fsdp2",
           "--shard-dir", str(demo), "--split-manifest", str(G4), "--exclude-scenes", EXCL,
           "--out-dir", str(out_dir), "--trainable-scope", "full", "--factorized-stop-head", "--subgoal-cond-move",
           "--drop-prev-action", "--proprio-mode", "none", "--balanced-batch-quota", "1,9,3,3", "--history-mode", "hybrid_4g4r",
           "--batch-size", "4", "--grad-accum", "4", "--history-frames", "8", "--image-size", "64",
           "--head-dim", "64", "--head-num-heads", "4", "--num-workers", "0", "--tiny", "--stop-radius-m", "1.0",
           "--no-stop-uses-polar-cond", "--use-rem-dist-head", "--rem-dist-weight", "0.5", "--stop-label-smoothing", "0.05",
           "--warmup-steps", "1", *extra]
    env = dict(os.environ, OMP_NUM_THREADS="2")
    r = subprocess.run(cmd, capture_output=True, text=True, env=env, timeout=1800)
    if expect_fail:
        return r
    if r.returncode != 0:
        print(r.stdout[-3000:]); print(r.stderr[-5000:])
        raise SystemExit(f"FAIL: trainer rc={r.returncode}")
    return r


base_out = tmp / "train_base"
if not (base_out / "final_bundle" / "nav_policy_config.json").is_file():
    cli(base_out, ["--steps", "1", "--seed", "3"])
from nav_policy import load_nav_policy_bundle  # noqa: E402

init_pol, _ = load_nav_policy_bundle(base_out / "final_bundle", device="cpu", param_dtype=torch.float32)
init_sd = {k: v.detach().clone() for k, v in init_pol.state_dict().items()}
# 4a. load_init_nav_bundle into a differently seeded fresh policy reproduces the bundle exactly
torch.manual_seed(123)
fresh = T.Qwen35NavPolicy.from_backbone(cfg=copy.deepcopy(init_pol.cfg), param_dtype=torch.float32, gradient_checkpointing=False)
diff_before = sum(int(not torch.equal(fresh.state_dict()[k], init_sd[k])) for k in init_sd)
info = T.load_init_nav_bundle(fresh, str(base_out / "final_bundle"))
diff_after = [k for k in init_sd if not torch.equal(fresh.state_dict()[k].float(), init_sd[k].float())]
assert diff_before > 0 and not diff_after and info["tensors_copied"] == len(init_sd), (diff_before, diff_after[:3])
bad_cfg = copy.deepcopy(init_pol.cfg)
bad_cfg.history_frames = 4
try:
    T.load_init_nav_bundle(T.Qwen35NavPolicy.from_backbone(cfg=bad_cfg, param_dtype=torch.float32, gradient_checkpointing=False),
                           str(base_out / "final_bundle"))
    raise SystemExit("FAIL: mismatched config accepted")
except ValueError:
    pass
print(f"INIT_BUNDLE_OK tensors={info['tensors_copied']} differed_before={diff_before} differ_after=0; mismatched cfg refused")
# 4b'. only two of the five held-out scenes excluded -> refused
EXCL_FULL = EXCL
EXCL = "1LXtFkjw3qL,5q7pvUzZiYa"
rr = cli(tmp / "train_refused", ["--steps", "1", "--onpolicy-shard-dirs", str(onp)], expect_fail=True)
assert rr.returncode != 0 and "all five train_cal_dev scenes" in (rr.stdout + rr.stderr), rr.stderr[-800:]
EXCL = EXCL_FULL
print("REFUSES_PARTIAL_HOLDOUT_OK")
# 4b. the fine-tune CLI: init bundle + on-policy shards, 2 steps, FSDP2 x 2 ranks
ft_out = tmp / "train_ft"
r = cli(ft_out, ["--steps", "2", "--seed", "17", "--init-nav-bundle", str(base_out / "final_bundle"),
                 "--onpolicy-shard-dirs", str(onp), "--onpolicy-batch-frac", "0.5", "--verify-cold-reload"])
ev = [json.loads(l) for l in r.stdout.splitlines() if l.startswith("{") and '"event"' in l]
start = next(e for e in ev if e.get("event") == "train_start")
init_ev = next(e for e in ev if e.get("event") == "init_nav_bundle")
onp_info = start["balanced_quota"]["onpolicy"]
assert onp_info["onpolicy_states"] == n_onp and onp_info["per_microbatch"] == {"demo": 2, "onpolicy": 2}
assert init_ev["tensors_copied"] == len(init_sd)
summ = json.loads((ft_out / "run_summary.json").read_text())
assert (ft_out / "TRAIN_COMPLETE").is_file() and (ft_out / "final_bundle" / "policy_weights.safetensors").is_file()
print("FINETUNE_CLI_OK", json.dumps({"onpolicy": onp_info, "init": init_ev["tensors_copied"],
                                       "steps": summ.get("steps"), "final_loss": summ.get("final_loss")}))
print("DATASET_TRAINER_TESTS_PASS")
