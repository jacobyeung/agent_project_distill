"""End-to-End R2R-CE Navigation VLA Trainer (FSDP2 FP32-Master / BF16-Compute & Legacy DeepSpeed ZeRO-3).

Trains `Qwen35NavPolicy` (`N0` base Qwen3.5-9B, `N1` step-544) or `SpatialV2NavPolicy` (`V2`)
directly on strictly causal teacher-forced `R2R-CE` `train_10pct_s0` RGB trajectories
using native action CE + optional auxiliary polar subgoal Huber loss.

Zero external geometry/depth/click-solver processes. Enforces strict `fp32` on all 72
Qwen3.5 `GatedDeltaNet` (`linear_attn.{A_log, dt_bias, norm.weight}`) tensors and exports one
self-contained offline policy bundle verified by cold reload.
"""
from __future__ import annotations

import argparse
import copy
import datetime
import faulthandler
import hashlib
import io
import json
import math
import os
import random
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch
import torch.distributed as dist
from safetensors.torch import save_file as safetensors_save_file
from torch.utils.data import DataLoader, DistributedSampler, Sampler, WeightedRandomSampler
from transformers.models.qwen3_5.modeling_qwen3_5 import Qwen3_5ForConditionalGeneration

from nav_dataset import (
    ACTION_NAMES,
    DEFAULT_SPLIT_MANIFEST,
    NUM_ACTIONS,
    R2RCETrajectoryDataset,
    SyntheticCausalNavDataset,
    nav_collate_fn,
)
from nav_policy import (
    DEFAULT_TAP_LAYERS,
    EXPECTED_DELTANET_FP32_COUNT,
    NavPolicyConfig,
    Qwen35NavPolicy,
    _SurrogateHashTokenizer,
    _is_deltanet_fp32_param_name,
    load_nav_policy_bundle,
    save_nav_policy_bundle,
)


def seed_everything(seed: int) -> None:
    random.seed(seed)
    np.random.seed(seed)
    torch.manual_seed(seed)
    if torch.cuda.is_available():
        torch.cuda.manual_seed_all(seed)


def get_blocked_eval_scenes(manifest_path: Path) -> List[str]:
    if not manifest_path.is_file():
        return []
    m = json.loads(manifest_path.read_text(encoding="utf-8"))
    blocked = set()
    for key in ("val_unseen_full", "val_unseen_600_s0", "rand100", "test"):
        if key in m.get("splits", {}):
            blocked.update(m["splits"][key].get("scene_ids", []))
    return sorted(blocked)


def parse_excluded_scenes(exclude_scenes: str) -> List[str]:
    """Parse comma-separated excluded scene IDs (treating empty string or 'NONE' as empty)."""
    raw = [s.strip() for s in (exclude_scenes or "").split(",") if s.strip()]
    return [s for s in raw if s.casefold() != "none"]


def filter_excluded_scenes(shard_dir: str | Path, exclude_scenes: str) -> Tuple[Optional[List[str]], List[str]]:
    """Compute `(allowed_scenes, excluded_scene_ids)` for `R2RCETrajectoryDataset` from shard `index.json`."""
    excluded_raw = parse_excluded_scenes(exclude_scenes)
    if not excluded_raw:
        return None, []
    extra_excluded = {s.casefold() for s in excluded_raw}
    idx_raw = json.loads((Path(shard_dir) / "index.json").read_text(encoding="utf-8"))
    all_shard_scenes = sorted({str(ep["scene"]) for ep in idx_raw["episodes"]})
    allowed_scenes = [s for s in all_shard_scenes if s.casefold() not in extra_excluded]
    return allowed_scenes, sorted(excluded_raw)


def apply_qwen35_fsdp2(
    policy: Qwen35NavPolicy,
    mesh: Optional[object] = None,
    reshard_after_forward: bool = True,
) -> Dict[str, int]:
    """Shard `Qwen35NavPolicy` using Spatial-V2's exact FP32-master / BF16-compute FSDP2 policy.

    Protects all 72/72 `linear_attn.{A_log, dt_bias, norm.weight}` params, `linear_attn.conv1d`
    (unsharded inside `linear_attn`'s FP32 FSDP group with BF16 activation compat hooks), and
    rotary `inv_freq` buffers in strict FP32, while sharding all other modules under
    `MixedPrecisionPolicy(param_dtype=torch.bfloat16, reduce_dtype=torch.float32, cast_forward_inputs=False)`.
    """
    from spatial_v2.stage2_model import apply_fsdp2_mixed_precision

    policy.enforce_gated_deltanet_fp32()
    for name, buf in policy.named_buffers():
        if name.endswith(
            (
                "rotary_emb.inv_freq",
                "rotary_pos_emb.inv_freq",
                "rotary_emb.original_inv_freq",
                "rotary_pos_emb.original_inv_freq",
            )
        ) and buf.dtype != torch.float32:
            buf.data = buf.data.float()
    return apply_fsdp2_mixed_precision(
        policy,
        mesh=mesh,
        reshard_after_forward=reshard_after_forward,
    )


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


def _sha256_file(path: Path, chunk_bytes: int = 1 << 22) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(chunk_bytes), b""):
            h.update(chunk)
    return h.hexdigest()


def _atomic_write_text(path: Path, text: str, tmp_dir: Optional[Path] = None) -> None:
    """Write a temp file, then `os.replace` onto `path` (readers never see a partial file; nothing is deleted).

    The temp file is `<path>.tmp` by default. With `tmp_dir` (same filesystem, e.g. the bundle's parent) it is
    `<tmp_dir>/.<parent name>.<name>.tmp`, so no temp file ever exists inside a bundle directory being hashed.
    """
    path = Path(path)
    if tmp_dir is None:
        tmp = path.with_name(path.name + ".tmp")
    else:
        tmp = Path(tmp_dir) / f".{path.parent.name}.{path.name}.tmp"
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


# Process-group (NCCL watchdog) timeout. Rank 0 exports + hashes the best bundle and spends up to 300 s on the GCS
# snapshot + 60 s on metrics_live while ranks 1..N wait in the next barrier; the 10-min default can trip on 4 H100s.
DIST_PG_TIMEOUT = datetime.timedelta(minutes=30)


def init_default_process_group(backend: str) -> None:
    """`dist.init_process_group` with the 30-minute `DIST_PG_TIMEOUT`."""
    dist.init_process_group(backend=backend, timeout=DIST_PG_TIMEOUT)


BEST_BUNDLE_READY_NAME = "BEST_BUNDLE_READY.json"
BEST_BUNDLE_WEIGHTS_NAMES = ("policy_weights.safetensors", "model_consolidated.safetensors")


def best_bundle_weights_file(bundle_dir: Path) -> Path:
    for name in BEST_BUNDLE_WEIGHTS_NAMES:
        if (Path(bundle_dir) / name).is_file():
            return Path(bundle_dir) / name
    raise FileNotFoundError(f"No weights file {BEST_BUNDLE_WEIGHTS_NAMES} in {bundle_dir}")


def mark_best_bundle_writing(bundle_dir: Path, step: int) -> None:
    """Before a re-export: atomically flip the READY marker to WRITING, so an interrupted export is never READY."""
    bdir = Path(bundle_dir)
    bdir.mkdir(parents=True, exist_ok=True)
    _atomic_write_text(bdir / BEST_BUNDLE_READY_NAME, json.dumps({"status": "WRITING", "step": int(step)}) + "\n",
                       tmp_dir=bdir.parent)


BEST_BUNDLE_HASH_SCOPE = "recursive"


def best_bundle_file_list(bundle_dir: Path) -> List[str]:
    """Every bundle file (recursive, POSIX paths relative to the bundle: `tokenizer/...`, `lm_config/...`) except the
    READY marker itself. Nothing else is skipped (`*.tmp` included): every file present must be in the marker."""
    bdir = Path(bundle_dir)
    return sorted(
        p.relative_to(bdir).as_posix()
        for p in bdir.rglob("*")
        if p.is_file() and p.relative_to(bdir).as_posix() != BEST_BUNDLE_READY_NAME
    )


def write_best_bundle_ready(bundle_dir: Path, step: int, val_composite_score: float) -> Dict[str, object]:
    """Write `BEST_BUNDLE_READY.json` LAST: exact sha256 of the weights and of EVERY other bundle file, recursively
    (`tokenizer/`, `lm_config/` included).

    Launchers and the evaluator accept `best_bundle/` only when the files on disk are exactly the listed set and every
    hash matches, so new weights paired with an older config / tokenizer / `best_val.json` (a crash mid-export) are
    detected and never published or evaluated.
    """
    bdir = Path(bundle_dir)
    weights = best_bundle_weights_file(bdir)
    files = {name: _sha256_file(bdir / name) for name in best_bundle_file_list(bdir)}
    marker: Dict[str, object] = {
        "status": "READY",
        "hash_scope": BEST_BUNDLE_HASH_SCOPE,
        "step": int(step),
        "weights_file": weights.name,
        "weights_sha256": files[weights.name],
        "weights_bytes": weights.stat().st_size,
        "val_composite_score": float(val_composite_score),
        "n_files": len(files),
        "files_sha256": files,
    }
    # Temp file in the bundle's PARENT, so the finalized bundle never holds a READY temp file next to it.
    _atomic_write_text(bdir / BEST_BUNDLE_READY_NAME, json.dumps(marker, indent=2) + "\n", tmp_dir=bdir.parent)
    return marker


def verify_best_bundle_ready(bundle_dir: Path) -> Dict[str, object]:
    """Python twin of the launchers' check: READY status, the files on disk are exactly the recursively listed set,
    and every listed sha256 matches (raises otherwise)."""
    bdir = Path(bundle_dir)
    marker = json.loads((bdir / BEST_BUNDLE_READY_NAME).read_text(encoding="utf-8"))
    if marker.get("status") != "READY":
        raise RuntimeError(f"best_bundle not READY: status={marker.get('status')!r}")
    if marker.get("hash_scope") != BEST_BUNDLE_HASH_SCOPE:
        raise RuntimeError(f"best_bundle READY marker hash_scope={marker.get('hash_scope')!r} (need recursive hashes)")
    files = dict(marker.get("files_sha256") or {})
    if files.get(str(marker["weights_file"])) != str(marker["weights_sha256"]):
        raise RuntimeError("best_bundle READY marker: weights_sha256 disagrees with files_sha256")
    on_disk = best_bundle_file_list(bdir)
    if sorted(files) != on_disk:
        raise RuntimeError(
            f"best_bundle file set != READY marker: missing={sorted(set(files) - set(on_disk))[:10]} "
            f"unlisted={sorted(set(on_disk) - set(files))[:10]}"
        )
    for name, want in sorted(files.items()):
        got = _sha256_file(bdir / name)
        if got != want:
            raise RuntimeError(f"best_bundle {name}: sha256 {got} != READY marker {want}")
    return marker


def configure_crash_diagnostics_and_sharing(num_workers: int) -> Dict[str, object]:
    """Enable `faulthandler` (C + Python stacks of every thread on SIGSEGV/SIGBUS/SIGFPE/SIGABRT/SIGILL) and, when
    DataLoader workers are used, the `file_system` tensor-sharing strategy (no per-tensor fd held open, so no fd
    exhaustion on a shared node). `num_workers=0` (the v4 launcher default) forks no workers and moves no batch
    through `/dev/shm` at all."""
    try:
        faulthandler.enable(all_threads=True)
    except (AttributeError, ValueError, io.UnsupportedOperation):  # sys.stderr without a real fd (captured)
        faulthandler.enable(file=sys.__stderr__, all_threads=True)
    if int(num_workers) > 0:
        torch.multiprocessing.set_sharing_strategy("file_system")
    return {
        "faulthandler": bool(faulthandler.is_enabled()),
        "num_workers": int(num_workers),
        "sharing_strategy": str(torch.multiprocessing.get_sharing_strategy()),
    }


def disk_free_gib(paths: Sequence[str] = ("/dev/shm", "/tmp")) -> Dict[str, Optional[float]]:
    """Free GiB per path via statvfs (cheap; None when a path is missing)."""
    out: Dict[str, Optional[float]] = {}
    for p in paths:
        try:
            out[p] = round(shutil.disk_usage(p).free / (1024.0**3), 2)
        except OSError:
            out[p] = None
    return out


def _gcloud_cmd() -> List[str]:
    """`GCLOUD_BIN` (default `gcloud`; may hold a wrapper path plus args) for mid-run uploads."""
    return shlex.split(os.environ.get("GCLOUD_BIN", "") or "gcloud")


def _gcloud_run(args: Sequence[object], timeout_s: float, capture_stdout: bool = False) -> Tuple[bool, str, str]:
    """One `gcloud <args>` (never a delete verb or flag) in its own process group; on timeout the whole group is killed,
    so a hung call can never stall training past `timeout_s`. Returns (ok, stdout, error)."""
    if timeout_s <= 0:
        return False, "", "no time left in the sync budget"
    cmd = _gcloud_cmd() + [str(a) for a in args]
    try:
        proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE if capture_stdout else subprocess.DEVNULL,
            stderr=subprocess.PIPE, text=True, start_new_session=True,
        )
    except OSError as e:
        return False, "", f"{type(e).__name__}: {e}"
    try:
        out, err = proc.communicate(timeout=timeout_s)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except OSError:
            proc.kill()
        try:
            proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            pass
        return False, "", f"timeout after {timeout_s:.0f}s"
    if proc.returncode != 0:
        return False, out or "", f"rc={proc.returncode}: {(err or '')[-400:].strip()}"
    return True, out or "", ""


def _gcloud_cp(
    srcs: Sequence[object], dst: str, timeout_s: float, recursive: bool = False, no_clobber: bool = False
) -> Tuple[bool, str]:
    """One `gcloud storage cp` (`no_clobber` never overwrites an existing object). Returns (ok, error)."""
    flags = (["-r"] if recursive else []) + (["--no-clobber"] if no_clobber else [])
    ok, _, err = _gcloud_run(["storage", "cp"] + flags + [str(s) for s in srcs] + [dst], timeout_s)
    return ok, err


# gcloud's NotFound wording (`storage cat|cp`: "The following URLs matched no objects or files"; `storage ls`: "One or
# more URLs matched no objects"). Any other failure (auth, 5xx, timeout) is a transport error, never "absent".
GCS_NOT_FOUND_RE = re.compile(r"matched no objects|No URLs matched")


def _gcloud_ls_objects(prefix: str, timeout_s: float) -> Tuple[bool, List[str], str]:
    """Relative POSIX paths of every object under `<prefix>/` (`gcloud storage ls -r`). NotFound = empty prefix."""
    prefix = str(prefix).rstrip("/")
    ok, out, err = _gcloud_run(["storage", "ls", "-r", f"{prefix}/"], timeout_s, capture_stdout=True)
    if not ok:
        if GCS_NOT_FOUND_RE.search(err):
            return True, [], ""
        return False, [], err
    rels = []
    for ln in out.splitlines():
        ln = ln.strip()
        if ln.startswith(prefix + "/") and not ln.endswith("/") and not (ln.startswith("gs://") and ln.endswith("/:")):  # skip only `^gs://.*/:$` dir headers
            rels.append(ln[len(prefix) + 1 :])
    return True, sorted(set(rels)), ""


def _gcloud_read_pointer(uri: str, timeout_s: float) -> Tuple[str, Optional[Dict[str, object]], str]:
    """Existing pointer: ("absent", None, "") on NotFound, ("present", dict, "") on a JSON object, ("invalid", None, why)
    on anything else that was read, ("error", None, err) on any transport / auth failure (caller must not overwrite)."""
    ok, out, err = _gcloud_run(["storage", "cat", uri], timeout_s, capture_stdout=True)
    if not ok:
        return ("absent", None, "") if GCS_NOT_FOUND_RE.search(err) else ("error", None, err)
    try:
        obj = json.loads(out)
    except ValueError as e:
        return "invalid", None, f"unparseable existing pointer: {e}"
    return ("present", obj, "") if isinstance(obj, dict) else ("invalid", None, "existing pointer is not a JSON object")


def _is_real_number(x: object) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def pointer_update_refusal(existing: Optional[Dict[str, object]], new_step: int, new_score: object) -> Optional[str]:
    """Anti-regression guard for `best_bundle_pointer.json`: the reason to keep `existing`, or None to replace it.

    Refuses when the new score is not finite, or when `existing` (numeric `val_composite_score`, int `step`) has a
    higher score, or the same score at the same or a later step. An existing pointer without those fields can be
    replaced (the evaluator rejects such a pointer anyway)."""
    if not (_is_real_number(new_score) and math.isfinite(float(new_score))):  # type: ignore[arg-type]
        return f"new val_composite_score={new_score!r} is not finite"
    if not isinstance(existing, dict):
        return None
    es, est = existing.get("val_composite_score"), existing.get("step")
    if not (_is_real_number(es) and isinstance(est, int) and not isinstance(est, bool)):
        return None
    es_f, ns_f = float(es), float(new_score)  # type: ignore[arg-type]
    if es_f > ns_f or (es_f == ns_f and int(est) >= int(new_step)):
        return (f"existing pointer step={est} val_composite_score={es_f} is not worse than new step={int(new_step)} "
                f"val_composite_score={ns_f}")
    return None


BEST_SNAPSHOTS_DIRNAME = "best_snapshots"
BEST_BUNDLE_POINTER_NAME = "best_bundle_pointer.json"


def new_snapshot_attempt_uid() -> str:
    """Fresh 12-hex attempt id: every sync writes into a never-used `step_<N>_<uid>/` prefix."""
    return uuid.uuid4().hex[:12]


def best_snapshot_uri(run_dst: str, step: int, attempt_uid: Optional[str] = None) -> str:
    """Immutable GCS prefix of one best-bundle upload attempt: `<run_dst>/best_snapshots/step_<step>_<attempt_uid>`."""
    base = f"{str(run_dst).rstrip('/')}/{BEST_SNAPSHOTS_DIRNAME}/step_{int(step)}"
    if attempt_uid is None:
        return base
    if not re.fullmatch(r"[A-Za-z0-9]+", str(attempt_uid)):
        raise ValueError(f"attempt_uid must be alphanumeric, got {attempt_uid!r}")
    return f"{base}_{attempt_uid}"


def check_gcs_best_dst(dst: str) -> str:
    """`--gcs-best-dst` is the RUN prefix (`gs://<bucket>/.../<run>`), never the mutable `.../best_bundle` prefix."""
    d = str(dst).rstrip("/")
    if not d.startswith("gs://") or d.endswith("/best_bundle") or d.endswith(f"/{BEST_SNAPSHOTS_DIRNAME}"):
        raise ValueError(
            f"--gcs-best-dst must be the run prefix gs://.../<run> (snapshots go to <run>/{BEST_SNAPSHOTS_DIRNAME}/"
            f"step_<N>_<uid>/ and the pointer to <run>/{BEST_BUNDLE_POINTER_NAME}), got {dst!r}"
        )
    return d


def gcs_sync_best_bundle(
    bundle_dir: Path,
    dst: str,
    step: int,
    metrics_path: Optional[Path] = None,
    timeout_s: float = 300.0,
    metrics_timeout_s: float = 60.0,
) -> Dict[str, object]:
    """Mid-run copy of a READY `best_bundle/` to a fresh IMMUTABLE GCS snapshot (fail-soft: never raises, never deletes).

    `dst` is the run prefix. Every call writes into a never-used `<dst>/best_snapshots/step_<step>_<attempt_uid>/`, so a
    retry never reuses stale `--no-clobber` objects and never touches an already-published snapshot. Order:
      0. `gcloud storage ls -r` proves the fresh prefix is empty;
      1. exactly the files the local READY marker lists (grouped per relative directory, `--no-clobber`; no recursive
         directory copy, so nothing unlisted is uploaded);
      2. `gcloud storage ls -r` of the snapshot must equal that payload set exactly (no extra, no missing object);
      3. the READY marker LAST (`--no-clobber`), read back and compared byte-for-byte;
      4. anti-regression: an existing `<dst>/best_bundle_pointer.json` with a higher score (or the same score at the
         same or a later step) is kept (`pointer_regression_refused`); a transport / auth error reading it never
         overwrites it; only NotFound or a worse pointer lets the new pointer (step, attempt_uid, gcs_uri,
         weights_file, weights_sha256, ready_sha256, val_composite_score) be written.
    A failed or refused sync leaves the previous pointer and every snapshot untouched. Then the `best_bundle_gcs_sync`
    event goes to stdout + `metrics.jsonl`, and `metrics.jsonl` is copied to `<dst>/metrics_live.jsonl`. The bundle
    steps share one `timeout_s` budget.
    """
    t0 = time.time()
    deadline = t0 + float(timeout_s)
    dst = str(dst).rstrip("/")
    bdir = Path(bundle_dir)
    attempt_uid = new_snapshot_attempt_uid()
    snap = best_snapshot_uri(dst, step, attempt_uid)
    pointer_uri = f"{dst}/{BEST_BUNDLE_POINTER_NAME}"
    rec: Dict[str, object] = {
        "event": "best_bundle_gcs_sync", "step": int(step), "dst": dst, "attempt_uid": attempt_uid,
        "snapshot_uri": snap, "pointer_uri": pointer_uri, "ok": False, "snapshot_ok": False, "pointer_ok": False,
        "pointer_regression_refused": False,
    }
    err = ""
    try:
        dst = check_gcs_best_dst(dst)
        marker_path = bdir / BEST_BUNDLE_READY_NAME
        marker_bytes = marker_path.read_bytes()
        marker = json.loads(marker_bytes.decode("utf-8"))
        if marker.get("status") != "READY" or int(marker.get("step", -1)) != int(step):
            raise RuntimeError(f"local marker status={marker.get('status')!r} step={marker.get('step')} (expected READY step={step})")
        if marker.get("hash_scope") != BEST_BUNDLE_HASH_SCOPE:
            raise RuntimeError(f"local marker hash_scope={marker.get('hash_scope')!r} (need recursive hashes)")
        listed = sorted(dict(marker.get("files_sha256") or {}))
        on_disk = best_bundle_file_list(bdir)
        if listed != on_disk or str(marker["weights_file"]) not in listed:
            raise FileNotFoundError(
                f"READY marker file set != bundle: missing={sorted(set(listed) - set(on_disk))[:10]} "
                f"unlisted={sorted(set(on_disk) - set(listed))[:10]}"
            )
        for n in listed:
            if not n or n.startswith("/") or ".." in n.split("/") or BEST_BUNDLE_READY_NAME == n:
                raise RuntimeError(f"READY marker lists an invalid relative path {n!r}")
        groups: Dict[str, List[Path]] = {}
        for n in listed:
            groups.setdefault(n.rsplit("/", 1)[0] if "/" in n else "", []).append(bdir / n)
        rec["n_files"] = len(listed)
        rec["n_subdirs"] = len({n.split("/", 1)[0] for n in listed if "/" in n})
        # 0. the attempt prefix is fresh: no object may exist under it before this attempt uploads anything
        ok, pre, err = _gcloud_ls_objects(snap, deadline - time.time())
        if ok and pre:
            ok, err = False, f"fresh snapshot prefix {snap}/ already holds {len(pre)} object(s) {pre[:5]} (nothing uploaded)"
        for rel_dir in sorted(groups):  # 1. exactly the listed payload, never a recursive directory copy
            if not ok:
                break
            ok, err = _gcloud_cp(groups[rel_dir], f"{snap}/{rel_dir + '/' if rel_dir else ''}", deadline - time.time(),
                                 no_clobber=True)
        if ok:  # 2. the remote snapshot holds exactly the payload (and no READY marker yet)
            ok, remote, err = _gcloud_ls_objects(snap, deadline - time.time())
            if ok and remote != listed:
                ok, err = False, (f"remote snapshot file set != READY payload: missing={sorted(set(listed) - set(remote))[:10]} "
                                  f"extra={sorted(set(remote) - set(listed))[:10]} (READY not uploaded; pointer not moved)")
        if ok:  # 3. READY marker strictly LAST inside the snapshot: every blob it lists has already landed
            ok, err = _gcloud_cp([marker_path], f"{snap}/{BEST_BUNDLE_READY_NAME}", deadline - time.time(), no_clobber=True)
        if ok:  # read the snapshot's READY back (--no-clobber skips silently)
            readback = bdir.parent / "_best_snapshot_ready_readback.json"
            _atomic_write_text(readback, "")
            ok, err = _gcloud_cp([f"{snap}/{BEST_BUNDLE_READY_NAME}"], str(readback), deadline - time.time())
            if ok and readback.read_bytes() != marker_bytes:
                ok, err = False, f"{snap} holds a different READY marker (snapshots are immutable; pointer not moved)"
        rec["snapshot_ok"] = bool(ok)
        if ok:  # 4. anti-regression pointer guard: never replace a better / newer published pointer
            new_score = marker.get("val_composite_score")
            status, existing, perr = _gcloud_read_pointer(pointer_uri, deadline - time.time())
            rec["pointer_existing"] = status
            if status == "error":
                ok, err = False, f"pointer_read_failed (existing pointer left untouched): {perr}"
            else:
                if status == "present" and isinstance(existing, dict):
                    rec["pointer_existing_step"] = existing.get("step")
                    rec["pointer_existing_score"] = existing.get("val_composite_score")
                why = pointer_update_refusal(existing if status == "present" else None, int(step), new_score)
                if why is not None:
                    rec["pointer_regression_refused"] = True
                    ok, err = False, f"pointer_regression_refused: {why} (snapshot {snap} kept; pointer untouched)"
                    print(json.dumps({"event": "pointer_regression_refused", "step": int(step), "snapshot_uri": snap,
                                      "reason": why}), flush=True)
        if ok:  # pointer LAST, only after the whole immutable snapshot exists and it improves on the published best
            pointer = {
                "schema": "nav_best_bundle_pointer_v2",
                "status": "READY",
                "step": int(step),
                "attempt_uid": attempt_uid,
                "gcs_uri": snap,
                "weights_file": str(marker["weights_file"]),
                "weights_sha256": str(marker["weights_sha256"]),
                "ready_sha256": hashlib.sha256(marker_bytes).hexdigest(),
                "val_composite_score": marker.get("val_composite_score"),
                "n_files": len(listed),
            }
            pointer_local = bdir.parent / "_best_bundle_pointer.json"
            _atomic_write_text(pointer_local, json.dumps(pointer, indent=2) + "\n")
            ok, err = _gcloud_cp([pointer_local], pointer_uri, deadline - time.time())
            rec["pointer_ok"] = bool(ok)
        rec["ok"] = bool(ok)
    except Exception as e:  # noqa: BLE001 - fail soft: a mid-run sync must never stop training
        err = f"{type(e).__name__}: {e}"
        rec["ok"] = False
    rec["elapsed_s"] = round(time.time() - t0, 2)
    if err:
        rec["error"] = err[-400:]
    print(json.dumps(rec), flush=True)
    if not rec["ok"]:
        print(
            f"[WARN] best_bundle GCS sync failed at step {step} (training continues; the previous pointer and snapshot "
            f"stay valid; end-of-run upload still runs): {err}",
            flush=True,
        )
    if metrics_path is not None:
        try:
            with Path(metrics_path).open("a", encoding="utf-8") as mf:
                mf.write(json.dumps(rec) + "\n")
            mok, merr = _gcloud_cp([Path(metrics_path)], f"{dst}/metrics_live.jsonl", float(metrics_timeout_s))
        except Exception as e:  # noqa: BLE001
            mok, merr = False, f"{type(e).__name__}: {e}"
        rec["metrics_live_ok"] = bool(mok)
        if not mok:
            print(f"[WARN] metrics_live.jsonl GCS sync failed at step {step} (training continues): {merr}", flush=True)
    return rec


def gather_qwen35_fsdp2_state_dict(policy: Qwen35NavPolicy) -> Dict[str, torch.Tensor]:
    """Gather full CPU state dict across ALL FSDP2 ranks without deadlock."""
    from torch.distributed.checkpoint.state_dict import StateDictOptions, get_model_state_dict

    opts = StateDictOptions(full_state_dict=True, cpu_offload=True)
    raw_sd = get_model_state_dict(policy, options=opts)
    out: Dict[str, torch.Tensor] = {}
    for k, v in raw_sd.items():
        t = v.full_tensor() if hasattr(v, "full_tensor") else v
        out[k] = t.detach().cpu().contiguous()
    return out


def export_qwen35_bundle_from_state_dict(
    policy_cfg: NavPolicyConfig,
    lm_config: object,
    tokenizer: object,
    full_sd: Dict[str, torch.Tensor],
    out_dir: str | Path,
    export_dtype: torch.dtype,
    extra_meta: Optional[Dict[str, object]] = None,
) -> Tuple[Dict[str, object], Dict[str, torch.Tensor]]:
    """Export a self-contained `Qwen35NavPolicy` bundle on rank 0 from an FSDP2 full state dict."""
    out_path = Path(out_dir)
    out_path.mkdir(parents=True, exist_ok=True)

    fp32_manifest: Dict[str, str] = {}
    state_dict: Dict[str, torch.Tensor] = {}
    rotary_suffixes = (
        "rotary_emb.inv_freq",
        "rotary_pos_emb.inv_freq",
        "rotary_emb.original_inv_freq",
        "rotary_pos_emb.original_inv_freq",
    )
    for k, v in full_sd.items():
        t = v.detach().cpu().contiguous()
        if _is_deltanet_fp32_param_name(k):
            if t.dtype != torch.float32:
                raise RuntimeError(
                    f"Exported GatedDeltaNet parameter {k!r} drifted to {t.dtype} before serialization!"
                )
            t = t.float()
            fp32_manifest[k] = str(t.dtype)
        elif k.endswith(rotary_suffixes) and t.is_floating_point():
            t = t.float()
        elif t.is_floating_point():
            t = t.to(dtype=export_dtype)
        state_dict[k] = t

    if len(fp32_manifest) != EXPECTED_DELTANET_FP32_COUNT:
        raise RuntimeError(
            f"Expected {EXPECTED_DELTANET_FP32_COUNT} GatedDeltaNet fp32 tensors in gathered state dict, "
            f"found {len(fp32_manifest)}."
        )

    clean_sd = _detach_shared_storages(state_dict)
    weights_path = out_path / "policy_weights.safetensors"
    tmp_weights = out_path / "policy_weights.safetensors.tmp"
    safetensors_save_file(clean_sd, str(tmp_weights))
    os.replace(tmp_weights, weights_path)

    lm_config.save_pretrained(str(out_path / "lm_config"))  # type: ignore[attr-defined]
    if not isinstance(tokenizer, _SurrogateHashTokenizer):
        tokenizer.save_pretrained(str(out_path / "tokenizer"))  # type: ignore[attr-defined]
    else:
        (out_path / "tokenizer").mkdir(parents=True, exist_ok=True)
        (out_path / "tokenizer" / "surrogate_vocab.json").write_text(
            json.dumps({"vocab_size": tokenizer.vocab_size}) + "\n",
            encoding="utf-8",
        )

    cfg_dict = asdict(policy_cfg)
    cfg_dict["tap_layers"] = list(policy_cfg.tap_layers)
    cfg_dict["requires_teacher_files"] = False
    _atomic_write_text(out_path / "nav_policy_config.json", json.dumps(cfg_dict, indent=2) + "\n")

    weights_sha256 = _sha256_file(weights_path)
    dtype_manifest: Dict[str, object] = {
        "schema": "nav_e2e_vla_bundle_v1",
        "requires_teacher_files": False,
        "weights_file": weights_path.name,
        "weights_bytes": weights_path.stat().st_size,
        "weights_sha256": weights_sha256,
        "gated_deltanet_fp32_count": len(fp32_manifest),
        "gated_deltanet_fp32_tensors": fp32_manifest,
        "extra_meta": extra_meta or {},
    }
    _atomic_write_text(out_path / "dtype_manifest.json", json.dumps(dtype_manifest, indent=2) + "\n")
    return dtype_manifest, clean_sd


def _build_qwen35_from_state_dict(
    policy_cfg: NavPolicyConfig,
    lm_config: object,
    tokenizer: object,
    state_dict: Dict[str, torch.Tensor],
    device: str | torch.device,
    param_dtype: torch.dtype,
) -> Qwen35NavPolicy:
    """Build an in-memory reference `Qwen35NavPolicy` directly from a gathered state dict (no disk read)."""
    prev_dtype = torch.get_default_dtype()
    try:
        torch.set_default_dtype(param_dtype)
        ref_lm = Qwen3_5ForConditionalGeneration(copy.deepcopy(lm_config))
    finally:
        torch.set_default_dtype(prev_dtype)
    ref_policy = Qwen35NavPolicy(cfg=copy.deepcopy(policy_cfg), lm=ref_lm, tokenizer=tokenizer)
    ref_policy.nav_head = ref_policy.nav_head.to(dtype=param_dtype)
    ref_policy.enforce_gated_deltanet_fp32()
    ref_policy.load_state_dict(state_dict, strict=True)
    ref_policy.to(device=device)
    ref_policy.enforce_gated_deltanet_fp32()
    ref_policy.verify_fp32_deltanet(expected_count=EXPECTED_DELTANET_FP32_COUNT)
    return ref_policy


def build_optimizer_param_groups(
    policy: Qwen35NavPolicy,
    lm_lr: float,
    head_lr: float,
    weight_decay: float,
) -> List[Dict[str, object]]:
    head_ids = {id(p) for p in policy.nav_head.parameters()}
    lm_decay, lm_nodecay, head_decay, head_nodecay = [], [], [], []
    for name, p in policy.named_parameters():
        if not p.requires_grad:
            continue
        is_no_decay = (
            p.ndim < 2
            or name.endswith(".bias")
            or "norm" in name
            or "A_log" in name
            or "dt_bias" in name
        )
        if id(p) in head_ids:
            (head_nodecay if is_no_decay else head_decay).append(p)
        else:
            (lm_nodecay if is_no_decay else lm_decay).append(p)

    groups: List[Dict[str, object]] = []
    if lm_decay:
        groups.append({"params": lm_decay, "lr": lm_lr, "weight_decay": weight_decay})
    if lm_nodecay:
        groups.append({"params": lm_nodecay, "lr": lm_lr, "weight_decay": 0.0})
    if head_decay:
        groups.append({"params": head_decay, "lr": head_lr, "weight_decay": weight_decay})
    if head_nodecay:
        groups.append({"params": head_nodecay, "lr": head_lr, "weight_decay": 0.0})
    return groups


def cosine_lr_multiplier(step: int, warmup_steps: int, total_steps: int, min_ratio: float = 0.05) -> float:
    if warmup_steps > 0 and step < warmup_steps:
        return float(step + 1) / float(warmup_steps)
    progress = float(step - warmup_steps) / float(max(total_steps - warmup_steps, 1))
    progress = min(max(progress, 0.0), 1.0)
    return min_ratio + 0.5 * (1.0 - min_ratio) * (1.0 + math.cos(math.pi * progress))


def compute_action_class_weights(
    mode: str,
    dataset: object,
    weight_cap: float = 4.0,
) -> tuple[Optional[torch.Tensor], Optional[Dict[str, object]]]:
    """Compute optional per-class CE weights normalized so E[w_y] == 1.0 on training data."""
    m = (mode or "").strip().lower()
    if m in ("", "none", "off"):
        return None, None
    if m == "auto":
        counts_map = getattr(dataset, "index", {}).get("action_counts") if hasattr(dataset, "index") else None
        if counts_map is not None:
            cnts = [int(counts_map[name]) for name in ACTION_NAMES]
        else:
            cnts = [0] * NUM_ACTIONS
            n_probe = min(len(dataset), 2048)  # type: ignore[arg-type]
            for i in range(n_probe):
                a = int(dataset[i]["action_gt"])  # type: ignore[index]
                cnts[a] += 1
        total = max(sum(cnts), 1)
        max_c = max(max(cnts), 1)
        probs = [c / float(total) for c in cnts]
        raw_inv_sqrt = [math.sqrt(float(max_c) / float(max(c, 1))) for c in cnts]
        capped = [min(r, float(weight_cap)) for r in raw_inv_sqrt]
        expected_w = sum(p * w for p, w in zip(probs, capped))
        normed = [w / max(expected_w, 1e-8) for w in capped]
        eff_prior = [p * w for p, w in zip(probs, normed)]
        info: Dict[str, object] = {
            "mode": "auto_capped_inv_sqrt",
            "weight_cap": float(weight_cap),
            "action_names": list(ACTION_NAMES),
            "counts": {ACTION_NAMES[i]: int(cnts[i]) for i in range(NUM_ACTIONS)},
            "probs": {ACTION_NAMES[i]: round(probs[i], 6) for i in range(NUM_ACTIONS)},
            "raw_inv_sqrt": {ACTION_NAMES[i]: round(raw_inv_sqrt[i], 5) for i in range(NUM_ACTIONS)},
            "capped_rel_majority": {ACTION_NAMES[i]: round(capped[i], 5) for i in range(NUM_ACTIONS)},
            "weights": {ACTION_NAMES[i]: round(normed[i], 5) for i in range(NUM_ACTIONS)},
            "effective_prior": {ACTION_NAMES[i]: round(eff_prior[i], 5) for i in range(NUM_ACTIONS)},
        }
        return torch.tensor(normed, dtype=torch.float32), info
    parts = [float(x.strip()) for x in mode.split(",") if x.strip()]
    if len(parts) != NUM_ACTIONS:
        raise ValueError(f"--action-class-weights expects 'none', 'auto', or {NUM_ACTIONS} comma floats; got {mode!r}")
    info = {
        "mode": "explicit",
        "action_names": list(ACTION_NAMES),
        "weights": {ACTION_NAMES[i]: round(parts[i], 5) for i in range(NUM_ACTIONS)},
    }
    return torch.tensor(parts, dtype=torch.float32), info


def summarize_confusion(conf: np.ndarray) -> Dict[str, object]:
    """Summarize 4x4 confusion matrix `conf[gt, pred]` into overall + per-class recall/precision/F1."""
    total = int(conf.sum())
    correct = int(np.trace(conf))
    per_class: Dict[str, Dict[str, object]] = {}
    recalls: List[float] = []
    f1s: List[float] = []
    for i, name in enumerate(ACTION_NAMES):
        gt_n = int(conf[i, :].sum())
        pr_n = int(conf[:, i].sum())
        tp = int(conf[i, i])
        rec = (tp / float(gt_n)) if gt_n > 0 else None
        prec = (tp / float(pr_n)) if pr_n > 0 else None
        f1 = (
            (2.0 * prec * rec / (prec + rec))
            if (prec is not None and rec is not None and (prec + rec) > 0.0)
            else (0.0 if (gt_n > 0 or pr_n > 0) else None)
        )
        if rec is not None:
            recalls.append(rec)
        if f1 is not None:
            f1s.append(f1)
        per_class[name] = {
            "gt_count": gt_n,
            "pred_count": pr_n,
            "tp": tp,
            "gt_frac": round(gt_n / float(max(total, 1)), 5),
            "pred_frac": round(pr_n / float(max(total, 1)), 5),
            "recall": round(rec, 4) if rec is not None else None,
            "precision": round(prec, 4) if prec is not None else None,
            "f1": round(f1, 4) if f1 is not None else None,
        }
    return {
        "total_samples": total,
        "overall_acc": round(correct / float(max(total, 1)), 4),
        "macro_recall": round(float(np.mean(recalls)), 4) if recalls else None,
        "macro_f1": round(float(np.mean(f1s)), 4) if f1s else None,
        "per_class": per_class,
        "matrix_gt_by_pred": conf.tolist(),
    }


class BalancedQuotaStepSampler(Sampler[int]):
    """Exact per-step class-quota sampler (e.g., 1 STOP / 3 FWD / 2 LEFT / 2 RIGHT per 8-sample step).

    Supports optional mixing of train-only obstacle-recovery transitions into non-STOP slots
    and multi-rank deterministic streams (no duplicate batches across Orchard 4x H100 ranks).
    """

    def __init__(
        self,
        sample_actions: Sequence[int],
        sample_is_recovery: Sequence[bool],
        quota: Sequence[int],
        num_steps: int,
        step_samples_per_rank: int,
        recovery_mix_frac: float = 0.0,
        seed: int = 17,
        rank: int = 0,
        sample_stop_flags: Optional[Sequence[bool]] = None,
    ) -> None:
        self.quota = [int(q) for q in quota]
        if len(self.quota) != NUM_ACTIONS or sum(self.quota) <= 0:
            raise ValueError(f"Expected 4 positive quota ints, got {self.quota}")
        q_sum = sum(self.quota)
        if step_samples_per_rank % q_sum != 0:
            raise ValueError(
                f"step_samples_per_rank={step_samples_per_rank} must be divisible by sum(quota)={q_sum}"
            )
        self.repeats_per_step = step_samples_per_rank // q_sum
        self.num_steps = int(num_steps)
        self.recovery_mix_frac = float(recovery_mix_frac)
        self.seed = int(seed)
        self.rank = int(rank)
        self.epoch = 0

        self.main_buckets: List[np.ndarray] = []
        self.rec_buckets: List[np.ndarray] = []
        acts_arr = np.asarray(sample_actions, dtype=np.int64)
        rec_arr = np.asarray(sample_is_recovery, dtype=np.bool_)
        if sample_stop_flags is not None:
            # v4: the STOP bucket holds every soft-STOP frame (stop_target == 1); those frames leave the move buckets.
            flags = np.asarray(sample_stop_flags, dtype=np.bool_)
            if flags.shape != acts_arr.shape:
                raise ValueError(f"sample_stop_flags length {flags.shape} != sample_actions length {acts_arr.shape}")
            if bool(np.any((acts_arr == 0) & ~flags)):
                raise ValueError("every terminal STOP frame (action 0) must carry stop_flag=True")
            acts_arr = np.where(flags, 0, acts_arr)
        for c in range(NUM_ACTIONS):
            main_idx = np.nonzero((acts_arr == c) & (~rec_arr))[0]
            rec_idx = np.nonzero((acts_arr == c) & rec_arr)[0]
            if self.quota[c] > 0 and len(main_idx) == 0 and len(rec_idx) == 0:
                raise RuntimeError(f"BalancedQuotaStepSampler: zero samples for action class {c} ({ACTION_NAMES[c]})")
            self.main_buckets.append(main_idx)
            self.rec_buckets.append(rec_idx)

    def set_epoch(self, epoch: int) -> None:
        self.epoch = int(epoch)

    def __len__(self) -> int:
        return self.num_steps * self.repeats_per_step * sum(self.quota)

    def __iter__(self):
        rng = np.random.default_rng(self.seed + self.rank * 1009 + self.epoch * 100003)
        indices: List[int] = []
        total_blocks = self.num_steps * self.repeats_per_step
        for _ in range(total_blocks):
            block: List[int] = []
            for c, q_c in enumerate(self.quota):
                main_b = self.main_buckets[c]
                rec_b = self.rec_buckets[c]
                for _k in range(q_c):
                    use_rec = (
                        c != 0
                        and len(rec_b) > 0
                        and (len(main_b) == 0 or float(rng.random()) < self.recovery_mix_frac)
                    )
                    pool = rec_b if use_rec else (main_b if len(main_b) > 0 else rec_b)
                    block.append(int(pool[int(rng.integers(0, len(pool)))]))
            rng.shuffle(block)
            indices.extend(block)
        return iter(indices)


class OnPolicyMixStepSampler(Sampler[int]):
    """nav_v5: every micro-batch is exactly `batch_size * (1 - frac)` demonstration samples + `batch_size * frac`
    on-policy samples, so every optimizer step (and every batch) is that mix.

    Demonstration slots come, in order, from the unchanged v4 `BalancedQuotaStepSampler` stream (quota, soft-STOP
    bucket and wall-recovery mixing as v4); with frac 0.5 and 16 samples per rank-step, two consecutive steps consume
    one exact quota block. On-policy slots are drawn uniformly with replacement from all on-policy states (standard
    DAgger aggregation: the collected states in their natural proportions). Deterministic per (seed, rank, epoch).
    """

    def __init__(self, demo_sampler: "BalancedQuotaStepSampler", onpolicy_indices: Sequence[int], num_steps: int,
                 batch_size: int, grad_accum: int, frac: float, seed: int = 17, rank: int = 0) -> None:
        n_onp = int(round(batch_size * float(frac)))
        if not (0 < n_onp < batch_size) or abs(n_onp - batch_size * float(frac)) > 1e-9:
            raise ValueError(f"--onpolicy-batch-frac {frac} must give an integer 0 < k < batch_size={batch_size}")
        if len(onpolicy_indices) == 0:
            raise ValueError("OnPolicyMixStepSampler: no on-policy samples")
        self.demo_sampler = demo_sampler
        self.onp = np.asarray(onpolicy_indices, dtype=np.int64)
        self.num_steps, self.batch_size, self.grad_accum = int(num_steps), int(batch_size), int(grad_accum)
        self.n_onp, self.n_demo = n_onp, int(batch_size) - n_onp
        self.seed, self.rank, self.epoch = int(seed), int(rank), 0
        need = self.num_steps * self.grad_accum * self.n_demo
        if len(demo_sampler) < need:
            raise ValueError(f"demo sampler yields {len(demo_sampler)} < {need} demonstration slots")

    def set_epoch(self, epoch: int) -> None:
        self.epoch = int(epoch)
        self.demo_sampler.set_epoch(epoch)

    def __len__(self) -> int:
        return self.num_steps * self.grad_accum * self.batch_size

    def __iter__(self):
        rng = np.random.default_rng(self.seed + 7919 + self.rank * 1009 + self.epoch * 100003)
        demo_it = iter(self.demo_sampler)
        out: List[int] = []
        for _ in range(self.num_steps * self.grad_accum):
            mb = [int(next(demo_it)) for _ in range(self.n_demo)]
            mb += [int(self.onp[int(rng.integers(0, len(self.onp)))]) for _ in range(self.n_onp)]
            rng.shuffle(mb)
            out.extend(mb)
        return iter(out)


def load_init_nav_bundle(policy, bundle_dir: str) -> Dict[str, object]:
    """nav_v5 fine-tune start: copy every tensor of an exported NavPolicy bundle into the freshly built policy (strict
    key set, shapes equal; bf16 bundle tensors upcast exactly into FP32 masters; the 72 GatedDeltaNet tensors are FP32
    in the bundle). Refuses a bundle whose head / input config differs from this run's."""
    from safetensors import safe_open

    bdir = Path(bundle_dir)
    bcfg = json.loads((bdir / "nav_policy_config.json").read_text(encoding="utf-8"))
    man = json.loads((bdir / "dtype_manifest.json").read_text(encoding="utf-8"))
    cur = asdict(policy.cfg)
    keys = ("backbone_type", "arm_name", "head_dim", "head_num_heads", "head_num_layers", "use_aux_polar", "image_size",
            "history_frames", "history_mode", "drop_prev_action", "proprio_mode", "factorized_stop_head",
            "subgoal_cond_move", "stop_uses_polar_cond", "use_rem_dist_head", "stop_radius_m", "tap_layers",
            "stop_at_max_tap", "max_text_tokens")
    diff = {k: (bcfg.get(k), cur.get(k)) for k in keys
            if (list(bcfg.get(k)) if isinstance(bcfg.get(k), (list, tuple)) else bcfg.get(k))
            != (list(cur.get(k)) if isinstance(cur.get(k), (list, tuple)) else cur.get(k))}
    if diff:
        raise ValueError(f"--init-nav-bundle config differs from this run (bundle, run): {diff}")
    sd = policy.state_dict()
    copied = 0
    with safe_open(str(bdir / man["weights_file"]), framework="pt", device="cpu") as f:
        fkeys = set(f.keys())
        if fkeys != set(sd.keys()):
            raise RuntimeError(f"--init-nav-bundle key mismatch: missing={sorted(set(sd) - fkeys)[:5]} "
                               f"unexpected={sorted(fkeys - set(sd))[:5]}")
        with torch.no_grad():
            for k in sorted(fkeys):
                t = f.get_tensor(k)
                if tuple(t.shape) != tuple(sd[k].shape):
                    raise RuntimeError(f"--init-nav-bundle shape mismatch {k}: {tuple(t.shape)} vs {tuple(sd[k].shape)}")
                if _is_deltanet_fp32_param_name(k) and t.dtype != torch.float32:
                    raise RuntimeError(f"--init-nav-bundle GatedDeltaNet tensor {k} is {t.dtype} in the bundle (need float32)")
                sd[k].copy_(t.to(dtype=sd[k].dtype))
                copied += 1
    return {"init_nav_bundle": str(bdir), "tensors_copied": copied, "weights_sha256": man.get("weights_sha256"),
            "bundle_extra_meta": man.get("extra_meta")}


VAL_NEAR_STOP_RADIUS_M = 1.0
VAL_REM_MAE_SCALE_M = 5.0


def binary_auroc(scores: Sequence[float], labels: Sequence[bool]) -> Optional[float]:
    """Exact ROC AUC via the Mann-Whitney U statistic with average ranks for ties (None if one class is absent)."""
    sc = np.asarray(scores, dtype=np.float64)
    lb = np.asarray(labels, dtype=np.bool_)
    n_pos = int(lb.sum())
    n_neg = int(lb.size - n_pos)
    if n_pos == 0 or n_neg == 0:
        return None
    order = np.argsort(sc, kind="mergesort")
    sorted_sc = sc[order]
    ranks = np.empty(sc.size, dtype=np.float64)
    i = 0
    while i < sc.size:
        j = i
        while j + 1 < sc.size and sorted_sc[j + 1] == sorted_sc[i]:
            j += 1
        ranks[order[i : j + 1]] = 0.5 * (i + j) + 1.0
        i = j + 1
    u = float(ranks[lb].sum()) - n_pos * (n_pos + 1) / 2.0
    return u / float(n_pos * n_neg)


def compute_open_loop_val_metrics(
    stop_prob: Sequence[float],
    move_pred: Sequence[int],
    pred_rem_dist_m: Optional[Sequence[float]],
    action_gt: Sequence[int],
    rem_dist_m: Sequence[float],
    rem_dist_valid: Sequence[float],
    near_radius_m: float = VAL_NEAR_STOP_RADIUS_M,
    move_logits_finite: Optional[Sequence[bool]] = None,
) -> Dict[str, object]:
    """Held-out `train_cal_dev` open-loop STOP / move / remaining-distance metrics and the composite selection score.

    Any non-finite STOP probability, move / action logit or `aux_polar` prediction (`move_logits_finite`, per sample),
    remaining-distance prediction or metric sets `val_all_finite=False` and `val_composite_score=-inf`, so such a checkpoint can never become best.
    """
    sp = np.asarray(stop_prob, dtype=np.float64)
    mp = np.asarray(move_pred, dtype=np.int64)
    ag = np.asarray(action_gt, dtype=np.int64)
    gt_rem = np.asarray(rem_dist_m, dtype=np.float64)
    rv = np.asarray(rem_dist_valid, dtype=np.float64) > 0.5
    term_auc = binary_auroc(sp, ag == 0)
    near_auc = binary_auroc(sp[rv], gt_rem[rv] <= float(near_radius_m)) if bool(rv.any()) else None
    non_stop = ag != 0
    move3_acc = float(np.mean(mp[non_stop] == ag[non_stop])) if bool(non_stop.any()) else None
    rem_mae = None
    if pred_rem_dist_m is not None and bool(rv.any()):
        pr = np.asarray(pred_rem_dist_m, dtype=np.float64)
        rem_mae = float(np.mean(np.abs(pr[rv] - gt_rem[rv])))
    near_s = 0.5 if near_auc is None else float(near_auc)
    move_s = 0.0 if move3_acc is None else float(move3_acc)
    if pred_rem_dist_m is not None:
        rem_s = max(0.0, 1.0 - (rem_mae if rem_mae is not None else VAL_REM_MAE_SCALE_M) / VAL_REM_MAE_SCALE_M)
        composite = 0.5 * near_s + 0.3 * move_s + 0.2 * rem_s
    else:
        composite = 0.6 * near_s + 0.4 * move_s
    all_finite = bool(np.all(np.isfinite(sp)))
    if move_logits_finite is not None:
        all_finite = all_finite and bool(np.all(np.asarray(move_logits_finite, dtype=np.bool_)))
    if pred_rem_dist_m is not None:
        all_finite = all_finite and bool(np.all(np.isfinite(np.asarray(pred_rem_dist_m, dtype=np.float64))))
    all_finite = all_finite and all(
        v is None or math.isfinite(float(v)) for v in (term_auc, near_auc, move3_acc, rem_mae, composite)
    )
    if not all_finite:
        composite = float("-inf")
    term = ag == 0
    return {
        "val_num_samples": int(ag.size),
        "val_num_terminal_stop": int(term.sum()),
        "val_num_near1m": int((rv & (gt_rem <= float(near_radius_m))).sum()),
        "val_terminal_stop_auroc": term_auc,
        "val_near1m_stop_auroc": near_auc,
        "val_rem_dist_mae_m": rem_mae,
        "val_move3_acc": move3_acc,
        "val_terminal_stop_prob_median": float(np.median(sp[term])) if bool(term.any()) else None,
        "val_nonterminal_stop_prob_median": float(np.median(sp[~term])) if bool((~term).any()) else None,
        "val_all_finite": bool(all_finite),
        "val_composite_score": float(composite),
    }


def select_is_best(val_metrics: Dict[str, object], best_val_metrics: Optional[Dict[str, object]]) -> bool:
    """New best only if every validation prediction and metric is finite AND the score beats the current best.

    A non-finite validation (`val_all_finite=False`, score -inf) is never selected, not even as the first one.
    """
    score = float(val_metrics["val_composite_score"])  # type: ignore[arg-type]
    if not (bool(val_metrics.get("val_all_finite", False)) and math.isfinite(score)):
        return False
    return best_val_metrics is None or score > float(best_val_metrics["val_composite_score"])  # type: ignore[arg-type]


def select_val_indices(n_total: int, max_samples: int, seed: int = 0) -> List[int]:
    """All indices, or a fixed-seed sorted subsample of `max_samples` (identical on every rank)."""
    if max_samples <= 0 or max_samples >= n_total:
        return list(range(n_total))
    rng = np.random.default_rng(seed)
    return sorted(int(i) for i in rng.choice(n_total, size=int(max_samples), replace=False))


def run_open_loop_validation(
    policy: torch.nn.Module,
    val_dataset: object,
    indices: Sequence[int],
    batch_size: int,
    rank: int,
    world_size: int,
    device: torch.device,
) -> Optional[Dict[str, object]]:
    """Open-loop held-out validation on ALL ranks; returns metrics on rank 0 (None elsewhere).

    Every rank runs exactly the same number of forward calls (`ceil(ceil(N / world) / batch)`, padded with a
    masked-out repeat of `indices[0]`) so FSDP2 all-gathers can never deadlock; per-rank rows are pooled with
    `all_gather_object`. Restores `policy.train()` afterwards.
    """
    n = len(indices)
    if n == 0:
        raise ValueError("Empty validation set")
    world = max(int(world_size), 1)
    my_idx = list(indices[rank::world])
    per_rank_max = (n + world - 1) // world
    n_batches = (per_rank_max + batch_size - 1) // batch_size
    rows: List[Tuple[float, int, float, int, float, float, bool]] = []
    has_rem = False
    was_training = policy.training
    policy.eval()
    try:
        with torch.no_grad(), torch.autocast(device_type=device.type, dtype=torch.bfloat16, enabled=(device.type == "cuda")):
            for b in range(n_batches):
                chunk = my_idx[b * batch_size : (b + 1) * batch_size]
                n_real = len(chunk)
                full = chunk + [int(indices[0])] * (batch_size - n_real)
                batch = nav_collate_fn([val_dataset[i] for i in full])  # type: ignore[index]
                out = policy(
                    rgb_history=batch["rgb_history"],
                    frame_mask=batch["frame_mask"],
                    instructions=batch["instructions"],
                    proprio=batch["proprio"],
                )
                if out.get("stop_logit") is not None and out.get("move_logits") is not None:
                    sl = out["stop_logit"].detach().float()
                    ml = out["move_logits"].detach().float()
                    sp = torch.sigmoid(sl).cpu()
                    mv = 1 + ml.argmax(dim=-1).cpu()
                    lg_ok = (torch.isfinite(sl.reshape(sl.shape[0], -1)).all(dim=-1) & torch.isfinite(ml).all(dim=-1)).cpu()
                else:
                    al = out["action_logits"].detach().float()
                    sp = torch.softmax(al, dim=-1)[:, 0].cpu()
                    mv = 1 + al[:, 1:].argmax(dim=-1).cpu()
                    lg_ok = torch.isfinite(al).all(dim=-1).cpu()
                # aux_polar is served too (the worker rejects non-finite outputs), so a NaN / Inf polar prediction
                # makes the whole validation non-finite even when the action logits are finite.
                pol_t = out.get("aux_polar")
                if pol_t is not None:
                    pol = pol_t.detach().float()
                    lg_ok = lg_ok & torch.isfinite(pol.reshape(pol.shape[0], -1)).all(dim=-1).cpu()
                rem_t = out.get("pred_rem_dist_m")
                rem_c = None
                if rem_t is not None:
                    has_rem = True
                    rem_c = rem_t.detach().float().cpu()
                for j in range(n_real):
                    rows.append(
                        (
                            float(sp[j]),
                            int(mv[j]),
                            float(rem_c[j]) if rem_c is not None else float("nan"),
                            int(batch["action_gt"][j]),
                            float(batch["rem_dist_m"][j]),
                            float(batch["rem_dist_valid"][j]),
                            bool(lg_ok[j]),
                        )
                    )
    finally:
        if was_training:
            policy.train()
    if dist.is_initialized() and world > 1:
        gathered: List[object] = [None] * world
        dist.all_gather_object(gathered, (rows, has_rem))
    else:
        gathered = [(rows, has_rem)]
    if rank != 0:
        return None
    all_rows: List[Tuple[float, int, float, int, float, float, bool]] = []
    any_rem = False
    for part in gathered:
        r_rows, r_rem = part  # type: ignore[misc]
        all_rows.extend(r_rows)
        any_rem = any_rem or bool(r_rem)
    if len(all_rows) != n:
        raise RuntimeError(f"Validation gathered {len(all_rows)} rows, expected {n}")
    cols = list(zip(*all_rows))
    return compute_open_loop_val_metrics(
        stop_prob=cols[0],
        move_pred=cols[1],
        pred_rem_dist_m=cols[2] if any_rem else None,
        action_gt=cols[3],
        rem_dist_m=cols[4],
        rem_dist_valid=cols[5],
        move_logits_finite=cols[6],
    )


def _out_to_cpu(out: Dict[str, object]) -> Dict[str, Optional[torch.Tensor]]:
    keys = ("action_logits", "stop_logit", "move_logits", "aux_polar", "pred_rem_dist_log")
    return {
        k: (out[k].detach().float().cpu() if isinstance(out.get(k), torch.Tensor) else None)  # type: ignore[union-attr]
        for k in keys
    }


def parity_max_abs_diffs(ref: Dict[str, Optional[torch.Tensor]], rel: Dict[str, Optional[torch.Tensor]]) -> Dict[str, object]:
    """Max |ref - rel| per head output; a head present on only one side is a hard mismatch (inf)."""
    names = {
        "action_logits": "logits_max_abs_diff",
        "stop_logit": "stop_max_abs_diff",
        "move_logits": "move_max_abs_diff",
        "aux_polar": "polar_max_abs_diff",
        "pred_rem_dist_log": "rem_dist_max_abs_diff",
    }
    out: Dict[str, object] = {}
    for k, name in names.items():
        a, b = ref.get(k), rel.get(k)
        if a is None and b is None:
            out[name] = 0.0 if k in ("action_logits", "aux_polar") else None
        elif a is None or b is None:
            out[name] = float("inf")
        else:
            out[name] = float((a - b).abs().max().item())
    return out


def parity_ok(diffs: Dict[str, object], tol: float) -> bool:
    return all((v is None) or (float(v) < tol) for v in diffs.values())  # type: ignore[arg-type]


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description="Train native end-to-end R2R-CE Qwen3.5 / Spatial-V2 Navigation VLA policy.")
    ap.add_argument("--arm", type=str, default="N0", choices=["N0", "N1", "V2"])
    ap.add_argument("--backbone-type", type=str, default="qwen35", choices=["qwen35", "spatial_v2"])
    ap.add_argument("--init-ckpt", type=str, default="", help="Local Qwen3.5-9B / step-544 / Spatial-V2 directory")
    ap.add_argument(
        "--spatial-v2-bundle",
        type=str,
        default="",
        help="Sealed Spatial-V2 unified or consolidated bundle directory (uses SpatialV2NavPolicy + FactorizedNavActionHead)",
    )
    ap.add_argument("--shard-dir", type=str, default="", help="Rendered R2R-CE causal shard directory")
    ap.add_argument("--synthetic-data", action="store_true", help="Use SyntheticCausalNavDataset (unit tests only)")
    ap.add_argument("--split-manifest", type=Path, default=DEFAULT_SPLIT_MANIFEST)
    ap.add_argument("--out-dir", type=Path, required=True)

    ap.add_argument("--steps", type=int, default=2000)
    ap.add_argument("--batch-size", type=int, default=2)
    ap.add_argument("--grad-accum", type=int, default=4)
    ap.add_argument("--history-frames", type=int, default=8)
    ap.add_argument("--history-mode", type=str, default="uniform", choices=["uniform", "hybrid_4g4r"])
    ap.add_argument("--image-size", type=int, default=256)
    ap.add_argument("--head-dim", type=int, default=512)
    ap.add_argument("--head-num-heads", type=int, default=8)
    ap.add_argument("--head-num-layers", type=int, default=2)
    ap.add_argument("--aux-polar-weight", type=float, default=0.25)
    ap.add_argument("--no-aux-polar", action="store_true")
    ap.add_argument("--factorized-stop-head", action="store_true", help="Factorize p(STOP)=sigmoid(s) and 3-way move head")
    ap.add_argument("--subgoal-cond-move", action="store_true", help="Condition move/stop decoders on predicted aux_polar subgoal")
    ap.add_argument(
        "--stop-threshold",
        type=float,
        default=None,
        help="p(STOP) threshold stored in the bundle config (default 0.5). Passing it explicitly also stores "
        "stop_threshold_explicit=True, so a flat 4-way head reloads with the threshold rule instead of the v3 argmax",
    )
    ap.add_argument(
        "--balanced-batch-quota",
        type=str,
        default="",
        help="Optional exact per-step class quota 's,f,l,r' (e.g. '1,3,2,2'); disables double class-weighting",
    )
    ap.add_argument("--recovery-shard-dir", type=str, default="", help="Optional train-only wall-recovery shard directory")
    ap.add_argument("--recovery-mix-frac", type=float, default=0.18, help="Fraction of non-STOP balanced slots drawn from recovery shards")
    ap.add_argument("--onpolicy-shard-dirs", type=str, default="",
                    help="nav_v5: comma list of on-policy shard dirs (schema r2rce_onpolicy_shards_v5); training scenes only")
    ap.add_argument("--onpolicy-batch-frac", type=float, default=0.5,
                    help="nav_v5: share of every micro-batch drawn from the on-policy states (needs --balanced-batch-quota)")
    ap.add_argument("--init-nav-bundle", type=str, default="",
                    help="nav_v5: start from an exported NavPolicy bundle (all weights incl. heads; N0/N1 only)")
    ap.add_argument("--exclude-scenes", type=str, default="", help="Optional comma-separated train scenes held out for calibration dev")
    # ---- Nav VLA v4 STOP recipe (every default reproduces v3)
    ap.add_argument("--stop-radius-m", type=float, default=0.0, help="Soft STOP targets on clean GT frames with remaining path <= this (v4: 1.0)")
    ap.add_argument(
        "--stop-uses-polar-cond",
        dest="stop_uses_polar_cond",
        action="store_true",
        default=True,
        help="STOP head reads the polar-conditioned h_dec (v3 default)",
    )
    ap.add_argument(
        "--no-stop-uses-polar-cond",
        dest="stop_uses_polar_cond",
        action="store_false",
        help="STOP head reads h directly (v4; move head keeps h_dec)",
    )
    ap.add_argument("--use-rem-dist-head", action="store_true", help="Add rem_dist_head(h) regressing log1p(remaining GT path m) (v4)")
    ap.add_argument("--rem-dist-weight", type=float, default=0.5)
    ap.add_argument("--stop-label-smoothing", type=float, default=0.0, help="Smooth binary STOP targets to [eps, 1-eps] (v4: 0.05)")
    ap.add_argument("--stop-decision-mode", type=str, default="prob", choices=["prob", "rem_dist", "prob_or_rem_dist"])
    ap.add_argument("--stop-rem-dist-m", type=float, default=1.0)
    ap.add_argument(
        "--val-every",
        type=int,
        default=0,
        help="Open-loop validation every N steps on the --exclude-scenes (train_cal_dev) episodes; 0 = off (v4: 250)",
    )
    ap.add_argument("--val-max-samples", type=int, default=0, help="Fixed-seed validation subsample size (0 = all frames)")
    ap.add_argument(
        "--action-class-weights",
        type=str,
        default="none",
        help="Optional per-class CE weights: 'none', 'auto' (capped inv-sqrt freq), or 4 comma floats",
    )
    ap.add_argument("--action-weight-cap", type=float, default=4.0, help="Max ratio vs majority class for --action-class-weights auto")
    ap.add_argument(
        "--drop-prev-action",
        action="store_true",
        help="Mask proprio[..., 4:8] (prev_action_onehot) to 0 in train & rollout to prevent causal-confusion absorbing traps",
    )
    ap.add_argument(
        "--proprio-mode",
        type=str,
        default="none",
        choices=["none", "heading_only", "full"],
        help="Admissible proprioception mode: 'none' (default, zero simulator state), 'heading_only' (drop dx/dz), or 'full'",
    )
    ap.add_argument(
        "--drop-sim-xy",
        action="store_true",
        help="Drop simulator dx_start/dz_start (downgrades --proprio-mode full -> heading_only; keeps 'none' as 'none')",
    )
    ap.add_argument(
        "--stop-oversample-prob",
        type=float,
        default=0.0,
        help="If >0 (e.g. 0.10), oversample STOP steps to target sampling probability without distorting turn vs forward ratios",
    )
    ap.add_argument("--trainable-scope", type=str, default="full", choices=["full", "top_taps", "head_only"])
    ap.add_argument(
        "--freeze-qwen-vision",
        action="store_true",
        help="Keep base Qwen3.5 vision encoder/merger frozen (while allowing any installed Vision LoRA adapters to train)",
    )
    ap.add_argument("--gradient-checkpointing", action="store_true")
    ap.add_argument("--lm-lr", type=float, default=2e-5)
    ap.add_argument("--frontend-lr", type=float, default=5e-5, help="Spatial-V2 Arm C frontend learning rate")
    ap.add_argument("--head-lr", type=float, default=2e-4)
    ap.add_argument("--weight-decay", type=float, default=0.01)
    ap.add_argument("--warmup-steps", type=int, default=50)
    ap.add_argument("--grad-clip", type=float, default=1.0)
    ap.add_argument("--num-workers", type=int, default=2, help="DataLoader workers (v4 launchers pass 0: no /dev/shm use)")
    ap.add_argument("--gcs-best-dst", type=str, default=None,
                    help="Optional GCS RUN prefix (gs://.../<run>): after every new best export rank 0 uploads an immutable "
                         "snapshot to a fresh <run>/best_snapshots/step_<N>_<uid>/ (exact listed files, remote set check, READY "
                         "marker last), then <run>/best_bundle_pointer.json unless the published pointer is better or newer, "
                         "and metrics.jsonl to <run>/metrics_live.jsonl")
    ap.add_argument("--gcs-best-timeout-s", type=float, default=300.0, help="Budget for one mid-run best_bundle GCS sync")
    ap.add_argument("--seed", type=int, default=17)
    ap.add_argument("--save-every", type=int, default=500)
    ap.add_argument("--verify-cold-reload", action="store_true")
    ap.add_argument("--tiny", action="store_true")

    # FSDP2 (shared by qwen35 N0/N1 and spatial_v2 V2) + Spatial-V2 serving options
    ap.add_argument("--sharding", type=str, default="none", choices=["none", "fsdp2"])
    ap.add_argument(
        "--fast-deltanet-backend",
        type=str,
        default="reference",
        choices=["reference", "solve_triangular", "triton_fwdsub"],
    )
    ap.add_argument("--action-exit-layer", type=int, default=24, help="Inference early-exit layer stored in Spatial-V2 bundle")
    ap.add_argument("--init-spatial-gate", type=float, default=0.1, help="Initial spatial_gate when attaching FactorizedNavActionHead")

    # DeepSpeed ZeRO-3 integration for Orchard 4x H100 (N0/N1)
    ap.add_argument("--deepspeed", type=str, default="", help="Path to DeepSpeed ZeRO-3 JSON config")
    ap.add_argument("--local_rank", type=int, default=-1)
    args = ap.parse_args(argv)
    # An explicit CLI --stop-threshold is a decoding instruction that must survive a cold reload of the bundle.
    args.stop_threshold_explicit = args.stop_threshold is not None
    if args.stop_threshold is None:
        args.stop_threshold = 0.5
    if not (0.0 <= float(args.stop_threshold) <= 1.0):
        ap.error(f"--stop-threshold must be in [0, 1], got {args.stop_threshold}")
    if args.gcs_best_dst:
        try:
            args.gcs_best_dst = check_gcs_best_dst(args.gcs_best_dst)
        except ValueError as e:
            ap.error(str(e))
    return args


def main() -> None:
    args = parse_args()
    crash_info = configure_crash_diagnostics_and_sharing(args.num_workers)
    use_s2_bridge = bool(args.spatial_v2_bundle) or (args.backbone_type == "spatial_v2")
    if args.spatial_v2_bundle:
        args.backbone_type = "spatial_v2"
        if not args.init_ckpt:
            args.init_ckpt = args.spatial_v2_bundle
    if not args.tiny and not args.init_ckpt and not args.spatial_v2_bundle:
        raise ValueError("Must pass --init-ckpt or --spatial-v2-bundle (or --tiny for unit tests).")
    if args.sharding == "fsdp2" and args.deepspeed:
        raise ValueError("Cannot combine --sharding fsdp2 with --deepspeed.")
    if use_s2_bridge and args.fast_deltanet_backend == "triton_fwdsub":
        raise ValueError("--fast-deltanet-backend triton_fwdsub is inference-only; use 'reference' or 'solve_triangular' for training.")

    use_ds = bool(args.deepspeed)
    use_fsdp2 = args.sharding == "fsdp2"
    if args.val_every < 0:
        raise ValueError("--val-every must be >= 0")
    if args.val_every > 0 and use_ds:
        raise ValueError("--val-every is supported with --sharding fsdp2 / none, not --deepspeed")
    if args.stop_radius_m < 0.0:
        raise ValueError("--stop-radius-m must be >= 0")
    if not (0.0 <= args.stop_label_smoothing < 0.5):
        raise ValueError("--stop-label-smoothing must be in [0, 0.5)")
    if args.stop_decision_mode != "prob" and not args.use_rem_dist_head:
        raise ValueError(f"--stop-decision-mode {args.stop_decision_mode} requires --use-rem-dist-head")
    if args.init_nav_bundle and (use_s2_bridge or args.deepspeed):
        raise ValueError("--init-nav-bundle supports N0/N1 Qwen3.5 policies under FSDP2 / single rank only")

    rank = int(os.environ.get("RANK", "0"))
    world_size = int(os.environ.get("WORLD_SIZE", "1"))
    local_rank = int(os.environ.get("LOCAL_RANK", str(max(args.local_rank, 0))))
    if world_size > 1 and args.sharding == "none" and not use_ds:
        # Unsharded ranks keep independent optimizers (no gradient sync) and race on the same best_bundle/*.tmp.
        raise ValueError("Multi-rank training requires --sharding fsdp2 (or deepspeed); --sharding none is single-rank only")
    is_main = rank == 0
    is_dist = world_size > 1
    initialized_dist_here = False

    seed_everything(args.seed)

    if torch.cuda.is_available():
        torch.cuda.set_device(local_rank if is_dist else 0)
        device = torch.device("cuda", local_rank if is_dist else 0)
    else:
        device = torch.device("cpu")

    if use_ds:
        import deepspeed

        deepspeed.init_distributed(timeout=DIST_PG_TIMEOUT)
    elif (is_dist or (use_fsdp2 and "MASTER_ADDR" in os.environ)) and not dist.is_initialized():
        backend = "nccl" if torch.cuda.is_available() else "gloo"
        init_default_process_group(backend)
        initialized_dist_here = True

    args.out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Build dataset with hard scene-leakage exclusion guard
    need_action_labels = bool(
        args.balanced_batch_quota or args.stop_oversample_prob > 0.0 or args.recovery_shard_dir or args.stop_radius_m > 0.0
    )
    excluded_scenes_list: List[str] = []
    blocked_scenes: List[str] = []
    if args.synthetic_data:
        dataset = SyntheticCausalNavDataset(
            num_samples=max(64, args.steps * args.batch_size * args.grad_accum),
            history_frames=args.history_frames,
            image_size=args.image_size,
            seed=args.seed,
        )
        dataset_scenes = ["synthetic_scene"]
    else:
        if not args.shard_dir:
            raise ValueError("Must pass --shard-dir for real R2R-CE training (or --synthetic-data for tests).")
        blocked_scenes = get_blocked_eval_scenes(args.split_manifest)
        # Filter out held-out train_cal_dev scenes via allowed_scenes while keeping eval splits strictly blocked
        allowed_scenes, excluded_scenes_list = filter_excluded_scenes(args.shard_dir, args.exclude_scenes)
        extra_dirs = [args.recovery_shard_dir] if args.recovery_shard_dir else None
        onpolicy_dirs = [d for d in args.onpolicy_shard_dirs.split(",") if d.strip()]
        if onpolicy_dirs:
            # nav_v5: the five frozen train_cal_dev scenes are always held out, and the canonical split manifest's
            # evaluation scenes are always blocked, whatever --exclude-scenes says.
            frozen_cal = {"1lxtfkjw3ql", "5q7pvuzziya", "7y3srwle3va", "vfuaq6m2qom", "vlzqgdo317f"}
            if allowed_scenes is None or not frozen_cal <= {s.casefold() for s in excluded_scenes_list}:
                raise ValueError("--onpolicy-shard-dirs needs all five train_cal_dev scenes in --exclude-scenes")
            if not blocked_scenes:
                raise ValueError("--onpolicy-shard-dirs needs the canonical --split-manifest (evaluation scene blocklist)")
        dataset = R2RCETrajectoryDataset(
            shard_dir=args.shard_dir,
            history_frames=args.history_frames,
            image_size=args.image_size,
            history_mode=args.history_mode,
            allowed_scenes=allowed_scenes,
            blocked_scenes=blocked_scenes,
            extra_shard_dirs=extra_dirs,
            load_action_labels=need_action_labels,
            stop_radius_m=args.stop_radius_m,
            onpolicy_shard_dirs=onpolicy_dirs or None,
        )
        dataset_scenes = sorted({ep["scene"] for ep in dataset.episodes})

    # 1b. Held-out open-loop validation set: ONLY the --exclude-scenes (train_cal_dev) episodes of the main shards
    val_dataset = None
    val_indices: List[int] = []
    if args.val_every > 0:
        if args.synthetic_data or not excluded_scenes_list:
            raise ValueError("--val-every > 0 needs real --shard-dir data and a non-empty --exclude-scenes held-out set")
        val_dataset = R2RCETrajectoryDataset(
            shard_dir=args.shard_dir,
            history_frames=args.history_frames,
            image_size=args.image_size,
            history_mode=args.history_mode,
            allowed_scenes=excluded_scenes_list,
            blocked_scenes=blocked_scenes,
            extra_shard_dirs=None,
            load_action_labels=True,
            stop_radius_m=VAL_NEAR_STOP_RADIUS_M,
        )
        val_scenes = sorted({str(ep["scene"]) for ep in val_dataset.episodes})
        overlap = sorted({x.casefold() for x in val_scenes} & {x.casefold() for x in dataset_scenes})
        if overlap:
            raise RuntimeError(f"Validation scenes overlap training scenes: {overlap}")
        if len(val_dataset) == 0:
            raise RuntimeError(f"No validation frames for excluded scenes {excluded_scenes_list} in {args.shard_dir}")
        val_indices = select_val_indices(len(val_dataset), args.val_max_samples, seed=0)

    action_class_weights_t, action_class_weights_info = compute_action_class_weights(
        args.action_class_weights,
        dataset,
        weight_cap=args.action_weight_cap,
    )
    if args.balanced_batch_quota and action_class_weights_t is not None:
        raise ValueError("Do not combine --balanced-batch-quota with --action-class-weights (avoid double reweighting).")
    if action_class_weights_t is not None:
        action_class_weights_t = action_class_weights_t.to(device=device, dtype=torch.float32)

    gen = torch.Generator()
    gen.manual_seed(args.seed + rank * 1009)
    stop_oversample_info: Optional[Dict[str, object]] = None
    balanced_quota_info: Optional[Dict[str, object]] = None

    if args.balanced_batch_quota:
        quota = [int(x.strip()) for x in args.balanced_batch_quota.split(",") if x.strip()]
        if hasattr(dataset, "sample_actions") and len(dataset.sample_actions) == len(dataset):
            s_actions = dataset.sample_actions
            s_rec = dataset.sample_is_recovery
        else:
            s_actions = [int(dataset[i]["action_gt"]) for i in range(len(dataset))]
            s_rec = [False] * len(dataset)
        s_stop_flags: Optional[List[bool]] = None
        if args.stop_radius_m > 0.0:
            flags = getattr(dataset, "sample_stop_flags", None)
            if flags is not None and len(flags) == len(dataset):
                s_stop_flags = list(flags)
            else:
                s_stop_flags = [float(dataset[i]["stop_target"]) > 0.5 for i in range(len(dataset))]
        onp_flags = list(getattr(dataset, "sample_is_onpolicy", []) or [])
        n_onp = int(sum(onp_flags))
        if args.onpolicy_shard_dirs.strip() and n_onp == 0:
            raise RuntimeError("--onpolicy-shard-dirs given but no usable on-policy state was loaded")
        if n_onp:
            # nav_v5: on-policy samples form the dataset tail; the v4 quota sampler sees only the demonstration prefix.
            n_demo = len(dataset) - n_onp
            if len(onp_flags) != len(dataset) or any(onp_flags[:n_demo]) or not all(onp_flags[n_demo:]):
                raise RuntimeError("on-policy samples must form the tail of the dataset")
            s_actions, s_rec = list(s_actions)[:n_demo], list(s_rec)[:n_demo]
            if s_stop_flags is not None:
                s_stop_flags = s_stop_flags[:n_demo]
            demo_per_step = args.batch_size * args.grad_accum - int(round(args.batch_size * args.onpolicy_batch_frac)) * args.grad_accum
            q_sum = sum(quota)
            base_steps = (args.steps + 2) * demo_per_step // q_sum + 2
        sampler = BalancedQuotaStepSampler(
            sample_actions=s_actions,
            sample_is_recovery=s_rec,
            quota=quota,
            num_steps=(base_steps if n_onp else args.steps + 2),
            step_samples_per_rank=args.batch_size * args.grad_accum,
            recovery_mix_frac=args.recovery_mix_frac if args.recovery_shard_dir else 0.0,
            seed=args.seed,
            rank=rank,
            sample_stop_flags=s_stop_flags,
        )
        quota_sampler = sampler
        onpolicy_info = None
        if n_onp:
            sampler = OnPolicyMixStepSampler(
                quota_sampler, list(range(n_demo, len(dataset))), num_steps=args.steps + 2,
                batch_size=args.batch_size, grad_accum=args.grad_accum, frac=args.onpolicy_batch_frac,
                seed=args.seed, rank=rank,
            )
            onp_stop = int(sum(1 for i in range(n_demo, len(dataset)) if dataset.sample_stop_flags[i]))
            onp_acts = np.bincount(np.asarray(dataset.sample_actions[n_demo:], dtype=np.int64), minlength=NUM_ACTIONS)
            onpolicy_info = {
                "onpolicy_shard_dirs": [d for d in args.onpolicy_shard_dirs.split(",") if d.strip()],
                "onpolicy_states": n_onp, "demo_samples": n_demo,
                "onpolicy_episodes": int(sum(1 for e in dataset.episodes if e.get("_is_onpolicy"))),
                "onpolicy_stop_target_states": onp_stop,
                "onpolicy_follower_actions": {ACTION_NAMES[i]: int(onp_acts[i]) for i in range(NUM_ACTIONS)},
                "onpolicy_batch_frac": float(args.onpolicy_batch_frac),
                "per_microbatch": {"demo": sampler.n_demo, "onpolicy": sampler.n_onp},
            }
        balanced_quota_info = {
            "stop_bucket": "soft_stop_target" if s_stop_flags is not None else "terminal_action_0",
            "stop_radius_m": float(args.stop_radius_m),
            "quota": {ACTION_NAMES[i]: int(quota[i]) for i in range(NUM_ACTIONS)},
            "recovery_shard_dir": args.recovery_shard_dir or None,
            "recovery_mix_frac": float(args.recovery_mix_frac) if args.recovery_shard_dir else 0.0,
            "main_bucket_sizes": {ACTION_NAMES[i]: int(len(quota_sampler.main_buckets[i])) for i in range(NUM_ACTIONS)},
            "recovery_bucket_sizes": {ACTION_NAMES[i]: int(len(quota_sampler.rec_buckets[i])) for i in range(NUM_ACTIONS)},
            "onpolicy": onpolicy_info,
        }
    elif args.stop_oversample_prob > 0.0:
        p_target = float(args.stop_oversample_prob)
        if not (0.0 < p_target < 0.5):
            raise ValueError(f"--stop-oversample-prob must be in (0, 0.5), got {p_target}")
        if hasattr(dataset, "sample_actions") and len(dataset.sample_actions) == len(dataset):
            is_stop = np.asarray(dataset.sample_actions, dtype=np.int64) == 0
        else:
            is_stop = np.array([int(dataset[i]["action_gt"]) == 0 for i in range(len(dataset))], dtype=np.bool_)
        n_stop = int(is_stop.sum())
        n_other = int(len(is_stop) - n_stop)
        if n_stop > 0 and n_other > 0:
            w_stop = p_target / float(n_stop)
            w_other = (1.0 - p_target) / float(n_other)
            sample_w = np.where(is_stop, w_stop, w_other)
            num_draw = max(len(dataset) // max(world_size, 1), args.batch_size * args.grad_accum)
            sampler = WeightedRandomSampler(
                weights=torch.from_numpy(sample_w.astype(np.float64)),
                num_samples=num_draw,
                replacement=True,
                generator=gen,
            )
            stop_oversample_info = {
                "target_stop_prob": p_target,
                "natural_stop_prob": round(n_stop / float(len(is_stop)), 6),
                "n_stop_samples": n_stop,
                "n_total_samples": int(len(is_stop)),
                "effective_stop_boost": round((w_stop / w_other), 3),
            }
        else:
            sampler = DistributedSampler(dataset, num_replicas=world_size, rank=rank, shuffle=True, seed=args.seed) if world_size > 1 else None
    else:
        sampler = DistributedSampler(dataset, num_replicas=world_size, rank=rank, shuffle=True, seed=args.seed) if world_size > 1 else None
    if any(getattr(dataset, "sample_is_onpolicy", []) or []) and not args.balanced_batch_quota:
        raise ValueError("--onpolicy-shard-dirs needs --balanced-batch-quota (the on-policy mix sampler wraps it)")

    loader = DataLoader(
        dataset,
        batch_size=args.batch_size,
        shuffle=(sampler is None),
        sampler=sampler,
        num_workers=args.num_workers,
        collate_fn=nav_collate_fn,
        drop_last=True,
        pin_memory=torch.cuda.is_available(),
        generator=gen if sampler is None else None,
    )

    # 2. Build policy from frozen-lineage base checkpoint (`N0`, `N1`) or sealed `Spatial-V2` bundle (`V2`)
    effective_proprio_mode = args.proprio_mode
    if args.drop_sim_xy and effective_proprio_mode == "full":
        effective_proprio_mode = "heading_only"

    if use_s2_bridge:
        from spatial_v2_nav_bridge import SpatialV2NavConfig, SpatialV2NavPolicy

        effective_proprio_mode = "none"
        args.factorized_stop_head = True
        args.subgoal_cond_move = True
        args.drop_prev_action = True
        # Under FSDP2, load FP32 master weights so MixedPrecisionPolicy(param_dtype=bf16) keeps exact AdamW updates!
        param_dtype = torch.float32 if (use_fsdp2 or not torch.cuda.is_available()) else torch.bfloat16
        s2_bundle_src = args.spatial_v2_bundle or args.init_ckpt
        s2_cfg = SpatialV2NavConfig(
            arm_name=args.arm,
            spatial_v2_bundle=s2_bundle_src,
            history_frames=args.history_frames,
            history_mode=args.history_mode,
            image_size=args.image_size,
            proprio_mode="none",
            drop_prev_action=True,
            factorized_stop_head=True,
            subgoal_cond_move=True,
            native_spatial_conditioning=True,
            use_aux_polar=not args.no_aux_polar,
            aux_polar_weight=0.0 if args.no_aux_polar else args.aux_polar_weight,
            stop_threshold=args.stop_threshold,
            action_exit_layer=args.action_exit_layer,
            fast_deltanet_backend=args.fast_deltanet_backend,
            detach_backbone=False,
            freeze_qwen_vision=bool(args.freeze_qwen_vision),
            tiny=args.tiny,
            stop_uses_polar_cond=False,  # structural: Spatial-V2 always computes stop_head(h)
            use_rem_dist_head=bool(args.use_rem_dist_head),
            rem_dist_weight=float(args.rem_dist_weight),
            stop_label_smoothing=float(args.stop_label_smoothing),
            stop_radius_m=float(args.stop_radius_m),
            stop_decision_mode=str(args.stop_decision_mode),
            stop_rem_dist_m=float(args.stop_rem_dist_m),
            stop_threshold_explicit=bool(args.stop_threshold_explicit),
        )
        policy, _s2_meta = SpatialV2NavPolicy.from_sealed_bundle(
            bundle_dir=s2_bundle_src,
            cfg=s2_cfg,
            device="cpu" if use_fsdp2 else device,
            param_dtype=param_dtype,
            gradient_checkpointing=args.gradient_checkpointing,
            init_spatial_gate=args.init_spatial_gate,
            offline=True,
            verify_sha256=True,
        )
        param_counts = policy.set_trainable_scope(
            args.trainable_scope,
            freeze_qwen_vision=bool(args.freeze_qwen_vision),
        )
        policy.enforce_gated_deltanet_fp32()
        fp32_count, _ = policy.verify_fp32_deltanet(expected_count=EXPECTED_DELTANET_FP32_COUNT)
        if use_fsdp2:
            if not is_dist and not dist.is_initialized():
                raise RuntimeError("--sharding fsdp2 requires distributed launch (torchrun with WORLD_SIZE >= 1).")
            if device.type == "cuda":
                policy.to(device=device)
            policy.apply_fsdp2()
        else:
            policy.to(device=device)
            policy.enforce_gated_deltanet_fp32()
        # Apply per-rank RNG offset ONLY after identical model construction & FSDP2 sharding
        seed_everything(args.seed + rank)
        param_groups = policy.build_optimizer_param_groups(
            lm_lr=args.lm_lr,
            frontend_lr=args.frontend_lr,
            head_lr=args.head_lr,
            weight_decay=args.weight_decay,
        )
        ds_engine = None
        optimizer = torch.optim.AdamW(param_groups, betas=(0.9, 0.95), eps=1e-8)
    else:
        # Under FSDP2, load FP32 master weights under identical seed across all ranks so newly initialized
        # nav_head weights match before sharding and MixedPrecisionPolicy(param_dtype=bf16, reduce_dtype=fp32)
        # keeps exact FP32 AdamW updates (matching Spatial-V2 v1.1!).
        if use_fsdp2:
            param_dtype = torch.float32
        else:
            seed_everything(args.seed + rank)
            param_dtype = torch.bfloat16 if torch.cuda.is_available() else torch.float32
        cfg = NavPolicyConfig(
            backbone_type=args.backbone_type,
            arm_name=args.arm,
            init_ckpt=args.init_ckpt,
            tap_layers=DEFAULT_TAP_LAYERS,
            head_dim=args.head_dim,
            head_num_heads=args.head_num_heads,
            head_num_layers=args.head_num_layers,
            use_aux_polar=not args.no_aux_polar,
            aux_polar_weight=0.0 if args.no_aux_polar else args.aux_polar_weight,
            image_size=args.image_size,
            history_frames=args.history_frames,
            history_mode=args.history_mode,
            detach_backbone=False,
            stop_at_max_tap=True,
            drop_prev_action=args.drop_prev_action,
            proprio_mode=effective_proprio_mode,
            factorized_stop_head=args.factorized_stop_head,
            subgoal_cond_move=args.subgoal_cond_move,
            stop_threshold=args.stop_threshold,
            tiny=args.tiny,
            stop_uses_polar_cond=bool(args.stop_uses_polar_cond),
            use_rem_dist_head=bool(args.use_rem_dist_head),
            rem_dist_weight=float(args.rem_dist_weight),
            stop_label_smoothing=float(args.stop_label_smoothing),
            stop_radius_m=float(args.stop_radius_m),
            stop_decision_mode=str(args.stop_decision_mode),
            stop_rem_dist_m=float(args.stop_rem_dist_m),
            stop_threshold_explicit=bool(args.stop_threshold_explicit),
        )
        policy = Qwen35NavPolicy.from_backbone(
            cfg=cfg,
            param_dtype=param_dtype,
            gradient_checkpointing=args.gradient_checkpointing,
        )
        if args.init_nav_bundle:
            policy.enforce_gated_deltanet_fp32()
            init_bundle_info = load_init_nav_bundle(policy, args.init_nav_bundle)
            if is_main:
                print(json.dumps({"event": "init_nav_bundle", **init_bundle_info}), flush=True)
        param_counts = policy.set_trainable_scope(args.trainable_scope)
        if args.freeze_qwen_vision:
            policy.lm.model.visual.requires_grad_(False)
            param_counts = {
                "total_params": sum(p.numel() for p in policy.parameters()),
                "trainable_params": sum(p.numel() for p in policy.parameters() if p.requires_grad),
            }
        policy.enforce_gated_deltanet_fp32()
        fp32_count, _ = policy.verify_fp32_deltanet(expected_count=EXPECTED_DELTANET_FP32_COUNT)

        ds_engine = None
        optimizer = None
        if use_fsdp2:
            if not dist.is_initialized():
                raise RuntimeError("--sharding fsdp2 requires distributed launch (torchrun with WORLD_SIZE >= 1).")
            if device.type == "cuda":
                policy.to(device=device)
            apply_qwen35_fsdp2(policy)
            fp32_count, _ = policy.verify_fp32_deltanet(expected_count=EXPECTED_DELTANET_FP32_COUNT)
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
            # Apply per-rank RNG offset ONLY after identical model construction & FSDP2 sharding
            seed_everything(args.seed + rank)
            param_groups = build_optimizer_param_groups(
                policy, lm_lr=args.lm_lr, head_lr=args.head_lr, weight_decay=args.weight_decay
            )
            optimizer = torch.optim.AdamW(param_groups, betas=(0.9, 0.95), eps=1e-8)
        elif use_ds:
            import deepspeed

            param_groups = build_optimizer_param_groups(
                policy, lm_lr=args.lm_lr, head_lr=args.head_lr, weight_decay=args.weight_decay
            )
            ds_cfg = json.loads(Path(args.deepspeed).read_text(encoding="utf-8"))
            ds_cfg["train_micro_batch_size_per_gpu"] = args.batch_size
            ds_cfg["gradient_accumulation_steps"] = args.grad_accum
            ds_cfg["train_batch_size"] = args.batch_size * args.grad_accum * world_size
            ds_cfg["gradient_clipping"] = args.grad_clip
            optimizer = torch.optim.AdamW(param_groups, betas=(0.9, 0.95), eps=1e-8)
            ds_engine, optimizer, _, _ = deepspeed.initialize(
                model=policy,
                optimizer=optimizer,
                config=ds_cfg,
            )
        else:
            policy.to(device=device)
            policy.enforce_gated_deltanet_fp32()
            param_groups = build_optimizer_param_groups(
                policy, lm_lr=args.lm_lr, head_lr=args.head_lr, weight_decay=args.weight_decay
            )
            optimizer = torch.optim.AdamW(param_groups, betas=(0.9, 0.95), eps=1e-8)

    if torch.cuda.is_available():
        torch.cuda.reset_peak_memory_stats(device)
        weights_vram_gib = torch.cuda.memory_allocated(device) / (1024.0**3)
    else:
        weights_vram_gib = 0.0

    metrics_path = args.out_dir / "metrics.jsonl"
    base_lrs = [float(g["lr"]) for g in optimizer.param_groups]

    effective_freeze_qwen_vision = bool(
        args.freeze_qwen_vision or (policy.cfg.freeze_qwen_vision if use_s2_bridge else False)
    )
    v4_recipe_info: Dict[str, object] = {
        "stop_radius_m": float(policy.cfg.stop_radius_m),
        "stop_uses_polar_cond": bool(policy.cfg.stop_uses_polar_cond),
        "use_rem_dist_head": bool(policy.cfg.use_rem_dist_head),
        "rem_dist_weight": float(policy.cfg.rem_dist_weight),
        "stop_label_smoothing": float(policy.cfg.stop_label_smoothing),
        "stop_decision_mode": str(policy.cfg.stop_decision_mode),
        "stop_rem_dist_m": float(policy.cfg.stop_rem_dist_m),
    }
    if is_main:
        print(
            json.dumps(
                {
                    "event": "train_start",
                    "arm": args.arm,
                    "backbone_type": args.backbone_type,
                    "spatial_v2_bundle": args.spatial_v2_bundle or None,
                    "init_ckpt": args.init_ckpt,
                    "sharding": args.sharding,
                    "trainable_scope": args.trainable_scope,
                    "freeze_qwen_vision": effective_freeze_qwen_vision,
                    "total_params": param_counts["total_params"],
                    "trainable_params": param_counts["trainable_params"],
                    "gated_deltanet_fp32_count": fp32_count,
                    "dataset_samples": len(dataset),
                    "dataset_scenes": len(dataset_scenes),
                    "excluded_scenes": excluded_scenes_list,
                    "history_mode": args.history_mode,
                    "drop_prev_action": bool(args.drop_prev_action),
                    "proprio_mode": effective_proprio_mode,
                    "factorized_stop_head": bool(args.factorized_stop_head),
                    "subgoal_cond_move": bool(args.subgoal_cond_move),
                    "action_exit_layer": args.action_exit_layer if use_s2_bridge else None,
                    "fast_deltanet_backend": args.fast_deltanet_backend if use_s2_bridge else None,
                    "balanced_quota": balanced_quota_info,
                    "stop_oversample": stop_oversample_info,
                    "action_class_weights": action_class_weights_info,
                    "nav_recipe_v4": v4_recipe_info,
                    "val_every": int(args.val_every),
                    "val_samples": len(val_indices),
                    "weights_vram_gib": round(weights_vram_gib, 3),
                    "deepspeed": bool(use_ds),
                    "world_size": world_size,
                    "crash_and_sharing": crash_info,
                    "gcs_best_dst": args.gcs_best_dst,
                    "disk_free_gib": disk_free_gib(),
                }
            ),
            flush=True,
        )

    best_bundle_dir = args.out_dir / "best_bundle"
    best_val_step: Optional[int] = None
    best_val_metrics: Optional[Dict[str, object]] = None
    val_history: List[Dict[str, object]] = []
    gcs_best_syncs: List[Dict[str, object]] = []

    def export_best_bundle(step_now: int, metrics_now: Dict[str, object]) -> None:
        """(Re)export `best_bundle/` in place, crash-detectably (nothing is ever deleted).

        Order: READY marker -> WRITING; weights / config / manifest (`*.tmp` -> `os.replace`); `best_val.json`;
        then `BEST_BUNDLE_READY.json` with the exact sha256 of every file, LAST. An interrupted export leaves a WRITING
        marker or hashes that no longer match, which the launchers refuse to upload.
        """
        if is_main:
            mark_best_bundle_writing(best_bundle_dir, step_now)
        if dist.is_initialized():
            dist.barrier()
        meta = {
            "arm": args.arm,
            "best_val_step": int(step_now),
            "best_val_metrics": metrics_now,
            "trainable_scope": args.trainable_scope,
            "sharding": args.sharding,
        }
        if use_s2_bridge:
            policy.export_consolidated_bundle(  # type: ignore[union-attr]
                best_bundle_dir,
                metrics={"step": int(step_now), **{k: v for k, v in metrics_now.items() if v is not None}},
                is_dist=is_dist,
                sharding=args.sharding,
                rank=rank,
                extra_metadata=meta,
                optimizer_steps=int(step_now),
            )
        elif use_fsdp2:
            full_sd_best = gather_qwen35_fsdp2_state_dict(policy)  # type: ignore[arg-type]
            if is_main:
                export_qwen35_bundle_from_state_dict(
                    policy_cfg=policy.cfg,  # type: ignore[union-attr]
                    lm_config=copy.deepcopy(policy.lm.config),  # type: ignore[union-attr]
                    tokenizer=policy.tokenizer,  # type: ignore[union-attr]
                    full_sd=full_sd_best,
                    out_dir=best_bundle_dir,
                    export_dtype=torch.bfloat16 if device.type == "cuda" else torch.float32,
                    extra_meta=meta,
                )
            del full_sd_best
        else:
            policy.enforce_gated_deltanet_fp32()  # type: ignore[union-attr]
            save_nav_policy_bundle(policy, best_bundle_dir, extra_meta=meta)  # type: ignore[arg-type]
        if is_main:
            best_bundle_dir.mkdir(parents=True, exist_ok=True)
            _atomic_write_text(
                best_bundle_dir / "best_val.json",
                json.dumps({"best_val_step": int(step_now), "best_val_metrics": metrics_now}, indent=2) + "\n",
                tmp_dir=best_bundle_dir.parent,
            )
            write_best_bundle_ready(best_bundle_dir, step_now, float(metrics_now["val_composite_score"]))
            if args.gcs_best_dst:
                # Rank 0 only, before the barrier; one bounded budget (kill on timeout) so a stuck GCS call cannot hang.
                gcs_best_syncs.append(
                    gcs_sync_best_bundle(best_bundle_dir, args.gcs_best_dst, step_now, metrics_path, args.gcs_best_timeout_s)
                )
        if dist.is_initialized():
            dist.barrier()
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

    # 3. Training loop
    policy.train()
    if ds_engine is not None:
        ds_engine.train()

    data_iter = iter(loader)
    epoch = 0
    step_logs: List[dict] = []
    nonfinite_steps = 0
    conf_all = np.zeros((NUM_ACTIONS, NUM_ACTIONS), dtype=np.int64)
    conf_last_q = np.zeros((NUM_ACTIONS, NUM_ACTIONS), dtype=np.int64)
    conf_win = np.zeros((NUM_ACTIONS, NUM_ACTIONS), dtype=np.int64)
    last_q_start = int(0.75 * args.steps)
    t_train_start = time.time()

    for step in range(1, args.steps + 1):
        t_step = time.time()
        lr_mult = cosine_lr_multiplier(step - 1, args.warmup_steps, args.steps)
        for g, blr in zip(optimizer.param_groups, base_lrs):
            g["lr"] = blr * lr_mult

        if ds_engine is None:
            optimizer.zero_grad(set_to_none=True)

        acc_loss = 0.0
        acc_act_loss = 0.0
        acc_pol_loss = 0.0
        acc_rem_loss = 0.0
        acc_correct = 0
        acc_total = 0
        step_gt_counts = [0] * NUM_ACTIONS
        step_pred_counts = [0] * NUM_ACTIONS

        for micro in range(args.grad_accum):
            try:
                batch = next(data_iter)
            except StopIteration:
                epoch += 1
                if sampler is not None and hasattr(sampler, "set_epoch"):
                    sampler.set_epoch(epoch)
                data_iter = iter(loader)
                batch = next(data_iter)

            if ds_engine is not None:
                out = ds_engine(
                    rgb_history=batch["rgb_history"],
                    frame_mask=batch["frame_mask"],
                    instructions=batch["instructions"],
                    proprio=batch["proprio"],
                    action_gt=batch["action_gt"],
                    aux_polar_gt=batch["aux_polar_gt"],
                    polar_valid=batch["polar_valid"],
                    action_class_weights=action_class_weights_t,
                    stop_target=batch["stop_target"],
                    rem_dist_gt=batch["rem_dist_gt"],
                    rem_dist_valid=batch["rem_dist_valid"],
                )
                loss = out["loss"]
                ds_engine.backward(loss)
                ds_engine.step()
            else:
                with torch.autocast(
                    device_type=device.type,
                    dtype=torch.bfloat16,
                    enabled=(device.type == "cuda"),
                ):
                    out = policy(
                        rgb_history=batch["rgb_history"],
                        frame_mask=batch["frame_mask"],
                        instructions=batch["instructions"],
                        proprio=batch["proprio"],
                        action_gt=batch["action_gt"],
                        aux_polar_gt=batch["aux_polar_gt"],
                        polar_valid=batch["polar_valid"],
                        action_class_weights=action_class_weights_t,
                        stop_target=batch["stop_target"],
                        rem_dist_gt=batch["rem_dist_gt"],
                        rem_dist_valid=batch["rem_dist_valid"],
                    )
                    loss = out["loss"]
                (loss / float(args.grad_accum)).backward()

            loss_val = float(loss.detach().float().item())
            act_val = float(out["action_loss"].detach().float().item())
            pol_val = float(out["polar_loss"].detach().float().item())
            rem_l = out.get("rem_dist_loss")
            rem_val = float(rem_l.detach().float().item()) if isinstance(rem_l, torch.Tensor) else 0.0
            if not (math.isfinite(loss_val) and math.isfinite(act_val) and math.isfinite(pol_val)):
                nonfinite_steps += 1
                raise RuntimeError(
                    f"Non-finite loss detected at step={step} micro={micro}: "
                    f"loss={loss_val}, act={act_val}, polar={pol_val}"
                )

            if args.factorized_stop_head and out.get("stop_logit") is not None and out.get("move_logits") is not None:
                stop_p = torch.sigmoid(out["stop_logit"].detach().float().cpu())
                move_p = 1 + out["move_logits"].detach().argmax(dim=-1).cpu()
                preds = torch.where(stop_p >= float(args.stop_threshold), torch.zeros_like(move_p), move_p)
            else:
                preds = out["action_logits"].detach().argmax(dim=-1).cpu()
            targets = batch["action_gt"].cpu()
            for gt_i, pr_i in zip(targets.tolist(), preds.tolist()):
                conf_all[gt_i, pr_i] += 1
                conf_win[gt_i, pr_i] += 1
                if step > last_q_start:
                    conf_last_q[gt_i, pr_i] += 1
                step_gt_counts[gt_i] += 1
                step_pred_counts[pr_i] += 1
            acc_correct += int((preds == targets).sum().item())
            acc_total += int(targets.numel())
            acc_loss += loss_val / float(args.grad_accum)
            acc_act_loss += act_val / float(args.grad_accum)
            acc_pol_loss += pol_val / float(args.grad_accum)
            acc_rem_loss += rem_val / float(args.grad_accum)

        if ds_engine is None:
            grad_norm = float(
                torch.nn.utils.clip_grad_norm_(
                    [p for p in policy.parameters() if p.requires_grad and p.grad is not None],
                    args.grad_clip,
                ).item()
            )
            if not math.isfinite(grad_norm):
                nonfinite_steps += 1
                raise RuntimeError(f"Non-finite grad_norm={grad_norm} at step={step}")
            pre_step_checksums = policy.s2.snapshot_subsystem_checksums() if use_s2_bridge else None
            optimizer.step()
            if use_s2_bridge:
                policy.s2.optimizer_steps = step
                assert pre_step_checksums is not None
                policy.s2.record_trained_subsystems_delta(pre_step_checksums, is_dist=is_dist, device=device)
            if not use_fsdp2:
                policy.enforce_gated_deltanet_fp32()
        else:
            grad_norm = float(ds_engine.get_global_grad_norm() or 0.0)

        dt_step = time.time() - t_step
        peak_vram_gib = torch.cuda.max_memory_allocated(device) / (1024.0**3) if torch.cuda.is_available() else 0.0
        rec = {
            "step": step,
            "loss": round(acc_loss, 5),
            "action_loss": round(acc_act_loss, 5),
            "polar_loss": round(acc_pol_loss, 5),
            "rem_dist_loss": round(acc_rem_loss, 5),
            "train_acc": round(acc_correct / max(acc_total, 1), 4),
            "gt_counts": step_gt_counts,
            "pred_counts": step_pred_counts,
            "grad_norm": round(grad_norm, 4),
            "lr_head": optimizer.param_groups[-1]["lr"],
            "step_s": round(dt_step, 3),
            "peak_vram_gib": round(peak_vram_gib, 3),
        }
        step_logs.append(rec)
        if is_main:
            with metrics_path.open("a", encoding="utf-8") as mf:
                mf.write(json.dumps(rec) + "\n")
            print(f"[step {step}/{args.steps}] " + json.dumps(rec), flush=True)
            if step % 50 == 0 or step == args.steps:
                win_sum = summarize_confusion(conf_win)
                print(
                    f"[window_confusion step={step}] " + json.dumps(win_sum),
                    flush=True,
                )
                conf_win.fill(0)

        # 3b. Held-out train_cal_dev open-loop validation on ALL ranks + best-checkpoint export (zero deletions)
        if val_dataset is not None and (step % args.val_every == 0 or step == args.steps):
            t_val = time.time()
            val_metrics = run_open_loop_validation(
                policy,
                val_dataset,
                val_indices,
                batch_size=args.batch_size,
                rank=rank,
                world_size=world_size,
                device=device,
            )
            decision: List[object] = [None]
            if is_main:
                assert val_metrics is not None
                is_best = select_is_best(val_metrics, best_val_metrics)
                decision = [{"is_best": bool(is_best), "metrics": val_metrics}]
            if dist.is_initialized() and world_size > 1:
                dist.broadcast_object_list(decision, src=0)
            dec = decision[0]
            assert isinstance(dec, dict)
            if dec["is_best"]:
                export_best_bundle(step, dec["metrics"])  # collective under FSDP2: every rank calls it
                best_val_step = step
                best_val_metrics = dict(dec["metrics"])
            val_rec = {
                "event": "val",
                "step": step,
                **dec["metrics"],
                "is_best": bool(dec["is_best"]),
                "best_val_step": best_val_step,
                "val_s": round(time.time() - t_val, 2),
                "disk_free_gib": disk_free_gib(),
            }
            val_history.append(val_rec)
            if is_main:
                with metrics_path.open("a", encoding="utf-8") as mf:
                    mf.write(json.dumps(val_rec) + "\n")
                print(f"[val step={step}] " + json.dumps(val_rec), flush=True)

    # 4. Export consolidated offline single-checkpoint bundle (capturing pre-export logits before export when verifying)
    if ds_engine is None:
        del optimizer
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

    final_bundle_dir = args.out_dir / "final_bundle"
    bundle_manifest: Optional[dict] = None
    qwen35_fsdp2_export_sd: Optional[Dict[str, torch.Tensor]] = None
    qwen35_fsdp2_lm_cfg: Optional[object] = None
    qwen35_fsdp2_tokenizer: Optional[object] = None
    qwen35_fsdp2_export_dtype: torch.dtype = torch.bfloat16 if device.type == "cuda" else torch.float32

    s2_probe_batch: Optional[Dict[str, object]] = None
    s2_reload_dtype: torch.dtype = torch.bfloat16 if device.type == "cuda" else torch.float32
    s2_pre_logits: Optional[torch.Tensor] = None
    s2_pre_stop: Optional[torch.Tensor] = None
    s2_pre_polar: Optional[torch.Tensor] = None
    s2_pre_ref: Optional[Dict[str, Optional[torch.Tensor]]] = None

    if use_s2_bridge:
        if args.verify_cold_reload and ds_engine is None:
            from spatial_v2_nav_bridge import SpatialV2NavPolicy, gather_s2_fsdp2_state_dict

            policy.s2.nav_v1_cfg.stop_threshold = float(policy.cfg.stop_threshold)
            policy.s2.serving_cfg.action_exit_layer = policy.cfg.action_exit_layer
            policy.s2.fast_deltanet_cfg.backend = policy.cfg.fast_deltanet_backend  # type: ignore[assignment]

            if is_main:
                s2_probe_batch = nav_collate_fn([dataset[0]])

            if use_fsdp2:
                # Gather unsharded FP32 weights across ALL ranks BEFORE export and compute pre-export reference logits on rank 0
                pre_export_sd = gather_s2_fsdp2_state_dict(policy)
                if is_main:
                    assert s2_probe_batch is not None
                    ref_pol = SpatialV2NavPolicy.from_state_dict(
                        s2_cfg_dict=policy.s2.export_config_dict(),
                        nav_cfg=policy.cfg,
                        tokenizer=policy.tokenizer,
                        state_dict=pre_export_sd,
                        device=device,
                        param_dtype=s2_reload_dtype,
                    )
                    ref_pol.eval()
                    with torch.no_grad(), torch.autocast(
                        device_type=device.type,
                        dtype=torch.bfloat16,
                        enabled=(device.type == "cuda"),
                    ):
                        pre_out = ref_pol(
                            rgb_history=s2_probe_batch["rgb_history"],
                            frame_mask=s2_probe_batch["frame_mask"],
                            instructions=s2_probe_batch["instructions"],
                            proprio=s2_probe_batch["proprio"],
                        )
                    s2_pre_logits = pre_out["action_logits"].detach().float().cpu()
                    s2_pre_stop = pre_out["stop_logit"].detach().float().cpu()
                    s2_pre_polar = pre_out["aux_polar"].detach().float().cpu() if pre_out["aux_polar"] is not None else None
                    s2_pre_ref = _out_to_cpu(pre_out)
                    del ref_pol
                    if torch.cuda.is_available():
                        torch.cuda.empty_cache()
                del pre_export_sd
                if dist.is_initialized():
                    dist.barrier()
            else:
                s2_reload_dtype = param_dtype
                if is_main:
                    assert s2_probe_batch is not None
                    policy.eval()
                    with torch.no_grad(), torch.autocast(
                        device_type=device.type,
                        dtype=torch.bfloat16,
                        enabled=(device.type == "cuda"),
                    ):
                        pre_out = policy(
                            rgb_history=s2_probe_batch["rgb_history"],
                            frame_mask=s2_probe_batch["frame_mask"],
                            instructions=s2_probe_batch["instructions"],
                            proprio=s2_probe_batch["proprio"],
                        )
                    s2_pre_logits = pre_out["action_logits"].detach().float().cpu()
                    s2_pre_stop = pre_out["stop_logit"].detach().float().cpu()
                    s2_pre_polar = pre_out["aux_polar"].detach().float().cpu() if pre_out["aux_polar"] is not None else None
                    s2_pre_ref = _out_to_cpu(pre_out)

        bundle_manifest = policy.export_consolidated_bundle(
            final_bundle_dir,
            metrics=step_logs[-1] if step_logs else {},
            is_dist=is_dist,
            sharding=args.sharding,
            rank=rank,
            extra_metadata={
                "arm": args.arm,
                "steps": args.steps,
                "trainable_scope": args.trainable_scope,
                "freeze_qwen_vision": bool(policy.cfg.freeze_qwen_vision),
                "final_loss": step_logs[-1]["loss"] if step_logs else None,
            },
            optimizer_steps=args.steps,
        )
        if dist.is_initialized():
            dist.barrier()
    elif ds_engine is not None:
        state_dict_16 = ds_engine._zero3_consolidated_16bit_state_dict()
        if is_main and state_dict_16 is not None:
            # Load consolidated weights into CPU copy for clean single-bundle export with fp32 DeltaNet
            policy_cpu = Qwen35NavPolicy.from_backbone(
                cfg=cfg,
                param_dtype=torch.bfloat16,
                gradient_checkpointing=False,
            )
            policy_cpu.load_state_dict(state_dict_16, strict=True)
            policy_cpu.enforce_gated_deltanet_fp32()
            bundle_manifest = save_nav_policy_bundle(
                policy_cpu,
                final_bundle_dir,
                extra_meta={
                    "arm": args.arm,
                    "steps": args.steps,
                    "final_loss": step_logs[-1]["loss"] if step_logs else None,
                },
            )
        if dist.is_initialized():
            dist.barrier()
    elif use_fsdp2:
        policy.verify_fp32_deltanet(expected_count=EXPECTED_DELTANET_FP32_COUNT)
        full_sd = gather_qwen35_fsdp2_state_dict(policy)
        if is_main:
            qwen35_fsdp2_lm_cfg = copy.deepcopy(policy.lm.config)
            qwen35_fsdp2_tokenizer = policy.tokenizer
            bundle_manifest, qwen35_fsdp2_export_sd = export_qwen35_bundle_from_state_dict(
                policy_cfg=policy.cfg,
                lm_config=qwen35_fsdp2_lm_cfg,
                tokenizer=qwen35_fsdp2_tokenizer,
                full_sd=full_sd,
                out_dir=final_bundle_dir,
                export_dtype=qwen35_fsdp2_export_dtype,
                extra_meta={
                    "arm": args.arm,
                    "steps": args.steps,
                    "trainable_scope": args.trainable_scope,
                    "sharding": args.sharding,
                    "final_loss": step_logs[-1]["loss"] if step_logs else None,
                },
            )
        del full_sd
        if dist.is_initialized():
            dist.barrier()
    else:
        policy.enforce_gated_deltanet_fp32()
        policy.verify_fp32_deltanet(expected_count=EXPECTED_DELTANET_FP32_COUNT)
        bundle_manifest = save_nav_policy_bundle(
            policy,
            final_bundle_dir,
            extra_meta={
                "arm": args.arm,
                "steps": args.steps,
                "trainable_scope": args.trainable_scope,
                "final_loss": step_logs[-1]["loss"] if step_logs else None,
            },
        )

    # 5. Optional post-export cold-reload numerical parity check (verifies 0-teacher offline reload)
    if (use_s2_bridge or use_fsdp2) and args.verify_cold_reload and ds_engine is None:
        # Free live training model symmetrically on all ranks so rank 0 has full VRAM for isolated cold reload
        del policy
        if torch.cuda.is_available():
            torch.cuda.empty_cache()

    cold_reload_receipt: Optional[dict] = None
    if is_main and args.verify_cold_reload and ds_engine is None:
        if use_s2_bridge:
            from spatial_v2_nav_bridge import SpatialV2NavPolicy

            assert s2_probe_batch is not None and s2_pre_logits is not None and s2_pre_stop is not None
            reloaded, rel_meta = SpatialV2NavPolicy.load_bundle(
                final_bundle_dir,
                device=device,
                param_dtype=s2_reload_dtype,
                offline=True,
                verify_sha256=True,
                allow_untrained_nav_head=(args.steps == 0),
            )
            reloaded.eval()
            with torch.no_grad(), torch.autocast(
                device_type=device.type,
                dtype=torch.bfloat16,
                enabled=(device.type == "cuda"),
            ):
                rel_out = reloaded(
                    rgb_history=s2_probe_batch["rgb_history"],
                    frame_mask=s2_probe_batch["frame_mask"],
                    instructions=s2_probe_batch["instructions"],
                    proprio=s2_probe_batch["proprio"],
                )
            rel_logits = rel_out["action_logits"].detach().float().cpu()
            rel_stop = rel_out["stop_logit"].detach().float().cpu()
            rel_polar = rel_out["aux_polar"].detach().float().cpu() if rel_out["aux_polar"] is not None else None
            assert s2_pre_ref is not None
            s2_diffs = parity_max_abs_diffs(s2_pre_ref, _out_to_cpu(rel_out))
            del reloaded
            if torch.cuda.is_available():
                torch.cuda.empty_cache()

            logits_max_diff = float((s2_pre_logits - rel_logits).abs().max().item())
            stop_max_diff = float((s2_pre_stop - rel_stop).abs().max().item())
            polar_max_diff = (
                float((s2_pre_polar - rel_polar).abs().max().item())
                if (s2_pre_polar is not None and rel_polar is not None)
                else 0.0
            )
            tol = 1e-5
            from spatial_v2_nav_bridge import safetensors_storage_dtypes, summarize_storage_dtype

            _fb_cfg_p = Path(final_bundle_dir) / "model_config.json"
            _fb_cfg = json.loads(_fb_cfg_p.read_text(encoding="utf-8")) if _fb_cfg_p.is_file() else {}
            _fb_manifest_p = Path(final_bundle_dir) / "dtype_manifest.json"
            _fb_weights = Path(final_bundle_dir) / (
                json.loads(_fb_manifest_p.read_text(encoding="utf-8")).get("weights_file", "model_consolidated.safetensors")
                if _fb_manifest_p.is_file() else "model_consolidated.safetensors"
            )
            _storage_counts = safetensors_storage_dtypes(_fb_weights) if _fb_weights.is_file() else {}
            cold_reload_receipt = {
                "passed": (
                    bool(torch.isfinite(rel_logits).all().item())
                    and bool(torch.isfinite(rel_stop).all().item())
                    and int(rel_meta["verified_fp32_count"]) == EXPECTED_DELTANET_FP32_COUNT
                    and logits_max_diff < tol
                    and stop_max_diff < tol
                    and polar_max_diff < tol
                    and parity_ok(s2_diffs, tol)
                ),
                "verified_fp32_count": int(rel_meta["verified_fp32_count"]),
                "nav_head_trained": bool(rel_meta.get("nav_head_trained", False)),
                "logits_max_abs_diff": logits_max_diff,
                "stop_max_abs_diff": stop_max_diff,
                "polar_max_abs_diff": polar_max_diff,
                "move_max_abs_diff": s2_diffs["move_max_abs_diff"],
                "rem_dist_max_abs_diff": s2_diffs["rem_dist_max_abs_diff"],
                "parity_tolerance": tol,
                "export_dtype": str(s2_reload_dtype),  # legacy key: the reload/parity compute dtype
                "compute_dtype": str(s2_reload_dtype).replace("torch.", ""),
                "weight_storage_dtype": summarize_storage_dtype(_storage_counts),
                "weight_storage_dtype_counts": _storage_counts,
                "da3_metric_exported": bool(_fb_cfg.get("da3_metric_exported", False)),
                "ref_logits": s2_pre_logits[0].tolist(),
                "rel_logits": rel_logits[0].tolist(),
            }
            if not cold_reload_receipt["passed"]:
                raise RuntimeError(f"Spatial-V2 pre/post-export cold-reload parity check failed: {cold_reload_receipt}")
        elif use_fsdp2:
            # Under FSDP2 for Qwen35NavPolicy: compare in-memory gathered full weights vs cold-reloaded bundle on rank 0
            assert bundle_manifest is not None
            assert qwen35_fsdp2_export_sd is not None
            assert qwen35_fsdp2_lm_cfg is not None
            assert qwen35_fsdp2_tokenizer is not None

            weights_path = final_bundle_dir / str(bundle_manifest["weights_file"])
            actual_sha = _sha256_file(weights_path)
            if actual_sha != str(bundle_manifest["weights_sha256"]):
                raise RuntimeError(
                    f"Cold-reload SHA256 mismatch for {weights_path}: {actual_sha} != {bundle_manifest['weights_sha256']}"
                )

            probe_batch = nav_collate_fn([dataset[0]])
            ref_policy = _build_qwen35_from_state_dict(
                policy_cfg=cfg,
                lm_config=qwen35_fsdp2_lm_cfg,
                tokenizer=qwen35_fsdp2_tokenizer,
                state_dict=qwen35_fsdp2_export_sd,
                device=device,
                param_dtype=qwen35_fsdp2_export_dtype,
            )
            ref_policy.eval()
            with torch.no_grad(), torch.autocast(
                device_type=device.type,
                dtype=torch.bfloat16,
                enabled=(device.type == "cuda"),
            ):
                ref_out = ref_policy(
                    rgb_history=probe_batch["rgb_history"],
                    frame_mask=probe_batch["frame_mask"],
                    instructions=probe_batch["instructions"],
                    proprio=probe_batch["proprio"],
                )
            ref_logits = ref_out["action_logits"].detach().float().cpu()
            ref_polar = ref_out["aux_polar"].detach().float().cpu() if ref_out["aux_polar"] is not None else None
            ref_all = _out_to_cpu(ref_out)
            del ref_policy
            qwen35_fsdp2_export_sd = None
            if torch.cuda.is_available():
                torch.cuda.empty_cache()

            reloaded, rel_meta = load_nav_policy_bundle(
                final_bundle_dir,
                device=device,
                param_dtype=qwen35_fsdp2_export_dtype,
            )
            reloaded.eval()
            with torch.no_grad(), torch.autocast(
                device_type=device.type,
                dtype=torch.bfloat16,
                enabled=(device.type == "cuda"),
            ):
                rel_out = reloaded(
                    rgb_history=probe_batch["rgb_history"],
                    frame_mask=probe_batch["frame_mask"],
                    instructions=probe_batch["instructions"],
                    proprio=probe_batch["proprio"],
                )
            rel_logits = rel_out["action_logits"].detach().float().cpu()
            rel_polar = rel_out["aux_polar"].detach().float().cpu() if rel_out["aux_polar"] is not None else None
            q_diffs = parity_max_abs_diffs(ref_all, _out_to_cpu(rel_out))
            del reloaded
            if torch.cuda.is_available():
                torch.cuda.empty_cache()

            logits_max_diff = float((ref_logits - rel_logits).abs().max().item())
            polar_max_diff = (
                float((ref_polar - rel_polar).abs().max().item())
                if (ref_polar is not None and rel_polar is not None)
                else 0.0
            )
            cold_reload_receipt = {
                "passed": (
                    bool(torch.isfinite(rel_logits).all().item())
                    and int(rel_meta["verified_fp32_count"]) == EXPECTED_DELTANET_FP32_COUNT
                    and logits_max_diff < 1e-6
                    and polar_max_diff < 1e-6
                    and parity_ok(q_diffs, 1e-6)
                ),
                "verified_fp32_count": int(rel_meta["verified_fp32_count"]),
                "logits_max_abs_diff": logits_max_diff,
                "polar_max_abs_diff": polar_max_diff,
                "stop_max_abs_diff": q_diffs["stop_max_abs_diff"],
                "move_max_abs_diff": q_diffs["move_max_abs_diff"],
                "rem_dist_max_abs_diff": q_diffs["rem_dist_max_abs_diff"],
                "export_dtype": str(qwen35_fsdp2_export_dtype),
                "ref_logits": ref_logits[0].tolist(),
                "rel_logits": rel_logits[0].tolist(),
            }
            if not cold_reload_receipt["passed"]:
                raise RuntimeError(f"FSDP2 Qwen35 cold-reload parity check failed: {cold_reload_receipt}")
        else:
            policy.eval()
            probe_batch = nav_collate_fn([dataset[0]])
            with torch.no_grad(), torch.autocast(
                device_type=device.type,
                dtype=torch.bfloat16,
                enabled=(device.type == "cuda"),
            ):
                ref_out = policy(
                    rgb_history=probe_batch["rgb_history"],
                    frame_mask=probe_batch["frame_mask"],
                    instructions=probe_batch["instructions"],
                    proprio=probe_batch["proprio"],
                )
            ref_logits = ref_out["action_logits"].detach().float().cpu()
            ref_polar = ref_out["aux_polar"].detach().float().cpu() if ref_out["aux_polar"] is not None else None
            ref_all = _out_to_cpu(ref_out)

            # Free live training model before cold reload to prove cold start & keep VRAM low
            del policy
            if torch.cuda.is_available():
                torch.cuda.empty_cache()

            reloaded, rel_meta = load_nav_policy_bundle(final_bundle_dir, device=device, param_dtype=param_dtype)
            reloaded.eval()
            with torch.no_grad(), torch.autocast(
                device_type=device.type,
                dtype=torch.bfloat16,
                enabled=(device.type == "cuda"),
            ):
                rel_out = reloaded(
                    rgb_history=probe_batch["rgb_history"],
                    frame_mask=probe_batch["frame_mask"],
                    instructions=probe_batch["instructions"],
                    proprio=probe_batch["proprio"],
                )
            rel_logits = rel_out["action_logits"].detach().float().cpu()
            rel_polar = rel_out["aux_polar"].detach().float().cpu() if rel_out["aux_polar"] is not None else None
            sp_diffs = parity_max_abs_diffs(ref_all, _out_to_cpu(rel_out))
            logits_max_diff = float((ref_logits - rel_logits).abs().max().item())
            polar_max_diff = (
                float((ref_polar - rel_polar).abs().max().item())
                if (ref_polar is not None and rel_polar is not None)
                else 0.0
            )
            cold_reload_receipt = {
                "passed": logits_max_diff <= 1e-2 and polar_max_diff <= 1e-2 and parity_ok(sp_diffs, 1e-2),
                "verified_fp32_count": int(rel_meta["verified_fp32_count"]),
                "logits_max_abs_diff": logits_max_diff,
                "polar_max_abs_diff": polar_max_diff,
                "stop_max_abs_diff": sp_diffs["stop_max_abs_diff"],
                "move_max_abs_diff": sp_diffs["move_max_abs_diff"],
                "rem_dist_max_abs_diff": sp_diffs["rem_dist_max_abs_diff"],
                "ref_logits": ref_logits[0].tolist(),
                "rel_logits": rel_logits[0].tolist(),
            }
            if not cold_reload_receipt["passed"]:
                raise RuntimeError(f"Cold-reload parity check failed: {cold_reload_receipt}")

    if is_main:
        per_class_all = summarize_confusion(conf_all)
        per_class_last_q = summarize_confusion(conf_last_q)
        summary = {
            "status": "TRAIN_COMPLETE",
            "arm": args.arm,
            "backbone_type": args.backbone_type,
            "spatial_v2_bundle": args.spatial_v2_bundle or None,
            "init_ckpt": args.init_ckpt,
            "sharding": args.sharding,
            "trainable_scope": args.trainable_scope,
            "freeze_qwen_vision": effective_freeze_qwen_vision,
            "steps": args.steps,
            "batch_size": args.batch_size,
            "grad_accum": args.grad_accum,
            "world_size": world_size,
            "global_batch_size": args.batch_size * args.grad_accum * world_size,
            "lm_lr": args.lm_lr,
            "frontend_lr": args.frontend_lr if use_s2_bridge else None,
            "head_lr": args.head_lr,
            "aux_polar_weight": 0.0 if args.no_aux_polar else args.aux_polar_weight,
            "history_mode": args.history_mode,
            "drop_prev_action": bool(args.drop_prev_action),
            "proprio_mode": effective_proprio_mode,
            "factorized_stop_head": bool(args.factorized_stop_head),
            "subgoal_cond_move": bool(args.subgoal_cond_move),
            "stop_threshold": float(args.stop_threshold),
            "stop_threshold_explicit": bool(args.stop_threshold_explicit),
            "action_exit_layer": args.action_exit_layer if use_s2_bridge else None,
            "fast_deltanet_backend": args.fast_deltanet_backend if use_s2_bridge else None,
            "balanced_quota": balanced_quota_info,
            "stop_oversample": stop_oversample_info,
            "action_class_weights": action_class_weights_info,
            "excluded_scenes": excluded_scenes_list,
            "nav_recipe_v4": v4_recipe_info,
            "val_every": int(args.val_every),
            "val_samples": len(val_indices),
            "best_val_step": best_val_step,
            "best_val_metrics": best_val_metrics,
            "best_bundle_dir": str(best_bundle_dir) if best_val_step is not None else None,
            "val_history": val_history,
            "crash_and_sharing": crash_info,
            "gcs_best_dst": args.gcs_best_dst,
            "gcs_best_syncs": gcs_best_syncs,
            "seed": args.seed,
            "nonfinite_steps": nonfinite_steps,
            "total_params": param_counts["total_params"],
            "trainable_params": param_counts["trainable_params"],
            "gated_deltanet_fp32_count": fp32_count,
            "weights_vram_gib": round(weights_vram_gib, 3),
            "peak_vram_gib": max((r["peak_vram_gib"] for r in step_logs), default=0.0),
            "mean_step_s": round(float(np.mean([r["step_s"] for r in step_logs])), 3) if step_logs else 0.0,
            "first_loss": step_logs[0]["loss"] if step_logs else None,
            "final_loss": step_logs[-1]["loss"] if step_logs else None,
            "last_quarter_mean_loss": round(float(np.mean([r["loss"] for r in step_logs[last_q_start:]])), 5)
            if step_logs[last_q_start:]
            else None,
            "last_quarter_mean_action_loss": round(
                float(np.mean([r["action_loss"] for r in step_logs[last_q_start:]])), 5
            )
            if step_logs[last_q_start:]
            else None,
            "last_quarter_mean_rem_dist_loss": round(
                float(np.mean([r.get("rem_dist_loss", 0.0) for r in step_logs[last_q_start:]])), 5
            )
            if step_logs[last_q_start:]
            else None,
            "last_quarter_mean_polar_loss": round(
                float(np.mean([r["polar_loss"] for r in step_logs[last_q_start:]])), 5
            )
            if step_logs[last_q_start:]
            else None,
            "per_class_metrics_all": per_class_all,
            "per_class_metrics_last_quarter": per_class_last_q,
            "elapsed_s": round(time.time() - t_train_start, 2),
            "bundle_dir": str(final_bundle_dir),
            "bundle_sha256": bundle_manifest.get("weights_sha256") if bundle_manifest else None,
            "bundle_bytes": bundle_manifest.get("weights_bytes") if bundle_manifest else None,
            "cold_reload_receipt": cold_reload_receipt,
        }
        (args.out_dir / "run_summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
        (args.out_dir / "TRAIN_COMPLETE").write_text("ok\n", encoding="utf-8")
        print("[TRAIN_COMPLETE] " + json.dumps(summary, indent=2), flush=True)

    if initialized_dist_here and dist.is_initialized():
        dist.barrier()
        dist.destroy_process_group()


if __name__ == "__main__":
    main()
