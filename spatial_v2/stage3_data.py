"""Spatial-V2 Stage-3 zero-tool QA SFT data.

Streams:
  1. `Stage3ZeroToolQADataset`: row-indexed E05 v2 zero-tool QA (one item per verified row, encoded
     strictly from `(prompt, gt_solver.canonical_answer)` by `encode_e05_student_qa`) on its exact K1
     capture join, with optional paired GaugeTwins.
  2. Geometry/grounding replay: K1 geometry-only captures (+ `stage1b_mask_targets` QMG supervision)
     mixed with Habitat Multi-FOV and Dyn4D clips through `MultiStreamStage2Dataset`.
  3. `Stage3MixedDataset`: exact `replay_frac` (default `0.25`) epoch-seeded interleave of 1 and 2.

Every emitted sample passes `assert_zero_tool_sample` (no `<tool_obs>` / `<tool_response>` markup in
`input_ids` or supervised labels) and carries the full AuxSlotReadout target schema
(`native_slots.AUX_SLOT_TARGET_KEYS`), invalid by default, so all ranks share one key set.
Aux targets come from `gt_solver` training labels only; they never enter model inputs.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch
from torch.utils.data import Dataset

from .native_slots import AUX_SLOT_TARGET_KEYS
from .stage2_data import (
    DeterministicTraceTokenizer,
    Stage2SpatialDataset,
    assert_no_tool_telemetry,
    build_synthetic_stage2_batch,
    collate_stage2_batch,
    encode_e05_student_qa,
)

TOOL_MARKERS: Tuple[str, ...] = ("<tool_obs>", "</tool_obs>", "<tool_response>", "</tool_response>")

_DIST_OPS = frozenset({"surface_gap", "surface_gap_disambig", "ego_polar_cam_k", "camera_motion"})
_SIZE_OPS = frozenset({"obb_size", "relative_size"})
_COUNT_OPS = frozenset({"count_3d_instances"})


class ZeroToolViolation(ValueError):
    """Raised when a Stage-3 student sequence carries tool-observation markup."""


def _marker_token_seqs(tokenizer: Any) -> List[List[int]]:
    seqs: List[List[int]] = []
    if tokenizer is None or not hasattr(tokenizer, "encode"):
        return seqs
    for m in TOOL_MARKERS:
        ids = [int(x) for x in tokenizer.encode(m, add_special_tokens=False)]
        if ids:
            seqs.append(ids)
    return seqs


def _contains_subseq(hay: Sequence[int], needle: Sequence[int]) -> bool:
    n = len(needle)
    if n == 0 or n > len(hay):
        return False
    first = needle[0]
    for i in range(len(hay) - n + 1):
        if hay[i] == first and list(hay[i : i + n]) == list(needle):
            return True
    return False


def assert_zero_tool_ids(
    input_ids: torch.Tensor,
    attention_mask: Optional[torch.Tensor],
    tokenizer: Any,
    labels: Optional[torch.Tensor] = None,
    where: str = "stage3_sample",
) -> None:
    """Fail closed if `<tool_obs>` / `<tool_response>` markup appears in valid input ids or supervised labels.

    Checks marker token-id subsequences (works for the surrogate tokenizer) and, when the tokenizer can
    decode, the decoded text of both the full valid sequence and the supervised (`labels != -100`) tokens.
    """
    ids = input_ids.reshape(-1).tolist()
    if attention_mask is not None:
        am = attention_mask.reshape(-1).tolist()
        ids = [t for t, a in zip(ids, am) if int(a) != 0]
    sup: List[int] = []
    if labels is not None:
        sup = [int(t) for t in labels.reshape(-1).tolist() if int(t) != -100]
    for seq in _marker_token_seqs(tokenizer):
        if _contains_subseq(ids, seq) or _contains_subseq(sup, seq):
            raise ZeroToolViolation(f"Tool-observation marker token ids {seq} present in {where}; failing closed!")
    if tokenizer is not None and hasattr(tokenizer, "decode") and not isinstance(tokenizer, DeterministicTraceTokenizer):
        for name, seq_ids in (("input_ids", ids), ("labels", sup)):
            if not seq_ids:
                continue
            text = str(tokenizer.decode(seq_ids, skip_special_tokens=False))
            for m in TOOL_MARKERS:
                if m in text:
                    raise ZeroToolViolation(f"Tool-observation marker {m!r} decoded from {where}.{name}; failing closed!")


def assert_zero_tool_sample(sample: Dict[str, Any], tokenizer: Any) -> None:
    """Zero `<tool_obs>` assertion for one collated-or-single Stage-3 sample (pairs are checked per member)."""
    if sample.get("__gauge_twin_pair__") is True:
        assert_zero_tool_sample(sample["original"], tokenizer)
        assert_zero_tool_sample(sample["twin"], tokenizer)
        return
    ids = sample["input_ids"]
    am = sample.get("attention_mask")
    lbl = sample.get("labels")
    assert torch.is_tensor(ids)
    if ids.ndim == 2:
        for b in range(ids.shape[0]):
            assert_zero_tool_ids(
                ids[b],
                am[b] if torch.is_tensor(am) else None,
                tokenizer,
                labels=lbl[b] if torch.is_tensor(lbl) else None,
                where=f"stage3_sample[{b}]",
            )
        return
    assert_zero_tool_ids(
        ids,
        am if torch.is_tensor(am) else None,
        tokenizer,
        labels=lbl if torch.is_tensor(lbl) else None,
    )


def assert_zero_tool_row(row: Dict[str, Any]) -> None:
    """Static zero-tool check of the two row fields the student ever sees (prompt, canonical answer)."""
    gt = row.get("gt_solver")
    if not isinstance(gt, dict):
        raise ZeroToolViolation(f"E05 v2 row {row.get('row_id')!r} lacks gt_solver")
    for field, text in (("prompt", row.get("prompt")), ("canonical_answer", gt.get("canonical_answer"))):
        s = str(text)
        for m in TOOL_MARKERS:
            if m in s:
                raise ZeroToolViolation(f"Marker {m!r} in E05 v2 row {row.get('row_id')!r}.{field}")
        assert_no_tool_telemetry(s.strip(), field_name=f"e05_v2.{field}")


# ---------------------------------------------------------------------------
# AuxSlotReadout targets (training labels only)
# ---------------------------------------------------------------------------


def empty_aux_slot_targets() -> Dict[str, torch.Tensor]:
    """Full AuxSlotReadout schema with every task invalid."""
    out: Dict[str, torch.Tensor] = {}
    for task, (t_key, v_key) in AUX_SLOT_TARGET_KEYS.items():
        out[t_key] = torch.zeros((2,) if task in ("chiral", "yaw") else (), dtype=torch.float32)
        out[v_key] = torch.tensor(False, dtype=torch.bool)
    return out


def _finite(x: Any) -> Optional[float]:
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def derive_aux_slot_targets(row: Optional[Dict[str, Any]]) -> Dict[str, torch.Tensor]:
    """Map an E05 v2 `gt_solver` dict onto AuxSlotReadout targets.

    `bearing_deg` -> chiral `(cos, sin)`; `yaw_deg` -> yaw `(cos, sin)`; `raw_m` -> `log1p` distance for
    distance/motion ops or `log1p` principal extent for size ops; `count_3d_instances` -> `log1p(count)`.
    """
    out = empty_aux_slot_targets()
    if not row:
        return out
    gt = row.get("gt_solver")
    if not isinstance(gt, dict):
        return out
    op = str(gt.get("op", ""))
    bearing = _finite(gt.get("bearing_deg"))
    if bearing is not None:
        r = math.radians(bearing)
        out["aux_chiral_cossin"] = torch.tensor([math.cos(r), math.sin(r)], dtype=torch.float32)
        out["aux_chiral_valid"] = torch.tensor(True)
    yaw = _finite(gt.get("yaw_deg"))
    if yaw is not None:
        r = math.radians(yaw)
        out["aux_yaw_cossin"] = torch.tensor([math.cos(r), math.sin(r)], dtype=torch.float32)
        out["aux_yaw_valid"] = torch.tensor(True)
    raw_m = _finite(gt.get("raw_m"))
    if raw_m is not None and raw_m >= 0.0:
        if op in _DIST_OPS:
            out["aux_log_dist"] = torch.tensor(math.log1p(raw_m), dtype=torch.float32)
            out["aux_dist_valid"] = torch.tensor(True)
        elif op in _SIZE_OPS:
            out["aux_log_size"] = torch.tensor(math.log1p(raw_m), dtype=torch.float32)
            out["aux_size_valid"] = torch.tensor(True)
    if op in _COUNT_OPS:
        cnt = _finite(gt.get("exact_val"))
        if cnt is not None and cnt >= 0.0:
            out["aux_log1p_count"] = torch.tensor(math.log1p(cnt), dtype=torch.float32)
            out["aux_count_valid"] = torch.tensor(True)
    return out


def adapt_aux_targets_to_twin(targets: Dict[str, torch.Tensor], mode: str) -> Dict[str, torch.Tensor]:
    """GaugeTwin target transport: metric distance/size/count are invariant under every twin mode;
    bearing/yaw stay for `intrinsics`/`reference_change`, flip `sin` under `mirror`, and are
    invalidated under `reversal` (view-order reversal re-labels the prompt's frame references)."""
    out = {k: v.clone() for k, v in targets.items()}
    if mode == "mirror":
        for t_key in ("aux_chiral_cossin", "aux_yaw_cossin"):
            out[t_key] = out[t_key] * torch.tensor([1.0, -1.0])
    elif mode == "reversal":
        for t_key, v_key in (("aux_chiral_cossin", "aux_chiral_valid"), ("aux_yaw_cossin", "aux_yaw_valid")):
            out[t_key] = torch.zeros_like(out[t_key])
            out[v_key] = torch.tensor(False)
    return out


def _attach(sample: Dict[str, Any], targets: Dict[str, torch.Tensor], stream: str, row_id: str) -> Dict[str, Any]:
    sample.update({k: v.clone() for k, v in targets.items()})
    sample["stage3_stream"] = stream
    sample["stage3_row_id"] = row_id
    return sample


# ---------------------------------------------------------------------------
# Datasets
# ---------------------------------------------------------------------------


class Stage3ZeroToolQADataset(Stage2SpatialDataset):
    """Row-indexed E05 v2 zero-tool QA on exact K1 capture joins (`len == #verified v2 rows`)."""

    def __init__(self, *args: Any, expected_matched_rows: Optional[int] = None, **kwargs: Any) -> None:
        kwargs.setdefault("split", "train")
        super().__init__(*args, **kwargs)
        if self.e05_by_scene:
            n_legacy = sum(len(v) for v in self.e05_by_scene.values())
            raise ZeroToolViolation(
                f"{n_legacy} non-v2 (multi-turn tool-trace) E05 rows joined; Stage-3 admits E05 v2 zero-tool rows only."
            )
        self.qa_index: List[Tuple[int, int]] = []
        for cap_idx, rec in enumerate(self.records):
            for j, (row, _cf0) in enumerate(self.verified_e05_v2_by_scene.get(rec.canonical, [])):
                assert_zero_tool_row(row)
                self.qa_index.append((cap_idx, j))
        if expected_matched_rows is not None and int(expected_matched_rows) > 0:
            if len(self.qa_index) != int(expected_matched_rows):
                raise RuntimeError(
                    f"Stage-3 E05 v2 zero-tool join matched {len(self.qa_index)} rows != expected "
                    f"{int(expected_matched_rows)} (join_stats={self.join_stats}); failing closed."
                )
        if not self.qa_index:
            raise RuntimeError(f"Stage-3 QA stream is empty (join_stats={self.join_stats}); failing closed.")

    def __len__(self) -> int:
        return len(self.qa_index)

    def __getitem__(self, idx: int) -> Dict[str, Any]:
        cap_idx, j = self.qa_index[idx]
        rec = self.records[cap_idx]
        full = self.verified_e05_v2_by_scene
        row, cf0 = full[rec.canonical][j]
        # Pin the candidate list to this row so the parent's capture-level selector joins exactly it.
        self.verified_e05_v2_by_scene = {rec.canonical: [(row, cf0)]}
        try:
            item = super().__getitem__(cap_idx)
        finally:
            self.verified_e05_v2_by_scene = full
        row_id = str(row.get("row_id", f"{rec.canonical}#{j}"))
        targets = derive_aux_slot_targets(row)
        members = [item["original"], item["twin"]] if item.get("__gauge_twin_pair__") is True else [item]
        for m in members:
            if not bool(m["has_lm_target"]):
                raise RuntimeError(
                    f"E05 v2 row {row_id!r} fell back to geometry-only on capture {rec.canonical!r}; failing closed."
                )
            mode = str(m.get("gauge_twin_mode", "original"))
            _attach(m, targets if mode == "original" else adapt_aux_targets_to_twin(targets, mode), "qa", row_id)
        assert_zero_tool_sample(item, self.tokenizer)
        return item


class Stage3MixedDataset(Dataset):
    """Exact-fraction epoch-seeded interleave of zero-tool QA and geometry/grounding replay.

    `len = ceil(n_qa / (1 - replay_frac))`; every epoch visits every QA row once and draws
    `len - n_qa` replay items (cycling a fresh permutation of the replay stream).
    """

    def __init__(
        self,
        qa_ds: Dataset,
        replay_ds: Optional[Dataset] = None,
        replay_frac: float = 0.25,
        seed: int = 20261129,
    ) -> None:
        super().__init__()
        if not 0.0 <= float(replay_frac) < 1.0:
            raise ValueError(f"replay_frac must be in [0, 1), got {replay_frac}")
        self.qa_ds = qa_ds
        self.replay_ds = replay_ds if (replay_ds is not None and float(replay_frac) > 0.0) else None
        self.replay_frac = float(replay_frac) if self.replay_ds is not None else 0.0
        self.seed = int(seed)
        self.epoch = 0
        self.tokenizer = getattr(qa_ds, "tokenizer", None)
        self.join_stats = getattr(qa_ds, "join_stats", {})
        # One QMG tensor schema across every stream (FSDP2: identical key sets on all ranks).
        streams: List[Any] = [qa_ds]
        if self.replay_ds is not None:
            streams.append(self.replay_ds)
            for child in ("k1_ds", "hab_ds", "dyn4d_ds"):
                c = getattr(self.replay_ds, child, None)
                if c is not None:
                    streams.append(c)
        any_qmg = any(bool(getattr(s, "emit_qmg_schema", False)) for s in streams)
        for s in streams:
            if hasattr(s, "emit_qmg_schema"):
                s.emit_qmg_schema = any_qmg
        self.emit_qmg_schema = any_qmg
        n_qa = len(qa_ds)  # type: ignore[arg-type]
        self.n_qa = int(n_qa)
        self.n_total = int(math.ceil(n_qa / (1.0 - self.replay_frac))) if self.replay_ds is not None else int(n_qa)
        self.n_replay = self.n_total - self.n_qa
        self.schedule: List[Tuple[str, int]] = []
        self.set_epoch(0)

    def set_epoch(self, epoch: int) -> None:
        self.epoch = int(epoch)
        for s in (self.qa_ds, self.replay_ds):
            if s is not None and hasattr(s, "set_epoch"):
                s.set_epoch(self.epoch)
        rng = np.random.default_rng(self.seed + 7919 * self.epoch)
        items: List[Tuple[str, int]] = [("qa", int(i)) for i in rng.permutation(self.n_qa).tolist()]
        if self.replay_ds is not None and self.n_replay > 0:
            n_rep_src = len(self.replay_ds)  # type: ignore[arg-type]
            order = rng.permutation(n_rep_src)
            items.extend(("replay", int(order[i % n_rep_src])) for i in range(self.n_replay))
        perm = rng.permutation(len(items))
        self.schedule = [items[int(i)] for i in perm.tolist()]

    def stream_summary(self) -> Dict[str, Any]:
        n_rep = sum(1 for s, _ in self.schedule if s == "replay")
        return {
            "total_epoch_samples": len(self.schedule),
            "qa": len(self.schedule) - n_rep,
            "replay": n_rep,
            "replay_frac_effective": (n_rep / max(1, len(self.schedule))),
            "emit_qmg_schema": self.emit_qmg_schema,
        }

    def __len__(self) -> int:
        return len(self.schedule)

    def __getitem__(self, idx: int) -> Dict[str, Any]:
        stream, j = self.schedule[idx]
        if stream == "qa":
            return self.qa_ds[j]
        assert self.replay_ds is not None
        item = self.replay_ds[j]
        members = [item["original"], item["twin"]] if item.get("__gauge_twin_pair__") is True else [item]
        for m in members:
            _attach(m, empty_aux_slot_targets(), "replay", str(m.get("capture_id", f"replay#{j}")))
        assert_zero_tool_sample(item, self.tokenizer)
        return item


def collate_stage3_batch(items: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """`collate_stage2_batch` over the tensor keys shared by every (flattened) item."""
    flat: List[Dict[str, Any]] = []
    for it in items:
        if it.get("__gauge_twin_pair__") is True:
            flat.extend([it["original"], it["twin"]])
        else:
            flat.append(it)
    common = set(flat[0].keys())
    for it in flat[1:]:
        common &= set(it.keys())
    trimmed = [{k: v for k, v in it.items() if k in common} for it in flat]
    return collate_stage2_batch(trimmed)


def build_synthetic_stage3_batch(
    batch_size: int = 1,
    num_views: int = 2,
    grid_h: int = 8,
    grid_w: int = 8,
    seq_len: int = 64,
    vocab_size: int = 1024,
    teacher_dim: int = 64,
    seed: int = 0,
    device: Optional[torch.device] = None,
    tokenizer: Optional[Any] = None,
) -> Tuple[Dict[str, torch.Tensor], torch.Tensor]:
    """Synthetic zero-tool QA batch (`prompt -> <answer>`) with dense aux targets, for tiny/smoke runs."""
    batch, teacher = build_synthetic_stage2_batch(
        batch_size=batch_size,
        num_views=num_views,
        grid_h=grid_h,
        grid_w=grid_w,
        seq_len=seq_len,
        vocab_size=vocab_size,
        teacher_dim=teacher_dim,
        has_4d_teacher=False,
        seed=seed,
    )
    tok = tokenizer if tokenizer is not None else DeterministicTraceTokenizer(vocab_size=vocab_size)
    enc = encode_e05_student_qa(
        prompt="Facing the bucket from the table, is the desk left or right?",
        canonical_answer="left",
        tokenizer=tok,
        max_seq_len=seq_len,
        vocab_size=vocab_size,
        allow_surrogate_tokenizer=isinstance(tok, DeterministicTraceTokenizer),
        reject_truncated_answer=True,
    )
    batch["input_ids"] = enc.input_ids.unsqueeze(0).expand(batch_size, -1).clone()
    batch["attention_mask"] = enc.attention_mask.unsqueeze(0).expand(batch_size, -1).clone()
    batch["labels"] = enc.labels.unsqueeze(0).expand(batch_size, -1).clone()
    pm = enc.prompt_attention_mask if enc.prompt_attention_mask is not None else (
        (enc.attention_mask == 1) & (enc.labels == -100)
    ).long()
    batch["prompt_attention_mask"] = pm.unsqueeze(0).expand(batch_size, -1).clone()
    gen = torch.Generator(device="cpu").manual_seed(int(seed) + 17)
    for task, (t_key, v_key) in AUX_SLOT_TARGET_KEYS.items():
        if task in ("chiral", "yaw"):
            ang = torch.rand((batch_size,), generator=gen) * (2.0 * math.pi)
            batch[t_key] = torch.stack([torch.cos(ang), torch.sin(ang)], dim=-1)
        else:
            batch[t_key] = torch.rand((batch_size,), generator=gen) * 2.0
        batch[v_key] = torch.ones((batch_size,), dtype=torch.bool)
    assert_zero_tool_sample(batch, tok)
    if device is not None:
        batch = {k: v.to(device) for k, v in batch.items()}
        teacher = teacher.to(device)
    return batch, teacher


# ---------------------------------------------------------------------------
# Zero-tool eval input builder (eval_7bench_qa.py / eval_g3_gate.py contract)
# ---------------------------------------------------------------------------

_OPTION_PREFIX_RE = None


def _strip_option_prefix(opt: str) -> str:
    import re

    global _OPTION_PREFIX_RE
    if _OPTION_PREFIX_RE is None:
        _OPTION_PREFIX_RE = re.compile(r"^\s*(?:\(?[A-Za-z]\)|[A-Za-z][\.\):])\s+")
    return _OPTION_PREFIX_RE.sub("", str(opt)).strip()


def render_zero_tool_user_prefix(prompt: str, tokenizer: Any) -> str:
    """Exact training-time user prefix of `encode_e05_student_qa` (ChatML + generation prompt, empty think stub stripped)."""
    import re

    p = str(prompt).strip()
    if hasattr(tokenizer, "apply_chat_template") and getattr(tokenizer, "chat_template", None):
        prefix = str(
            tokenizer.apply_chat_template([{"role": "user", "content": p}], tokenize=False, add_generation_prompt=True)
        )
        return re.sub(r"<think>\s*(?:</think>\s*)?$", "", prefix)
    return f"<|im_start|>user\n{p}<|im_end|>\n<|im_start|>assistant\n"


def _resolve_media_path(p: str, media_root: Optional[str]) -> str:
    from pathlib import Path as _P

    pp = _P(str(p))
    if not pp.is_absolute() and media_root:
        pp = _P(media_root) / pp
    return str(pp)


def _uniform_indices(n_total: int, n_pick: int) -> List[int]:
    if n_total <= n_pick:
        return list(range(n_total))
    return [int(round(x)) for x in np.linspace(0, n_total - 1, n_pick).tolist()]


def _frames_from_video(path: str, n_anchor: int) -> List[np.ndarray]:
    """Decode `n_anchor` uniformly spaced RGB frames (uint8 HWC) with whichever decoder is installed."""
    try:
        import cv2  # type: ignore[import-not-found]

        cap = cv2.VideoCapture(path)
        n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        frames: List[np.ndarray] = []
        for fi in _uniform_indices(max(n, 1), n_anchor):
            cap.set(cv2.CAP_PROP_POS_FRAMES, fi)
            ok, fr = cap.read()
            if ok:
                frames.append(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB))
        cap.release()
        if frames:
            return frames
    except ImportError:
        pass
    try:
        import decord  # type: ignore[import-not-found]

        vr = decord.VideoReader(path)
        return [vr[i].asnumpy() for i in _uniform_indices(len(vr), n_anchor)]
    except ImportError:
        pass
    from torchvision.io import read_video  # type: ignore[import-not-found]

    vid, _, _ = read_video(path, pts_unit="sec", output_format="THWC")
    return [vid[i].numpy() for i in _uniform_indices(int(vid.shape[0]), n_anchor)]


def _rgb_arrays_to_tensor(
    frames: Sequence[np.ndarray], height: int, width: int, mean: Tuple[float, float, float], std: Tuple[float, float, float]
) -> torch.Tensor:
    """Same PIL `BILINEAR` (antialiased on downscale) resize + normalization as training `_load_rgb_tensor`."""
    from PIL import Image

    imgs = [
        np.asarray(Image.fromarray(np.asarray(f, dtype=np.uint8)).convert("RGB").resize((width, height), resample=Image.BILINEAR), dtype=np.float32) / 255.0
        for f in frames
    ]
    t = torch.from_numpy(np.stack(imgs, axis=0)).permute(0, 3, 1, 2).contiguous()
    m = torch.tensor(mean, dtype=torch.float32).view(1, 3, 1, 1)
    s = torch.tensor(std, dtype=torch.float32).view(1, 3, 1, 1)
    return (t - m) / s


def build_zero_tool_eval_inputs(
    model_input: Dict[str, Any],
    tokenizer: Any = None,
    model: Any = None,
    device: Any = "cpu",
    media_root: Optional[str] = None,
    num_views: int = 16,
    grid_hw: Optional[Tuple[int, int]] = None,
    num_anchor_frames: int = 32,
) -> Dict[str, Any]:
    """Gold-free `EvalItem.model_input` -> `model.generate_zero_tool(**kwargs)` inputs.

    Reads only `question`/`prompt`, `options`, and media (`frame_paths` / `media_paths` / `video_path`,
    top-level or under `media`, resolved against `media_root`). Samples `num_views` frames uniformly
    (videos: over a `num_anchor_frames` anchor grid, matching K1's 32 anchors), loads them with the
    training PIL bilinear resize + Qwen / ImageNet normalization, prefixes the training frame-index
    mapping, and tokenizes with the exact training ChatML user prefix. Returns `rgb_da3`, `rgb_qwen`,
    `input_ids`, `attention_mask`, `frame_indices`, `timestamps`, `view_mask`, `tokenizer`,
    `eos_token_id`, `pad_token_id` (never `max_new_tokens` / `slot_intervention_mode`).
    """
    from .data_k1_local import IMAGENET_MEAN, IMAGENET_STD, QWEN_MEAN, QWEN_STD, _load_rgb_tensor
    from .stage2_data import format_frame_index_prompt

    if tokenizer is None:
        raise ValueError("build_zero_tool_eval_inputs requires the bundle tokenizer")
    media = dict(model_input.get("media") or {})
    for k in ("frame_paths", "media_paths", "video_path", "timestamps"):
        if k in model_input and k not in media:
            media[k] = model_input[k]
    if grid_hw is None:
        grid_hw = (8, 8) if bool(getattr(model, "tiny", False)) else (20, 20)
    gh, gw = int(grid_hw[0]), int(grid_hw[1])

    paths = media.get("frame_paths") or media.get("media_paths")
    if isinstance(paths, str):
        paths = [paths]
    video = media.get("video_path")
    if paths:
        all_paths = [_resolve_media_path(p, media_root) for p in paths]
        img_paths = [p for p in all_paths if not p.lower().endswith((".mp4", ".mov", ".avi", ".mkv", ".webm"))]
        if not img_paths and all_paths:
            video, paths = all_paths[0], None
    if paths:
        sel = _uniform_indices(len(img_paths), int(num_views))
        sel_paths = [img_paths[i] for i in sel]
        rgb_q = _load_rgb_tensor(sel_paths, gh * 16, gw * 16, QWEN_MEAN, QWEN_STD)
        rgb_d = _load_rgb_tensor(sel_paths, gh * 14, gw * 14, IMAGENET_MEAN, IMAGENET_STD)
    elif video:
        frames = _frames_from_video(_resolve_media_path(str(video), media_root), int(num_anchor_frames))
        if not frames:
            raise RuntimeError(f"No frames decoded from video {video!r}")
        sel = _uniform_indices(len(frames), int(num_views))
        picked = [frames[i] for i in sel]
        rgb_q = _rgb_arrays_to_tensor(picked, gh * 16, gw * 16, QWEN_MEAN, QWEN_STD)
        rgb_d = _rgb_arrays_to_tensor(picked, gh * 14, gw * 14, IMAGENET_MEAN, IMAGENET_STD)
    else:
        raise ValueError(f"model_input has no frame_paths/media_paths/video_path (keys={sorted(model_input.keys())})")

    question = str(model_input.get("question") or model_input.get("prompt") or "").strip()
    if not question:
        raise ValueError("model_input has an empty question/prompt")
    opts = model_input.get("options")
    if opts:
        letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        question = question + "\n" + "\n".join(f"{letters[i]}. {_strip_option_prefix(o)}" for i, o in enumerate(opts))
    prompt = format_frame_index_prompt(question, sel)
    for m in TOOL_MARKERS:
        if m in prompt:
            raise ZeroToolViolation(f"Tool marker {m!r} in eval prompt")
    prefix = render_zero_tool_user_prefix(prompt, tokenizer)
    ids = [int(x) for x in tokenizer.encode(prefix, add_special_tokens=False)]

    ts_raw = media.get("timestamps")
    if isinstance(ts_raw, (list, tuple)) and len(ts_raw) >= (max(sel) + 1 if paths else 0) and paths:
        ts = torch.tensor([float(ts_raw[i]) for i in sel], dtype=torch.float32)
    else:
        ts = torch.tensor([float(i) for i in sel], dtype=torch.float32)

    dev = torch.device(device) if not isinstance(device, torch.device) else device
    p_dtype = torch.float32
    if model is not None and hasattr(model, "lm"):
        p_dtype = next(model.lm.model.visual.parameters()).dtype
    n = len(sel)
    eos = getattr(tokenizer, "eos_token_id", None)
    pad = getattr(tokenizer, "pad_token_id", None)
    return {
        "rgb_da3": rgb_d.unsqueeze(0).to(device=dev, dtype=p_dtype),
        "rgb_qwen": rgb_q.unsqueeze(0).to(device=dev, dtype=p_dtype),
        "input_ids": torch.tensor([ids], dtype=torch.long, device=dev),
        "attention_mask": torch.ones((1, len(ids)), dtype=torch.long, device=dev),
        "frame_indices": torch.tensor([sel], dtype=torch.long, device=dev),
        "timestamps": ts.view(1, n).to(device=dev),
        "view_mask": torch.ones((1, n), dtype=torch.bool, device=dev),
        "tokenizer": tokenizer,
        "eos_token_id": int(eos) if eos is not None else None,
        "pad_token_id": int(pad) if pad is not None else None,
    }
