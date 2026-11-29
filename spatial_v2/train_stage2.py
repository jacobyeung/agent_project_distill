"""Spatial-V2 Stage-2 Full 9B Trainer (FSDP2 / DDP / 1-GPU BF16 + Liger/Chunked CE + GCS Sync).

Supports:
  - `--frontend {corresp_stem, da3_nested}` (Arm B correspondence side-stem vs Arm C DA3-Nested trunk)
  - `--init-ckpt <path|synthetic>` (`step-544` or base `Qwen3.5-9B`, or `synthetic` for zero-disk
    exact-9B-architecture VRAM benchmarking)
  - `--stage1a-ckpt <path>` (loads winning KT-6 Stage-1A front-end weights with `fusion_gate=0`)
  - `--sharding {fsdp2, ddp, none}` (composable PyTorch FSDP2 `fully_shard` for Orchard 4x H100 80GB)
  - `--use-vla-aux` (optional Stage-2b FlowExpert continuous VLA action head at taps 12, 16, 24)
  - Exact VRAM decomposition (`weights_vram_gib`, `post_forward_vram_gib`, `activation_vram_gib`,
    `peak_vram_gib`), throughput (`steps/s`, `tokens/s`), and 4x H100 80GB FSDP2 VRAM projection.
"""

from __future__ import annotations

import argparse
import ctypes
import faulthandler
import gc
import json
import math
import multiprocessing
import os
import random
import signal
import subprocess
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Literal, Optional, Tuple, TypeVar

import numpy as np
import torch
import torch.distributed as dist
import torch.nn as nn
from torch.nn.parallel import DistributedDataParallel as DDP
from torch.utils.data import DataLoader
from torch.utils.data.distributed import DistributedSampler

import hashlib
import shutil
from safetensors.torch import load_file as load_safetensors_file
from safetensors.torch import save_file as save_safetensors_file

from transformers.models.qwen3_5.configuration_qwen3_5 import Qwen3_5Config

from .arm_c_loader import DEFAULT_DA3_DIR, resolve_da3_weights_path
from .config import (
    ArmCV1Config,
    FastDeltaNetConfig,
    MicroGrounderConfig,
    NavV1Config,
    ServingConfig,
    VisionLoRAConfig,
)
from .data_k1_local import DEFAULT_EXCL_DIR, DEFAULT_FRAMES_ROOT, DEFAULT_MANIFEST_PATH
from .stage1a_model import DEFAULT_DA3_CKPT, DEFAULT_QWEN_VISUAL_CKPT, DA3GiantTeacher
from .stage2_data import (
    DEFAULT_E05_JSONL,
    Dyn4DStage2Dataset,
    HabMultiFovStage2Dataset,
    MultiStreamStage2Dataset,
    Stage2SpatialDataset,
    build_synthetic_stage2_batch,
    collate_stage2_batch,
)
from .stage2_model import (
    HAS_LIGER_FLCE,
    FrontendType,
    SpatialV2Stage2Model,
    apply_fsdp2_mixed_precision,
    collect_all_fp32_protected_manifest,
    collect_fp32_dtype_manifest,
    verify_gated_deltanet_fp32,
)


def seed_everything(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def init_distributed() -> Tuple[bool, int, int, int]:
    if "RANK" in os.environ and "WORLD_SIZE" in os.environ:
        rank = int(os.environ["RANK"])
        world_size = int(os.environ["WORLD_SIZE"])
        local_rank = int(os.environ.get("LOCAL_RANK", 0))
        backend = "nccl" if torch.cuda.is_available() else "gloo"
        dist.init_process_group(backend=backend)
        if torch.cuda.is_available():
            torch.cuda.set_device(local_rank)
        return True, rank, world_size, local_rank
    return False, 0, 1, 0


_T = TypeVar("_T")
_GIB = float(1024**3)


def _malloc_trim() -> bool:
    """Return freed glibc heap pages to the OS (`malloc_trim(0)`); never raises."""
    try:
        libc = ctypes.CDLL("libc.so.6")
        return bool(libc.malloc_trim(0))
    except Exception:
        return False


def _read_vmrss_kib(pid: Optional[int] = None) -> int:
    """`VmRSS` (kB) of `pid` (default: this process) from `/proc/<pid>/status`; 0 when unreadable."""
    try:
        status = Path(f"/proc/{'self' if pid is None else int(pid)}/status").read_text()
    except Exception:
        return 0
    for line in status.splitlines():
        if line.startswith("VmRSS:"):
            try:
                return int(line.split()[1])
            except Exception:
                return 0
    return 0


def _descendant_pids(pid: int) -> List[int]:
    """All descendant PIDs of `pid` (recursive: forkserver DataLoader workers are grandchildren)."""
    try:
        import psutil  # type: ignore[import-not-found]

        return [int(c.pid) for c in psutil.Process(int(pid)).children(recursive=True)]
    except Exception:
        pass
    out: List[int] = []
    seen = {int(pid)}
    frontier = [int(pid)]
    while frontier:
        cur = frontier.pop()
        try:
            tids = [t.name for t in Path(f"/proc/{cur}/task").iterdir()]
        except Exception:
            continue
        for tid in tids:
            try:
                kids = Path(f"/proc/{cur}/task/{tid}/children").read_text().split()
            except Exception:
                continue
            for k in kids:
                try:
                    kp = int(k)
                except ValueError:
                    continue
                if kp not in seen:
                    seen.add(kp)
                    out.append(kp)
                    frontier.append(kp)
    return out


def read_host_rss_gib() -> float:
    """This process's resident set size in GiB (`/proc/self/status` VmRSS)."""
    return float(_read_vmrss_kib()) * 1024.0 / _GIB


def read_child_rss_gib() -> float:
    """Summed VmRSS (GiB) of every descendant process (DataLoader workers, forkserver, resource tracker)."""
    return float(sum(_read_vmrss_kib(p) for p in _descendant_pids(os.getpid()))) * 1024.0 / _GIB


def read_cgroup_mem_gib() -> float:
    """Memory charged to this process's cgroup in GiB (cgroup v2 `memory.current`, v1 fallback); -1.0 if unreadable."""
    candidates: List[Path] = []
    try:
        for line in Path("/proc/self/cgroup").read_text().splitlines():
            parts = line.strip().split(":", 2)
            if len(parts) != 3:
                continue
            hid, controllers, cg_path = parts
            rel = cg_path.lstrip("/")
            if hid == "0" and controllers == "":
                candidates.append(Path("/sys/fs/cgroup") / rel / "memory.current")
            elif "memory" in controllers.split(","):
                candidates.append(Path("/sys/fs/cgroup/memory") / rel / "memory.usage_in_bytes")
    except Exception:
        pass
    candidates += [Path("/sys/fs/cgroup/memory.current"), Path("/sys/fs/cgroup/memory/memory.usage_in_bytes")]
    for c in candidates:
        try:
            return float(int(c.read_text().strip())) / _GIB
        except Exception:
            continue
    return -1.0


def host_mem_stats() -> Dict[str, float]:
    """Host-RAM snapshot for crash forensics: own RSS, descendant RSS, and cgroup-charged memory (GiB)."""
    stats = {"host_rss_gib": -1.0, "child_rss_gib": -1.0, "cgroup_mem_gib": -1.0}
    for key, fn in (
        ("host_rss_gib", read_host_rss_gib),
        ("child_rss_gib", read_child_rss_gib),
        ("cgroup_mem_gib", read_cgroup_mem_gib),
    ):
        try:
            stats[key] = round(float(fn()), 3)
        except Exception:
            pass
    return stats


def staggered_rank_build(
    build_fn: Callable[[], _T],
    *,
    is_dist: bool,
    rank: int,
    world_size: int,
    label: str = "build",
) -> _T:
    """Run `build_fn` one rank at a time, returning freed host heap to the OS before the next rank starts.

    Every rank calls `dist.barrier()` exactly `world_size` times regardless of its own turn, so the
    collective sequence stays symmetric. `build_fn` must not issue collectives (FSDP2 `fully_shard`
    runs after this function returns on all ranks).
    """
    result: Optional[_T] = None
    built = False
    for r in range(world_size if is_dist else 1):
        if (not is_dist) or rank == r:
            result = build_fn()
            built = True
            gc.collect()
            _malloc_trim()
            print(f"[Stage-2 Host-RAM] rank={rank} {label} loaded {json.dumps(host_mem_stats())}", flush=True)
        if is_dist:
            dist.barrier()
    if not built:
        raise RuntimeError(f"staggered_rank_build({label!r}): rank {rank} never built its object")
    return result  # type: ignore[return-value]


def _dataloader_mp_context() -> str:
    """`forkserver` workers fork from a small clean zygote instead of the trainer's multi-GB heap."""
    methods = multiprocessing.get_all_start_methods()
    return "forkserver" if "forkserver" in methods else "spawn"


def build_stage2_train_loader(
    train_ds: Any,
    *,
    batch_size: int,
    sampler: Optional[Any],
    num_workers: int,
    pin_memory: bool,
    collate_fn: Callable[..., Any],
    generator: Optional[torch.Generator],
) -> DataLoader:
    """Stage-2 DataLoader; non-persistent `forkserver` workers so `set_epoch()` stream mixes apply each epoch."""
    mp_kwargs: Dict[str, Any] = {}
    if int(num_workers) > 0:
        mp_kwargs = {"multiprocessing_context": _dataloader_mp_context(), "persistent_workers": False}
    return DataLoader(
        train_ds,
        batch_size=batch_size,
        shuffle=(sampler is None),
        sampler=sampler,
        num_workers=int(num_workers),
        pin_memory=pin_memory,
        drop_last=True,
        collate_fn=collate_fn,
        generator=generator,
        **mp_kwargs,
    )


def _release_loader_iter(it: Optional[Iterator[Any]]) -> None:
    """Join a DataLoader iterator's worker processes now instead of waiting for garbage collection."""
    shutdown = getattr(it, "_shutdown_workers", None)
    if callable(shutdown):
        try:
            shutdown()
        except Exception:
            pass


class EpochRolloverIterator:
    """Endless batch stream over `loader` that fully retires each epoch's workers before spawning the next.

    At `StopIteration` it joins the old workers, drops the only reference to the old iterator,
    runs `gc.collect()` + `malloc_trim(0)`, advances dataset/sampler epochs, and only then calls
    `iter(loader)`, so two epochs' worker sets never coexist.
    """

    def __init__(self, loader: DataLoader, sampler: Optional[Any] = None) -> None:
        self.loader = loader
        self.sampler = sampler
        self.epoch = 0
        self.rollovers = 0
        self._it: Optional[Iterator[Any]] = None

    def start(self) -> None:
        gc.collect()
        _malloc_trim()
        self._it = iter(self.loader)

    def close(self) -> None:
        old = self._it
        self._it = None
        _release_loader_iter(old)
        del old
        gc.collect()

    def next(self) -> Any:
        if self._it is None:
            self.start()
        try:
            return next(self._it)  # type: ignore[arg-type]
        except StopIteration:
            pass
        self.epoch += 1
        self.rollovers += 1
        self.close()
        _malloc_trim()
        if hasattr(self.loader.dataset, "set_epoch"):
            self.loader.dataset.set_epoch(self.epoch)  # type: ignore[union-attr]
        if self.sampler is not None and hasattr(self.sampler, "set_epoch"):
            self.sampler.set_epoch(self.epoch)
        self._it = iter(self.loader)
        return next(self._it)


def enable_crash_tracebacks() -> None:
    """Dump all-thread Python tracebacks on fatal signals, and on demand via `kill -USR1 <pid>`."""
    try:
        faulthandler.enable(all_threads=True)
    except Exception:
        pass
    if hasattr(faulthandler, "register") and hasattr(signal, "SIGUSR1"):
        try:
            faulthandler.register(signal.SIGUSR1, all_threads=True)
        except Exception:
            pass


def cosine_lr_multiplier(step: int, total_steps: int, warmup_steps: int, min_ratio: float = 0.05) -> float:
    if step < warmup_steps:
        return float(step + 1) / float(max(1, warmup_steps))
    denom = max(1, total_steps - warmup_steps)
    progress = min(1.0, float(step - warmup_steps) / float(denom))
    return min_ratio + 0.5 * (1.0 - min_ratio) * (1.0 + math.cos(math.pi * progress))


class StatelessLowMemAdamW(torch.optim.Optimizer):
    """Zero-extra-VRAM decoupled weight-decay + RMS-normalized update for 1-GPU 49GB 9B smoke runs.

    When testing a full 9.5B-trainable model in BF16 on a single 49 GB GPU, weights (18.4 GiB) +
    BF16 gradients (17.8 GiB) + checkpointed activations (~3.5 GiB) consume ~39.7 GiB. Allocating
    71 GiB of FP32 AdamW state tensors on that single GPU would exceed 49 GB (whereas on 4x H100 80GB
    FSDP2 shards them to 17.8 GiB/GPU). This optimizer performs decoupled weight decay + per-tensor
    RMS-normalized gradient updates in-place with 0 B of persistent GPU state overhead.
    """

    def __init__(
        self,
        params: Iterable[Dict[str, object]],
        lr: float = 1e-5,
        weight_decay: float = 0.01,
        eps: float = 1e-8,
    ) -> None:
        defaults = dict(lr=lr, weight_decay=weight_decay, eps=eps)
        super().__init__(params, defaults)

    @torch.no_grad()
    def step(self, closure=None):  # type: ignore[override]
        loss = None
        if closure is not None:
            with torch.enable_grad():
                loss = closure()
        for group in self.param_groups:
            lr = float(group["lr"])
            wd = float(group.get("weight_decay", 0.0))
            eps = float(group.get("eps", 1e-8))
            for p in group["params"]:
                if p.grad is None:
                    continue
                g = p.grad
                if wd != 0.0:
                    p.mul_(1.0 - lr * wd)
                rms = g.float().pow(2).mean().sqrt().clamp_min(eps).to(p.dtype)
                p.add_(g / rms, alpha=-lr)
        return loss


def apply_fsdp2_sharding(model: SpatialV2Stage2Model, mesh: Optional[object] = None) -> Dict[str, int]:
    """Apply PyTorch composable FSDP2 (`fully_shard`) with uniform-dtype FP32/BF16 param groups (P0.4)."""
    return apply_fsdp2_mixed_precision(model, mesh=mesh)


def project_4xh100_fsdp2_vram(
    total_params: int,
    trainable_params: int,
    measured_activation_gib: float,
    world_size: int = 4,
    fp32_protected_params: int = 0,
) -> Dict[str, object]:
    """Analytical 4x H100 80GB FSDP2 (`fully_shard`) per-GPU VRAM estimate from measured activations (P2)."""
    gib = 1024.0**3
    bf16_params = max(0, int(total_params) - int(fp32_protected_params))
    sharded_params_gib = (bf16_params * 2.0 + int(fp32_protected_params) * 4.0) / (world_size * gib)
    sharded_grads_bf16_gib = (trainable_params * 2.0) / (world_size * gib)
    # AdamW m + v in FP32 (8B/trainable param) + FP32 master copy (4B for BF16 trainable params)
    bf16_trainable = max(0, int(trainable_params) - int(fp32_protected_params))
    sharded_adamw_fp32_gib = (trainable_params * 8.0 + bf16_trainable * 4.0) / (world_size * gib)
    allgather_buffer_gib = 1.10
    cuda_nccl_context_gib = 2.40
    projected_peak_gib = (
        sharded_params_gib
        + sharded_grads_bf16_gib
        + sharded_adamw_fp32_gib
        + allgather_buffer_gib
        + measured_activation_gib
        + cuda_nccl_context_gib
    )
    return {
        "is_analytical_projection": True,
        "world_size": world_size,
        "fp32_protected_params": int(fp32_protected_params),
        "sharded_params_bf16_gib": round(sharded_params_gib, 3),
        "sharded_grads_bf16_gib": round(sharded_grads_bf16_gib, 3),
        "sharded_adamw_fp32_gib": round(sharded_adamw_fp32_gib, 3),
        "allgather_buffer_gib": round(allgather_buffer_gib, 3),
        "measured_activation_gib": round(measured_activation_gib, 3),
        "cuda_nccl_context_gib": round(cuda_nccl_context_gib, 3),
        "projected_per_h100_peak_gib": round(projected_peak_gib, 3),
        "h100_80gb_headroom_gib": round(79.18 - projected_peak_gib, 3),
    }


def sync_checkpoint_to_gcs(local_path: Path, gcs_uri_prefix: str) -> bool:
    """Sync checkpoint from node-local `/tmp` directly to `gs://cmu-gpucloud-jjyeung/spatial_v2/...`."""
    if not gcs_uri_prefix:
        return False
    dst = gcs_uri_prefix.rstrip("/") + "/" + local_path.name
    cmd = ["gcloud", "storage", "cp", str(local_path), dst]
    res = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if res.returncode != 0:
        print(f"[GCS Sync Warning] Failed to upload {local_path} -> {dst}: {res.stderr.strip()}", flush=True)
        return False
    print(f"[GCS Sync OK] Uploaded {local_path} -> {dst}", flush=True)
    return True


def _sha256_file(path: Path, chunk_bytes: int = 16 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            buf = f.read(chunk_bytes)
            if not buf:
                break
            h.update(buf)
    return h.hexdigest()


def _gather_full_state_dict(
    model: SpatialV2Stage2Model,
    is_dist: bool = False,
    sharding: str = "none",
) -> Dict[str, torch.Tensor]:
    """Gather a full CPU state dict across all ranks (handles single-GPU, DDP, and FSDP2/DTensor cleanly)."""
    if is_dist and sharding == "fsdp2":
        from torch.distributed.checkpoint.state_dict import StateDictOptions, get_model_state_dict

        opts = StateDictOptions(full_state_dict=True, cpu_offload=True)
        raw_sd = get_model_state_dict(model, options=opts)
    else:
        raw_sd = model.state_dict()
    out: Dict[str, torch.Tensor] = {}
    for k, v in raw_sd.items():
        t = v.full_tensor() if hasattr(v, "full_tensor") else v
        out[k] = t.detach().cpu().contiguous()
    return out


def _detach_shared_storages(state_dict: Dict[str, torch.Tensor]) -> Dict[str, torch.Tensor]:
    """Clone any tensor sharing storage (e.g., tied lm_head/embed_tokens) for safetensors compatibility."""
    seen_ptrs: set[Tuple[int, Tuple[int, ...], torch.dtype]] = set()
    clean: Dict[str, torch.Tensor] = {}
    for k, t in state_dict.items():
        t_cpu = t.detach().cpu().contiguous()
        ptr_key = (int(t_cpu.untyped_storage().data_ptr()), tuple(t_cpu.shape), t_cpu.dtype)
        if ptr_key in seen_ptrs:
            t_cpu = t_cpu.clone()
        else:
            seen_ptrs.add(ptr_key)
        clean[k] = t_cpu
    return clean


def export_consolidated_bundle(
    bundle_dir: str | Path,
    model: SpatialV2Stage2Model,
    tokenizer: Optional[object] = None,
    tokenizer_dir: Optional[str | Path] = None,
    metrics: Optional[Dict[str, object]] = None,
    is_dist: bool = False,
    sharding: str = "none",
    rank: int = 0,
    extra_metadata: Optional[Dict[str, object]] = None,
    optimizer_steps: Optional[int] = None,
    trained_subsystems: Optional[Dict[str, bool]] = None,
) -> Dict[str, object]:
    """Export a self-contained single-checkpoint Spatial-V2 deployment bundle (P0.3, P0.4, P0.8).

    Must be called on ALL ranks when `sharding == "fsdp2"` so full state dict gathering does not deadlock.
    Saves:
      - `model_consolidated.safetensors` (full trained LM + Arm C + native heads + slots + VLA head; ZERO `da3_metric`)
      - `model_config.json` (complete self-contained Qwen3.5 + DA3 + Spatial-V2 config; ZERO Trinity paths!)
      - `dtype_manifest.json` (72 GatedDeltaNet + rotary + geometry fp32 tensor manifest + SHA256)
      - `tokenizer/` (when tokenizer or `tokenizer_dir` is provided)
    """
    if sharding != "fsdp2":
        model.enforce_gated_deltanet_fp32()
    lm_layers = getattr(getattr(getattr(model, "lm", None), "model", None), "language_model", None)
    expected_fp32_cnt = (
        3 * sum(1 for lyr in lm_layers.layers if getattr(lyr, "linear_attn", None) is not None)
        if lm_layers is not None and hasattr(lm_layers, "layers")
        else 72
    )
    fp32_count, _ = verify_gated_deltanet_fp32(model, expected_count=expected_fp32_cnt)
    fp32_manifest = collect_fp32_dtype_manifest(model)
    all_fp32_manifest = collect_all_fp32_protected_manifest(model)

    full_sd = _gather_full_state_dict(model, is_dist=is_dist, sharding=sharding)

    if is_dist and rank != 0:
        return {"rank": rank, "exported_by_rank0": True}

    out_dir = Path(bundle_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # Guarantee zero exported da3_metric teacher weights and strict fp32 on all protected tensors
    forbidden = [k for k in full_sd.keys() if "da3_metric" in k]
    if forbidden:
        raise RuntimeError(f"Refusing to export da3_metric teacher weights in deployment bundle: {forbidden[:5]}")
    for k in fp32_manifest.keys():
        if k in full_sd and full_sd[k].dtype != torch.float32:
            raise RuntimeError(
                f"Exported GatedDeltaNet parameter {k!r} drifted to {full_sd[k].dtype} before serialization!"
            )

    clean_sd = _detach_shared_storages(full_sd)
    weights_path = out_dir / "model_consolidated.safetensors"
    tmp_weights = out_dir / "model_consolidated.safetensors.tmp"
    save_safetensors_file(clean_sd, str(tmp_weights))
    os.replace(tmp_weights, weights_path)
    weights_sha256 = _sha256_file(weights_path)

    eff_opt_steps = int(
        optimizer_steps if optimizer_steps is not None else getattr(model, "optimizer_steps", 0)
    )
    eff_trained_subsystems: Dict[str, bool] = (
        {k: bool(v) for k, v in trained_subsystems.items()}
        if trained_subsystems is not None
        else dict(
            getattr(
                model,
                "trained_subsystems",
                {"lm": False, "geometry": False, "slots": False, "vla": False},
            )
        )
    )
    model_cfg: Dict[str, object] = dict(model.export_config_dict())
    model_cfg["optimizer_steps"] = eff_opt_steps
    model_cfg["trained_subsystems"] = eff_trained_subsystems
    model_cfg["format"] = "spatial_v2_consolidated_v2"
    model_cfg["requires_teacher_files"] = False
    model_cfg["external_tool_calls_at_inference"] = False
    (out_dir / "model_config.json").write_text(json.dumps(model_cfg, indent=2) + "\n")

    dtype_manifest_payload: Dict[str, object] = {
        "weights_file": weights_path.name,
        "weights_sha256": weights_sha256,
        "total_tensors": len(clean_sd),
        "gated_deltanet_fp32_count": fp32_count,
        "gated_deltanet_fp32_tensors": fp32_manifest,
        "all_fp32_protected_tensors": all_fp32_manifest,
        "requires_teacher_files": False,
        "metrics": metrics or {},
        "extra_metadata": extra_metadata or {},
    }
    (out_dir / "dtype_manifest.json").write_text(json.dumps(dtype_manifest_payload, indent=2) + "\n")

    # Save tokenizer artifacts if provided
    tok_out = out_dir / "tokenizer"
    tokenizer_saved = False
    if tokenizer is not None and hasattr(tokenizer, "save_pretrained"):
        tok_out.mkdir(parents=True, exist_ok=True)
        tokenizer.save_pretrained(str(tok_out))  # type: ignore[union-attr]
        tokenizer_saved = True
    elif tokenizer_dir is not None and Path(tokenizer_dir).is_dir():
        tok_out.mkdir(parents=True, exist_ok=True)
        for fname in (
            "tokenizer.json",
            "tokenizer_config.json",
            "vocab.json",
            "merges.txt",
            "special_tokens_map.json",
            "chat_template.jinja",
            "added_tokens.json",
        ):
            src_f = Path(tokenizer_dir) / fname
            if src_f.is_file():
                shutil.copy2(src_f, tok_out / fname)
                tokenizer_saved = True

    return {
        "bundle_dir": str(out_dir),
        "weights_path": str(weights_path),
        "weights_sha256": weights_sha256,
        "total_tensors": len(clean_sd),
        "gated_deltanet_fp32_count": fp32_count,
        "tokenizer_saved": tokenizer_saved,
    }


def cold_load_consolidated_bundle(
    bundle_dir: str | Path,
    device: str | torch.device = "cpu",
    dtype: Optional[torch.dtype] = None,
    offline: bool = True,
    verify_sha256: bool = True,
) -> Tuple[SpatialV2Stage2Model, Dict[str, object]]:
    """Cold-load a consolidated Spatial-V2 bundle 100% offline with ZERO teacher/Trinity files (P0.3, P0.8)."""
    bdir = Path(bundle_dir)
    cfg_path = bdir / "model_config.json"
    manifest_path = bdir / "dtype_manifest.json"
    if not cfg_path.is_file() or not manifest_path.is_file():
        raise FileNotFoundError(f"Incomplete consolidated bundle at {bdir}: missing model_config.json or dtype_manifest.json")

    model_cfg = json.loads(cfg_path.read_text())
    manifest = json.loads(manifest_path.read_text())
    weights_path = bdir / str(manifest["weights_file"])
    if not weights_path.is_file():
        raise FileNotFoundError(f"Missing consolidated weights at {weights_path}")

    if verify_sha256:
        actual_sha = _sha256_file(weights_path)
        expected_sha = str(manifest["weights_sha256"])
        if actual_sha != expected_sha:
            raise RuntimeError(
                f"Consolidated bundle SHA256 mismatch for {weights_path}: expected {expected_sha}, got {actual_sha}"
            )

    prev_hf_offline = os.environ.get("HF_HUB_OFFLINE")
    prev_tf_offline = os.environ.get("TRANSFORMERS_OFFLINE")
    try:
        if offline:
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["TRANSFORMERS_OFFLINE"] = "1"

        qwen_cfg = (
            Qwen3_5Config.from_dict(model_cfg["qwen_config"])
            if "qwen_config" in model_cfg and model_cfg["qwen_config"] is not None
            else None
        )

        mg_cfg = (
            MicroGrounderConfig(**model_cfg["micro_grounder_cfg"])
            if isinstance(model_cfg.get("micro_grounder_cfg"), dict)
            else None
        )
        vl_cfg = (
            VisionLoRAConfig(**model_cfg["vision_lora_cfg"])
            if isinstance(model_cfg.get("vision_lora_cfg"), dict)
            else None
        )
        ac_cfg = (
            ArmCV1Config(**model_cfg["arm_c_v1_cfg"])
            if isinstance(model_cfg.get("arm_c_v1_cfg"), dict)
            else None
        )
        fd_cfg = (
            FastDeltaNetConfig(**model_cfg["fast_deltanet_cfg"])
            if isinstance(model_cfg.get("fast_deltanet_cfg"), dict)
            else None
        )
        nv_cfg = (
            NavV1Config(**model_cfg["nav_v1_cfg"])
            if isinstance(model_cfg.get("nav_v1_cfg"), dict)
            else None
        )
        sv_cfg = (
            ServingConfig(**model_cfg["serving_cfg"])
            if isinstance(model_cfg.get("serving_cfg"), dict)
            else None
        )
        slots_impl = model_cfg.get(
            "slots_implementation",
            model_cfg.get("geo_slots_cfg", {}).get("implementation", "legacy")
            if isinstance(model_cfg.get("geo_slots_cfg"), dict)
            else "legacy",
        )
        vla_cfg_d = model_cfg.get("vla_head_cfg", {}) if isinstance(model_cfg.get("vla_head_cfg"), dict) else {}
        gs_cfg_d = model_cfg.get("geo_slots_cfg", {}) if isinstance(model_cfg.get("geo_slots_cfg"), dict) else {}

        model = SpatialV2Stage2Model(
            frontend=model_cfg["frontend"],
            init_ckpt=None,
            qwen_visual_ckpt=None,
            da3_ckpt=None,
            da3_arch_config=model_cfg.get("da3_arch_config"),
            qwen_config=qwen_cfg,
            stage1a_ckpt=None,
            arm_c_ckpt=None,
            teacher_dim=int(model_cfg.get("teacher_dim", 64 if model_cfg.get("tiny") else 3072)),
            tap_layers=tuple(int(x) for x in model_cfg.get("tap_layers", [16, 24])),
            slot_inject_layers=tuple(int(x) for x in model_cfg.get("slot_inject_layers", [16, 24])),
            freeze_scale_donor=bool(model_cfg.get("freeze_scale_donor", True)),
            scale_donor_enabled=bool(model_cfg.get("scale_donor_loaded", False)),
            freeze_qwen_vision=bool(model_cfg.get("freeze_qwen_vision", False)),
            arm_c_trunk_mode=model_cfg.get("arm_c_trunk_mode", "last4"),
            rope_max_coord=int(model_cfg.get("rope_max_coord", 27)),
            lora_rank=int(model_cfg.get("lora_rank", 16)),
            lora_alpha=float(model_cfg.get("lora_alpha", 32.0)),
            lora_start_block=int(model_cfg.get("lora_start_block", 24)),
            unfreeze_last_k=int(model_cfg.get("unfreeze_last_k", 4)),
            use_geo_slots=bool(model_cfg.get("use_geo_slots", True)),
            depth_fov_norm=bool(model_cfg.get("depth_fov_norm", True)),
            use_scale_anchor=bool(model_cfg.get("use_scale_anchor", True)),
            use_4d_flow=bool(model_cfg.get("use_4d_flow", True)),
            use_vla_aux=bool(model_cfg.get("use_vla_aux", False)),
            vla_head_mode=model_cfg.get("vla_head_mode", "none"),
            vla_chunk_size=model_cfg.get("vla_chunk_size"),
            vla_action_dim=model_cfg.get("vla_action_dim"),
            vla_proprio_dim=model_cfg.get("vla_proprio_dim"),
            detach_vla_backbone=bool(model_cfg.get("detach_vla_backbone", False)),
            allow_compact_fallback=bool(model_cfg.get("tiny", False)),
            skip_pretrained_load=True,  # ZERO external DA3 teacher/YAML files touched!
            gradient_checkpointing=False,
            tiny=bool(model_cfg.get("tiny", False)),
            param_dtype=dtype,
            micro_grounder_cfg=mg_cfg,
            vision_lora_cfg=vl_cfg,
            slots_implementation=slots_impl,
            arm_c_v1_cfg=ac_cfg,
            fast_deltanet_cfg=fd_cfg,
            nav_v1_cfg=nv_cfg,
            serving_cfg=sv_cfg,
            canonical_contact_conditioning=bool(vla_cfg_d.get("canonical_contact_conditioning", False)),
            canonical_pair_consistency_weight=float(vla_cfg_d.get("canonical_pair_consistency_weight", 0.35)),
            canonical_contact_aux_weight=float(vla_cfg_d.get("canonical_contact_aux_weight", 0.50)),
            enable_relational_slots=bool(
                model_cfg.get("enable_relational_slots", gs_cfg_d.get("enable_relational_slots", False))
            ),
            relational_topk_slots=int(
                model_cfg.get("relational_topk_slots", gs_cfg_d.get("relational_topk_slots", 4))
            ),
            relational_tau_max=float(
                model_cfg.get("relational_tau_max", gs_cfg_d.get("relational_tau_max", 64.0))
            ),
            slot_gate_init=float(model_cfg.get("slot_gate_init", gs_cfg_d.get("slot_gate_init", 0.0))),
            whole_vis_mask_prob=float(
                model_cfg.get("whole_vis_mask_prob", gs_cfg_d.get("whole_vis_mask_prob", 0.0))
            ),
            qmg_loss_weight=float(model_cfg.get("qmg_loss_weight", 0.5)),
            zhi_loss_weight=float(model_cfg.get("zhi_loss_weight", 0.0)),
        )

        # P0.3: Promote protected params to fp32 BEFORE load_state_dict so fp32 checkpoint values NEVER truncate!
        model.enforce_gated_deltanet_fp32()
        sd = load_safetensors_file(str(weights_path), device="cpu")
        forbidden = [k for k in sd.keys() if "da3_metric" in k]
        if forbidden:
            raise RuntimeError(f"Consolidated bundle contains forbidden da3_metric weights: {forbidden[:5]}")
        if dtype is not None:
            # Cast BEFORE the load: `load_state_dict` copies into each parameter's existing dtype, so the FP32
            # GatedDeltaNet / rotary / geometry tensors and `log_gamma_donor` take the bundle values bit-exactly
            # while every other tensor takes `dtype`. A cast after the load would round FP32 values through
            # `dtype`. Optional heads (AuxSlotReadout, CanonicalContactHead) attach first so they take `dtype` too.
            model.attach_heads_for_state_dict(sd)
            model = model.to(dtype=dtype)
        if model.scale_donor.log_gamma_donor is not None:
            model.scale_donor.log_gamma_donor.data = model.scale_donor.log_gamma_donor.data.float()
        model.enforce_gated_deltanet_fp32()
        model.load_state_dict(sd, strict=True)
        model.optimizer_steps = int(model_cfg.get("optimizer_steps", 0))
        if isinstance(model_cfg.get("trained_subsystems"), dict):
            model.trained_subsystems = {k: bool(v) for k, v in model_cfg["trained_subsystems"].items()}

        model = model.to(device=device)  # device only: the dtype cast ran before the load
        model.enforce_gated_deltanet_fp32()

        expected_fp32_count = int(manifest.get("gated_deltanet_fp32_count", 72))
        actual_count, _ = verify_gated_deltanet_fp32(model, expected_count=expected_fp32_count)
        loaded_manifest = collect_fp32_dtype_manifest(model)
        if loaded_manifest != manifest.get("gated_deltanet_fp32_tensors", loaded_manifest):
            raise RuntimeError("Reloaded GatedDeltaNet fp32 tensor manifest does not match exported manifest.")
    finally:
        if offline:
            if prev_hf_offline is None:
                os.environ.pop("HF_HUB_OFFLINE", None)
            else:
                os.environ["HF_HUB_OFFLINE"] = prev_hf_offline
            if prev_tf_offline is None:
                os.environ.pop("TRANSFORMERS_OFFLINE", None)
            else:
                os.environ["TRANSFORMERS_OFFLINE"] = prev_tf_offline

    return model, {"model_config": model_cfg, "dtype_manifest": manifest, "verified_fp32_count": actual_count}


_SAVE_BARRIER_GROUP: Optional[object] = None


def _post_save_barrier() -> None:
    """All ranks wait for rank 0's gather/serialize/upload on a long-timeout CPU (gloo) group, never the NCCL watchdog."""
    global _SAVE_BARRIER_GROUP
    if _SAVE_BARRIER_GROUP is None:
        from datetime import timedelta

        timeout_s = float(os.environ.get("STAGE2_SAVE_BARRIER_TIMEOUT_S", "7200"))
        _SAVE_BARRIER_GROUP = dist.new_group(backend="gloo", timeout=timedelta(seconds=timeout_s))
    dist.barrier(group=_SAVE_BARRIER_GROUP)


def save_stage2_checkpoint(
    path: Path,
    model: SpatialV2Stage2Model,
    optimizer: torch.optim.Optimizer,
    step: int,
    args: argparse.Namespace,
    metrics: Dict[str, object],
    gcs_sync_uri: Optional[str] = None,
    is_dist: bool = False,
    sharding: str = "none",
    rank: int = 0,
) -> None:
    """Save complete Spatial-V2 checkpoint (default full LM + Arm C + native heads + slots + fp32 manifest)."""
    if sharding != "fsdp2":
        model.enforce_gated_deltanet_fp32()
    fp32_manifest = collect_fp32_dtype_manifest(model)
    full_sd = _gather_full_state_dict(model, is_dist=is_dist, sharding=sharding)
    save_full = bool(getattr(args, "save_full_lm", True)) or model.tiny
    want_opt_save = bool(getattr(args, "save_optimizer", False)) or not (is_dist and sharding == "fsdp2")
    full_opt_sd: Optional[Dict[str, object]] = None
    if save_full and want_opt_save and is_dist and sharding == "fsdp2":
        from torch.distributed.checkpoint.state_dict import StateDictOptions, get_optimizer_state_dict

        full_opt_sd = get_optimizer_state_dict(
            model, optimizer, options=StateDictOptions(full_state_dict=True, cpu_offload=True)
        )

    if is_dist and rank != 0:
        del full_sd, full_opt_sd
        gc.collect()
        _post_save_barrier()
        return
    try:
        _write_stage2_payload(path, model, optimizer, step, args, metrics, gcs_sync_uri, is_dist, sharding,
                              fp32_manifest, full_sd, save_full, full_opt_sd)
    finally:
        del full_sd, full_opt_sd
        gc.collect()
        _malloc_trim()
        if is_dist:
            _post_save_barrier()


def _write_stage2_payload(
    path: Path,
    model: SpatialV2Stage2Model,
    optimizer: torch.optim.Optimizer,
    step: int,
    args: argparse.Namespace,
    metrics: Dict[str, object],
    gcs_sync_uri: Optional[str],
    is_dist: bool,
    sharding: str,
    fp32_manifest: Dict[str, str],
    full_sd: Dict[str, torch.Tensor],
    save_full: bool,
    full_opt_sd: Optional[Dict[str, object]],
) -> None:
    """Rank-0 payload serialization + optional GCS sync; drops `payload` and returns its heap before returning."""

    def _sub_sd(prefix: str) -> Dict[str, torch.Tensor]:
        p = prefix + "."
        return {k[len(p) :]: v for k, v in full_sd.items() if k.startswith(p)}

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".pt.tmp")
    payload: Dict[str, object] = {
        "step": step,
        "model_config": model.export_config_dict(),
        "frontend": model.frontend_type,
        "tap_layers": model.tap_layers,
        "slot_inject_layers": model.slot_inject_layers,
        "freeze_scale_donor": model.freeze_scale_donor,
        "use_geo_slots": model.use_geo_slots,
        "depth_fov_norm": model.depth_fov_norm,
        "use_scale_anchor": model.use_scale_anchor,
        "use_4d_flow": model.use_4d_flow,
        "use_vla_aux": model.use_vla_aux,
        "vla_head_mode": model.vla_head_mode,
        "tiny": model.tiny,
        "args": vars(args),
        "metrics": metrics,
        "gated_deltanet_fp32_manifest": fp32_manifest,
        "frontend_state_dict": _sub_sd("frontend"),
        "slot_cross_attns": _sub_sd("slot_cross_attns"),
        "tap_pose_heads": _sub_sd("tap_pose_heads"),
        "tap_depth_heads": _sub_sd("tap_depth_heads"),
        "tap_cam_projs": _sub_sd("tap_cam_projs"),
        "sf2_loss": _sub_sd("sf2_loss"),
        "front_sf2_probe": _sub_sd("front_sf2_probe"),
        "scale_donor": _sub_sd("scale_donor"),
    }
    if model.front_pose_head is not None:
        payload["front_pose_head"] = _sub_sd("front_pose_head")
    if model.front_depth_head is not None:
        payload["front_depth_head"] = _sub_sd("front_depth_head")
    if model.flow_expert is not None:
        payload["flow_expert"] = _sub_sd("flow_expert")
    if model.qwen_oft_head is not None:
        payload["qwen_oft_head"] = _sub_sd("qwen_oft_head")
    if model.nav_action_head is not None:
        payload["nav_action_head"] = _sub_sd("nav_action_head")
    if model.micro_grounder is not None:
        payload["micro_grounder"] = _sub_sd("micro_grounder")
    if save_full:
        payload["model_state_dict"] = full_sd
        payload["lm_state_dict"] = _sub_sd("lm")
        if full_opt_sd is not None:
            payload["optimizer_state_dict"] = full_opt_sd
            payload["optimizer_state_saved"] = True
        elif not (is_dist and sharding == "fsdp2"):
            payload["optimizer_state_dict"] = optimizer.state_dict()
            payload["optimizer_state_saved"] = True
        else:
            payload["optimizer_state_saved"] = False
    else:
        payload["optimizer_state_saved"] = False
    try:
        torch.save(payload, tmp)
        os.replace(tmp, path)
    finally:
        del payload
        gc.collect()
        _malloc_trim()
    if gcs_sync_uri:
        sync_checkpoint_to_gcs(path, gcs_sync_uri)


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Train Spatial-V2 Stage-2 Full 9B Model.")
    ap.add_argument(
        "--frontend",
        type=str,
        choices=("arm_c_native", "corresp_stem", "da3_nested"),
        default="arm_c_native",
    )
    ap.add_argument("--out-dir", type=str, required=True)
    ap.add_argument(
        "--init-ckpt",
        type=str,
        default="synthetic",
        help="Path to Qwen3.5-9B / step-544 checkpoint directory or safetensors, or 'synthetic' for 0-disk init",
    )
    ap.add_argument("--qwen-visual-ckpt", type=str, default=DEFAULT_QWEN_VISUAL_CKPT)
    ap.add_argument("--da3-ckpt", type=str, default=DEFAULT_DA3_CKPT)
    ap.add_argument("--stage1a-ckpt", type=str, default=None, help="Winning KT-6 Stage-1A front-end checkpoint")
    ap.add_argument("--arm-c-ckpt", type=str, default=None, help="Trained Stage-1A Arm C delta checkpoint (`train_arm_c.py`)")
    ap.add_argument("--arm-c-trunk-mode", type=str, choices=("last4", "lora16", "frozen"), default="last4")
    ap.add_argument("--rope-max-coord", type=int, default=27)
    ap.add_argument("--sharding", type=str, choices=("fsdp2", "ddp", "none"), default="none")
    ap.add_argument("--steps", type=int, default=1000)
    ap.add_argument("--batch-size", type=int, default=1)
    ap.add_argument("--grad-accum", type=int, default=1)
    ap.add_argument("--num-views", type=int, default=8)
    ap.add_argument("--grid-h", type=int, default=20)
    ap.add_argument("--grid-w", type=int, default=20)
    ap.add_argument("--seq-len", type=int, default=128)
    ap.add_argument("--teacher-dim", type=int, default=3072)
    ap.add_argument("--lm-lr", type=float, default=1e-5)
    ap.add_argument("--frontend-lr", type=float, default=5e-5)
    ap.add_argument("--head-lr", type=float, default=2e-4)
    ap.add_argument("--weight-decay", type=float, default=0.01)
    ap.add_argument("--warmup-steps", type=int, default=50)
    ap.add_argument("--max-grad-norm", type=float, default=1.0)
    ap.add_argument("--lora-rank", type=int, default=16)
    ap.add_argument("--lora-alpha", type=float, default=32.0)
    ap.add_argument("--unfreeze-last-k", type=int, default=4)
    ap.add_argument("--no-freeze-scale-donor", action="store_true")
    ap.add_argument("--freeze-qwen-vision", action="store_true")
    ap.add_argument("--no-geo-slots", action="store_true")
    ap.add_argument("--no-depth-fov-norm", action="store_true")
    ap.add_argument("--no-scale-anchor", action="store_true")
    ap.add_argument("--no-4d-flow", action="store_true")
    ap.add_argument("--use-vla-aux", action="store_true")
    ap.add_argument(
        "--vla-head-mode",
        type=str,
        choices=("none", "qwen_oft", "flow_expert", "nav_head"),
        default="none",
    )
    ap.add_argument("--vla-chunk-size", type=int, default=None)
    ap.add_argument("--vla-action-dim", type=int, default=None)
    ap.add_argument("--vla-proprio-dim", type=int, default=None)
    ap.add_argument("--detach-vla-backbone", action="store_true")
    ap.add_argument("--allow-compact-fallback", action="store_true")
    ap.add_argument("--no-grad-ckpt", action="store_true")
    ap.add_argument("--synthetic-data", action="store_true", help="Zero-disk synthetic data for VRAM smoke tests")
    ap.add_argument("--has-4d-teacher", action="store_true", help="Enable 4D dynamic teacher targets in synthetic mode")
    ap.add_argument("--tiny", action="store_true", help="Tiny 32-layer Qwen3.5 config for fast CPU unit tests")
    ap.add_argument("--tokenizer-path", type=str, default=None, help="Real HF tokenizer directory (defaults to --init-ckpt dir)")
    ap.add_argument("--use-gauge-twins", action="store_true", help="Enable paired GaugeTwin augmentations in Stage2SpatialDataset")
    ap.add_argument("--single-gpu-opt", type=str, choices=("auto", "adamw", "stateless"), default="auto")
    ap.add_argument("--save-every", type=int, default=250)
    ap.add_argument("--save-full-lm", dest="save_full_lm", action="store_true", default=True)
    ap.add_argument("--no-save-full-lm", dest="save_full_lm", action="store_false")
    ap.add_argument(
        "--save-optimizer",
        action="store_true",
        help="Gather and save full AdamW optimizer state on FSDP2 periodic checkpoints (off by default to keep checkpoints lean).",
    )
    ap.add_argument("--export-bundle-dir", type=str, default="")
    ap.add_argument("--skip-final-save", action="store_true")
    ap.add_argument("--gcs-sync-uri", type=str, default="")
    ap.add_argument("--manifest", type=str, default=DEFAULT_MANIFEST_PATH)
    ap.add_argument("--frames-root", type=str, default=DEFAULT_FRAMES_ROOT)
    ap.add_argument("--gt-root", type=str, default=None, help="Optional relocated GT .npz root for Orchard staging")
    ap.add_argument("--excl-dir", type=str, default=DEFAULT_EXCL_DIR)
    ap.add_argument("--e05-jsonl", type=str, default=DEFAULT_E05_JSONL)
    ap.add_argument("--random-subsample", action="store_true")
    ap.add_argument("--num-workers", type=int, default=2)
    ap.add_argument("--log-every", type=int, default=1)
    ap.add_argument("--seed", type=int, default=20261128)
    # Spatial-V2 v1.0 modular flags (ALL default to legacy off -> 0 overhead on legacy invocations!)
    ap.add_argument("--enable-micro-grounder", action="store_true")
    ap.add_argument("--enable-vision-lora", action="store_true")
    ap.add_argument("--vision-lora-rank", type=int, default=16)
    ap.add_argument("--slots-implementation", type=str, choices=("legacy", "structured_se3"), default="legacy")
    ap.add_argument(
        "--arm-c-attention-mode",
        type=str,
        choices=("legacy", "bidirectional", "timestamp_causal", "mixed"),
        default="legacy",
    )
    ap.add_argument(
        "--fast-deltanet-backend",
        type=str,
        choices=("reference", "solve_triangular", "triton_fwdsub"),
        default="reference",
    )
    ap.add_argument("--nav-factorized-stop", action="store_true")
    ap.add_argument("--nav-spatial-cond", action="store_true")
    ap.add_argument("--action-exit-layer", type=int, default=None)
    # Spatial-V2 v1.1 full-stack Stage-2 flags (ALL default off/legacy when --preset none!)
    ap.add_argument("--preset", type=str, choices=("none", "spatial_v2_v1"), default="none")
    ap.add_argument("--qmg-ckpt", type=str, default=None, help="Warm-start QwenMicroGrounder ckpt dir or best_ckpt.pt")
    ap.add_argument(
        "--qmg-grounder-only",
        dest="qmg_grounder_only",
        action="store_true",
        default=None,
        help="Load only micro_grounder weights from --qmg-ckpt and keep vision_lora B=0 (defaults True when --freeze-qwen-vision is set).",
    )
    ap.add_argument(
        "--no-qmg-grounder-only",
        dest="qmg_grounder_only",
        action="store_false",
        help="Also load vision_lora weights from --qmg-ckpt even when --freeze-qwen-vision is set.",
    )
    ap.add_argument("--stage1b-mask-dir", type=str, default=None, help="Stage-1B dense mask target dir (`stage1b_mask_targets/`)")
    ap.add_argument("--hab-multifov-dir", type=str, default=None, help="Habitat MP3D Multi-FOV training clips dir")
    ap.add_argument("--dyn4d-dir", type=str, default=None, help="Dynamic 4D Point4D/tracks teacher dir")
    ap.add_argument("--hab-mix-prob", type=float, default=0.0, help="Habitat Multi-FOV stream sampling fraction (auto 0.20 if dir set)")
    ap.add_argument("--dyn4d-mix-prob", type=float, default=0.0, help="Dyn4D stream sampling fraction (auto 0.15 if dir set)")
    ap.add_argument("--enable-se3-relational-slots", action="store_true")
    ap.add_argument("--relational-topk-slots", type=int, default=4)
    ap.add_argument("--relational-tau-max", type=float, default=64.0)
    ap.add_argument("--whole-vis-mask-prob", type=float, default=0.0)
    ap.add_argument("--slot-gate-init", type=float, default=0.0)
    ap.add_argument("--canonical-contact", action="store_true")
    ap.add_argument("--qmg-loss-weight", type=float, default=0.5)
    ap.add_argument(
        "--zhi-loss-weight",
        type=float,
        default=None,
        help="Direct high-res z_hi depth loss weight (0.0 for legacy/flags-off; 0.30 in --preset spatial_v2_v1).",
    )
    return ap.parse_args()


def apply_stage2_cli_preset(args: argparse.Namespace) -> argparse.Namespace:
    """Apply promoted Spatial-V2 v1.1 defaults when `--preset spatial_v2_v1` is selected (`none` is a no-op)."""
    if getattr(args, "preset", "none") == "spatial_v2_v1":
        args.frontend = "arm_c_native"
        args.enable_micro_grounder = True
        args.enable_vision_lora = True
        args.slots_implementation = "structured_se3"
        args.enable_se3_relational_slots = True
        if args.arm_c_attention_mode == "legacy":
            args.arm_c_attention_mode = "timestamp_causal"
        if args.fast_deltanet_backend == "reference":
            args.fast_deltanet_backend = "solve_triangular"
        if float(args.slot_gate_init) == 0.0:
            args.slot_gate_init = 0.25
        if float(args.whole_vis_mask_prob) == 0.0:
            args.whole_vis_mask_prob = 0.25
        if args.vla_head_mode == "qwen_oft":
            args.canonical_contact = True
        if getattr(args, "zhi_loss_weight", None) is None:
            args.zhi_loss_weight = 0.30
    else:
        if getattr(args, "zhi_loss_weight", None) is None:
            args.zhi_loss_weight = 0.0
    args.zhi_loss_weight = float(args.zhi_loss_weight)
    return args


def inspect_base_vision_state(
    model: SpatialV2Stage2Model,
    *,
    is_dist: bool = False,
    sharding: str = "none",
) -> Dict[str, object]:
    """Inspect base Qwen ViT+merger freeze count, vision_lora B max abs, and deterministic base SHA-256.

    Under FSDP2, calls `.full_tensor()` on DTensor parameters in sorted key order across all ranks so
    the collective stays synchronized and returns the exact full unsharded base-vision fingerprint.
    """
    visual = model.lm.model.visual
    h = hashlib.sha256()
    base_total = 0
    base_trainable = 0
    base_tensor_count = 0
    lora_trainable = 0
    lora_b_count = 0
    lora_b_max_abs = 0.0

    for name, param in sorted(visual.named_parameters(), key=lambda kv: kv[0]):
        t_raw = param.detach()
        if hasattr(t_raw, "full_tensor"):
            t_full = t_raw.full_tensor().cpu().contiguous()
        else:
            t_full = t_raw.cpu().contiguous()

        if "lora_b" in name:
            lora_b_count += 1
            if param.requires_grad:
                lora_trainable += int(t_full.numel())
            if t_full.numel() > 0:
                lora_b_max_abs = max(lora_b_max_abs, float(t_full.float().abs().max().item()))
            continue
        if "lora_a" in name:
            if param.requires_grad:
                lora_trainable += int(t_full.numel())
            continue

        base_tensor_count += 1
        base_total += int(t_full.numel())
        if param.requires_grad:
            base_trainable += int(t_full.numel())
        h.update(name.encode("utf-8"))
        h.update(str(tuple(t_full.shape)).encode("utf-8"))
        h.update(str(t_full.dtype).encode("utf-8"))
        h.update(t_full.view(torch.uint8).numpy().tobytes())

    return {
        "base_vision_tensor_count": base_tensor_count,
        "base_vision_total_params": base_total,
        "base_vision_trainable_params": base_trainable,
        "vision_lora_trainable_params": lora_trainable,
        "vision_lora_b_count": lora_b_count,
        "vision_lora_b_max_abs": lora_b_max_abs,
        "base_vision_sha256": h.hexdigest(),
    }


def save_reload_parity_reference(
    model: SpatialV2Stage2Model,
    out_dir: Path,
    *,
    device: torch.device,
    amp_dtype: torch.dtype,
    use_amp: bool,
    grid_h: int,
    grid_w: int,
    is_main: bool,
) -> Optional[Path]:
    """Run one deterministic eval forward pass (all ranks synchronized) and save pre-export reference outputs."""
    was_training = model.training
    model.eval()
    try:
        gen = torch.Generator(device="cpu").manual_seed(123456)
        vocab_sz = int(model.lm.config.text_config.vocab_size)
        rgb_q = torch.randn((1, 2, 3, grid_h * 16, grid_w * 16), generator=gen, dtype=torch.float32) * 0.25
        rgb_d = torch.randn((1, 2, 3, grid_h * 14, grid_w * 14), generator=gen, dtype=torch.float32) * 0.25
        input_ids = torch.randint(4, min(vocab_sz, 1024), (1, 16), generator=gen, dtype=torch.long)
        attn_mask = torch.ones((1, 16), dtype=torch.long)
        prompt_mask = torch.ones((1, 16), dtype=torch.bool)
        view_mask = torch.ones((1, 2), dtype=torch.bool)
        timestamps = torch.tensor([[0.0, 1.0]], dtype=torch.float32)

        with torch.no_grad(), torch.amp.autocast(device_type=device.type, dtype=amp_dtype, enabled=use_amp):
            out = model(
                rgb_qwen=rgb_q.to(device=device, dtype=amp_dtype if use_amp else torch.float32),
                rgb_da3=rgb_d.to(device=device, dtype=amp_dtype if use_amp else torch.float32),
                input_ids=input_ids.to(device=device),
                attention_mask=attn_mask.to(device=device),
                prompt_attention_mask=prompt_mask.to(device=device),
                timestamps=timestamps.to(device=device),
                view_mask=view_mask.to(device=device),
                return_logits=True,
            )
        assert not isinstance(out, tuple) and out.logits is not None
        ref_path = out_dir / "reload_parity_ref.pt"
        if is_main:
            payload = {
                "grid_h": int(grid_h),
                "grid_w": int(grid_w),
                "use_amp": bool(use_amp),
                "amp_dtype": str(amp_dtype),
                "rgb_qwen": rgb_q,
                "rgb_da3": rgb_d,
                "input_ids": input_ids,
                "attention_mask": attn_mask,
                "prompt_attention_mask": prompt_mask,
                "timestamps": timestamps,
                "view_mask": view_mask,
                # Save last 4 text token logits (compact & deterministic) + full geometry depth/rot
                "logits_tail": out.logits[:, -4:, :256].detach().float().cpu(),
                "z_final": out.geometry.z_final.detach().float().cpu() if out.geometry is not None else None,
                "rot_final": out.geometry.pose_out.rot.detach().float().cpu() if out.geometry is not None else None,
            }
            torch.save(payload, str(ref_path))
        return ref_path if is_main else None
    finally:
        if was_training:
            model.train()


def main() -> None:
    enable_crash_tracebacks()
    args = apply_stage2_cli_preset(parse_args())
    is_dist, rank, world_size, local_rank = init_distributed()
    is_main = rank == 0
    # Identical single-seed init across ALL ranks BEFORE model construction and FSDP2 sharding!
    # Per-rank RNG offset (`args.seed + rank`) is applied ONLY to data sampling AFTER sharding.
    seed_everything(args.seed)

    device = torch.device(f"cuda:{local_rank}" if torch.cuda.is_available() else "cpu")
    amp_dtype = torch.bfloat16 if device.type == "cuda" else torch.float32
    use_amp = device.type == "cuda"
    # FSDP2 keeps FP32 master parameters so AdamW updates at lr=1e-5 never underflow in BF16;
    # MixedPrecisionPolicy(param_dtype=bfloat16, reduce_dtype=float32) performs BF16 compute!
    model_param_dtype = torch.float32 if args.sharding == "fsdp2" else (amp_dtype if device.type == "cuda" else torch.float32)

    out_dir = Path(args.out_dir)
    if is_main:
        out_dir.mkdir(parents=True, exist_ok=True)

    if device.type == "cuda":
        torch.cuda.set_device(device)
        _ = torch.empty(1, device=device)
        torch.cuda.empty_cache()
        torch.cuda.reset_peak_memory_stats(device)

    # 1. Build Stage-2 Model — NEVER silently drop real DA3 weights when non-tiny!
    t_init0 = time.monotonic()
    use_synth_lm = args.tiny or str(args.init_ckpt).lower() in ("", "none", "synthetic")
    use_real_da3 = not args.tiny
    da3_ckpt_resolved: Optional[str] = str(resolve_da3_weights_path(args.da3_ckpt)) if use_real_da3 else None
    eff_qmg_grounder_only = bool(args.freeze_qwen_vision) if args.qmg_grounder_only is None else bool(args.qmg_grounder_only)
    # Ranks build + move the FP32 student one at a time (bounds host RAM to one CPU copy), then
    # gc + malloc_trim(0) return the freed heap before the next rank starts; FSDP2 shards afterwards.
    def _build_student() -> SpatialV2Stage2Model:
        seed_everything(args.seed)
        return SpatialV2Stage2Model(
            frontend=args.frontend,
            init_ckpt=None if use_synth_lm else args.init_ckpt,
            qwen_visual_ckpt=None if use_synth_lm else args.qwen_visual_ckpt,
            da3_ckpt=da3_ckpt_resolved,
            stage1a_ckpt=args.stage1a_ckpt,
            arm_c_ckpt=args.arm_c_ckpt,
            teacher_dim=64 if args.tiny else args.teacher_dim,
            tap_layers=(16, 24),
            freeze_scale_donor=(not args.no_freeze_scale_donor),
            freeze_qwen_vision=args.freeze_qwen_vision,
            lora_rank=args.lora_rank,
            lora_alpha=args.lora_alpha,
            unfreeze_last_k=args.unfreeze_last_k,
            arm_c_trunk_mode=args.arm_c_trunk_mode,
            rope_max_coord=args.rope_max_coord,
            use_geo_slots=(not args.no_geo_slots),
            depth_fov_norm=(not args.no_depth_fov_norm),
            use_scale_anchor=(not args.no_scale_anchor),
            use_4d_flow=(not args.no_4d_flow),
            use_vla_aux=args.use_vla_aux,
            vla_head_mode=args.vla_head_mode,
            vla_chunk_size=args.vla_chunk_size,
            vla_action_dim=args.vla_action_dim,
            vla_proprio_dim=args.vla_proprio_dim,
            detach_vla_backbone=args.detach_vla_backbone,
            allow_compact_fallback=args.allow_compact_fallback,
            gradient_checkpointing=(not args.no_grad_ckpt),
            tiny=args.tiny,
            param_dtype=model_param_dtype,
            micro_grounder_cfg=MicroGrounderConfig(
                enabled=bool(args.enable_micro_grounder),
                d_model=64 if args.tiny else 256,
                d_fpn=32 if args.tiny else 128,
                num_heads=4 if args.tiny else 8,
                num_vl_layers=1 if args.tiny else 2,
                mid_vision_block=2 if args.tiny else 17,
            )
            if args.enable_micro_grounder
            else None,
            vision_lora_cfg=VisionLoRAConfig(
                enabled=bool(args.enable_vision_lora),
                rank=int(args.vision_lora_rank),
                alpha=float(args.vision_lora_rank) * 2.0,
                start_block=2 if args.tiny else 25,
                end_block=4 if args.tiny else 27,
            )
            if args.enable_vision_lora
            else None,
            slots_implementation=args.slots_implementation,
            arm_c_v1_cfg=ArmCV1Config(attention_mode=args.arm_c_attention_mode)
            if args.arm_c_attention_mode != "legacy"
            else None,
            fast_deltanet_cfg=FastDeltaNetConfig(backend=args.fast_deltanet_backend)
            if args.fast_deltanet_backend != "reference"
            else None,
            nav_v1_cfg=NavV1Config(
                factorized_stop=bool(args.nav_factorized_stop),
                native_spatial_conditioning=bool(args.nav_spatial_cond),
            )
            if (args.nav_factorized_stop or args.nav_spatial_cond)
            else None,
            serving_cfg=ServingConfig(action_exit_layer=args.action_exit_layer)
            if args.action_exit_layer is not None
            else None,
            canonical_contact_conditioning=bool(args.canonical_contact),
            enable_relational_slots=bool(args.enable_se3_relational_slots),
            relational_topk_slots=int(args.relational_topk_slots),
            relational_tau_max=float(args.relational_tau_max),
            slot_gate_init=float(args.slot_gate_init),
            whole_vis_mask_prob=float(args.whole_vis_mask_prob),
            qmg_loss_weight=float(args.qmg_loss_weight),
            zhi_loss_weight=float(args.zhi_loss_weight),
            qmg_ckpt=args.qmg_ckpt,
            qmg_grounder_only=eff_qmg_grounder_only,
        ).to(device=device, dtype=model_param_dtype)

    model = staggered_rank_build(_build_student, is_dist=is_dist, rank=rank, world_size=world_size, label="student")
    model.verify_fp32_deltanet(expected_count=72)

    # Step-0 vision freeze, vision_lora B=0, and base ViT+merger SHA-256 verification (before FSDP2 sharding!)
    vision_step0_check = inspect_base_vision_state(model, is_dist=False, sharding="none")
    if args.freeze_qwen_vision:
        if int(vision_step0_check["base_vision_trainable_params"]) != 0:
            raise RuntimeError(
                f"Step-0 vision freeze check failed: expected base_vision_trainable_params == 0, "
                f"got {vision_step0_check['base_vision_trainable_params']}!"
            )
        if eff_qmg_grounder_only and float(vision_step0_check["vision_lora_b_max_abs"]) != 0.0:
            raise RuntimeError(
                f"Step-0 vision LoRA B=0 check failed under --freeze-qwen-vision + grounder-only QMG: "
                f"expected max |B| == 0.0, got {vision_step0_check['vision_lora_b_max_abs']}!"
            )
    if is_main:
        print(f"[Stage-2 Step-0 Vision Check] {json.dumps(vision_step0_check)}", flush=True)

    param_counts = model.parameter_counts()
    init_time_s = time.monotonic() - t_init0

    # 2. Apply FSDP2 (`fully_shard`) or DDP if running multi-GPU
    train_engine: nn.Module = model
    if is_dist and args.sharding == "fsdp2":
        apply_fsdp2_sharding(model)
        train_engine = model
    elif is_dist and args.sharding == "ddp":
        # Conditional branches (e.g., stream_gate without prev_state, anchor_conf_mlp without anchors,
        # bridge_cam_proj) may be unused in single-window clips (P1.9).
        train_engine = DDP(
            model,
            device_ids=[local_rank] if device.type == "cuda" else None,
            find_unused_parameters=True,
        )

    # Apply per-rank RNG offset ONLY after identical model construction & sharding!
    seed_everything(args.seed + rank)

    # Measure post-sharding weight allocation so activation delta (post_fwd - weights) stays on one basis (P2)
    weights_vram_gib = (
        float(torch.cuda.memory_allocated(device)) / (1024.0**3) if device.type == "cuda" else 0.0
    )

    # 3. Optimizer selection (auto-selects StatelessLowMemAdamW on single <=49GB GPU with >3B trainable params)
    param_groups = model.build_param_groups(
        lm_lr=args.lm_lr,
        frontend_lr=args.frontend_lr,
        head_lr=args.head_lr,
        weight_decay=args.weight_decay,
    )
    use_stateless_opt = args.single_gpu_opt == "stateless" or (
        args.single_gpu_opt == "auto"
        and world_size == 1
        and param_counts["total_trainable"] > 3_000_000_000
    )
    if use_stateless_opt:
        optimizer: torch.optim.Optimizer = StatelessLowMemAdamW(
            param_groups, lr=args.lm_lr, weight_decay=args.weight_decay
        )
        opt_name = "StatelessLowMemAdamW (1-GPU 49GB full-9B mode)"
    else:
        optimizer = torch.optim.AdamW(param_groups, betas=(0.9, 0.95), eps=1e-8)
        opt_name = "torch.optim.AdamW"

    # 4. Data pipeline (real leakage-verified K1+E05 dataset or zero-disk synthetic batch stream)
    train_loader: Optional[DataLoader] = None
    train_sampler: Optional[DistributedSampler] = None
    teacher: Optional[DA3GiantTeacher] = None
    split_summary: Dict[str, object] = {"mode": "synthetic_zero_disk"}

    resolved_tokenizer_path: Optional[str] = args.tokenizer_path
    if not resolved_tokenizer_path and args.init_ckpt and Path(args.init_ckpt).is_dir():
        resolved_tokenizer_path = args.init_ckpt

    train_ds: Optional[object] = None
    e05_join_stats: Dict[str, object] = {}
    stream_summary: Dict[str, object] = {"mode": "synthetic_zero_disk"}
    stage1b_mask_stats: Dict[str, object] = {"enabled": False}
    startup_join_receipt: Dict[str, object] = {
        "mode": "synthetic_zero_disk",
        "k1_captures": 0,
        "e05_matched_rows": 0,
        "e05_matched_scenes": 0,
        "e05_matched_captures": 0,
        "qmg_mask_k1_matched_captures": 0,
        "qmg_mask_k1_matched_cap_frames": 0,
        "qmg_mask_k1_matched_rows": 0,
        "hab_clips": 0,
        "dyn4d_clips": 0,
        "dyn4d_clips_with_tracks": 0,
    }
    if not args.synthetic_data:
        if model.use_vla_aux:
            raise ValueError(
                f"Real Stage2SpatialDataset (K1+E05) emits no VLA action/navigation targets, "
                f"so vla_head_mode={model.vla_head_mode!r} would leave l_vla_aux=0.0 (P1.7). "
                "Use --vla-head-mode none for K1+E05 training or run a VLA dataset/synthetic smoke."
            )
        e05_jsonl_eff: Optional[str] = (
            args.e05_jsonl
            if (args.e05_jsonl is not None and str(args.e05_jsonl).strip().lower() not in ("", "none"))
            else None
        )
        stage1b_mask_eff: Optional[str] = (
            args.stage1b_mask_dir
            if (args.stage1b_mask_dir is not None and str(args.stage1b_mask_dir).strip().lower() not in ("", "none"))
            else None
        )
        k1_ds = Stage2SpatialDataset(
            split="train",
            num_views=args.num_views,
            grid_h=args.grid_h,
            grid_w=args.grid_w,
            max_seq_len=args.seq_len,
            vocab_size=model.lm.config.text_config.vocab_size,
            manifest_path=args.manifest,
            frames_root=args.frames_root,
            excl_dir=args.excl_dir,
            gt_root=args.gt_root,
            e05_jsonl=e05_jsonl_eff,
            random_subsample=args.random_subsample,
            seed=args.seed,
            tokenizer_path=resolved_tokenizer_path,
            allow_surrogate_tokenizer=bool(args.tiny and resolved_tokenizer_path is None),
            use_gauge_twins=bool(args.use_gauge_twins),
            stage1b_mask_dir=stage1b_mask_eff,
        )
        e05_join_stats = dict(k1_ds.join_stats)
        stage1b_mask_stats = dict(k1_ds.stage1b_mask_stats)
        if e05_jsonl_eff is not None and int(e05_join_stats.get("matched", 0)) == 0:
            raise RuntimeError(
                f"E05 exact join matched 0 supervised QA rows from {e05_jsonl_eff!r} "
                f"(join_stats={e05_join_stats}); refusing silent geometry-only training! "
                "Pass --e05-jsonl '' explicitly for geometry-only mode."
            )

        hab_dir_eff = (
            args.hab_multifov_dir
            if (args.hab_multifov_dir is not None and str(args.hab_multifov_dir).strip().lower() not in ("", "none"))
            else None
        )
        dyn4d_dir_eff = (
            args.dyn4d_dir
            if (args.dyn4d_dir is not None and str(args.dyn4d_dir).strip().lower() not in ("", "none"))
            else None
        )
        hab_ds: Optional[HabMultiFovStage2Dataset] = None
        dyn4d_ds: Optional[Dyn4DStage2Dataset] = None
        if hab_dir_eff is not None:
            hab_ds = HabMultiFovStage2Dataset(
                root_dir=hab_dir_eff,
                num_views=args.num_views,
                grid_h=args.grid_h,
                grid_w=args.grid_w,
                max_seq_len=args.seq_len,
                vocab_size=model.lm.config.text_config.vocab_size,
                excl_dir=args.excl_dir,
                tokenizer=k1_ds.tokenizer,
                random_subsample=args.random_subsample,
                seed=args.seed,
                emit_qmg_schema=k1_ds.emit_qmg_schema,
                qmg_query_len=k1_ds.qmg_query_len,
            )
        if dyn4d_dir_eff is not None:
            dyn4d_ds = Dyn4DStage2Dataset(
                root_dir=dyn4d_dir_eff,
                num_views=args.num_views,
                grid_h=args.grid_h,
                grid_w=args.grid_w,
                max_seq_len=args.seq_len,
                vocab_size=model.lm.config.text_config.vocab_size,
                excl_dir=args.excl_dir,
                tokenizer=k1_ds.tokenizer,
                random_subsample=args.random_subsample,
                seed=args.seed,
                emit_qmg_schema=k1_ds.emit_qmg_schema,
                qmg_query_len=k1_ds.qmg_query_len,
            )

        if hab_ds is not None or dyn4d_ds is not None:
            hab_p = float(args.hab_mix_prob) if float(args.hab_mix_prob) > 0.0 else (0.20 if hab_ds is not None else 0.0)
            dyn_p = float(args.dyn4d_mix_prob) if float(args.dyn4d_mix_prob) > 0.0 else (0.15 if dyn4d_ds is not None else 0.0)
            train_ds = MultiStreamStage2Dataset(
                k1_ds=k1_ds,
                hab_ds=hab_ds,
                dyn4d_ds=dyn4d_ds,
                hab_mix_prob=hab_p,
                dyn4d_mix_prob=dyn_p,
                seed=args.seed,
            )
            stream_summary = train_ds.stream_summary()
        else:
            train_ds = k1_ds
            stream_summary = {"total_epoch_samples": len(k1_ds), "emit_qmg_schema": k1_ds.emit_qmg_schema, "k1_len": len(k1_ds)}

        if stage1b_mask_eff is not None and (not args.tiny) and int(stage1b_mask_stats.get("k1_matched_cap_frames", 0)) == 0:
            raise RuntimeError(
                f"Stage-1B mask dir {stage1b_mask_eff!r} matched 0 K1 capture-frames "
                f"(stage1b_mask_stats={stage1b_mask_stats}); refusing silent empty QMG supervision!"
            )

        startup_join_receipt = {
            "mode": "real_multistream",
            "k1_captures": len(k1_ds),
            "e05_matched_rows": int(e05_join_stats.get("matched", 0)),
            "e05_matched_scenes": int(e05_join_stats.get("matched_scenes", e05_join_stats.get("matched_captures", 0))),
            "e05_matched_captures": int(e05_join_stats.get("matched_captures", 0)),
            "qmg_mask_k1_matched_captures": int(stage1b_mask_stats.get("k1_matched_captures", 0)),
            "qmg_mask_k1_matched_cap_frames": int(stage1b_mask_stats.get("k1_matched_cap_frames", 0)),
            "qmg_mask_k1_matched_rows": int(stage1b_mask_stats.get("k1_matched_rows", 0)),
            "hab_clips": len(hab_ds) if hab_ds is not None else 0,
            "dyn4d_clips": len(dyn4d_ds) if dyn4d_ds is not None else 0,
            "dyn4d_clips_with_tracks": int(dyn4d_ds.summary.get("clips_with_tracks", 0)) if dyn4d_ds is not None else 0,
        }
        if is_main:
            print(f"[Stage-2 Join Receipt] {json.dumps(startup_join_receipt)}", flush=True)

        split_summary = getattr(k1_ds, "split_summary", {"train_captures": len(k1_ds)})
        train_sampler = (
            DistributedSampler(train_ds, num_replicas=world_size, rank=rank, shuffle=True, seed=args.seed)  # type: ignore[arg-type]
            if is_dist
            else None
        )
        # Dedicated seeded DataLoader generator (fixes Codex Stage-1A item #2)
        dl_gen = torch.Generator().manual_seed(args.seed)
        train_loader = build_stage2_train_loader(
            train_ds,
            batch_size=args.batch_size,
            sampler=train_sampler,
            num_workers=args.num_workers,
            pin_memory=(device.type == "cuda"),
            collate_fn=collate_stage2_batch,
            generator=dl_gen,
        )

        def _build_teacher() -> DA3GiantTeacher:
            return DA3GiantTeacher(
                ckpt_path=None if args.tiny else da3_ckpt_resolved,
                tiny=args.tiny,
                tiny_dim=64 if args.tiny else args.teacher_dim,
            ).to(device=device, dtype=amp_dtype).eval()

        teacher = staggered_rank_build(_build_teacher, is_dist=is_dist, rank=rank, world_size=world_size, label="da3_teacher")

    hm, wm = args.grid_h // 2, args.grid_w // 2
    tokens_per_sample = args.num_views * hm * wm + args.seq_len
    tokens_per_step = tokens_per_sample * args.batch_size * args.grad_accum * world_size

    if is_main:
        header = {
            "frontend": args.frontend,
            "world_size": world_size,
            "sharding": args.sharding,
            "device": str(device),
            "gpu_name": torch.cuda.get_device_name(device) if device.type == "cuda" else "cpu",
            "optimizer": opt_name,
            "liger_flce_available": HAS_LIGER_FLCE,
            "gradient_checkpointing": not args.no_grad_ckpt,
            "freeze_scale_donor": not args.no_freeze_scale_donor,
            "use_vla_aux": args.use_vla_aux,
            "tap_layers": list(model.tap_layers),
            "num_views": args.num_views,
            "grid_hw": [args.grid_h, args.grid_w],
            "seq_len": args.seq_len,
            "tokens_per_sample": tokens_per_sample,
            "tokens_per_step": tokens_per_step,
            "weights_vram_gib": round(weights_vram_gib, 3),
            "init_time_s": round(init_time_s, 3),
            "param_counts": param_counts,
            "split_summary": split_summary,
            "e05_join_stats": e05_join_stats,
            "preset": args.preset,
            "enable_relational_slots": bool(model.enable_relational_slots),
            "slot_gate_init": float(model.slot_gate_init),
            "whole_vis_mask_prob": float(model.whole_vis_mask_prob),
            "qmg_loss_weight": float(model.qmg_loss_weight),
            "zhi_loss_weight": float(model.zhi_loss_weight),
            "freeze_qwen_vision": bool(args.freeze_qwen_vision),
            "qmg_grounder_only": bool(eff_qmg_grounder_only),
            "qmg_load_manifest": getattr(model, "qmg_load_manifest", None),
            "arm_c_load_manifest": (
                model.frontend.load_manifest.to_dict()
                if getattr(model.frontend, "load_manifest", None) is not None
                else None
            ),
            "vision_step0_check": vision_step0_check,
            "stage1b_mask_stats": stage1b_mask_stats,
            "startup_join_receipt": startup_join_receipt,
            "stream_summary": stream_summary,
        }
        print(f"[Stage-2 Startup] {json.dumps(header)}", flush=True)
        (out_dir / "config_summary.json").write_text(json.dumps(header, indent=2) + "\n")

    log_f = (out_dir / "train_log.jsonl").open("a") if is_main else None
    # gc + malloc_trim(0) right before the first workers start, so they never see a bloated parent heap.
    batch_stream: Optional[EpochRolloverIterator] = None
    if train_loader is not None:
        batch_stream = EpochRolloverIterator(train_loader, sampler=train_sampler)
        batch_stream.start()
    if is_main:
        print(f"[Stage-2 Host-RAM] rank={rank} pre_train {json.dumps(host_mem_stats())}", flush=True)
    step_times: List[float] = []
    loss_curve: List[Dict[str, object]] = []
    max_activation_vram_gib = 0.0

    train_engine.train()
    for step in range(1, args.steps + 1):
        t_step0 = time.monotonic()
        lr_mult = cosine_lr_multiplier(step - 1, args.steps, args.warmup_steps)
        for pg in optimizer.param_groups:
            pg["lr"] = float(pg["base_lr"]) * lr_mult

        optimizer.zero_grad(set_to_none=True)
        accum_metrics: Dict[str, float] = {}
        post_fwd_vram_gib = 0.0

        for micro in range(args.grad_accum):
            if args.synthetic_data:
                gpu_batch, teacher_feats = build_synthetic_stage2_batch(
                    batch_size=args.batch_size,
                    num_views=args.num_views,
                    grid_h=args.grid_h,
                    grid_w=args.grid_w,
                    seq_len=args.seq_len,
                    vocab_size=model.lm.config.text_config.vocab_size,
                    teacher_dim=64 if args.tiny else args.teacher_dim,
                    has_4d_teacher=args.has_4d_teacher,
                    include_vla=model.use_vla_aux,
                    vla_chunk_size=model.vla_head_cfg.chunk_size,
                    vla_action_dim=model.vla_head_cfg.action_dim,
                    vla_proprio_dim=model.vla_head_cfg.proprio_dim,
                    vla_head_mode=model.vla_head_mode,
                    nav_num_actions=model.vla_head_cfg.nav_num_actions,
                    device=device,
                    dtype=amp_dtype,
                    seed=args.seed + step * 100 + micro + rank * 10000,
                )
            else:
                assert batch_stream is not None and teacher is not None
                # Epoch rollover joins the old workers + gc + malloc_trim BEFORE iter(train_loader).
                raw_batch = batch_stream.next()
                gpu_batch = {
                    k: v.to(device, non_blocking=True) for k, v in raw_batch.items() if torch.is_tensor(v)
                }
                with torch.no_grad(), torch.amp.autocast(device_type=device.type, dtype=amp_dtype, enabled=use_amp):
                    teacher_feats = teacher(gpu_batch["rgb_da3"])

            sync_ctx = (
                train_engine.no_sync()  # type: ignore[operator]
                if (is_dist and args.sharding == "ddp" and micro < args.grad_accum - 1)
                else torch.enable_grad()
            )
            with sync_ctx:
                with torch.amp.autocast(device_type=device.type, dtype=amp_dtype, enabled=use_amp):
                    _, loss, loss_dict = train_engine(
                        rgb_qwen=gpu_batch["rgb_qwen"],
                        rgb_da3=gpu_batch["rgb_da3"],
                        input_ids=gpu_batch["input_ids"],
                        attention_mask=gpu_batch["attention_mask"],
                        prompt_attention_mask=gpu_batch.get("prompt_attention_mask"),
                        labels=gpu_batch["labels"],
                        timestamps=gpu_batch["timestamps"],
                        view_mask=gpu_batch["view_mask"],
                        frame_ids=gpu_batch.get("frame_ids"),
                        batch=gpu_batch,
                        teacher_feats=teacher_feats,
                        return_logits=False,
                    )
                    scaled_loss = loss / float(args.grad_accum)

                if device.type == "cuda":
                    post_fwd_vram_gib = max(
                        post_fwd_vram_gib, float(torch.cuda.memory_allocated(device)) / (1024.0**3)
                    )

                scaled_loss.backward()

            for mk, mv in loss_dict.items():
                val = float(mv.item()) if torch.is_tensor(mv) else float(mv)
                accum_metrics[mk] = accum_metrics.get(mk, 0.0) + val / float(args.grad_accum)

        grad_norm = float(torch.nn.utils.clip_grad_norm_(model.parameters(), args.max_grad_norm).item())
        if not math.isfinite(grad_norm):
            raise RuntimeError(f"Non-finite gradient norm detected at step {step}: grad_norm={grad_norm}")
        pre_step_checksums = model.snapshot_subsystem_checksums()
        optimizer.step()
        model.optimizer_steps = step
        model.record_trained_subsystems_delta(pre_step_checksums, is_dist=is_dist, device=device)

        # All-reduce scalar step metrics across ranks so rank 0 logs true cluster-wide means!
        if is_dist and accum_metrics:
            metric_keys = sorted(accum_metrics.keys())
            m_tensor = torch.tensor(
                [float(accum_metrics[k]) for k in metric_keys],
                dtype=torch.float64,
                device=device,
            )
            dist.all_reduce(m_tensor, op=dist.ReduceOp.AVG)
            for k, val_r in zip(metric_keys, m_tensor.tolist()):
                accum_metrics[k] = float(val_r)

        if device.type == "cuda":
            torch.cuda.synchronize(device)
        dt = time.monotonic() - t_step0
        step_times.append(dt)

        peak_vram_gib = (
            float(torch.cuda.max_memory_allocated(device)) / (1024.0**3) if device.type == "cuda" else 0.0
        )
        peak_reserved_gib = (
            float(torch.cuda.max_memory_reserved(device)) / (1024.0**3) if device.type == "cuda" else 0.0
        )
        act_vram_gib = max(0.0, post_fwd_vram_gib - weights_vram_gib)
        max_activation_vram_gib = max(max_activation_vram_gib, act_vram_gib)

        steps_per_sec = 1.0 / max(dt, 1e-6)
        toks_per_sec = float(tokens_per_step) / max(dt, 1e-6)

        rec: Dict[str, object] = {
            "step": step,
            "frontend": args.frontend,
            "loss": round(accum_metrics.get("total_loss", 0.0), 5),
            "l_lm": round(accum_metrics.get("l_lm", 0.0), 5),
            "l_geo": round(accum_metrics.get("l_geo", 0.0), 5),
            "l_sf2": round(accum_metrics.get("l_sf2", 0.0), 5),
            "l_qmg": round(accum_metrics.get("l_qmg", 0.0), 5),
            "l_zhi": round(accum_metrics.get("l_zhi", 0.0), 5),
            "l_vla_aux": round(accum_metrics.get("l_vla_aux", 0.0), 5),
            "geo_16_depth": round(accum_metrics.get("geo_16_depth", 0.0), 5),
            "geo_24_depth": round(accum_metrics.get("geo_24_depth", 0.0), 5),
            "geo_16_pose": round(accum_metrics.get("geo_16_pose", 0.0), 5),
            "geo_24_pose": round(accum_metrics.get("geo_24_pose", 0.0), 5),
            "sf2_feat_l16": round(accum_metrics.get("sf2_feat_l16", 0.0), 5),
            "sf2_feat_l24": round(accum_metrics.get("sf2_feat_l24", 0.0), 5),
            "fusion_gate": round(accum_metrics.get("fusion_gate", 0.0), 6),
            "grad_norm": round(grad_norm, 4),
            "step_time_s": round(dt, 4),
            "steps_per_sec": round(steps_per_sec, 4),
            "tokens_per_sec": round(toks_per_sec, 2),
            "weights_vram_gib": round(weights_vram_gib, 3),
            "post_fwd_vram_gib": round(post_fwd_vram_gib, 3),
            "activation_vram_gib": round(act_vram_gib, 3),
            "peak_vram_gib": round(peak_vram_gib, 3),
            "peak_reserved_gib": round(peak_reserved_gib, 3),
        }
        mem_sampled = step == 1 or step % 10 == 0
        if mem_sampled:
            rec.update(host_mem_stats())
            rec["data_epoch"] = int(batch_stream.epoch) if batch_stream is not None else 0
        loss_curve.append(rec)

        if is_main and (step % args.log_every == 0 or step == 1 or step == args.steps or mem_sampled):
            mem_str = (
                f" host_rss={rec['host_rss_gib']:.2f} child_rss={rec['child_rss_gib']:.2f} "
                f"cgroup={rec['cgroup_mem_gib']:.2f} GiB epoch={rec['data_epoch']}"
                if mem_sampled
                else ""
            )
            print(
                f"[step {step:04d}/{args.steps}] front={args.frontend} "
                f"loss={rec['loss']:.4f} (lm={rec['l_lm']:.3f} geo={rec['l_geo']:.3f} sf2={rec['l_sf2']:.3f} "
                f"qmg={rec['l_qmg']:.3f} zhi={rec['l_zhi']:.3f}) "
                f"gate={rec['fusion_gate']:+.5f} gnorm={rec['grad_norm']:.2f} "
                f"{rec['steps_per_sec']:.3f} step/s ({rec['tokens_per_sec']:.1f} tok/s) "
                f"act={rec['activation_vram_gib']:.2f} GiB peak={rec['peak_vram_gib']:.2f} GiB" + mem_str,
                flush=True,
            )
            assert log_f is not None
            log_f.write(json.dumps(rec) + "\n")
            log_f.flush()

        if args.save_every > 0 and step % args.save_every == 0:
            save_stage2_checkpoint(
                out_dir / f"step_{step:06d}.pt",
                model,
                optimizer,
                step,
                args,
                rec,
                gcs_sync_uri=args.gcs_sync_uri,
                is_dist=is_dist,
                sharding=args.sharding,
                rank=rank,
            )

    ckpt_path = out_dir / "latest.pt"
    if not args.skip_final_save:
        save_stage2_checkpoint(
            ckpt_path,
            model,
            optimizer,
            args.steps,
            args,
            loss_curve[-1] if loss_curve else {},
            gcs_sync_uri=args.gcs_sync_uri,
            is_dist=is_dist,
            sharding=args.sharding,
            rank=rank,
        )

    # Retire DataLoader workers and return their heap before the consolidated export gathers weights.
    if batch_stream is not None:
        batch_stream.close()
        _malloc_trim()

    # End-of-training frozen base Qwen ViT+merger SHA-256 bit-identical re-verification (all ranks synchronized)
    vision_end_check = inspect_base_vision_state(model, is_dist=is_dist, sharding=args.sharding)
    base_vision_sha256_match = (
        vision_end_check["base_vision_sha256"] == vision_step0_check["base_vision_sha256"]
    )
    if args.freeze_qwen_vision and not base_vision_sha256_match:
        raise RuntimeError(
            "FATAL: Frozen base Qwen ViT+merger SHA-256 drifted during training! "
            f"step0={vision_step0_check['base_vision_sha256']} != end={vision_end_check['base_vision_sha256']}"
        )
    if is_main:
        print(
            f"[Stage-2 End Vision Check] match={base_vision_sha256_match} "
            f"sha256={vision_end_check['base_vision_sha256']} "
            f"lora_b_max_abs={vision_end_check['vision_lora_b_max_abs']:.6e}",
            flush=True,
        )

    export_info: Optional[Dict[str, object]] = None
    reload_parity_ref_path: Optional[Path] = None
    if args.export_bundle_dir:
        reload_parity_ref_path = save_reload_parity_reference(
            model=model,
            out_dir=out_dir,
            device=device,
            amp_dtype=amp_dtype,
            use_amp=use_amp,
            grid_h=args.grid_h,
            grid_w=args.grid_w,
            is_main=is_main,
        )
        tok_dir = resolved_tokenizer_path
        export_info = export_consolidated_bundle(
            bundle_dir=args.export_bundle_dir,
            model=model,
            tokenizer=train_ds.tokenizer if train_ds is not None else None,
            tokenizer_dir=tok_dir,
            metrics=loss_curve[-1] if loss_curve else {},
            is_dist=is_dist,
            sharding=args.sharding,
            rank=rank,
            optimizer_steps=int(model.optimizer_steps),
        )

    if is_main:
        if log_f is not None:
            log_f.close()
        steady = step_times[1:] if len(step_times) > 2 else step_times
        mean_step_s = float(np.mean(steady)) if steady else 0.0
        mean_steps_per_sec = 1.0 / max(mean_step_s, 1e-6)
        mean_tokens_per_sec = float(tokens_per_step) / max(mean_step_s, 1e-6)

        fp32_protected_params = sum(p.numel() for p in model.parameters() if p.dtype == torch.float32)
        h100_projection = project_4xh100_fsdp2_vram(
            total_params=param_counts["total_params"],
            trainable_params=param_counts["total_trainable"],
            measured_activation_gib=max_activation_vram_gib,
            world_size=4,
            fp32_protected_params=fp32_protected_params,
        )

        summary = {
            "frontend": args.frontend,
            "steps": args.steps,
            "world_size": world_size,
            "sharding": args.sharding,
            "device": str(device),
            "gpu_name": torch.cuda.get_device_name(device) if device.type == "cuda" else "cpu",
            "optimizer": opt_name,
            "weights_vram_gib": round(weights_vram_gib, 3),
            "max_activation_vram_gib": round(max_activation_vram_gib, 3),
            "peak_vram_gib": round(
                float(torch.cuda.max_memory_allocated(device)) / (1024.0**3) if device.type == "cuda" else 0.0,
                3,
            ),
            "peak_reserved_gib": round(
                float(torch.cuda.max_memory_reserved(device)) / (1024.0**3) if device.type == "cuda" else 0.0,
                3,
            ),
            "mean_step_time_s": round(mean_step_s, 4),
            "mean_steps_per_sec": round(mean_steps_per_sec, 4),
            "mean_tokens_per_sec": round(mean_tokens_per_sec, 2),
            "loss_step1": loss_curve[0]["loss"] if loss_curve else None,
            "loss_final": loss_curve[-1]["loss"] if loss_curve else None,
            "loss_curve": loss_curve,
            "param_counts": param_counts,
            "orchard_4xh100_fsdp2_projection": h100_projection,
            "checkpoint": str(ckpt_path) if not args.skip_final_save else None,
            "consolidated_bundle": export_info,
            "reload_parity_ref": str(reload_parity_ref_path) if reload_parity_ref_path is not None else None,
            "vision_step0_check": vision_step0_check,
            "vision_end_check": vision_end_check,
            "base_vision_sha256_match": base_vision_sha256_match,
            "qmg_load_manifest": getattr(model, "qmg_load_manifest", None),
            "arm_c_load_manifest": (
                model.frontend.load_manifest.to_dict()
                if getattr(model.frontend, "load_manifest", None) is not None
                else None
            ),
            "startup_join_receipt": startup_join_receipt,
        }
        (out_dir / "run_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
        print(
            f"[Stage-2 DONE] frontend={args.frontend} peak_vram={summary['peak_vram_gib']:.2f} GiB "
            f"(weights={summary['weights_vram_gib']:.2f} GiB, act={summary['max_activation_vram_gib']:.2f} GiB) "
            f"steady={summary['mean_steps_per_sec']:.3f} step/s ({summary['mean_tokens_per_sec']:.1f} tok/s) "
            f"4xH100_FSDP2_proj={h100_projection['projected_per_h100_peak_gib']:.2f} GiB/GPU",
            flush=True,
        )

    if is_dist:
        dist.barrier()
        dist.destroy_process_group()


if __name__ == "__main__":
    main()
