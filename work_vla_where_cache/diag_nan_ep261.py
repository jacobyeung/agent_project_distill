import json, math
from pathlib import Path
import numpy as np
import build_where_cache_d5_s0 as B
from vla_where import cache as C, geometry_viewset as GV, scale as S
from vla_where.backends.sam3 import Sam3Proposals
from vla_where.backends.student import StudentQueries, load_student
from vla_where.provider import Config, WhereProvider

def find_nans(obj, path=""):
    out = []
    if isinstance(obj, float):
        if not math.isfinite(obj):
            out.append((path, obj))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            out.extend(find_nans(v, f"{path}.{k}"))
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            out.extend(find_nans(v, f"{path}[{i}]"))
    return out

cfg = Config(g3t_mirror_x=True)
model, processor, export_sha = load_student(B.FULL_WEIGHTS, "cuda")
last_logits, generate, groups = B.build_qwen_calls(model, processor)
student = StudentQueries(last_logits, generate, groups, weights_sha=export_sha)
geometry = GV.ViewSetG3T.load_pinned(B.G3T_W, B.G3T_C, device="cuda", mirror_x=cfg.g3t_mirror_x)
proposals = Sam3Proposals.load(dict(B.SAM3_CFG, device="cuda"))
he = S.HandEye.load(B.HAND_EYE_PATH, B.HAND_EYE_SHA)
prov = WhereProvider(student, student, proposals, geometry, he, cfg)
accel = B.BatchedEpisodeAccelerator(model, processor, groups, proposals.tower, prov, batch_size=96)
accel.attach()

src = B.DirectorySource(B.WHERE_FRAMES_DIR)
eid = "libero_spatial/task03/ep000261"
ep = src.episode(eid)
accel.precompute_episode(ep)
for t in range(len(ep)):
    obs = ep.observation(t, cfg.history_offsets)
    out = prov.where(obs)
    d = out.to_dict()
    nans = find_nans(d)
    if nans:
        print(f"FOUND NON-FINITE at {eid} t={t}: {nans}")
        print("  vector finite?", np.all(np.isfinite(out.vector())))
        print("  line:", out.line)
        print("  meta:", d["meta"])
        for ent in d["entities"]:
            if find_nans(ent):
                print("  entity:", ent)
