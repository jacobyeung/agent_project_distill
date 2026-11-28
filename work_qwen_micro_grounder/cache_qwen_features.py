#!/usr/bin/env python3
"""Cache in-checkpoint Qwen3.5-9B (`m544_full_weights`) pre-merge vision & text features
for the zero-leak room-disjoint `stage1b_mask_targets/` benchmark (2,920 unique frames).

ZERO external detectors / encoders (no SAM 3, no CLIP, no GroundingDINO).
Uses ONLY `m544_full_weights` `Qwen3_5VisionModel` (patch=16, spatial_merge=2) and
`Qwen3_5TextModel` (`embed_tokens` + early layers `0..7`).

Outputs under `/scratch/jjyeung/orch_home_distill/work_qwen_micro_grounder/cache/`:
  - `meta.json`: exact zero-leak split (`172` fit / `20` calib / `22` eval_dev rooms),
    image list (`2,920`), query list, guard SHA256.
  - `rgb_384.npy`: `[2920, 3, 384, 384]` uint8 RGB for `HighResRGBStem`.
  - `vis_384_x26norm.npy`, `vis_384_x17.npy`: `[2920, 24, 24, 1152]` fp16 (`384x384`).
  - `vis_640_x26norm.npy`, `vis_640_x17.npy`, `vis_640_x24.npy`: `[2920, 40, 40, 1152]` fp16 (`640x640`).
  - `vis_768_x26norm.npy`, `vis_768_x17.npy`: `[2920, 48, 48, 1152]` fp16 (`768x768`).
  - `text_qwen_cache.pt`: `{query: {l0, l4, l8, input_ids}}` from `m544_full_weights`.
  - `qwen_vis_tail.pt`: exact `blocks.25`, `blocks.26`, `merger`, `rotary_pos_emb` weights from `m544`.
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Dict, List, Tuple

import numpy as np
from PIL import Image
import torch
from safetensors import safe_open
from transformers import AutoTokenizer
from transformers.models.qwen3_5.modeling_qwen3_5 import (
    Qwen3_5TextConfig,
    Qwen3_5TextModel,
    Qwen3_5VisionConfig,
    Qwen3_5VisionModel,
    get_vision_bilinear_indices_and_weights,
    get_vision_cu_seqlens,
    get_vision_position_ids,
)

ROOT = Path("/scratch/jjyeung/orch_home_distill")
QWEN_DIR = ROOT / "work_vla_where_cache" / "m544_full_weights"
STAGE1B_DIR = ROOT / "stage1b_mask_targets"
BS3_META = ROOT / "work_bs3_slots_probe" / "probe_data" / "meta.json"
OUT_DIR = ROOT / "work_qwen_micro_grounder" / "cache"

sys.path.insert(0, str(ROOT / "work_c2_mask_targets"))
from split_guard import ZeroLeakSplitGuard  # noqa: E402


def load_jsonl(path: Path) -> List[Dict]:
    with open(path, "r") as f:
        return [json.loads(line) for line in f if line.strip()]


def build_zero_leak_meta() -> Dict:
    guard = ZeroLeakSplitGuard()
    guard.verify_all_canaries()

    with open(BS3_META, "r") as f:
        bs3_meta = json.load(f)
    fit_rooms = set(bs3_meta["train_fit_rooms"])
    calib_rooms = set(bs3_meta["thresh_calib_rooms"])
    eval_rooms = set(bs3_meta["eval_dev_rooms"])
    assert len(fit_rooms & calib_rooms) == 0
    assert len(fit_rooms & eval_rooms) == 0
    assert len(calib_rooms & eval_rooms) == 0

    train_rows = load_jsonl(STAGE1B_DIR / "manifest_train.jsonl")
    dev_rows = load_jsonl(STAGE1B_DIR / "manifest_train_dev.jsonl")
    all_rows = train_rows + dev_rows

    # Fail-closed zero-leak check across all 233 unique captures
    seen_caps = set()
    for r in all_rows:
        cap = r["capture_id"]
        room = r["room_id"]
        if cap not in seen_caps:
            guard.assert_clean(cap, room_id=room)
            seen_caps.add(cap)

    # Assign exact split tag
    fit_cnt = calib_cnt = eval_cnt = 0
    for r in train_rows:
        if r["room_id"] in fit_rooms:
            r["probe_split"] = "train_fit"
            fit_cnt += 1
        elif r["room_id"] in calib_rooms:
            r["probe_split"] = "thresh_calib"
            calib_cnt += 1
        else:
            raise RuntimeError(f"Unmapped train room: {r['room_id']}")
    for r in dev_rows:
        assert r["room_id"] in eval_rooms, f"Unmapped dev room: {r['room_id']}"
        r["probe_split"] = "eval_dev"
        eval_cnt += 1

    unique_images = sorted(set(r["image_path"] for r in all_rows))
    unique_queries = sorted(set(r["query_text"] for r in all_rows))
    print(
        f"[SPLIT] Zero-leak verified (guard={guard.guard_sha256[:16]}): "
        f"fit={fit_cnt} ({len(fit_rooms)}r), calib={calib_cnt} ({len(calib_rooms)}r), "
        f"eval={eval_cnt} ({len(eval_rooms)}r) | imgs={len(unique_images)}, queries={len(unique_queries)}",
        flush=True,
    )
    return {
        "split_guard_sha256": guard.guard_sha256,
        "qwen_dir": str(QWEN_DIR),
        "train_fit_rooms": sorted(fit_rooms),
        "thresh_calib_rooms": sorted(calib_rooms),
        "eval_dev_rooms": sorted(eval_rooms),
        "counts": {"train_fit": fit_cnt, "thresh_calib": calib_cnt, "eval_dev": eval_cnt},
        "unique_images": unique_images,
        "unique_queries": unique_queries,
    }


def cache_rgb_384(unique_images: List[str], out_path: Path) -> None:
    if out_path.exists():
        print(f"[RGB] Already exists: {out_path}", flush=True)
        return
    t0 = time.perf_counter()
    n = len(unique_images)
    arr = np.lib.format.open_memmap(str(out_path), mode="w+", dtype=np.uint8, shape=(n, 3, 384, 384))
    for i, p in enumerate(unique_images):
        with Image.open(p) as im:
            im_r = im.convert("RGB").resize((384, 384), Image.BILINEAR)
            arr[i] = np.asarray(im_r, dtype=np.uint8).transpose(2, 0, 1)
        if (i + 1) % 1000 == 0 or (i + 1) == n:
            print(f"[RGB] {i+1}/{n} ({time.perf_counter()-t0:.1f}s)", flush=True)
    arr.flush()


def pack_qwen_patches_batch(imgs_norm: torch.Tensor, patch_size: int = 16, m_size: int = 2) -> Tuple[torch.Tensor, torch.Tensor]:
    """imgs_norm: [B, 3, H, W] -> (x_blocks [B*Hm*Wm*4, 3*2*16*16], grid_thw [B, 3])."""
    bsz, c, h, w = imgs_norm.shape
    h2, w2 = h // patch_size, w // patch_size
    hm, wm = h2 // m_size, w2 // m_size
    x_pair = imgs_norm.unsqueeze(2).expand(bsz, c, 2, h, w)
    x_blocks = (
        x_pair.reshape(bsz, c, 2, hm, m_size, patch_size, wm, m_size, patch_size)
        .permute(0, 3, 6, 4, 7, 1, 2, 5, 8)
        .contiguous()
        .reshape(-1, c * 2 * patch_size * patch_size)
    )
    grid = torch.tensor([[1, h2, w2]] * bsz, device=imgs_norm.device, dtype=torch.long)
    return x_blocks, grid


def unshuffle_premerge_batch(hs: torch.Tensor, bsz: int, hm: int, wm: int) -> torch.Tensor:
    """hs: [B*Hm*Wm*4, D] -> [B, Hm*2, Wm*2, D] in exact (row, col) spatial order."""
    dim = hs.shape[-1]
    return hs.view(bsz, hm, wm, 2, 2, dim).permute(0, 1, 3, 2, 4, 5).contiguous().view(bsz, hm * 2, wm * 2, dim)


def cache_vision_features(unique_images: List[str], out_dir: Path) -> None:
    cfg_dict = json.load(open(QWEN_DIR / "config.json"))
    vcfg = Qwen3_5VisionConfig(**cfg_dict["vision_config"])
    vis = Qwen3_5VisionModel(vcfg).to(device="cuda", dtype=torch.bfloat16).eval()
    sd = {}
    with safe_open(str(QWEN_DIR / "model-00005-of-00005.safetensors"), framework="pt", device="cpu") as f:
        for k in f.keys():
            if k.startswith("model.visual."):
                sd[k[len("model.visual.") :]] = f.get_tensor(k)
    vis.load_state_dict(sd, strict=True)

    # Save lightweight tail weights (blocks.25, blocks.26, merger, rotary_pos_emb) for fast training & LoRA
    tail_path = out_dir / "qwen_vis_tail.pt"
    if not tail_path.exists():
        tail_sd = {
            "vision_config": cfg_dict["vision_config"],
            "merger": {k: v.cpu() for k, v in vis.merger.state_dict().items()},
            "block25": {k: v.cpu() for k, v in vis.blocks[25].state_dict().items()},
            "block26": {k: v.cpu() for k, v in vis.blocks[26].state_dict().items()},
        }
        torch.save(tail_sd, tail_path)
        print(f"[VIS] Saved qwen_vis_tail.pt -> {tail_path}", flush=True)

    specs = [
        # (res, batch_size, taps_to_save)
        (384, 16, ("x26norm", "x17")),
        (640, 8, ("x26norm", "x17", "x24")),
        (768, 4, ("x26norm", "x17")),
    ]
    n = len(unique_images)

    for res, bs, taps in specs:
        h2 = w2 = res // 16
        hm = wm = h2 // 2
        paths = {t: out_dir / f"vis_{res}_{t}.npy" for t in taps}
        if all(p.exists() for p in paths.values()):
            print(f"[VIS-{res}] All taps already cached.", flush=True)
            continue

        mmaps = {
            t: np.lib.format.open_memmap(str(p), mode="w+", dtype=np.float16, shape=(n, h2, w2, 1152))
            for t, p in paths.items()
        }
        t0 = time.perf_counter()
        torch.cuda.reset_peak_memory_stats()

        # Precompute static position embeddings for batch size `bs` (and fallback for tail batch)
        pos_cache: Dict[int, Tuple] = {}

        def get_pos(cur_b: int):
            if cur_b not in pos_cache:
                g = torch.tensor([[1, h2, w2]] * cur_b, device="cuda", dtype=torch.long)
                bi, bw = get_vision_bilinear_indices_and_weights(
                    g, num_grid_per_side=vis.num_grid_per_side, spatial_merge_size=2, kwargs={}
                )
                pids = get_vision_position_ids(g, vis.spatial_merge_size, kwargs={})
                cu = get_vision_cu_seqlens(g, kwargs={})
                pe = (vis.pos_embed(bi) * bw[:, :, None]).sum(0).to(torch.bfloat16)
                rpe = vis.rotary_pos_emb(pids).reshape(pe.size(0), -1)
                emb = torch.cat((rpe, rpe), dim=-1)
                pos_cache[cur_b] = (pe, cu, (emb.cos(), emb.sin()))
            return pos_cache[cur_b]

        with torch.no_grad():
            for start in range(0, n, bs):
                end = min(n, start + bs)
                cur_b = end - start
                imgs = []
                for p in unique_images[start:end]:
                    with Image.open(p) as im:
                        im_r = im.convert("RGB").resize((res, res), Image.BILINEAR)
                        arr = (np.asarray(im_r, dtype=np.float32) / 255.0 - 0.5) / 0.5
                        imgs.append(arr.transpose(2, 0, 1))
                x_img = torch.from_numpy(np.stack(imgs, axis=0)).to(device="cuda", dtype=torch.bfloat16)
                xb, _ = pack_qwen_patches_batch(x_img)
                pe, cu, pos_emb = get_pos(cur_b)
                hs = vis.patch_embed(xb) + pe

                x17 = x24 = None
                for i, blk in enumerate(vis.blocks):
                    hs = blk(hs, cu_seqlens=cu, position_embeddings=pos_emb)
                    if i == 17 and "x17" in mmaps:
                        x17 = unshuffle_premerge_batch(hs, cur_b, hm, wm)
                    if i == 24 and "x24" in mmaps:
                        x24 = unshuffle_premerge_batch(hs, cur_b, hm, wm)

                if "x26norm" in mmaps:
                    x26n = unshuffle_premerge_batch(vis.merger.norm(hs), cur_b, hm, wm)
                    mmaps["x26norm"][start:end] = x26n.to(torch.float16).cpu().numpy()
                if x17 is not None:
                    mmaps["x17"][start:end] = x17.to(torch.float16).cpu().numpy()
                if x24 is not None:
                    mmaps["x24"][start:end] = x24.to(torch.float16).cpu().numpy()

                if end % 500 < bs or end == n:
                    vram = torch.cuda.max_memory_allocated() / 1024**2
                    print(
                        f"[VIS-{res}] {end}/{n} ({time.perf_counter()-t0:.1f}s) peak_vram={vram:.0f}MiB",
                        flush=True,
                    )

        for mm in mmaps.values():
            mm.flush()

    del vis
    torch.cuda.empty_cache()


def cache_text_features(unique_queries: List[str], out_path: Path) -> None:
    if out_path.exists():
        print(f"[TEXT] Already exists: {out_path}", flush=True)
        return
    t0 = time.perf_counter()
    tok = AutoTokenizer.from_pretrained(str(QWEN_DIR), local_files_only=True)
    cfg = json.load(open(QWEN_DIR / "config.json"))
    idx = json.load(open(QWEN_DIR / "model.safetensors.index.json"))["weight_map"]
    tcfg_8 = Qwen3_5TextConfig(
        **{
            **cfg["text_config"],
            "num_hidden_layers": 8,
            "layer_types": cfg["text_config"]["layer_types"][:8],
        }
    )
    lm8 = Qwen3_5TextModel(tcfg_8).to(dtype=torch.bfloat16)
    needed_prefix = ("model.language_model.embed_tokens.",) + tuple(
        f"model.language_model.layers.{i}." for i in range(8)
    )
    by_shard: Dict[str, List[str]] = {}
    for k, shard in idx.items():
        if k.startswith(needed_prefix):
            by_shard.setdefault(shard, []).append(k)
    sd = {}
    for shard, keys in by_shard.items():
        with safe_open(str(QWEN_DIR / shard), framework="pt", device="cpu") as f:
            for k in keys:
                sd[k[len("model.language_model.") :]] = f.get_tensor(k)
    lm8.load_state_dict(sd, strict=False)
    for n, p in lm8.named_parameters():
        if any(s in n for s in ("A_log", "dt_bias", "linear_attn.norm")):
            p.data = p.data.float()
    lm8 = lm8.cuda().eval()

    # Exact BPE-safe token-ID concatenation (no trailing-space BPE merge bug!)
    prefix_ids = tok.encode("Locate the indoor object:", add_special_tokens=False)
    prefix_len = len(prefix_ids)
    pad_id = tok.pad_token_id if tok.pad_token_id is not None else tok.eos_token_id

    out_dict: Dict[str, Dict[str, torch.Tensor]] = {}
    bs = 32
    with torch.no_grad():
        for start in range(0, len(unique_queries), bs):
            batch_q = unique_queries[start : start + bs]
            q_id_lists = [tok.encode(" " + q, add_special_tokens=False) for q in batch_q]
            for q, qids in zip(batch_q, q_id_lists):
                assert len(qids) >= 1, f"Empty tokenization for {q!r}"
            seqs = [prefix_ids + qids for qids in q_id_lists]
            max_len = max(len(s) for s in seqs)
            input_ids = torch.full((len(batch_q), max_len), pad_id, dtype=torch.long, device="cuda")
            attn_mask = torch.zeros((len(batch_q), max_len), dtype=torch.long, device="cuda")
            for bi, s in enumerate(seqs):
                input_ids[bi, : len(s)] = torch.tensor(s, dtype=torch.long, device="cuda")
                attn_mask[bi, : len(s)] = 1

            # Pure L0 on query tokens only, plus contextualized L4 / L8 on query slice
            out = lm8(input_ids=input_ids, attention_mask=attn_mask, output_hidden_states=True)
            h0 = out.hidden_states[0]
            h4 = out.hidden_states[4]
            h8 = out.hidden_states[8]
            for bi, (q, qids) in enumerate(zip(batch_q, q_id_lists)):
                ql = len(qids)
                s0 = h0[bi, prefix_len : prefix_len + ql].to(torch.float16).cpu()
                s4 = h4[bi, prefix_len : prefix_len + ql].to(torch.float16).cpu()
                s8 = h8[bi, prefix_len : prefix_len + ql].to(torch.float16).cpu()
                assert torch.isfinite(s0).all() and torch.isfinite(s4).all() and torch.isfinite(s8).all()
                out_dict[q] = {
                    "l0": s0,
                    "l4": s4,
                    "l8": s8,
                    "input_ids": torch.tensor(qids, dtype=torch.long),
                }

    torch.save(out_dict, out_path)
    print(f"[TEXT] Cached {len(out_dict)} unique queries (L0, L4, L8) in {time.perf_counter()-t0:.1f}s -> {out_path}", flush=True)
    del lm8
    torch.cuda.empty_cache()


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    t_all = time.perf_counter()
    meta = build_zero_leak_meta()
    with open(OUT_DIR / "meta.json", "w") as f:
        json.dump(meta, f, indent=2)

    cache_rgb_384(meta["unique_images"], OUT_DIR / "rgb_384.npy")
    cache_text_features(meta["unique_queries"], OUT_DIR / "text_qwen_cache.pt")
    cache_vision_features(meta["unique_images"], OUT_DIR)
    print(f"[DONE] All caches ready in {time.perf_counter()-t_all:.1f}s -> {OUT_DIR}", flush=True)


if __name__ == "__main__":
    main()
