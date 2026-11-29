#!/usr/bin/env python3
import json, time
from collections import defaultdict
from pathlib import Path
import torch
import torch.nn.functional as F
from safetensors import safe_open
from transformers.models.qwen3_5.modeling_qwen3_5 import (
    Qwen3_5VisionConfig, Qwen3_5VisionModel,
    get_vision_bilinear_indices_and_weights, get_vision_cu_seqlens, get_vision_position_ids
)

root = Path("/scratch/jjyeung/orch_home_distill")
meta = json.load(open(root / "work_qwen_micro_grounder/cache/meta.json"))
tcache = torch.load(root / "work_qwen_micro_grounder/cache/text_qwen_cache.pt", map_location="cpu", weights_only=True)
fit_rooms = set(meta["train_fit_rooms"])
train_rows = [json.loads(l) for l in open(root / "stage1b_mask_targets/manifest_train.jsonl") if l.strip()]
dev_rows = [json.loads(l) for l in open(root / "stage1b_mask_targets/manifest_train_dev.jsonl") if l.strip()]

fit_qs = sorted(set(r["query_text"] for r in train_rows if r["room_id"] in fit_rooms))
dev_qs = sorted(set(r["query_text"] for r in dev_rows))
fit_set = set(fit_qs)

def emb(q):
    e0 = F.normalize(tcache[q]["l0"].float().mean(0), dim=0)
    e8 = F.normalize(tcache[q]["l8"].float().mean(0), dim=0)
    return F.normalize(torch.cat([e0, e8], dim=0), dim=0)

fit_E = torch.stack([emb(q) for q in fit_qs])
dev_counts = defaultdict(lambda: [0, 0])
for r in dev_rows:
    dev_counts[r["query_text"]][0 if r["is_present"] == 1 else 1] += 1

rows_info = []
for q in dev_qs:
    if q in fit_set:
        continue
    e = emb(q)
    sims = (fit_E @ e)
    top_sim, top_idx = sims.max(0)
    p, n = dev_counts[q]
    rows_info.append((float(top_sim), q, fit_qs[int(top_idx)], p, n))
rows_info.sort()
print("Exact-unseen eval_dev queries sorted by max Qwen L0+L8 cosine sim to train_fit:")
for sim, q, nn_q, p, n in rows_info:
    print(f"  sim={sim:.3f} | {q:<26} -> {nn_q:<26} | pos={p:2d} neg={n:2d}")

# Benchmark ViT
qdir = root / "work_vla_where_cache/m544_full_weights"
cfg = json.load(open(qdir / "config.json"))
vcfg = Qwen3_5VisionConfig(**cfg["vision_config"])
vcfg._attn_implementation = "sdpa"
vis = Qwen3_5VisionModel(vcfg).to(device="cuda", dtype=torch.bfloat16).eval()
sd = {}
with safe_open(str(qdir / "model-00005-of-00005.safetensors"), framework="pt", device="cpu") as f:
    for k in f.keys():
        if k.startswith("model.visual."):
            sd[k[len("model.visual."):]] = f.get_tensor(k)
vis.load_state_dict(sd, strict=True)

for bs in (2, 16, 32):
    h2 = w2 = 24
    hm = wm = 12
    xb = torch.randn(bs * hm * wm * 4, 3 * 2 * 16 * 16, device="cuda", dtype=torch.bfloat16)
    g = torch.tensor([[1, h2, w2]] * bs, device="cuda", dtype=torch.long)
    bi, bw = get_vision_bilinear_indices_and_weights(g, num_grid_per_side=vis.num_grid_per_side, spatial_merge_size=2, kwargs={})
    pids = get_vision_position_ids(g, vis.spatial_merge_size, kwargs={})
    cu = get_vision_cu_seqlens(g, kwargs={})
    pe = (vis.pos_embed(bi) * bw[:, :, None]).sum(0).to(torch.bfloat16)
    rpe = vis.rotary_pos_emb(pids).reshape(pe.size(0), -1)
    emb_t = torch.cat((rpe, rpe), dim=-1)
    pos_emb = (emb_t.cos().to(torch.bfloat16), emb_t.sin().to(torch.bfloat16))
    with torch.no_grad():
        for _ in range(5):
            hs = vis.patch_embed(xb) + pe
            for blk in vis.blocks:
                hs = blk(hs, cu_seqlens=cu, position_embeddings=pos_emb)
        torch.cuda.synchronize()
        t0 = time.perf_counter()
        iters = 20
        for _ in range(iters):
            hs = vis.patch_embed(xb) + pe
            for blk in vis.blocks:
                hs = blk(hs, cu_seqlens=cu, position_embeddings=pos_emb)
        torch.cuda.synchronize()
        dt = (time.perf_counter() - t0) * 1000.0 / iters
        vram = torch.cuda.max_memory_allocated() / 1024**2
        print(f"bs={bs:2d} (384x384 crops): {dt:6.2f} ms/batch ({bs*1000/dt:6.1f} crops/s) peak_vram={vram:.0f}MiB")
