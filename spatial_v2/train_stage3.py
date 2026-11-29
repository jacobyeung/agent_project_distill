"""Spatial-V2 Stage-3 native zero-tool QA SFT trainer (FSDP2 / DDP / single device).

Pipeline:
  1. Fail-fast data build: row-indexed E05 v2 zero-tool QA (`Stage3ZeroToolQADataset`, zero `<tool_obs>`)
     + optional paired GaugeTwins + geometry/grounding replay (K1 + Hab-MultiFOV + Dyn4D +
     `stage1b_mask_targets`, default `replay_frac=0.25`).
  2. Cold-load ONE verified Stage-2 consolidated bundle (`--init-bundle`): SHA-256, `da3_metric_exported=False`,
     `72/72` FP32 GatedDeltaNet, FP32 rotary `inv_freq`; optional AuxSlotReadout attached as a fresh head
     (strict Stage-2 load minus the new head). Ranks load sequentially to bound host RAM.
  3. Frozen base Qwen ViT + merger (`base_vision_trainable == 0` at step 0, bit-identical SHA-256 at end);
     trainable: vision tail LoRA, Arm C, QMG, SE(3) + relational slots, AuxSlotReadout, low-LR LLM.
  4. WholeVisMask (`--whole-vis-mask-prob 0.25`) train-only; eval/generation always 0.0.
  5. Export ONE sealed consolidated bundle + `manifest.json` (`stage="stage3_qa_sft"`) + live state digest,
     then `--verify-bundle` runs the isolated offline cold-reload verification in a fresh process.
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import json
import math
import os
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import torch
import torch.distributed as dist
import torch.nn as nn
from torch.nn.parallel import DistributedDataParallel as DDP
from torch.utils.data import DataLoader
from torch.utils.data.distributed import DistributedSampler

from .data_k1_local import DEFAULT_EXCL_DIR, DEFAULT_FRAMES_ROOT, DEFAULT_MANIFEST_PATH
from .stage2_data import (
    DEFAULT_E05_JSONL,
    Dyn4DStage2Dataset,
    HabMultiFovStage2Dataset,
    MultiStreamStage2Dataset,
    Stage2SpatialDataset,
    load_checkpoint_tokenizer,
)
from .stage2_model import (
    SpatialV2Stage2Model,
    apply_fsdp2_mixed_precision,
    verify_gated_deltanet_fp32,
)
from .stage3_data import (
    Stage3MixedDataset,
    Stage3ZeroToolQADataset,
    assert_zero_tool_sample,
    build_synthetic_stage3_batch,
    collate_stage3_batch,
    load_row_id_exclusions,
    load_scene_exclusions,
)
from .train_stage2 import (
    EpochRolloverIterator,
    _malloc_trim,
    _gather_full_state_dict,
    build_stage2_train_loader,
    cold_load_consolidated_bundle,
    cosine_lr_multiplier,
    enable_crash_tracebacks,
    export_consolidated_bundle,
    host_mem_stats,
    init_distributed,
    inspect_base_vision_state,
    seed_everything,
)

STAGE3_NAME = "stage3_qa_sft"
EXPECTED_GDN_FP32 = 72


def cuda_peak_mem_gib(device: torch.device) -> Dict[str, float]:
    """Peak CUDA allocated / reserved memory (GiB) on `device` since process start; 0.0 off CUDA."""
    if device.type != "cuda" or not torch.cuda.is_available():
        return {"peak_alloc_gib": 0.0, "peak_reserved_gib": 0.0}
    return {
        "peak_alloc_gib": round(float(torch.cuda.max_memory_allocated(device)) / float(1024**3), 3),
        "peak_reserved_gib": round(float(torch.cuda.max_memory_reserved(device)) / float(1024**3), 3),
    }


# ---------------------------------------------------------------------------
# Bundle verification helpers
# ---------------------------------------------------------------------------


def read_bundle_meta(bundle_dir: str | Path) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    bdir = Path(bundle_dir)
    cfg_p, man_p = bdir / "model_config.json", bdir / "dtype_manifest.json"
    if not cfg_p.is_file() or not man_p.is_file():
        raise FileNotFoundError(f"Not a consolidated bundle (missing model_config.json/dtype_manifest.json): {bdir}")
    return json.loads(cfg_p.read_text()), json.loads(man_p.read_text())


def check_rotary_inv_freq_fp32(model: nn.Module) -> int:
    """Every `*inv_freq` buffer must be FP32; returns the count checked."""
    n = 0
    for name, buf in model.named_buffers():
        if name.endswith("inv_freq"):
            n += 1
            if buf.dtype != torch.float32:
                raise RuntimeError(f"Rotary buffer {name} is {buf.dtype}, expected torch.float32")
    if n == 0:
        raise RuntimeError("No rotary inv_freq buffers found; refusing unverified rotary precision.")
    return n


def check_no_da3_metric(model: nn.Module, model_cfg: Dict[str, Any]) -> None:
    if bool(model_cfg.get("da3_metric_exported", False)):
        raise RuntimeError("Bundle declares da3_metric_exported=True; Stage-3 requires a deployable bundle.")
    bad = [k for k in model.state_dict().keys() if "da3_metric" in k]
    if bad:
        raise RuntimeError(f"Bundle carries da3_metric teacher tensors: {bad[:4]}")
    trunk = getattr(getattr(model, "frontend", None), "trunk", None)
    if trunk is not None and getattr(trunk, "da3_metric", None) is not None:
        raise RuntimeError("Arm C trunk holds a live da3_metric teacher module.")


def state_dict_digest(state_dict: Dict[str, torch.Tensor]) -> str:
    """Bit-exact SHA-256 over (name, shape, dtype, bytes) of every tensor in sorted key order."""
    h = hashlib.sha256()
    for k in sorted(state_dict.keys()):
        t = state_dict[k].detach().cpu().contiguous()
        h.update(k.encode("utf-8"))
        h.update(str(tuple(t.shape)).encode("utf-8"))
        h.update(str(t.dtype).encode("utf-8"))
        h.update(t.view(torch.uint8).numpy().tobytes() if t.numel() > 0 else b"")
    return h.hexdigest()


def cold_load_stage_bundle(
    bundle_dir: str | Path,
    *,
    dtype: Optional[torch.dtype] = torch.float32,
    verify_sha256: bool = True,
    use_aux_slot_readout: bool = False,
    aux_slot_readout_weight: Optional[float] = None,
) -> Tuple[SpatialV2Stage2Model, Dict[str, Any]]:
    """Strict offline cold-load + Stage-3 admission checks; optionally attach a fresh AuxSlotReadout."""
    model_cfg, manifest = read_bundle_meta(bundle_dir)
    model, meta = cold_load_consolidated_bundle(
        bundle_dir, device="cpu", dtype=dtype, offline=True, verify_sha256=verify_sha256
    )
    check_no_da3_metric(model, model_cfg)
    gdn_count, _ = verify_gated_deltanet_fp32(model, expected_count=EXPECTED_GDN_FP32)
    n_rotary = check_rotary_inv_freq_fp32(model)
    had_aux = model.aux_slot_readout is not None
    warm_mode = "strict"
    if use_aux_slot_readout and not had_aux:
        model.enable_aux_slot_readout(weight=aux_slot_readout_weight)
        warm_mode = "strict_minus_new_aux_head"
    elif had_aux and aux_slot_readout_weight is not None:
        model.aux_slot_readout_weight = float(aux_slot_readout_weight)
    info = {
        "bundle_dir": str(bundle_dir),
        "weights_sha256": str(manifest.get("weights_sha256", "")),
        "gated_deltanet_fp32_count": int(gdn_count),
        "rotary_inv_freq_fp32_buffers": int(n_rotary),
        "da3_metric_exported": False,
        "warm_load_mode": warm_mode,
        "aux_slot_readout_in_bundle": bool(had_aux),
        "parent_optimizer_steps": int(model_cfg.get("optimizer_steps", 0)),
        "parent_trained_subsystems": dict(model_cfg.get("trained_subsystems", {})),
        "parent_stage": str(model_cfg.get("stage", "stage2")),
        "verified_fp32_count": int(meta.get("verified_fp32_count", gdn_count)),
    }
    return model, info


def apply_qwen_vision_freeze(model: SpatialV2Stage2Model) -> Dict[str, int]:
    """Freeze base Qwen ViT + merger; keep only in-place vision LoRA (`lora_a`/`lora_b`) trainable."""
    n_lora = 0
    for name, p in model.lm.model.visual.named_parameters():
        is_lora = ("lora_a" in name) or ("lora_b" in name)
        p.requires_grad_(bool(is_lora))
        n_lora += int(is_lora)
    model.freeze_qwen_vision = True
    model.vision_lora_cfg.freeze_base_vision = True
    return {"vision_lora_tensors": n_lora}


def build_stage3_param_groups(
    model: SpatialV2Stage2Model,
    lm_lr: float,
    frontend_lr: float,
    head_lr: float,
    weight_decay: float,
    slot_gate_lr_mult: float,
) -> List[Dict[str, Any]]:
    """`build_param_groups` + vision tail LoRA moved out of the LM bucket into its own frontend-LR group."""
    groups = model.build_param_groups(
        lm_lr=lm_lr,
        frontend_lr=frontend_lr,
        head_lr=head_lr,
        weight_decay=weight_decay,
        slot_gate_lr_mult=slot_gate_lr_mult,
    )
    lora_params = [
        p
        for n, p in model.lm.model.visual.named_parameters()
        if p.requires_grad and (("lora_a" in n) or ("lora_b" in n))
    ]
    lora_ids = {id(p) for p in lora_params}
    out: List[Dict[str, Any]] = []
    for g in groups:
        kept = [p for p in g["params"] if id(p) not in lora_ids]  # type: ignore[union-attr]
        if kept:
            out.append({**g, "params": kept})
    if lora_params:
        out.append(
            {
                "name": "vision_lora",
                "params": lora_params,
                "lr": frontend_lr,
                "base_lr": frontend_lr,
                "weight_decay": weight_decay,
            }
        )
    return out


def deterministic_probe_inputs(grid_h: int, grid_w: int, vocab: int, seed: int = 123456) -> Dict[str, torch.Tensor]:
    gen = torch.Generator(device="cpu").manual_seed(seed)
    return {
        "rgb_qwen": torch.randn((1, 2, 3, grid_h * 16, grid_w * 16), generator=gen) * 0.25,
        "rgb_da3": torch.randn((1, 2, 3, grid_h * 14, grid_w * 14), generator=gen) * 0.25,
        "input_ids": torch.randint(4, min(vocab, 1024), (1, 16), generator=gen, dtype=torch.long),
        "timestamps": torch.tensor([[0.0, 1.0]], dtype=torch.float32),
    }


@torch.no_grad()
def reload_forward_reference(
    model: SpatialV2Stage2Model,
    grid_h: int,
    grid_w: int,
    device: torch.device,
    max_new_tokens: int = 4,
) -> Dict[str, Any]:
    """Deterministic eval forward + zero-tool generation probe with KV-cache vs full-recompute parity."""
    model.eval()
    if device.type == "cpu":
        torch.set_num_threads(int(os.environ.get("S3_VERIFY_CPU_THREADS", "4")))
    vocab = int(model.lm.config.text_config.vocab_size)
    x = {k: v.to(device) for k, v in deterministic_probe_inputs(grid_h, grid_w, vocab).items()}
    p_dtype = next(model.lm.model.visual.parameters()).dtype
    rgb_q, rgb_d = x["rgb_qwen"].to(p_dtype), x["rgb_da3"].to(p_dtype)
    ids = x["input_ids"]
    ones = torch.ones_like(ids)
    out = model(
        rgb_qwen=rgb_q,
        rgb_da3=rgb_d,
        input_ids=ids,
        attention_mask=ones,
        prompt_attention_mask=ones.bool(),
        timestamps=x["timestamps"],
        return_logits=True,
    )
    gen = model.generate_zero_tool(
        rgb_d, rgb_q, ids, ones, timestamps=x["timestamps"], max_new_tokens=max_new_tokens, return_step_logits=True
    )
    first = gen["generated_ids"][:, :1]
    full_ids = torch.cat([ids, first], dim=1)
    pmask = torch.zeros_like(full_ids, dtype=torch.bool)
    pmask[:, : ids.shape[1]] = True
    full = model(
        rgb_qwen=rgb_q,
        rgb_da3=rgb_d,
        input_ids=full_ids,
        attention_mask=torch.ones_like(full_ids),
        prompt_attention_mask=pmask,
        timestamps=x["timestamps"],
        return_logits=True,
    )
    step_logits = gen["step_logits"]
    kv_diff = (
        float((full.logits[:, -1].float() - step_logits[1]).abs().max().item()) if len(step_logits) > 1 else 0.0
    )
    prefill_diff = float((out.logits[:, -1].float() - step_logits[0]).abs().max().item())
    return {
        "logits_tail": out.logits[:, -4:, :256].float().cpu(),
        "z_final": out.geometry.z_final.float().cpu() if out.geometry is not None else None,
        "slots_center_3d": out.slots.center_3d.float().cpu() if out.slots is not None else None,
        "generated_ids": gen["generated_ids"].cpu(),
        "kv_cache_vs_full_max_abs_diff": kv_diff,
        "prefill_vs_forward_max_abs_diff": prefill_diff,
        "prefill_ms": float(gen["prefill_ms"]),
        "decode_ms": float(gen["decode_ms"]),
    }


def verify_stage3_bundle(
    bundle_dir: str | Path,
    *,
    device: str = "cpu",
    dtype: torch.dtype = torch.float32,
    expected_parent_sha256: Optional[str] = None,
    live_digest_path: Optional[str | Path] = None,
    out_json: Optional[str | Path] = None,
    out_pt: Optional[str | Path] = None,
) -> Dict[str, Any]:
    """Isolated offline cold-reload verification of a sealed Stage-3 bundle (run in a fresh process)."""
    bdir = Path(bundle_dir)
    stage_manifest = json.loads((bdir / "manifest.json").read_text())
    if stage_manifest.get("stage") != STAGE3_NAME:
        raise RuntimeError(f"manifest.json stage={stage_manifest.get('stage')!r} != {STAGE3_NAME!r}")
    if expected_parent_sha256 and stage_manifest.get("parent_bundle_sha256") != expected_parent_sha256:
        raise RuntimeError("parent_bundle_sha256 mismatch between manifest and expected Stage-2 parent")
    if bool(stage_manifest.get("da3_metric_exported", True)):
        raise RuntimeError("Stage-3 manifest must declare da3_metric_exported=False")
    model, info = cold_load_stage_bundle(bdir, dtype=dtype, verify_sha256=True)
    if info["weights_sha256"] != stage_manifest.get("weights_sha256"):
        raise RuntimeError("weights_sha256 mismatch between manifest.json and dtype_manifest.json")
    res: Dict[str, Any] = {"bundle_dir": str(bdir), **info}
    digest = state_dict_digest(model.state_dict())
    res["state_digest"] = digest
    if live_digest_path is not None and Path(live_digest_path).is_file():
        live = json.loads(Path(live_digest_path).read_text())
        res["state_digest_match_live"] = bool(live.get("state_sha256") == digest)
        if not res["state_digest_match_live"]:
            raise RuntimeError("Reloaded state digest != live trained-model digest (export drift)")
    vis = inspect_base_vision_state(model)
    res["base_vision_sha256"] = vis["base_vision_sha256"]
    if vis["base_vision_sha256"] != stage_manifest.get("base_vision_sha256"):
        raise RuntimeError("Reloaded base_vision_sha256 != manifest base_vision_sha256")
    dev = torch.device(device)
    model = model.to(device=dev)
    model.enforce_gated_deltanet_fp32()
    grid = stage_manifest.get("grid_hw", [8, 8] if stage_manifest.get("tiny") else [20, 20])
    probe = reload_forward_reference(model, int(grid[0]), int(grid[1]), dev)
    res["kv_cache_vs_full_max_abs_diff"] = probe["kv_cache_vs_full_max_abs_diff"]
    res["prefill_vs_forward_max_abs_diff"] = probe["prefill_vs_forward_max_abs_diff"]
    res["generated_ids"] = probe["generated_ids"].tolist()
    res["prefill_ms"] = probe["prefill_ms"]
    res["decode_ms"] = probe["decode_ms"]
    res["ok"] = bool(
        np.isfinite(probe["logits_tail"].numpy()).all()
        and (dtype != torch.float32 or probe["kv_cache_vs_full_max_abs_diff"] < 1e-4)
    )
    if out_pt is not None:
        torch.save(probe, str(out_pt))
    if out_json is not None:
        Path(out_json).write_text(json.dumps(res, indent=2) + "\n")
    if not res["ok"]:
        raise RuntimeError(f"Stage-3 bundle verification failed: {res}")
    return res


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------


def _opt_path(v: Optional[str]) -> Optional[str]:
    return v if (v is not None and str(v).strip().lower() not in ("", "none")) else None


def _file_sha256(path: Optional[str]) -> Optional[str]:
    if not path:
        return None
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def stage3_exclusion_lineage(args: argparse.Namespace, qa_ds: Optional[Any] = None) -> Dict[str, Any]:
    """Held-out eval lineage recorded in `manifest.json` (read by `eval_g3_gate.py`)."""
    scenes_f = _opt_path(getattr(args, "exclude_scenes_file", None))
    rows_f = _opt_path(getattr(args, "exclude_e05_qids_file", None))
    stats = dict(getattr(qa_ds, "exclusion_stats", {}) or {})
    return {
        "exclude_scenes_file": scenes_f,
        "exclude_scenes_sha256": _file_sha256(scenes_f),
        "exclude_scenes": load_scene_exclusions(scenes_f) if scenes_f else [],
        "exclude_e05_qids_file": rows_f,
        "exclude_e05_qids_sha256": _file_sha256(rows_f),
        "exclude_same_room": not bool(getattr(args, "no_exclude_same_room", False)),
        "applies_to": ["stage3_zero_tool_qa", "stage3_k1_geometry_replay"],
        **{k: v for k, v in stats.items() if k != "exclude_same_room"},
    }


def build_stage3_dataset(args: argparse.Namespace, vocab_size: int, tokenizer_path: Optional[str]) -> Stage3MixedDataset:
    stage1b = _opt_path(args.stage1b_mask_dir)
    excl_scenes = load_scene_exclusions(_opt_path(args.exclude_scenes_file))
    excl_rows = load_row_id_exclusions(_opt_path(args.exclude_e05_qids_file))
    if _opt_path(args.exclude_scenes_file) and not excl_scenes:
        raise RuntimeError(f"--exclude-scenes-file {args.exclude_scenes_file} lists no scenes; failing closed")
    qa_ds = Stage3ZeroToolQADataset(
        split="train",
        num_views=args.num_views,
        grid_h=args.grid_h,
        grid_w=args.grid_w,
        max_seq_len=args.seq_len,
        vocab_size=vocab_size,
        manifest_path=args.manifest,
        frames_root=args.frames_root,
        excl_dir=args.excl_dir,
        gt_root=_opt_path(args.gt_root),
        e05_jsonl=args.e05_jsonl,
        random_subsample=args.random_subsample,
        seed=args.seed,
        tokenizer_path=tokenizer_path,
        allow_surrogate_tokenizer=bool(args.tiny and tokenizer_path is None),
        use_gauge_twins=bool(args.use_gauge_twins),
        return_gauge_twin_pair=bool(args.use_gauge_twins),
        stage1b_mask_dir=stage1b,
        expected_matched_rows=(int(args.expect_e05_rows) if int(args.expect_e05_rows) > 0 else None),
        exclude_scenes=excl_scenes,
        exclude_row_ids=excl_rows,
        exclude_same_room=not bool(args.no_exclude_same_room),
    )
    if excl_scenes:
        cap_left = {r.canonical for r in qa_ds.records}
        rooms_left = {r.room for r in qa_ds.records}
        leaked = sorted(set(excl_scenes) & cap_left)
        if leaked:
            raise RuntimeError(f"Excluded scenes still in the Stage-3 capture set: {leaked[:5]}")
        dropped_rooms = {r for r in getattr(qa_ds, "_excluded_rooms", set())}
        if dropped_rooms & rooms_left:
            raise RuntimeError("Excluded rooms still in the Stage-3 capture set")
    replay: Optional[Any] = None
    if float(args.replay_frac) > 0.0:
        k1_geo = Stage2SpatialDataset(
            split="train",
            num_views=args.num_views,
            grid_h=args.grid_h,
            grid_w=args.grid_w,
            max_seq_len=args.seq_len,
            vocab_size=vocab_size,
            excl_dir=args.excl_dir,
            e05_jsonl=None,
            records_override=qa_ds.records,
            random_subsample=args.random_subsample,
            seed=args.seed + 1,
            tokenizer=qa_ds.tokenizer,
            allow_surrogate_tokenizer=qa_ds.allow_surrogate_tokenizer_flag,
            stage1b_mask_dir=stage1b,
        )
        hab_dir, dyn_dir = _opt_path(args.hab_multifov_dir), _opt_path(args.dyn4d_dir)
        common = dict(
            num_views=args.num_views,
            grid_h=args.grid_h,
            grid_w=args.grid_w,
            max_seq_len=args.seq_len,
            vocab_size=vocab_size,
            excl_dir=args.excl_dir,
            tokenizer=qa_ds.tokenizer,
            random_subsample=args.random_subsample,
            seed=args.seed + 2,
            emit_qmg_schema=k1_geo.emit_qmg_schema,
            qmg_query_len=k1_geo.qmg_query_len,
        )
        hab_ds = HabMultiFovStage2Dataset(root_dir=hab_dir, **common) if hab_dir else None
        dyn_ds = Dyn4DStage2Dataset(root_dir=dyn_dir, **common) if dyn_dir else None
        if hab_ds is not None or dyn_ds is not None:
            replay = MultiStreamStage2Dataset(
                k1_ds=k1_geo,
                hab_ds=hab_ds,
                dyn4d_ds=dyn_ds,
                hab_mix_prob=float(args.hab_mix_prob) if hab_ds is not None else 0.0,
                dyn4d_mix_prob=float(args.dyn4d_mix_prob) if dyn_ds is not None else 0.0,
                seed=args.seed + 3,
            )
        else:
            replay = k1_geo
    return Stage3MixedDataset(qa_ds, replay_ds=replay, replay_frac=float(args.replay_frac), seed=args.seed)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def parse_args(argv: Optional[List[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Spatial-V2 Stage-3 native zero-tool QA SFT.")
    ap.add_argument("--init-bundle", type=str, default="", help="Verified Stage-2 consolidated bundle dir")
    ap.add_argument("--out-dir", type=str, default="")
    ap.add_argument("--export-bundle-dir", type=str, default="")
    ap.add_argument("--sharding", choices=("fsdp2", "ddp", "none"), default="none")
    ap.add_argument("--steps", type=int, default=600)
    ap.add_argument("--batch-size", type=int, default=1)
    ap.add_argument("--grad-accum", type=int, default=1)
    ap.add_argument("--num-views", type=int, default=8)
    ap.add_argument("--grid-h", type=int, default=20)
    ap.add_argument("--grid-w", type=int, default=20)
    ap.add_argument("--seq-len", type=int, default=128)
    ap.add_argument("--lm-lr", type=float, default=2e-6)
    ap.add_argument("--frontend-lr", type=float, default=3e-6)
    ap.add_argument("--head-lr", type=float, default=5e-5)
    ap.add_argument("--slot-gate-lr-mult", type=float, default=3.0)
    ap.add_argument("--weight-decay", type=float, default=0.01)
    ap.add_argument("--warmup-steps", type=int, default=30)
    ap.add_argument("--max-grad-norm", type=float, default=1.0)
    ap.add_argument("--freeze-qwen-vision", dest="freeze_qwen_vision", action="store_true", default=True)
    ap.add_argument("--no-freeze-qwen-vision", dest="freeze_qwen_vision", action="store_false")
    ap.add_argument("--use-aux-slot-readout", action="store_true")
    ap.add_argument("--aux-slot-readout-weight", type=float, default=0.2)
    ap.add_argument("--whole-vis-mask-prob", type=float, default=0.25)
    ap.add_argument("--replay-frac", type=float, default=0.25)
    ap.add_argument("--use-gauge-twins", action="store_true", help="Paired GaugeTwin counterfactual QA twins")
    ap.add_argument("--e05-jsonl", type=str, default=DEFAULT_E05_JSONL)
    ap.add_argument("--expect-e05-rows", type=int, default=0, help="Fail closed unless exactly N rows join (0=off)")
    ap.add_argument("--exclude-scenes-file", type=str, default=None,
                    help="Held-out eval captures (txt/json/eval JSONL, e.g. manifests/dev_twins_30_scenes.txt) "
                         "dropped from QA AND K1 geometry replay")
    ap.add_argument("--exclude-e05-qids-file", "--exclude-row-ids-file", dest="exclude_e05_qids_file", type=str,
                    default=None, help="E05 v2 row_ids (txt, or eval JSONL qids `<bench>:<row_id>`) dropped from QA")
    ap.add_argument("--no-exclude-same-room", action="store_true",
                    help="Keep other captures of an excluded capture's physical room (default: drop them)")
    ap.add_argument("--manifest", type=str, default=DEFAULT_MANIFEST_PATH)
    ap.add_argument("--frames-root", type=str, default=DEFAULT_FRAMES_ROOT)
    ap.add_argument("--gt-root", type=str, default=None)
    ap.add_argument("--excl-dir", type=str, default=DEFAULT_EXCL_DIR)
    ap.add_argument("--stage1b-mask-dir", type=str, default=None)
    ap.add_argument("--hab-multifov-dir", type=str, default=None)
    ap.add_argument("--dyn4d-dir", type=str, default=None)
    ap.add_argument("--hab-mix-prob", type=float, default=0.20)
    ap.add_argument("--dyn4d-mix-prob", type=float, default=0.15)
    ap.add_argument("--random-subsample", action="store_true")
    ap.add_argument("--tokenizer-path", type=str, default=None, help="Defaults to <init-bundle>/tokenizer")
    ap.add_argument("--synthetic-data", action="store_true", help="Zero-disk synthetic zero-tool QA batches")
    ap.add_argument("--tiny", action="store_true")
    ap.add_argument("--no-grad-ckpt", action="store_true")
    ap.add_argument("--num-workers", type=int, default=2)
    ap.add_argument("--log-every", type=int, default=1)
    ap.add_argument("--seed", type=int, default=20261129)
    ap.add_argument("--inline-reload-check", action="store_true", help="Rank-0 in-process reload after export")
    # Isolated verification mode (fresh process; no training)
    ap.add_argument("--verify-bundle", type=str, default="")
    ap.add_argument("--verify-device", type=str, default="cpu")
    ap.add_argument("--verify-dtype", choices=("fp32", "bf16"), default="fp32")
    ap.add_argument("--expected-parent-sha256", type=str, default="")
    ap.add_argument("--live-digest", type=str, default="")
    ap.add_argument("--verify-out-json", type=str, default="")
    ap.add_argument("--verify-out-pt", type=str, default="")
    return ap.parse_args(argv)


# ---------------------------------------------------------------------------
# Training
# ---------------------------------------------------------------------------


def _resolve_tokenizer_path(args: argparse.Namespace) -> Optional[str]:
    if args.tokenizer_path:
        return str(args.tokenizer_path)
    cand = Path(args.init_bundle) / "tokenizer"
    return str(cand) if cand.is_dir() and any(cand.iterdir()) else None


def run_stage3(args: argparse.Namespace) -> Dict[str, Any]:
    if not args.init_bundle:
        raise ValueError("--init-bundle (verified Stage-2 consolidated bundle) is required")
    if not args.out_dir:
        raise ValueError("--out-dir is required")
    enable_crash_tracebacks()
    is_dist, rank, world_size, local_rank = init_distributed()
    is_main = rank == 0
    seed_everything(args.seed)
    device = torch.device(f"cuda:{local_rank}" if torch.cuda.is_available() else "cpu")
    amp_dtype = torch.bfloat16 if device.type == "cuda" else torch.float32
    use_amp = device.type == "cuda"
    load_dtype = torch.float32 if (args.sharding == "fsdp2" or device.type != "cuda") else torch.bfloat16
    out_dir = Path(args.out_dir)
    if is_main:
        out_dir.mkdir(parents=True, exist_ok=True)
    if device.type == "cuda":
        torch.cuda.set_device(device)

    parent_cfg, parent_manifest = read_bundle_meta(args.init_bundle)
    parent_sha = str(parent_manifest["weights_sha256"])
    vocab_size = int(parent_cfg["qwen_config"]["text_config"]["vocab_size"])
    tok_path = _resolve_tokenizer_path(args)

    # 1. Fail-fast data build BEFORE the 10B cold load.
    train_ds: Optional[Stage3MixedDataset] = None
    tokenizer: Optional[Any] = None
    stream_summary: Dict[str, Any] = {"mode": "synthetic_zero_disk"}
    exclusion_lineage: Dict[str, Any] = stage3_exclusion_lineage(args)
    if not args.synthetic_data:
        train_ds = build_stage3_dataset(args, vocab_size=vocab_size, tokenizer_path=tok_path)
        tokenizer = train_ds.tokenizer
        exclusion_lineage = stage3_exclusion_lineage(args, train_ds.qa_ds)
        stream_summary = {**train_ds.stream_summary(), "e05_v2_rows": train_ds.n_qa, "join_stats": train_ds.join_stats}
        if is_main:
            print(f"[Stage-3 Data] {json.dumps(stream_summary, default=str)}", flush=True)
    elif tok_path is not None:
        tokenizer = load_checkpoint_tokenizer(tok_path, local_files_only=True)

    # 2. Cold-load the Stage-2 parent (ranks sequential: bounds host RAM to one fp32 copy + state dict).
    model: Optional[SpatialV2Stage2Model] = None
    load_info: Dict[str, Any] = {}
    for r in range(world_size if is_dist else 1):
        if (not is_dist) or rank == r:
            model, load_info = cold_load_stage_bundle(
                args.init_bundle,
                dtype=load_dtype,
                verify_sha256=is_main,
                use_aux_slot_readout=bool(args.use_aux_slot_readout),
                aux_slot_readout_weight=float(args.aux_slot_readout_weight),
            )
            model = model.to(device=device)
            model.enforce_gated_deltanet_fp32()
            gc.collect()
        if is_dist:
            dist.barrier()
    assert model is not None
    if load_info["weights_sha256"] != parent_sha:
        raise RuntimeError("Loaded parent weights_sha256 differs from parent dtype_manifest")

    # 3. Stage-3 knobs: WholeVisMask (train-only), vision freeze, gradient checkpointing, fresh step counters.
    model.whole_vis_mask_prob = float(args.whole_vis_mask_prob)
    model.geo_slots_cfg.whole_vis_mask_prob = float(args.whole_vis_mask_prob)
    if args.freeze_qwen_vision:
        apply_qwen_vision_freeze(model)
    if not args.no_grad_ckpt:
        model.gradient_checkpointing = True
        model.lm.gradient_checkpointing_enable(gradient_checkpointing_kwargs={"use_reentrant": False})
    model.optimizer_steps = 0
    model.trained_subsystems = {"lm": False, "geometry": False, "slots": False, "vla": False}

    vision_step0 = inspect_base_vision_state(model, is_dist=False, sharding="none")
    if args.freeze_qwen_vision and int(vision_step0["base_vision_trainable_params"]) != 0:
        raise RuntimeError(f"Step-0 base_vision_trainable={vision_step0['base_vision_trainable_params']} != 0")
    if is_main:
        print(f"[Stage-3 Load] {json.dumps(load_info)} vision_step0={json.dumps(vision_step0)}", flush=True)

    train_engine: nn.Module = model
    if is_dist and args.sharding == "fsdp2":
        apply_fsdp2_mixed_precision(model)
    elif is_dist and args.sharding == "ddp":
        train_engine = DDP(model, device_ids=[local_rank] if device.type == "cuda" else None, find_unused_parameters=True)
    seed_everything(args.seed + rank)

    param_groups = build_stage3_param_groups(
        model,
        lm_lr=args.lm_lr,
        frontend_lr=args.frontend_lr,
        head_lr=args.head_lr,
        weight_decay=args.weight_decay,
        slot_gate_lr_mult=args.slot_gate_lr_mult,
    )
    optimizer = torch.optim.AdamW(param_groups, betas=(0.9, 0.95), eps=1e-8)

    loader: Optional[DataLoader] = None
    sampler: Optional[DistributedSampler] = None
    if train_ds is not None:
        sampler = (
            DistributedSampler(train_ds, num_replicas=world_size, rank=rank, shuffle=True, seed=args.seed)
            if is_dist
            else None
        )
        # Non-persistent `forkserver` workers (fork from a small zygote, not the trainer's heap); the rollover
        # iterator joins each epoch's workers and drops the old iterator before the next epoch's spawn.
        loader = build_stage2_train_loader(
            train_ds,
            batch_size=args.batch_size,
            sampler=sampler,
            num_workers=args.num_workers,
            pin_memory=(device.type == "cuda"),
            collate_fn=collate_stage3_batch,
            generator=torch.Generator().manual_seed(args.seed),
        )

    header = {
        "stage": STAGE3_NAME,
        "world_size": world_size,
        "sharding": args.sharding,
        "device": str(device),
        "parent_bundle_sha256": parent_sha,
        "load_info": load_info,
        "lrs": {"lm": args.lm_lr, "frontend": args.frontend_lr, "head": args.head_lr, "slot_gate_mult": args.slot_gate_lr_mult},
        "param_groups": {str(g.get("name")): sum(p.numel() for p in g["params"]) for g in param_groups},
        "whole_vis_mask_prob": float(args.whole_vis_mask_prob),
        "use_aux_slot_readout": bool(model.aux_slot_readout is not None),
        "replay_frac": float(args.replay_frac),
        "use_gauge_twins": bool(args.use_gauge_twins),
        "stream_summary": stream_summary,
        "stage3_eval_exclusions": exclusion_lineage,
        "dataloader_mp_context": (loader.multiprocessing_context.get_start_method() if (loader is not None and loader.multiprocessing_context is not None) else None),
        "vision_step0": vision_step0,
    }
    if is_main:
        (out_dir / "config_summary.json").write_text(json.dumps(header, indent=2, default=str) + "\n")

    log_f = (out_dir / "train_log.jsonl").open("a") if is_main else None
    data_iter = EpochRolloverIterator(loader, sampler=sampler) if loader is not None else None
    loss_curve: List[Dict[str, Any]] = []
    train_engine.train()
    for step in range(1, args.steps + 1):
        t0 = time.monotonic()
        lr_mult = cosine_lr_multiplier(step - 1, args.steps, args.warmup_steps)
        for pg in optimizer.param_groups:
            pg["lr"] = float(pg["base_lr"]) * lr_mult
        optimizer.zero_grad(set_to_none=True)
        acc: Dict[str, float] = {}
        for micro in range(args.grad_accum):
            if loader is None:
                batch, _ = build_synthetic_stage3_batch(
                    batch_size=args.batch_size,
                    num_views=args.num_views,
                    grid_h=args.grid_h,
                    grid_w=args.grid_w,
                    seq_len=args.seq_len,
                    vocab_size=vocab_size,
                    seed=args.seed + 100 * step + micro + 10000 * rank,
                    device=device,
                    tokenizer=tokenizer,
                )
            else:
                assert data_iter is not None
                raw = data_iter.next()  # epoch rollover: join old workers + `del` old iterator before re-spawn
                batch = {k: v.to(device, non_blocking=True) for k, v in raw.items() if torch.is_tensor(v)}
            with torch.amp.autocast(device_type=device.type, dtype=amp_dtype, enabled=use_amp):
                _, loss, loss_dict = train_engine(
                    rgb_qwen=batch["rgb_qwen"],
                    rgb_da3=batch["rgb_da3"],
                    input_ids=batch["input_ids"],
                    attention_mask=batch["attention_mask"],
                    prompt_attention_mask=batch.get("prompt_attention_mask"),
                    labels=batch["labels"],
                    timestamps=batch["timestamps"],
                    view_mask=batch["view_mask"],
                    frame_ids=batch.get("frame_ids"),
                    batch=batch,
                    return_logits=False,
                )
            (loss / float(args.grad_accum)).backward()
            for k, v in loss_dict.items():
                acc[k] = acc.get(k, 0.0) + (float(v.item()) if torch.is_tensor(v) else float(v)) / float(args.grad_accum)
        grad_norm = float(torch.nn.utils.clip_grad_norm_(model.parameters(), args.max_grad_norm).item())
        if not math.isfinite(grad_norm):
            raise RuntimeError(f"Non-finite grad norm at step {step}: {grad_norm}")
        before = model.snapshot_subsystem_checksums()
        optimizer.step()
        model.optimizer_steps = step
        model.record_trained_subsystems_delta(before, is_dist=is_dist, device=device)
        if is_dist and acc:
            keys = sorted(acc.keys())
            t = torch.tensor([acc[k] for k in keys], dtype=torch.float64, device=device)
            dist.all_reduce(t, op=dist.ReduceOp.SUM)
            for k, v in zip(keys, (t / float(world_size)).tolist()):
                acc[k] = float(v)
        rec = {
            "step": step,
            "loss": round(acc.get("total_loss", 0.0), 6),
            "l_lm": round(acc.get("l_lm", 0.0), 6),
            "l_geo": round(acc.get("l_geo", 0.0), 6),
            "l_qmg": round(acc.get("l_qmg", 0.0), 6),
            "l_zhi": round(acc.get("l_zhi", 0.0), 6),
            "l_aux_slot": round(acc.get("l_aux_slot", 0.0), 6),
            "grad_norm": round(grad_norm, 4),
            "lr_mult": round(lr_mult, 5),
            "step_time_s": round(time.monotonic() - t0, 3),
        }
        rec.update(cuda_peak_mem_gib(device))
        if step == 1 or step % 10 == 0 or step == args.steps:
            rec.update(host_mem_stats())
            rec["rank"] = rank
            rec["data_epoch"] = int(data_iter.epoch) if data_iter is not None else 0
            if is_dist:
                rss = torch.tensor([rec["host_rss_gib"], rec["child_rss_gib"]], dtype=torch.float64, device=device)
                all_rss = [torch.zeros_like(rss) for _ in range(world_size)]
                dist.all_gather(all_rss, rss)
                rec["per_rank_host_rss_gib"] = [round(float(x[0]), 3) for x in all_rss]
                rec["per_rank_child_rss_gib"] = [round(float(x[1]), 3) for x in all_rss]
            print(f"[stage3 mem rank{rank} step{step}] host_rss={rec['host_rss_gib']:.2f} child_rss={rec['child_rss_gib']:.2f} "
                  f"cgroup={rec['cgroup_mem_gib']:.2f} GiB peak_alloc={rec['peak_alloc_gib']:.2f} peak_reserved={rec['peak_reserved_gib']:.2f} GiB epoch={rec['data_epoch']}", flush=True)
        loss_curve.append(rec)
        if is_main and (step % args.log_every == 0 or step in (1, args.steps)):
            print(f"[stage3 {step:05d}/{args.steps}] {json.dumps(rec)}", flush=True)
            assert log_f is not None
            log_f.write(json.dumps(rec) + "\n")
            log_f.flush()

    if data_iter is not None:
        data_iter.close()
        del data_iter
        gc.collect()
        _malloc_trim()

    # 4. End-of-training frozen-ViT bit-identity check (collective under FSDP2).
    vision_end = inspect_base_vision_state(model, is_dist=is_dist, sharding=args.sharding)
    vision_match = vision_end["base_vision_sha256"] == vision_step0["base_vision_sha256"]
    if args.freeze_qwen_vision and not vision_match:
        raise RuntimeError(
            f"Frozen base ViT SHA-256 drifted: {vision_step0['base_vision_sha256']} -> {vision_end['base_vision_sha256']}"
        )

    # 5. Live state digest (all ranks gather) + sealed export + manifest.
    summary: Dict[str, Any] = {"stage": STAGE3_NAME, "steps": args.steps, "loss_curve_tail": loss_curve[-5:]}
    if args.export_bundle_dir:
        full_sd = _gather_full_state_dict(model, is_dist=is_dist, sharding=args.sharding)
        live_digest = state_dict_digest(full_sd) if is_main else ""
        del full_sd
        gc.collect()
        trained = dict(model.trained_subsystems)
        export_info = export_consolidated_bundle(
            bundle_dir=args.export_bundle_dir,
            model=model,
            tokenizer=tokenizer,
            tokenizer_dir=tok_path,
            metrics=loss_curve[-1] if loss_curve else {},
            is_dist=is_dist,
            sharding=args.sharding,
            rank=rank,
            extra_metadata={"stage": STAGE3_NAME, "parent_bundle_sha256": parent_sha},
            optimizer_steps=int(model.optimizer_steps),
            trained_subsystems=trained,
        )
        if is_main:
            bdir = Path(args.export_bundle_dir)
            cfg_p = bdir / "model_config.json"
            cfg = json.loads(cfg_p.read_text())
            cfg.update({"stage": STAGE3_NAME, "da3_metric_exported": False, "parent_bundle_sha256": parent_sha})
            cfg_p.write_text(json.dumps(cfg, indent=2) + "\n")
            manifest = {
                "stage": STAGE3_NAME,
                "format": "spatial_v2_consolidated_v2",
                "weights_file": "model_consolidated.safetensors",
                "weights_sha256": export_info["weights_sha256"],
                "parent_bundle_sha256": parent_sha,
                "parent_bundle_dir": str(args.init_bundle),
                "parent_stage": load_info.get("parent_stage"),
                "parent_optimizer_steps": load_info.get("parent_optimizer_steps"),
                "parent_trained_subsystems": load_info.get("parent_trained_subsystems"),
                "warm_load_mode": load_info.get("warm_load_mode"),
                "base_vision_sha256": vision_end["base_vision_sha256"],
                "base_vision_sha256_step0": vision_step0["base_vision_sha256"],
                "base_vision_sha256_match": bool(vision_match),
                "base_vision_trainable_params_step0": int(vision_step0["base_vision_trainable_params"]),
                "trained_subsystems": trained,
                "optimizer_steps": int(model.optimizer_steps),
                "da3_metric_exported": False,
                "gated_deltanet_fp32_count": int(export_info["gated_deltanet_fp32_count"]),
                "use_aux_slot_readout": bool(model.aux_slot_readout is not None),
                "whole_vis_mask_prob_train": float(args.whole_vis_mask_prob),
                "whole_vis_mask_prob_eval": 0.0,
                "replay_frac": float(args.replay_frac),
                "use_gauge_twins": bool(args.use_gauge_twins),
                "stream_summary": stream_summary,
                "stage3_eval_exclusions": exclusion_lineage,
                "grid_hw": [int(args.grid_h), int(args.grid_w)],
                "tiny": bool(args.tiny),
                "external_tool_calls_at_inference": False,
                "live_state_sha256": live_digest,
            }
            (bdir / "manifest.json").write_text(json.dumps(manifest, indent=2, default=str) + "\n")
            (out_dir / "live_state_digest.json").write_text(json.dumps({"state_sha256": live_digest}) + "\n")
            summary["export"] = export_info
            summary["manifest"] = manifest
            if args.inline_reload_check:
                rm, _ = cold_load_stage_bundle(bdir, dtype=torch.float32, verify_sha256=True)
                summary["inline_reload_state_digest_match"] = state_dict_digest(rm.state_dict()) == live_digest
                ref = reload_forward_reference(rm, int(args.grid_h), int(args.grid_w), torch.device("cpu"))
                torch.save(ref, str(out_dir / "inline_reload_ref.pt"))
                summary["inline_reload_kv_diff"] = ref["kv_cache_vs_full_max_abs_diff"]
                del rm
        if is_dist:
            dist.barrier()

    summary.update(cuda_peak_mem_gib(device))
    summary["dataloader_mp_context"] = header["dataloader_mp_context"]
    summary["vision_step0"] = vision_step0
    summary["vision_end"] = vision_end
    summary["base_vision_sha256_match"] = bool(vision_match)
    summary["trained_subsystems"] = dict(model.trained_subsystems)
    if is_main:
        if log_f is not None:
            log_f.close()
        (out_dir / "run_summary.json").write_text(json.dumps(summary, indent=2, default=str) + "\n")
        print(f"[Stage-3 DONE] {json.dumps({k: summary[k] for k in ('base_vision_sha256_match', 'trained_subsystems')})}", flush=True)
    if is_dist:
        dist.barrier()
    return summary


def main(argv: Optional[List[str]] = None) -> None:
    args = parse_args(argv)
    if args.verify_bundle:
        res = verify_stage3_bundle(
            args.verify_bundle,
            device=args.verify_device,
            dtype=torch.float32 if args.verify_dtype == "fp32" else torch.bfloat16,
            expected_parent_sha256=args.expected_parent_sha256 or None,
            live_digest_path=args.live_digest or None,
            out_json=args.verify_out_json or None,
            out_pt=args.verify_out_pt or None,
        )
        print(f"[Stage-3 VERIFY OK] {json.dumps({k: res[k] for k in ('weights_sha256', 'gated_deltanet_fp32_count', 'kv_cache_vs_full_max_abs_diff')})}", flush=True)
        return
    run_stage3(args)
    if dist.is_available() and dist.is_initialized():
        dist.destroy_process_group()


if __name__ == "__main__":
    main()
