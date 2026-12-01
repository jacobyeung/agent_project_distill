"""B1' trainer: plain Qwen3.5-9B (HF `AutoModelForImageTextToText`), naive supervised QA fine-tune.

The model sees, step by step, the QA samples the Spatial-V2 language model saw (`schedule.py`): phase 1 replays
Stage-2's QA samples (1,000 steps, LM LR 2e-6, warmup 50, cosine to 0.05), phase 2 replays Stage-3's (1,000 steps,
LM LR 2e-6, warmup 30, cosine to 0.05, fresh AdamW state as in Stage-3). Numerics follow Spatial-V2: FP32 master
weights under FSDP2 (`spatial_v2.stage2_model.apply_fsdp2_mixed_precision`, BF16 compute, FP32 reduce, GatedDeltaNet
`A_log`/`dt_bias`/norm in FP32), BF16 autocast, activation checkpointing, AdamW(0.9, 0.95, eps 1e-8), weight decay 0.01
on the decay group (Spatial-V2's name rule), grad-norm clip 1.0. Trainable: every language-model parameter
(decoder, embeddings, lm_head: 8,953,803,264); vision tower and merger frozen; no LoRA; no image masking.

Loss normalisation equals Spatial-V2's LM term: each QA sample contributes its token-mean cross-entropy on the
target tokens divided by the step's 16 sample slots (Spatial-V2: loss / grad_accum per micro-batch, averaged over
4 ranks by FSDP); the step's QA samples are spread round-robin over the ranks, and a rank with fewer samples runs
zero-weight passes so every rank issues the same collectives.

Modes: `full` (both phases from the schedules), `smoke` (a few dozen steps on a handful of schedule rows; on one GPU
the trainable scope can be cut to the last N decoder layers so FSDP2 + AdamW fit), and `tiny` checks on CPU.
Outputs: train_log.jsonl, run_summary.json, the phase-1 FP32 checkpoint, and an HF export (`model-*.safetensors` +
`model.safetensors.index.json`, B0's tensor names and dtypes) that the evaluator loads exactly as it loads B0 / B1.
"""
from __future__ import annotations

import argparse
import datetime
import gc
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

import torch
import torch.distributed as dist
import torch.nn as nn
import torch.nn.functional as F

from spatial_v2 import eval_7bench_qa as E

from b1prime.data import ExampleBuilder, check_example
from b1prime.schedule import PHASES, SLOTS_PER_STEP

LM_TRAINABLE_EXPECTED = 8_953_803_264  # Spatial-V2 qwen35_text_total + lm_head (config_summary of s2_v11_full1000)
HF_PROCESSOR_IMPL = "image_only"  # B0 and B1 are evaluated with HF_PROCESSOR=image_only (ImageOnlyVLProcessor)
HF_CONFIG_FILES = ("config.json", "generation_config.json", "preprocessor_config.json", "video_preprocessor_config.json",
                   "chat_template.jinja", "tokenizer.json", "tokenizer_config.json", "vocab.json", "merges.txt",
                   "special_tokens_map.json", "added_tokens.json")  # orchard_eval_qa_launch.sh HF-tar staging list


def cosine_lr_multiplier(step: int, total_steps: int, warmup_steps: int, min_ratio: float = 0.05) -> float:
    """Verbatim copy of `spatial_v2.train_stage2.cosine_lr_multiplier` (used by Stage-2 and Stage-3)."""
    if step < warmup_steps:
        return float(step + 1) / float(max(1, warmup_steps))
    denom = max(1, total_steps - warmup_steps)
    progress = min(1.0, float(step - warmup_steps) / float(denom))
    return min_ratio + 0.5 * (1.0 - min_ratio) * (1.0 + math.cos(math.pi * progress))


def say(msg: str, rank: int = 0) -> None:
    if rank == 0:
        print(msg, flush=True)


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


class PlainLM(nn.Module):
    """Root module holding the HF model as `.lm`, so Spatial-V2's FSDP2 sharding helper applies unchanged."""

    def __init__(self, hf: nn.Module) -> None:
        super().__init__()
        self.lm = hf

    def forward(self, **kw: Any) -> Any:
        return self.lm(**kw)

    def enforce_gated_deltanet_fp32(self) -> "PlainLM":
        """LM part of `SpatialV2Stage2Model.enforce_gated_deltanet_fp32` (A_log, dt_bias, norm, rotary in FP32)."""
        lm_text = self.lm.model.language_model
        for layer in lm_text.layers:
            lin = getattr(layer, "linear_attn", None)
            if lin is None:
                continue
            for attr in ("A_log", "dt_bias"):
                p = getattr(lin, attr, None)
                if isinstance(p, nn.Parameter) and p.dtype != torch.float32:
                    p.data = p.data.to(dtype=torch.float32)
            norm = getattr(lin, "norm", None)
            if norm is not None and isinstance(getattr(norm, "weight", None), nn.Parameter) and norm.weight.dtype != torch.float32:
                norm.weight.data = norm.weight.data.to(dtype=torch.float32)
        for mod in (lm_text, self.lm.model.visual):
            for rot_attr in ("rotary_emb", "rotary_pos_emb"):
                rot = getattr(mod, rot_attr, None)
                if rot is None:
                    continue
                for buf_attr in ("inv_freq", "original_inv_freq"):
                    buf = getattr(rot, buf_attr, None)
                    if torch.is_tensor(buf) and buf.dtype != torch.float32:
                        setattr(rot, buf_attr, buf.to(dtype=torch.float32))
        return self


def lm_param_groups(model: nn.Module, lr: float, weight_decay: float) -> List[Dict[str, Any]]:
    """Spatial-V2 `build_param_groups` rule for LM parameters (no decay: ndim<=1, *.bias, *norm*, *gate*)."""
    dec, nodec = [], []
    for name, p in model.named_parameters():
        if not p.requires_grad:
            continue
        n = name.lower()
        if p.ndim <= 1 or name.endswith(".bias") or "norm" in n or "gate" in n:
            nodec.append(p)
        else:
            dec.append(p)
    groups = []
    if dec:
        groups.append({"name": "lm_decay", "params": dec, "lr": lr, "base_lr": lr, "weight_decay": weight_decay})
    if nodec:
        groups.append({"name": "lm_no_decay", "params": nodec, "lr": lr, "base_lr": lr, "weight_decay": 0.0})
    return groups


def load_entries(path: Path) -> Dict[int, List[Dict[str, Any]]]:
    by_step: Dict[int, List[Dict[str, Any]]] = {}
    with open(path, encoding="utf-8") as f:
        for ln in f:
            if ln.strip():
                e = json.loads(ln)
                by_step.setdefault(int(e["step"]), []).append(e)
    for s in by_step:
        by_step[s].sort(key=lambda e: (int(e["rank"]), int(e["micro"])))
    return by_step


class PassList(torch.utils.data.Dataset):
    """This rank's ordered training passes; workers build each example with the evaluator's code."""

    def __init__(self, passes: List[Tuple[int, int, int, Dict[str, Any], float]], builder: ExampleBuilder) -> None:
        self.passes = passes
        self.builder = builder

    def __len__(self) -> int:
        return len(self.passes)

    def __getitem__(self, i: int) -> Dict[str, Any]:
        phase, step, k, entry, w = self.passes[i]
        ex = self.builder.build(entry)
        ex.update(phase=phase, step=step, k=k, weight=w, answer=entry["answer"])
        return ex


def plan_passes(plan: List[Tuple[int, int, int, List[Dict[str, Any]]]], rank: int, world: int,
                weight_real: float) -> Tuple[List[Tuple[int, int, int, Dict[str, Any], float]], Dict[Tuple[int, int], int]]:
    """Round-robin the step's QA samples over ranks; pad with zero-weight passes so all ranks run n_pass passes."""
    passes: List[Tuple[int, int, int, Dict[str, Any], float]] = []
    n_pass_of: Dict[Tuple[int, int], int] = {}
    for phase, step, _, ents in plan:
        n_pass = int(math.ceil(len(ents) / world)) if ents else 0
        n_pass_of[(phase, step)] = n_pass
        mine = ents[rank::world]
        for k in range(n_pass):
            if k < len(mine):
                passes.append((phase, step, k, mine[k], weight_real))
            else:
                passes.append((phase, step, k, (mine[0] if mine else ents[0]), 0.0))
    return passes, n_pass_of


def init_distributed(device_kind: str) -> Tuple[bool, int, int, int]:
    if "RANK" in os.environ and "WORLD_SIZE" in os.environ and int(os.environ["WORLD_SIZE"]) >= 1 and os.environ.get("B1P_NO_DIST") != "1":
        backend = "nccl" if device_kind == "cuda" else "gloo"
        dist.init_process_group(backend=backend, timeout=datetime.timedelta(minutes=90))
        return True, dist.get_rank(), dist.get_world_size(), int(os.environ.get("LOCAL_RANK", "0"))
    return False, 0, 1, 0


def build_model(hf_dir: str, device: torch.device, scope: str, init_state: Optional[str], is_dist: bool, rank: int,
                world: int, grad_ckpt: bool) -> PlainLM:
    from transformers import AutoModelForImageTextToText

    model: Optional[PlainLM] = None
    for r in range(world if is_dist else 1):  # rank-sequential cold load bounds host RAM (as train_stage3)
        if (not is_dist) or rank == r:
            kw: Dict[str, Any] = {"local_files_only": True, "device_map": None}
            try:
                hf = AutoModelForImageTextToText.from_pretrained(hf_dir, dtype=torch.float32, **kw)
            except TypeError:
                hf = AutoModelForImageTextToText.from_pretrained(hf_dir, torch_dtype=torch.float32, **kw)
            if init_state:
                from safetensors.torch import load_file

                sd = load_file(init_state)
                missing, unexpected = hf.load_state_dict(sd, strict=False)
                if missing or unexpected:
                    raise RuntimeError(f"phase-1 state mismatch: missing={list(missing)[:5]} unexpected={list(unexpected)[:5]}")
                del sd
            for cfg in (hf.config, getattr(hf.config, "text_config", None)):
                if cfg is not None:
                    cfg.use_cache = False
            n_fd = install_deltanet_backend(hf)
            if rank == 0 and r == 0:
                print(f"B1PRIME_DELTANET backend=solve_triangular chunk=64 layers_patched={n_fd}", flush=True)
            for p in hf.parameters():
                p.requires_grad_(True)
            for p in hf.model.visual.parameters():
                p.requires_grad_(False)
            if scope.startswith("last"):
                n_last = int(scope[4:])
                lt = hf.model.language_model
                for p in hf.parameters():
                    p.requires_grad_(False)
                for layer in list(lt.layers)[-n_last:]:
                    for p in layer.parameters():
                        p.requires_grad_(True)
                for p in lt.norm.parameters():
                    p.requires_grad_(True)
            elif scope != "full":
                raise ValueError(f"unknown trainable scope {scope!r}")
            if grad_ckpt:
                hf.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
            model = PlainLM(hf).to(device=device)
            model.enforce_gated_deltanet_fp32()
            gc.collect()
        if is_dist:
            dist.barrier()
    assert model is not None
    return model


def install_deltanet_backend(hf: nn.Module) -> int:
    """Spatial-V2's GatedDeltaNet chunk solver: Stage-2 forces `solve_triangular` (train_stage2.py:1103) and Stage-3
    inherits it from the bundle config; B1' trains with the same exact FP32 solver (chunk 64)."""
    from spatial_v2.fast_deltanet import install_fast_deltanet_backend

    return int(install_fast_deltanet_backend(hf, backend="solve_triangular", chunk_size=64))


def full_state_dict(model: PlainLM, sharded: bool) -> Dict[str, torch.Tensor]:
    """Unsharded CPU state dict (rank 0 holds values under FSDP2), names without the `lm.` root prefix."""
    if sharded:
        from torch.distributed.checkpoint.state_dict import StateDictOptions, get_model_state_dict

        sd = get_model_state_dict(model, options=StateDictOptions(full_state_dict=True, cpu_offload=True))
    else:
        sd = {k: v.detach().to("cpu") for k, v in model.state_dict().items()}
    return {k[3:] if k.startswith("lm.") else k: v for k, v in sd.items()}


def ref_dtypes(ref_dir: Path) -> Dict[str, str]:
    """Per-tensor dtype in the reference (B0) checkpoint, read from safetensors headers only."""
    out: Dict[str, str] = {}
    idx = ref_dir / "model.safetensors.index.json"
    files = sorted(set(json.loads(idx.read_text())["weight_map"].values())) if idx.is_file() else ["model.safetensors"]
    for fn in files:
        hdr = E.read_safetensors_header(ref_dir / fn)
        for k, v in hdr.items():
            if k != "__metadata__":
                out[k] = str(v["dtype"])
    return out


_ST_DT = {"BF16": torch.bfloat16, "F32": torch.float32, "F16": torch.float16}


def export_hf(sd: Mapping[str, torch.Tensor], ref_dir: Path, out_dir: Path, shard_bytes: int = 5 * 10**9) -> Dict[str, Any]:
    """Write `model-*.safetensors` + index with the reference checkpoint's names and per-tensor dtypes."""
    from safetensors.torch import save_file

    out_dir.mkdir(parents=True, exist_ok=True)
    ref = ref_dtypes(ref_dir)
    not_in_ref = sorted(k for k in sd if k not in ref)
    if not_in_ref:
        raise RuntimeError(f"{len(not_in_ref)} trained tensors have no counterpart in {ref_dir}: {not_in_ref[:5]}")
    ref_only = sorted(k for k in ref if k not in sd)
    shards: List[Dict[str, torch.Tensor]] = [{}]
    size = 0
    for k in sorted(sd):
        t = sd[k].detach().to(dtype=_ST_DT[ref[k]]).contiguous()
        nb = t.numel() * t.element_size()
        if shards[-1] and size + nb > shard_bytes:
            shards.append({})
            size = 0
        shards[-1][k] = t
        size += nb
    n = len(shards)
    weight_map: Dict[str, str] = {}
    total = 0
    for i, sh in enumerate(shards):
        fn = f"model-{i + 1:05d}-of-{n:05d}.safetensors"
        save_file(sh, str(out_dir / fn), metadata={"format": "pt"})
        for k, t in sh.items():
            weight_map[k] = fn
            total += t.numel() * t.element_size()
    (out_dir / "model.safetensors.index.json").write_text(
        json.dumps({"metadata": {"total_size": total}, "weight_map": weight_map}, indent=2, sort_keys=True) + "\n")
    return {"n_tensors": len(weight_map), "n_shards": n, "total_bytes": total, "ref_only_keys": len(ref_only),
            "ref_only_examples": ref_only[:5], "dtypes": sorted({ref[k] for k in sd})}


def stage_like_eval_launcher(export_dir: Path, config_dir: Path, stage_dir: Path) -> Path:
    """Mirror orchard_eval_qa_launch.sh's HF-tar staging: weights + index from the export, metadata from B0."""
    stage_dir.mkdir(parents=True, exist_ok=True)
    for p in sorted(export_dir.glob("model-*.safetensors")):
        if not (stage_dir / p.name).exists():
            os.link(p, stage_dir / p.name)
    shutil.copy(export_dir / "model.safetensors.index.json", stage_dir / "model.safetensors.index.json")
    for f in HF_CONFIG_FILES:
        if (config_dir / f).exists() and not (stage_dir / f).exists():
            shutil.copy(config_dir / f, stage_dir / f)
    return stage_dir


def reload_and_answer(stage_dir: Path, sd: Mapping[str, torch.Tensor], data_root: str, rows: Sequence[Mapping[str, Any]],
                      device: torch.device, dtype: torch.dtype, export_dtypes: Mapping[str, str]) -> Dict[str, Any]:
    """Cold reload through the evaluator's loader and adapter; weight parity; answer training rows."""
    model, proc = E.load_hf_baseline(str(stage_dir), dtype, device, HF_PROCESSOR_IMPL)
    info = E.describe_hf_baseline(stage_dir, model_id="B1prime/b1prime_v1")
    rsd = model.state_dict()
    probe = sorted(sd)  # every exported tensor
    missing = [k for k in probe if k not in rsd]
    if missing:
        raise RuntimeError(f"reloaded model lacks {len(missing)} exported tensors: {missing[:5]}")
    maxdiff = 0.0
    for k in probe:
        a = rsd[k].detach().float().cpu()
        if tuple(a.shape) != tuple(sd[k].shape):
            raise RuntimeError(f"shape mismatch after reload for {k}: {tuple(a.shape)} vs {tuple(sd[k].shape)}")
        # the trained tensor as written (reference dtype), then as the loader holds it
        b = sd[k].detach().to(_ST_DT[export_dtypes[k]]).to(rsd[k].dtype).float().cpu()
        maxdiff = max(maxdiff, float((a - b).abs().max().item()) if a.numel() else 0.0)
    ad = E.HFBaselineAdapter(model, proc, info, device=device, media_root=data_root, builder_kwargs={"num_views": 16},
                             image_hw=(320, 320), think_mode="strip", format_instruction=False, prefill_answer=False,
                             max_new_tokens=32)
    answers = []
    n_exact = 0
    for r in rows:
        mi = {"qid": f"b1prime_train:{r['row_id']}", "benchmark": "b1prime_train", "question": r["raw_prompt"],
              "scene_id": r["canonical"], "media": {"canonical_scene": r["canonical"],
                                                    "contact_frames_0idx": list(r["contact_frames_0idx"])}}
        res = ad.generate(mi)
        seg = E._answer_segment(res.text).strip()
        exact = seg == str(r["answer"]).strip()
        n_exact += int(exact)
        answers.append({"row_id": r["row_id"], "family": r.get("family"), "gold": r["answer"], "pred_text": res.text,
                        "exact": exact, "n_new_tokens": res.n_new_tokens, "rendered_tail": (ad.last_rendered_text or "")[-160:]})
    return {"weights_probe_tensors": len(probe), "weights_probe_maxdiff": maxdiff,
            "hf_baseline_identity_sha256": info.get("hf_baseline_identity_sha256"), "hf_model_id": info.get("hf_model_id"),
            "generation": ad.generation_settings(), "answers": answers, "n_exact": n_exact, "n_rows": len(rows)}


_BG: List[Optional[subprocess.Popen]] = []


def forward_kept(model: nn.Module, inp: Mapping[str, torch.Tensor], keep: int) -> Any:
    """Forward computing logits only for the last `keep` positions (HF `logits_to_keep`); full logits if unsupported."""
    try:
        return model(**inp, use_cache=False, logits_to_keep=keep)
    except TypeError as exc:
        if "logits_to_keep" not in str(exc):
            raise
        return model(**inp, use_cache=False)


def gcs_cp(src: Path, dst: str) -> Optional[subprocess.Popen]:
    if not dst:
        return None
    return subprocess.Popen(["gcloud", "storage", "cp", str(src), dst], stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["full", "smoke", "timing"], required=True)
    ap.add_argument("--schedule-dir", required=True)
    ap.add_argument("--data-root", required=True)
    ap.add_argument("--hf-dir", required=True, help="model to start from (B0 snapshot; tiny dir in CPU tests)")
    ap.add_argument("--ref-hf-dir", default="", help="names/dtypes/config for the export (default --hf-dir)")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--gcs-out", default="", help="gs:// prefix for the phase-1 checkpoint and the export")
    ap.add_argument("--phases", default="1,2")
    ap.add_argument("--resume-phase1", default="", help="local FP32 phase-1 safetensors: skip phase 1")
    ap.add_argument("--max-steps", type=int, default=0, help="truncate each phase (tests only)")
    ap.add_argument("--smoke-rows", type=int, default=8)
    ap.add_argument("--smoke-steps", type=int, default=40)
    ap.add_argument("--smoke-lr", type=float, default=1e-5)
    ap.add_argument("--smoke-warmup", type=int, default=5)
    ap.add_argument("--trainable-scope", default="full", help="full | lastN (smoke on one GPU)")
    ap.add_argument("--max-grad-norm", type=float, default=1.0)
    ap.add_argument("--weight-decay", type=float, default=0.01)
    ap.add_argument("--lm-lr", type=float, default=0.0, help="override both phases' LM LR (B1'-hi uses 1e-5)")
    ap.add_argument("--num-workers", type=int, default=6)
    ap.add_argument("--sharding", choices=["fsdp2", "none"], default="fsdp2")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--no-grad-ckpt", action="store_true")
    ap.add_argument("--reload-rows", type=int, default=8)
    ap.add_argument("--skip-export", action="store_true")
    ap.add_argument("--expect-lm-trainable", type=int, default=LM_TRAINABLE_EXPECTED, help="0 disables (tiny)")
    ap.add_argument("--timing-passes", type=int, default=12)
    ap.add_argument("--allow-test-world", action="store_true", help="CPU tests: full mode without 4 CUDA ranks")
    ap.add_argument("--expect-schedule-sha256", default="", help="p1,p2: recorded in the phase-1 manifest and checked on resume")
    ap.add_argument("--rows-sha256", default="42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792")
    args = ap.parse_args(argv)
    if args.mode == "timing":
        return timing_main(args)

    dev_kind = "cuda" if (args.device == "cuda" and torch.cuda.is_available()) else "cpu"
    is_dist, rank, world, local_rank = init_distributed(dev_kind)
    device = torch.device(f"cuda:{local_rank}" if dev_kind == "cuda" else "cpu")
    use_amp = dev_kind == "cuda"
    amp_dtype = torch.bfloat16
    sharded = bool(is_dist and args.sharding == "fsdp2")
    if args.mode == "full" and not args.allow_test_world and not (is_dist and world == 4 and dev_kind == "cuda" and sharded):
        raise RuntimeError(f"full mode needs 4 CUDA ranks under FSDP2 (is_dist={is_dist} world={world} device={dev_kind} "
                           f"sharded={sharded}); --allow-test-world is for CPU tests only")
    out = Path(args.out_dir)
    if rank == 0:
        out.mkdir(parents=True, exist_ok=True)
    torch.manual_seed(17 + rank)
    t_init = time.monotonic()
    sched_dir = Path(args.schedule_dir)
    ref_dir = Path(args.ref_hf_dir or args.hf_dir)

    # ---- plan: (phase, step, n_steps, entries) ----
    plan: List[Tuple[int, int, int, List[Dict[str, Any]]]] = []
    phase_cfg: Dict[int, Dict[str, Any]] = {}
    phases = [int(x) for x in args.phases.split(",") if x.strip()]
    if args.resume_phase1:
        phases = [p for p in phases if p != 1]
    if args.mode == "full":
        for ph in phases:
            by_step = load_entries(sched_dir / f"schedule_p{ph}.jsonl")
            n_steps = int(PHASES[ph]["steps"])
            if args.max_steps:
                n_steps = min(n_steps, int(args.max_steps))
            lr = float(args.lm_lr) if args.lm_lr > 0 else float(PHASES[ph]["lm_lr"])
            phase_cfg[ph] = {"steps": n_steps, "warmup": int(PHASES[ph]["warmup"]), "lr": lr}
            for s in range(1, n_steps + 1):
                plan.append((ph, s, n_steps, by_step.get(s, [])))
        weight_real = float(world) / float(SLOTS_PER_STEP)
    else:
        by_step = load_entries(sched_dir / "schedule_p1.jsonl")
        flat = [e for s in sorted(by_step) for e in by_step[s]]
        rows = flat[: int(args.smoke_rows)]
        phase_cfg[0] = {"steps": int(args.smoke_steps), "warmup": int(args.smoke_warmup), "lr": float(args.smoke_lr)}
        for s in range(1, int(args.smoke_steps) + 1):
            plan.append((0, s, int(args.smoke_steps), rows))
        weight_real = float(world) / float(len(rows))  # smoke: mean over the step's rows
    passes, n_pass_of = plan_passes(plan, rank, world, weight_real)
    n_qa_total = sum(len(p[3]) for p in plan)
    say(f"B1PRIME_PLAN mode={args.mode} phases={sorted(phase_cfg)} steps={len(plan)} qa_samples={n_qa_total} "
        f"passes_per_rank={len(passes)} world={world} weight_real={weight_real:.5f} cfg={json.dumps(phase_cfg)}", rank)

    # ---- processor + example builder; DataLoader workers fork BEFORE the model load (small parent heap) ----
    processor = E.load_hf_processor(str(ref_dir if (ref_dir / "tokenizer.json").exists() else args.hf_dir), HF_PROCESSOR_IMPL)
    builder = ExampleBuilder(processor, args.data_root)
    first = plan[0][3][0] if plan and plan[0][3] else None
    if first is not None:
        chk = check_example(builder.build(first), builder.tok, first["answer"])
        say(f"B1PRIME_EXAMPLE_CHECK ok={all(chk.values())} {json.dumps(chk)}", rank)
        if not all(chk.values()):
            raise RuntimeError(f"example self-check failed: {chk}")
    ds = PassList(passes, builder)
    loader = torch.utils.data.DataLoader(ds, batch_size=None, shuffle=False, num_workers=int(args.num_workers),
                                         persistent_workers=int(args.num_workers) > 0,
                                         prefetch_factor=(4 if int(args.num_workers) > 0 else None))
    it = iter(loader)  # workers fork here, before CUDA is initialised and before the model load
    if dev_kind == "cuda":
        torch.cuda.set_device(device)

    if args.resume_phase1:
        verify_phase1_manifest(Path(args.resume_phase1), args)
    # ---- model ----
    model = build_model(args.hf_dir, device, args.trainable_scope, args.resume_phase1 or None, is_dist, rank, world,
                        grad_ckpt=not args.no_grad_ckpt)
    n_vis_trainable = sum(p.numel() for p in model.lm.model.visual.parameters() if p.requires_grad)
    n_trainable = sum(p.numel() for p in model.parameters() if p.requires_grad)
    say(f"B1PRIME_MODEL trainable={n_trainable} vision_trainable={n_vis_trainable} scope={args.trainable_scope} "
        f"class={type(model.lm).__name__} init={'phase1:' + args.resume_phase1 if args.resume_phase1 else args.hf_dir}", rank)
    if n_vis_trainable != 0:
        raise RuntimeError("vision tower must be frozen")
    if args.trainable_scope == "full" and args.expect_lm_trainable and n_trainable != int(args.expect_lm_trainable):
        raise RuntimeError(f"LM trainable {n_trainable} != expected {args.expect_lm_trainable}")
    if sharded:
        counts = apply_fsdp2(model)
        say(f"B1PRIME_FSDP2 {json.dumps(counts)}", rank)
    trainable = [p for p in model.parameters() if p.requires_grad]
    say(f"B1PRIME_INIT_S {time.monotonic() - t_init:.1f}", rank)

    log_f = open(out / "train_log.jsonl", "a") if rank == 0 else None
    summary: Dict[str, Any] = {"mode": args.mode, "world": world, "sharding": args.sharding if is_dist else "none",
                               "phase_cfg": phase_cfg, "qa_samples": n_qa_total, "trainable": n_trainable,
                               "weight_real": weight_real, "phases": {}}
    model.train()
    first_logits_check = True
    cur_phase = None
    optimizer: Optional[torch.optim.Optimizer] = None
    step_times: List[float] = []
    for ph, step, n_steps, ents in plan:
        if ph != cur_phase:
            if cur_phase is not None:
                summary["phases"][str(cur_phase)]["end_step_time_s_mean"] = (sum(step_times) / max(1, len(step_times)))
                finish_phase(cur_phase, model, sharded, rank, out, args, summary)
            cur_phase = ph
            step_times = []
            optimizer = torch.optim.AdamW(lm_param_groups(model, phase_cfg[ph]["lr"], args.weight_decay),
                                          betas=(0.9, 0.95), eps=1e-8)  # fresh state per phase (Stage-3 does)
            summary["phases"][str(ph)] = {"groups": {g["name"]: sum(p.numel() for p in g["params"]) for g in optimizer.param_groups}}
            say(f"B1PRIME_PHASE_START phase={ph} steps={n_steps} lr={phase_cfg[ph]['lr']} warmup={phase_cfg[ph]['warmup']} "
                f"groups={json.dumps(summary['phases'][str(ph)]['groups'])}", rank)
        assert optimizer is not None
        t0 = time.monotonic()
        mult = cosine_lr_multiplier(step - 1, n_steps, phase_cfg[ph]["warmup"])
        for g in optimizer.param_groups:
            g["lr"] = float(g["base_lr"]) * mult
        optimizer.zero_grad(set_to_none=True)
        loss_sum = torch.zeros((), dtype=torch.float64)
        n_real = 0
        for _ in range(n_pass_of[(ph, step)]):
            ex = next(it)
            if (ex["phase"], ex["step"]) != (ph, step):
                raise RuntimeError(f"pass order desync: got {(ex['phase'], ex['step'])} want {(ph, step)}")
            inp = {k: v.to(device, non_blocking=True) for k, v in ex["inputs"].items()}
            ans = ex["answer_ids"].to(device)
            A = int(ans.numel())
            with torch.autocast(device_type=dev_kind, dtype=amp_dtype, enabled=use_amp):
                outp = forward_kept(model, inp, A + 1)
            logits = outp.logits
            if logits.shape[1] != A + 1:  # logits_to_keep ignored: slice the full sequence
                logits = logits[:, -(A + 1):]
            if first_logits_check:
                say(f"B1PRIME_FWD_CHECK seq={int(inp['input_ids'].shape[1])} logits_kept={int(outp.logits.shape[1])} A={A}", rank)
                first_logits_check = False
            loss = F.cross_entropy(logits[0, :A].float(), ans)
            if not torch.isfinite(loss):
                raise RuntimeError(f"non-finite loss at phase {ph} step {step} row {ex['meta']['row_id']}")
            (loss * float(ex["weight"])).backward()
            if float(ex["weight"]) > 0:
                loss_sum += float(loss.detach().item())
                n_real += 1
        gn = torch.nn.utils.clip_grad_norm_(trainable, args.max_grad_norm) if trainable else torch.zeros(())
        gn = gn.full_tensor() if hasattr(gn, "full_tensor") else gn
        if not math.isfinite(float(gn)):
            raise RuntimeError(f"non-finite gradient norm at phase {ph} step {step}: {float(gn)}")  # as train_stage2/3
        optimizer.step()
        stats = torch.tensor([float(loss_sum.item()), float(n_real)], dtype=torch.float64, device=device)
        if is_dist:
            dist.all_reduce(stats)
        dt = time.monotonic() - t0
        step_times.append(dt)
        rec = {"phase": ph, "step": step, "n_qa": len(ents), "n_pass": n_pass_of[(ph, step)],
               "loss": (float(stats[0]) / max(1.0, float(stats[1]))) if float(stats[1]) > 0 else None,
               "lr": optimizer.param_groups[0]["lr"], "grad_norm": float(gn),
               "clip_factor": (min(1.0, args.max_grad_norm / float(gn)) if float(gn) > 0 else 1.0), "step_time_s": round(dt, 3),
               "peak_vram_gib": round(torch.cuda.max_memory_allocated(device) / 2**30, 2) if dev_kind == "cuda" else 0.0}
        if rank == 0:
            assert log_f is not None
            log_f.write(json.dumps(rec) + "\n")
            log_f.flush()
            if step <= 20 or step % 10 == 0 or step == n_steps:
                say(f"[B1P] phase={ph} step={step}/{n_steps} n_qa={rec['n_qa']} loss={rec['loss']} lr={rec['lr']:.3e} "
                    f"gn={rec['grad_norm']:.3f} t={dt:.2f}s peak={rec['peak_vram_gib']}GiB", rank)
            if rec["loss"] is not None and not math.isfinite(rec["loss"]):
                raise RuntimeError("non-finite step loss")
    if cur_phase is not None:
        summary["phases"][str(cur_phase)]["end_step_time_s_mean"] = (sum(step_times) / max(1, len(step_times)))
        finish_phase(cur_phase, model, sharded, rank, out, args, summary)  # phase-1-only runs still save it
    if log_f is not None:
        log_f.close()

    # ---- export + cold reload through the evaluator ----
    final_phase = cur_phase
    sd = full_state_dict(model, sharded)
    del optimizer
    if rank == 0:
        exp_dir = out / "export"
        if not args.skip_export:
            exp = export_hf(sd, ref_dir, exp_dir)
            summary["export"] = exp
            say(f"B1PRIME_EXPORT {json.dumps(exp)}", rank)
    model_cpu_free(model)
    if is_dist:
        dist.barrier()
    ok_all = True
    if rank == 0 and not args.skip_export:
      try:
        tar = out / "b1prime_hf.tar"
        subprocess.run(["tar", "-cf", str(tar), "-C", str(out), "export"], check=True)
        tar_sha = sha256_file(tar)
        (out / "b1prime_hf.tar.sha256").write_text(f"{tar_sha}  b1prime_hf.tar\n")
        summary["export_tar_sha256"] = tar_sha
        say(f"B1PRIME_EXPORT_TAR sha256={tar_sha} bytes={tar.stat().st_size}", rank)
        rows = reload_rows(plan, final_phase, int(args.reload_rows))
        stage = stage_like_eval_launcher(out / "export", ref_dir, out / "reload_stage" / "b1prime_v1")
        rel = reload_and_answer(stage, sd, args.data_root, rows, device,
                                torch.bfloat16 if dev_kind == "cuda" else torch.float32, ref_dtypes(ref_dir))
        summary["reload"] = rel
        say(f"B1PRIME_RELOAD tensors_checked={rel['weights_probe_tensors']} maxdiff={rel['weights_probe_maxdiff']} "
            f"identity={rel['hf_baseline_identity_sha256']} exact={rel['n_exact']}/{rel['n_rows']} (answers are not a pass criterion)", rank)
        for a in rel["answers"]:
            say(f"B1PRIME_ANSWER row={a['row_id']} family={a['family']} gold={a['gold']!r} pred={a['pred_text']!r} exact={a['exact']}", rank)
        reload_ok = rel["weights_probe_maxdiff"] == 0.0 and rel["n_rows"] > 0 and all(a["n_new_tokens"] > 0 for a in rel["answers"])
        (out / "run_summary.json").write_text(json.dumps(summary, indent=2, default=str) + "\n")
        procs = [gcs_cp(p, f"{args.gcs_out.rstrip('/')}/{p.name}") for p in
                 (tar, out / "b1prime_hf.tar.sha256", out / "run_summary.json", out / "train_log.jsonl")] if args.gcs_out else []
        upload_ok = True
        for pr in procs + _BG:
            if pr is not None:
                pr.wait()
                if pr.returncode != 0:
                    upload_ok = False
                    say(f"B1PRIME_UPLOAD_FAIL rc={pr.returncode} {pr.stderr.read().decode()[:300] if pr.stderr else ''}", rank)
        ok_all = bool(reload_ok and upload_ok)
        say(f"B1PRIME_DONE ok={ok_all} reload_ok={reload_ok} upload_ok={upload_ok} mode={args.mode} export_sha256={tar_sha}", rank)
      except Exception as exc:  # noqa: BLE001 - reported, then every rank exits non-zero
        ok_all = False
        say(f"B1PRIME_DONE ok=False error={type(exc).__name__}: {str(exc)[:400]}", rank)
    elif rank == 0:
        (out / "run_summary.json").write_text(json.dumps(summary, indent=2, default=str) + "\n")
        say("B1PRIME_DONE ok=True export=skipped", rank)
    if is_dist:
        flag = [ok_all]
        dist.broadcast_object_list(flag, src=0)
        ok_all = bool(flag[0])
        dist.barrier()
        dist.destroy_process_group()
    return 0 if ok_all else 4


def timing_main(args: argparse.Namespace) -> int:
    """One-GPU compute timing of B1' passes at full LM scope: BF16 weights, no optimizer, no FSDP (no comms).

    Measures forward + backward (activation checkpointing on) of phase-2 schedule samples, the per-pass compute the
    4-GPU run repeats ceil(n_qa / 4) times per step on each rank; communication and AdamW are not included.
    """
    from transformers import AutoModelForImageTextToText

    device = torch.device("cuda:0")
    torch.cuda.set_device(device)
    processor = E.load_hf_processor(args.hf_dir, HF_PROCESSOR_IMPL)
    builder = ExampleBuilder(processor, args.data_root)
    by_step = load_entries(Path(args.schedule_dir) / "schedule_p2.jsonl")
    ents = [e for s in sorted(by_step) for e in by_step[s]][: int(args.timing_passes)]
    exs = [builder.build(e) for e in ents]
    try:
        hf = AutoModelForImageTextToText.from_pretrained(args.hf_dir, dtype=torch.bfloat16, local_files_only=True, device_map=None)
    except TypeError:
        hf = AutoModelForImageTextToText.from_pretrained(args.hf_dir, torch_dtype=torch.bfloat16, local_files_only=True, device_map=None)
    for p in hf.model.visual.parameters():
        p.requires_grad_(False)
    install_deltanet_backend(hf)
    hf.config.use_cache = False
    hf.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    hf.to(device).train()
    times, losses = [], []
    for i, ex in enumerate(exs):
        inp = {k: v.to(device) for k, v in ex["inputs"].items()}
        ans = ex["answer_ids"].to(device)
        A = int(ans.numel())
        torch.cuda.synchronize()
        t0 = time.monotonic()
        with torch.autocast(device_type="cuda", dtype=torch.bfloat16):
            outp = forward_kept(hf, inp, A + 1)
        logits = outp.logits if outp.logits.shape[1] == A + 1 else outp.logits[:, -(A + 1):]
        loss = F.cross_entropy(logits[0, :A].float(), ans)
        loss.backward()
        torch.cuda.synchronize()
        times.append(time.monotonic() - t0)
        losses.append(float(loss.item()))
        for p in hf.parameters():
            p.grad = None
    steady = times[2:] if len(times) > 3 else times
    mean = sum(steady) / max(1, len(steady))
    print(f"B1PRIME_TIMING passes={len(times)} s_per_pass_mean={mean:.3f} s_per_pass_all={[round(t, 3) for t in times]} "
          f"loss_b0={[round(l, 3) for l in losses]} seq={[int(e['inputs']['input_ids'].shape[1]) for e in exs]} "
          f"peak_gib={torch.cuda.max_memory_allocated(device) / 2**30:.1f}", flush=True)
    return 0


def apply_fsdp2(model: PlainLM) -> Dict[str, int]:
    from spatial_v2.stage2_model import apply_fsdp2_mixed_precision

    return apply_fsdp2_mixed_precision(model)


def model_cpu_free(model: nn.Module) -> None:
    for p in model.parameters():
        p.grad = None
    gc.collect()
    if torch.cuda.is_available():
        torch.cuda.empty_cache()


def reload_rows(plan: List[Tuple[int, int, int, List[Dict[str, Any]]]], phase: Optional[int], n: int) -> List[Dict[str, Any]]:
    """`n` distinct training rows (different families first) from the last phase, for the reload answer check."""
    seen, out = set(), []
    fams = set()
    pool = [e for ph, _, _, ents in plan if ph == phase for e in ents]
    for prefer_new_family in (True, False):
        for e in pool:
            if len(out) >= n:
                break
            if e["row_id"] in seen or (prefer_new_family and e["family"] in fams):
                continue
            seen.add(e["row_id"])
            fams.add(e["family"])
            out.append(e)
    return out


def verify_phase1_manifest(ckpt: Path, args: argparse.Namespace) -> None:
    """Resume only from a phase-1 checkpoint of this exact recipe: digest, LR, steps, base, rows and schedules."""
    man = json.loads((ckpt.parent / "phase1_done.json").read_text())
    want_lr = float(args.lm_lr) if args.lm_lr > 0 else float(PHASES[1]["lm_lr"])
    checks = {
        "sha256": sha256_file(ckpt) == man.get("sha256"),
        "lm_lr": float(man.get("lm_lr", -1)) == want_lr,
        "steps": int(man.get("steps", -1)) == int(PHASES[1]["steps"]),
        "mode": man.get("mode") == "full",
        "rows_sha256": man.get("rows_sha256") == args.rows_sha256,
        "schedule_sha256": bool(args.expect_schedule_sha256) and man.get("schedule_sha256") == args.expect_schedule_sha256,
        "base_model": man.get("base_model") == str(args.hf_dir),
    }
    print(f"B1PRIME_RESUME_CHECK {json.dumps(checks)} manifest={json.dumps(man)}", flush=True)
    if not all(checks.values()):
        raise RuntimeError(f"phase-1 checkpoint manifest does not match this run: {checks}")


def finish_phase(phase: int, model: PlainLM, sharded: bool, rank: int, out: Path, args: argparse.Namespace,
                 summary: Dict[str, Any]) -> None:
    """Phase-1 FP32 checkpoint (lets a resubmission skip phase 1; never needed by phase 2 in the same job)."""
    if phase != 1:
        return
    sd = full_state_dict(model, sharded)
    if rank == 0:
        from safetensors.torch import save_file

        d = out / "phase1"
        d.mkdir(parents=True, exist_ok=True)
        f = d / "model_fp32.safetensors"
        save_file({k: v.contiguous() for k, v in sd.items()}, str(f), metadata={"format": "pt"})
        info = {"file": f.name, "bytes": f.stat().st_size, "n_tensors": len(sd), "sha256": sha256_file(f),
                "phase": 1, "steps": int(PHASES[1]["steps"]) if not args.max_steps else int(args.max_steps),
                "lm_lr": float(args.lm_lr) if args.lm_lr > 0 else float(PHASES[1]["lm_lr"]),
                "base_model": str(args.hf_dir), "rows_sha256": args.rows_sha256,
                "schedule_sha256": args.expect_schedule_sha256, "mode": args.mode}
        (d / "phase1_done.json").write_text(json.dumps(info) + "\n")  # written after the weights; uploaded after them
        summary["phase1_checkpoint"] = info
        say(f"B1PRIME_PHASE1_SAVED {json.dumps(info)}", rank)
        if args.gcs_out:  # weights first, manifest only after the weights landed (background; waited on at the end)
            dst = args.gcs_out.rstrip("/") + "/phase1"
            _BG.append(subprocess.Popen(["bash", "-c", f'gcloud storage cp "{f}" "{dst}/{f.name}" && '
                                         f'gcloud storage cp "{d / "phase1_done.json"}" "{dst}/phase1_done.json"'],
                                        stdout=subprocess.DEVNULL, stderr=subprocess.PIPE))
    del sd
    gc.collect()
    if sharded:
        dist.barrier()


if __name__ == "__main__":
    sys.exit(main())
