import sys, time, torch
sys.path.insert(0, '/scratch/jjyeung/orch_home_distill')
from spatial_v2.eval_stage1b_geom import load_stage1b_deployable_model

t0 = time.perf_counter()
dev = torch.device('cuda:0')
trunk, depth_head, pose_head, meta = load_stage1b_deployable_model(
    dev,
    ckpt_path='/scratch/jjyeung/orch_home_distill/spatial_v2/runs/stage1b_geom_v1/v3/ckpt_best.pt',
    compute_hashes=False,
)
trunk.eval(); depth_head.eval(); pose_head.eval()
print(f"Loaded Stage-1B-Geom v3 in {time.perf_counter()-t0:.2f}s | da3_metric={trunk.da3_metric}", flush=True)

x = torch.randn(1, 16, 3, 280, 280, device=dev, dtype=torch.bfloat16)
with torch.no_grad(), torch.amp.autocast('cuda', dtype=torch.bfloat16):
    tout = trunk(x)
    pout = pose_head(tout.patch_tokens)
    dout = depth_head(tout.patch_tokens, pout, z_rel=tout.z_rel, z_rel_conf=tout.z_rel_conf, cam_tokens=tout.cam_tokens)
torch.cuda.synchronize()
t1 = time.perf_counter()
with torch.no_grad(), torch.amp.autocast('cuda', dtype=torch.bfloat16):
    tout = trunk(x)
    pout = pose_head(tout.patch_tokens)
    dout = depth_head(tout.patch_tokens, pout, z_rel=tout.z_rel, z_rel_conf=tout.z_rel_conf, cam_tokens=tout.cam_tokens)
torch.cuda.synchronize()
print(f"16-view Stage-1B v3 forward: {(time.perf_counter()-t1)*1000:.1f} ms", flush=True)
print("tout:", {k: tuple(v.shape) if isinstance(v, torch.Tensor) else type(v).__name__ for k, v in vars(tout).items()})
print("pout:", {k: tuple(v.shape) if isinstance(v, torch.Tensor) else type(v).__name__ for k, v in vars(pout).items()})
print("dout:", {k: tuple(v.shape) if isinstance(v, torch.Tensor) else type(v).__name__ for k, v in vars(dout).items()})
