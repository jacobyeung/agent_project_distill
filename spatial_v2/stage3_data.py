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
    bearing/yaw stay for `intrinsics`/`scale`, flip `sin` under `mirror`, and are invalidated under
    `reversal` / `reference_change` (view reordering re-labels the prompt's frame references and the
    reference camera)."""
    out = {k: v.clone() for k, v in targets.items()}
    if mode == "mirror":
        for t_key in ("aux_chiral_cossin", "aux_yaw_cossin"):
            out[t_key] = out[t_key] * torch.tensor([1.0, -1.0])
    elif mode in ("reversal", "reference_change"):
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


def _strip_qid_prefix(x: str) -> str:
    s = str(x).strip()
    return s.split(":", 1)[1] if ":" in s else s


def load_scene_exclusions(path: Optional[str]) -> List[str]:
    """Capture ids (`<dataset>/<scene>`) to exclude from Stage-3 training.

    Accepts a text file (one id per line, `#` comments), a JSON list / `{"scenes": [...]}`, or a normalized
    eval JSONL (`scene_id` or `media.canonical_scene` per row, e.g. `dev_twins.jsonl`).
    """
    if not path:
        return []
    import json as _json
    from pathlib import Path as _P

    p = _P(str(path))
    text = p.read_text(encoding="utf-8")
    out: List[str] = []
    if p.suffix == ".json":
        obj = _json.loads(text)
        seq = obj.get("scenes", obj.get("scene_ids", [])) if isinstance(obj, dict) else obj
        out = [str(s).strip() for s in seq]
    elif p.suffix == ".jsonl":
        for line in text.splitlines():
            if not line.strip():
                continue
            row = _json.loads(line)
            media = row.get("media") or {}
            out.append(str(media.get("canonical_scene") or row.get("scene_id") or "").strip())
    else:
        out = [ln.split("#", 1)[0].strip() for ln in text.splitlines()]
    return sorted({s for s in out if s})


def load_row_id_exclusions(path: Optional[str]) -> List[str]:
    """E05 v2 `row_id`s to exclude: text file (one id per line) or eval JSONL (`qid` = `<bench>:<row_id>`)."""
    if not path:
        return []
    import json as _json
    from pathlib import Path as _P

    p = _P(str(path))
    text = p.read_text(encoding="utf-8")
    if p.suffix == ".jsonl":
        ids = [_strip_qid_prefix(_json.loads(l)["qid"]) for l in text.splitlines() if l.strip()]
    else:
        ids = [_strip_qid_prefix(ln.split("#", 1)[0]) for ln in text.splitlines()]
    return sorted({s for s in ids if s})


# GaugeTwin modes whose QA answer is unchanged, so the twin must keep its LM target.
LABEL_PRESERVING_TWIN_MODES = frozenset({"original", "intrinsics", "scale"})


class Stage3ZeroToolQADataset(Stage2SpatialDataset):
    """Row-indexed E05 v2 zero-tool QA on exact K1 capture joins (`len == #verified v2 rows`).

    `exclude_scenes` drops held-out eval captures (and, with `exclude_same_room=True`, every other capture of
    the same physical room) from `self.records` BEFORE the QA index is built, so neither the QA stream nor the
    K1 geometry replay (`records_override=qa_ds.records`) ever sees them. `exclude_row_ids` drops individual
    E05 v2 rows by `row_id`.
    """

    def __init__(
        self,
        *args: Any,
        expected_matched_rows: Optional[int] = None,
        exclude_scenes: Optional[Sequence[str]] = None,
        exclude_row_ids: Optional[Sequence[str]] = None,
        exclude_same_room: bool = True,
        **kwargs: Any,
    ) -> None:
        kwargs.setdefault("split", "train")
        super().__init__(*args, **kwargs)
        if self.e05_by_scene:
            n_legacy = sum(len(v) for v in self.e05_by_scene.values())
            raise ZeroToolViolation(
                f"{n_legacy} non-v2 (multi-turn tool-trace) E05 rows joined; Stage-3 admits E05 v2 zero-tool rows only."
            )
        self.exclusion_stats = self._apply_eval_exclusions(exclude_scenes, exclude_row_ids, exclude_same_room)
        self.join_stats = {**self.join_stats, "stage3_exclusions": self.exclusion_stats}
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

    def _apply_eval_exclusions(
        self,
        exclude_scenes: Optional[Sequence[str]],
        exclude_row_ids: Optional[Sequence[str]],
        exclude_same_room: bool,
    ) -> Dict[str, Any]:
        excl = {str(s).strip() for s in (exclude_scenes or []) if str(s).strip()}
        excl_rows = {str(s).strip() for s in (exclude_row_ids or []) if str(s).strip()}
        stats: Dict[str, Any] = {
            "n_exclude_scenes": len(excl),
            "n_exclude_row_ids": len(excl_rows),
            "exclude_same_room": bool(exclude_same_room),
            "dropped_captures": [],
            "dropped_qa_rows": 0,
        }
        if not excl and not excl_rows:
            return stats
        present = {r.canonical for r in self.records}
        rooms = {r.room for r in self.records if r.canonical in excl} if exclude_same_room else set()
        keep_recs = [r for r in self.records if r.canonical not in excl and r.room not in rooms]
        dropped = sorted(r.canonical for r in self.records if r.canonical in excl or r.room in rooms)
        keep_caps = {r.canonical for r in keep_recs}
        n_before = sum(len(v) for v in self.verified_e05_v2_by_scene.values())
        filtered: Dict[str, List[Tuple[Dict[str, object], Tuple[int, ...]]]] = {}
        for scene, lst in self.verified_e05_v2_by_scene.items():
            if scene not in keep_caps:
                continue
            kept = [(row, cf0) for row, cf0 in lst if str(row.get("row_id", "")) not in excl_rows]
            if kept:
                filtered[scene] = kept
        n_after = sum(len(v) for v in filtered.values())
        self.records = keep_recs
        self._excluded_rooms = set(rooms)
        self.verified_e05_v2_by_scene = filtered
        if self.stage1b_masks_by_cap_frame:
            self.stage1b_masks_by_cap_frame = {
                k: v for k, v in self.stage1b_masks_by_cap_frame.items() if k[0] in keep_caps
            }
        # Fail closed: nothing excluded may survive in either stream.
        for r in self.records:
            if r.canonical in excl or r.room in rooms:
                raise RuntimeError(f"Excluded capture {r.canonical!r} survived Stage-3 exclusion")
        for lst in self.verified_e05_v2_by_scene.values():
            for row, _ in lst:
                if str(row.get("row_id", "")) in excl_rows:
                    raise RuntimeError(f"Excluded E05 v2 row {row.get('row_id')!r} survived Stage-3 exclusion")
        stats.update(
            dropped_captures=dropped,
            n_dropped_captures=len(dropped),
            n_same_room_siblings=len([c for c in dropped if c not in excl]),
            exclude_scenes_not_in_split=sorted(excl - present),
            dropped_qa_rows=int(n_before - n_after),
            qa_rows_before=int(n_before),
            qa_rows_after=int(n_after),
        )
        return stats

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
            mode = str(m.get("gauge_twin_mode", "original"))
            # Label-preserving members must keep the QA target; mirror/reversal/reference_change twins change
            # the answer, so `apply_gauge_twin` masks their labels and they train geometry + aux targets only.
            if mode in LABEL_PRESERVING_TWIN_MODES and not bool(m["has_lm_target"]):
                raise RuntimeError(
                    f"E05 v2 row {row_id!r} fell back to geometry-only on capture {rec.canonical!r} "
                    f"(gauge_twin_mode={mode!r}); failing closed."
                )
            if not bool(m["has_lm_target"]) and torch.is_tensor(m.get("labels")) and bool((m["labels"] != -100).any()):
                raise RuntimeError(f"GaugeTwin {mode!r} of row {row_id!r} has has_lm_target=False but supervised labels")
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


# ---------------------------------------------------------------------------
# Eval media resolution (normalized benchmark JSONL -> real frames / videos)
# ---------------------------------------------------------------------------
#
# `media_root` may list several roots (`os.pathsep` or `,` separated); each staged archive extracts to:
#   vsibench_videos.tar     -> vsibench_videos/{arkitscenes,scannet,scannetpp}/<scene_id>.mp4  (vsi5130, vsti450)
#   revsi_32frame.tar       -> 32_frame/<scene_id>.mp4                                          (revsi999)
#   dsi_frames.tar          -> frames/<scene_id>/<scene_id>_%06d.png                            (dsi, 8 clips)
#   DSI-Bench videos        -> DSI-Bench/videos/<relative_path>  (scene_id = sha1(relative_path)[:16],
#                              map in manifests/dsi_scene_to_relpath.json)                        (dsi)
#   k1_stage2_bundle.tar    -> manifest_train_clean.json + frames/<h[:2]>/<h>.png (or k1_tree/...) (dev_twins)
# DSI-Bench ships every augmentation (`std`/`reverse`/`hflip`/`reverse_hflip`) as its own pre-transformed clip
# with its own scene_id, so DSI media is `pre_transformed` and the builder never re-applies the qid's aug.

K1_NUM_ANCHORS = 32
_VIDEO_EXTS = (".mp4", ".mov", ".avi", ".mkv", ".webm")
_IMG_EXTS = (".png", ".jpg", ".jpeg", ".bmp", ".webp")
_DSI_AUGS = ("std", "reverse", "hflip", "reverse_hflip")
_DSI_DATASETS = frozenset({"dsibench", "dsi"})
_REVSI_DATASETS = frozenset({"arkitscenes_revsi", "3rscan", "multiscan", "scannetppv2", "scannetv2"})
_TRANSFORMS = frozenset({"reverse", "hflip"})
_MANIFEST_DIR = __import__("pathlib").Path(__file__).resolve().parent / "manifests"


class EvalMediaNotFound(FileNotFoundError):
    """Raised when no staged frames/video exist for an eval item (fail closed, never text-only)."""


def _media_roots(media_root: Optional[str]) -> List[str]:
    import os
    import re

    raw: List[str] = []
    for src in (media_root, os.environ.get("SPATIAL_V2_MEDIA_ROOTS")):
        if src:
            raw.extend(p for p in re.split(r"[,%s]" % re.escape(os.pathsep), str(src)) if p.strip())
    seen: List[str] = []
    for p in raw:
        if p not in seen:
            seen.append(p)
    return seen


def _resolve_media_path(p: str, media_root: Optional[str]) -> str:
    from pathlib import Path as _P

    pp = _P(str(p))
    if pp.is_absolute():
        return str(pp)
    roots = _media_roots(media_root)
    for r in roots:
        cand = _P(r) / pp
        if cand.exists():
            return str(cand)
    return str((_P(roots[0]) / pp) if roots else pp)


def _uniform_indices(n_total: int, n_pick: int) -> List[int]:
    if n_total <= n_pick:
        return list(range(n_total))
    return [int(round(x)) for x in np.linspace(0, n_total - 1, n_pick).tolist()]


def _natural_key(s: str) -> List[Any]:
    import re

    return [int(t) if t.isdigit() else t for t in re.split(r"(\d+)", s)]


def _list_frame_dir(d: str) -> List[str]:
    import os

    names = [n for n in os.listdir(d) if n.lower().endswith(_IMG_EXTS)]
    return [os.path.join(d, n) for n in sorted(names, key=_natural_key)]


_DSI_MAP_CACHE: Dict[str, Dict[str, str]] = {}


def _dsi_scene_map() -> Dict[str, str]:
    import json as _json

    key = str(_MANIFEST_DIR / "dsi_scene_to_relpath.json")
    if key not in _DSI_MAP_CACHE:
        p = _MANIFEST_DIR / "dsi_scene_to_relpath.json"
        _DSI_MAP_CACHE[key] = dict(_json.loads(p.read_text())["scenes"]) if p.is_file() else {}
    return _DSI_MAP_CACHE[key]


_K1_CACHE: Dict[str, Dict[str, Any]] = {}


def _k1_manifest(manifest_path: str) -> Dict[str, Any]:
    import json as _json

    if manifest_path not in _K1_CACHE:
        m = _json.loads(open(manifest_path, "r", encoding="utf-8").read())
        caps = m["captures"]
        caps = caps if isinstance(caps, list) else list(caps.values())
        _K1_CACHE[manifest_path] = {str(c["canonical"]): c for c in caps}
    return _K1_CACHE[manifest_path]


def _resolve_k1_capture(canonical: str, roots: Sequence[str]) -> Optional[Dict[str, Any]]:
    """K1 32-anchor capture (same anchor paths + min-max timestamps as `data_k1_local.build_clean_k1_splits`)."""
    import os

    for r in roots:
        for sub in ("", "k1_tree", "data", "k1"):
            mp = os.path.join(r, sub, "manifest_train_clean.json")
            if not os.path.isfile(mp):
                continue
            cap = _k1_manifest(mp).get(canonical)
            if cap is None:
                continue
            frames_root = os.path.join(os.path.dirname(mp), "frames")
            dense = cap.get("dense_frames", [])
            slots = cap.get("anchor_slots", [])
            if len(slots) != K1_NUM_ANCHORS or len(dense) < K1_NUM_ANCHORS:
                raise EvalMediaNotFound(f"K1 capture {canonical!r} lacks a 32-anchor grid in {mp}")
            paths = []
            for s in slots:
                h = str(dense[int(s)]["sha256"])
                fp = os.path.join(frames_root, h[:2], f"{h}.png")
                if not os.path.isfile(fp):
                    raise EvalMediaNotFound(f"K1 anchor frame missing for {canonical!r}: {fp}")
                paths.append(fp)
            ts_raw = cap.get("model_row", {}).get("student_input", {}).get("timestamps") or []
            ts = [float(t) for t in ts_raw] if len(ts_raw) == len(paths) else None
            return {"kind": "frames", "paths": paths, "timestamps": ts, "timestamps_are_sec": False,
                    "source": f"k1:{mp}", "anchor_grid": "k1_manifest"}
    return None


def _frame_list_rels(media: Dict[str, Any]) -> Tuple[List[str], Optional[List[float]], List[Optional[str]]]:
    """`media.frames` -> (relative names under `frames_dir`, per-frame seconds or None, per-frame camera ids)."""
    fmt = str(media.get("frame_name_fmt") or "{camera_id}/f{frame_idx:06d}.jpg")
    rels: List[str] = []
    ts: List[Optional[float]] = []
    cams: List[Optional[str]] = []
    for e in media["frames"]:
        if isinstance(e, str):
            rels.append(e)
            ts.append(None)
            cams.append(None)
            continue
        if isinstance(e, dict):
            cam, idx, t = e.get("camera_id", e.get("camera")), e.get("frame_idx", e.get("idx")), e.get("time_s")
        elif isinstance(e, (list, tuple)) and len(e) >= 2:
            cam, idx, t = e[0], e[1], (e[2] if len(e) > 2 else None)
        else:
            raise EvalMediaNotFound(f"Unrecognized media.frames entry {e!r}")
        if cam is None or idx is None:
            raise EvalMediaNotFound(f"media.frames entry lacks camera_id/frame_idx: {e!r}")
        rels.append(fmt.format(camera_id=str(cam), frame_idx=int(idx)))
        ts.append(None if t is None else float(t))
        cams.append(str(cam))
    times = [float(t) for t in ts] if ts and all(t is not None for t in ts) else None  # type: ignore[arg-type]
    return rels, times, cams


def _frame_list_pins(media: Dict[str, Any], cams: Sequence[Optional[str]], times: Optional[Sequence[float]]) -> List[int]:
    """Indices of `frame_packet.exo_refs` frames (`{stream, time_s}`), which anchor/view subsampling must keep."""
    refs = (media.get("frame_packet") or {}).get("exo_refs") or []
    pins: List[int] = []
    for ref in refs:
        if not isinstance(ref, dict) or ref.get("stream") is None:
            continue
        hits = [i for i, c in enumerate(cams) if c == str(ref["stream"])]
        if times is not None and ref.get("time_s") is not None and hits:
            hits = [min(hits, key=lambda i: abs(float(times[i]) - float(ref["time_s"])))]
        pins.extend(h for h in hits if h not in pins)
    return sorted(pins)


def _resolve_frame_list(media: Dict[str, Any], roots: Sequence[str], tried: List[str]) -> Optional[Dict[str, Any]]:
    """Resolve every `media.frames` entry under one media root; all frames must exist (fail closed)."""
    import os

    rels, times, cams = _frame_list_rels(media)
    fdir = str(media.get("frames_dir") or "").strip().strip("/")
    bench_dirs = [fdir] if fdir else [""]
    if fdir:
        ds = str(media.get("dataset") or "").strip()
        bench_dirs += [f"{p}/{fdir}" for p in ("egoexo4d_2ab", "egoexo4d_2ab_frames", ds) if p]
    for r in roots:
        for d in bench_dirs:
            base_dir = os.path.join(r, d) if d else r
            first = os.path.join(base_dir, rels[0])
            tried.append(first)
            if not os.path.isfile(first):
                continue
            paths = [os.path.join(base_dir, rel) for rel in rels]
            missing = [p for p in paths if not os.path.isfile(p)]
            if missing:
                raise EvalMediaNotFound(f"{len(missing)}/{len(paths)} listed frames missing under {base_dir}: {missing[:3]}")
            return {"kind": "frames", "paths": paths, "timestamps": times, "timestamps_are_sec": times is not None,
                    "frame_cameras": cams, "pinned_indices": _frame_list_pins(media, cams, times),
                    "source": f"frame_list:{base_dir}"}
    return None


def resolve_eval_media(model_input: Dict[str, Any], media_root: Optional[str]) -> Dict[str, Any]:
    """Gold-free `(benchmark, dataset, scene_id, canonical_scene, media)` -> real frames or video on disk.

    Returns `{"kind": "frames"|"video", "paths" | "video", "timestamps", "pre_transformed", "source"}`.
    Raises `EvalMediaNotFound` (listing every candidate tried) when nothing is staged.
    """
    import os

    media = dict(model_input.get("media") or {})
    for k in ("frame_paths", "media_paths", "video_path", "timestamps", "fps", "K", "K_ref_hw"):
        if k in model_input and k not in media:
            media[k] = model_input[k]
    roots = _media_roots(media_root)
    bench = str(model_input.get("benchmark") or "").lower()
    dataset = str(media.get("dataset") or "").strip()
    ds_l = dataset.lower()
    scene = str(model_input.get("scene_id") or "").strip()
    canonical = str(media.get("canonical_scene") or "").strip()
    is_dsi = ds_l in _DSI_DATASETS or bench == "dsi"
    pre = media.get("pre_transformed")
    pre_transformed = bool(pre) if pre is not None else bool(is_dsi)
    base = {"pre_transformed": pre_transformed, "timestamps": media.get("timestamps"), "fps": media.get("fps")}

    # 1. Explicit paths in the item.
    paths = media.get("frame_paths") or media.get("media_paths")
    if isinstance(paths, str):
        paths = [paths]
    if paths:
        allp = [_resolve_media_path(p, media_root) for p in paths]
        imgs = [p for p in allp if not p.lower().endswith(_VIDEO_EXTS)]
        if imgs:
            return {**base, "kind": "frames", "paths": imgs, "source": "explicit:frame_paths"}
        return {**base, "kind": "video", "video": allp[0], "source": "explicit:media_paths"}
    if media.get("video_path"):
        return {**base, "kind": "video", "video": _resolve_media_path(str(media["video_path"]), media_root),
                "source": "explicit:video_path"}

    tried: List[str] = []

    # 1b. Per-frame lists (`egoexo4d_2ab`): `media.frames` = `[[camera_id, frame_idx, time_s], ...]` (or relative
    #     path strings / dicts) under `media.frames_dir`, named by `media.frame_name_fmt`.
    if isinstance(media.get("frames"), (list, tuple)) and media.get("frames"):
        listed = _resolve_frame_list(media, roots, tried)
        if listed is not None:
            return {**base, **listed}
        raise EvalMediaNotFound(
            f"Listed frames missing for qid={model_input.get('qid')!r} benchmark={bench!r} "
            f"frames_dir={media.get('frames_dir')!r}; tried {tried[:12]}{' ...' if len(tried) > 12 else ''}"
        )

    def _first_video(rels: Sequence[str]) -> Optional[str]:
        for r in roots:
            for rel in rels:
                p = os.path.join(r, rel)
                tried.append(p)
                if os.path.isfile(p):
                    return p
        return None

    def _first_dir(rels: Sequence[str]) -> Optional[str]:
        for r in roots:
            for rel in rels:
                p = os.path.join(r, rel)
                tried.append(p + "/")
                if os.path.isdir(p) and _list_frame_dir(p):
                    return p
        return None

    # 2. K1 captures (dev_twins / R0-dev): exact 32-anchor grid from the K1 manifest.
    if canonical:
        k1 = _resolve_k1_capture(canonical, roots)
        if k1 is not None:
            return {**base, **k1, "pre_transformed": False}
        tried.append(f"k1_manifest[{canonical}] under {roots}")

    # 3. DSI-Bench: per-aug pre-transformed clip resolved by scene hash.
    if is_dsi and scene:
        d = _first_dir([f"frames/{scene}", f"dsi/frames/{scene}", f"dsi_frames/{scene}", scene])
        if d:
            return {**base, "kind": "frames", "paths": _list_frame_dir(d), "source": f"dsi_frames:{d}",
                    "dsi_relpath": _dsi_scene_map().get(scene)}
        rel = _dsi_scene_map().get(scene)
        rels = [f"dsi_videos/{scene}.mp4", f"dsi/{scene}.mp4"]
        if rel:
            rels = [f"DSI-Bench/videos/{rel}", f"dsi/DSI-Bench/videos/{rel}", f"dsi_videos/{rel}"] + rels
        v = _first_video(rels)
        if v:
            return {**base, "kind": "video", "video": v, "source": f"dsi_video:{v}", "dsi_relpath": rel}

    # 4. VSIBench / VSTI videos and ReVSI 32-frame clips; generic fallbacks.
    if scene:
        rels: List[str] = []
        if bench.startswith("revsi") or ds_l in _REVSI_DATASETS:
            rels += [f"32_frame/{scene}.mp4", f"revsi/32_frame/{scene}.mp4"]
        if ds_l:
            rels += [f"vsibench_videos/{ds_l}/{scene}.mp4", f"{ds_l}/{scene}.mp4", f"{dataset}/{scene}.mp4"]
        rels += [f"{bench}/{scene}.mp4", f"{scene}.mp4"]
        v = _first_video(rels)
        if v:
            return {**base, "kind": "video", "video": v, "source": f"video:{v}"}
        d = _first_dir([f"{bench}/{scene}", f"{ds_l}/{scene}", scene])
        if d:
            return {**base, "kind": "frames", "paths": _list_frame_dir(d), "source": f"frames:{d}"}
    raise EvalMediaNotFound(
        f"No staged media for qid={model_input.get('qid')!r} benchmark={bench!r} dataset={dataset!r} "
        f"scene_id={scene!r} canonical_scene={canonical!r}; tried {tried[:12]}{' ...' if len(tried) > 12 else ''}"
    )


# ---------------------------------------------------------------------------
# Video decoding on the 32-anchor grid (exact frame indices + real PTS seconds)
# ---------------------------------------------------------------------------

_VIDEO_CACHE: "Dict[Tuple[str, int], Tuple[List[np.ndarray], List[float], int]]" = {}
_VIDEO_CACHE_ORDER: List[Tuple[str, int]] = []
VIDEO_CACHE_MAX = 6


def _decode_anchor_frames_av(path: str, n_anchor: int) -> Tuple[List[np.ndarray], List[float], int]:
    import av  # type: ignore[import-not-found]

    with av.open(path) as c:
        s = c.streams.video[0]
        s.thread_type = "AUTO"
        n = int(s.frames or 0)
        if n <= 0:
            n = sum(1 for pkt in c.demux(s) if pkt.size)
            c.seek(0)
        want = _uniform_indices(max(n, 1), n_anchor)
        want_set, last = set(want), max(want)
        tb = float(s.time_base) if s.time_base is not None else None
        rate = float(s.average_rate) if s.average_rate else None
        got: Dict[int, Tuple[np.ndarray, float]] = {}
        for i, fr in enumerate(c.decode(s)):
            if i in want_set:
                if fr.pts is not None and tb is not None:
                    t = float(fr.pts) * tb
                elif rate:
                    t = i / rate
                else:
                    t = float(i)
                got[i] = (fr.to_ndarray(format="rgb24"), t)
            if i >= last:
                break
    idx = [i for i in want if i in got]
    if not idx:
        return [], [], n
    t0 = got[idx[0]][1]
    return [got[i][0] for i in idx], [got[i][1] - t0 for i in idx], n


def _decode_anchor_frames_cv2(path: str, n_anchor: int) -> Tuple[List[np.ndarray], List[float], int]:
    import cv2  # type: ignore[import-not-found]

    cap = cv2.VideoCapture(path)
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
    want = _uniform_indices(max(n, 1), n_anchor)
    want_set, last = set(want), max(want)
    frames: List[np.ndarray] = []
    ts: List[float] = []
    i = 0
    while i <= last:
        if not cap.grab():
            break
        if i in want_set:
            ok, fr = cap.retrieve()
            if ok:
                msec = float(cap.get(cv2.CAP_PROP_POS_MSEC) or 0.0)
                frames.append(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB))
                ts.append(msec / 1000.0 if msec > 0 or not fps else i / fps)
        i += 1
    cap.release()
    return frames, [t - ts[0] for t in ts] if ts else [], n


def _decode_anchor_frames(path: str, n_anchor: int) -> Tuple[List[np.ndarray], List[float], int]:
    """Decode the `n_anchor` uniform anchor frames (exact sequential decode) and their PTS (seconds, from 0)."""
    key = (str(path), int(n_anchor))
    if key in _VIDEO_CACHE:
        return _VIDEO_CACHE[key]
    import os

    if not os.path.isfile(path):
        raise EvalMediaNotFound(f"Video not found: {path}")
    out: Optional[Tuple[List[np.ndarray], List[float], int]] = None
    for fn in (_decode_anchor_frames_av, _decode_anchor_frames_cv2):
        try:
            out = fn(path, n_anchor)
        except ImportError:
            continue
        if out[0]:
            break
    if out is None or not out[0]:
        try:
            import decord  # type: ignore[import-not-found]

            vr = decord.VideoReader(path)
            want = _uniform_indices(len(vr), n_anchor)
            fps = float(vr.get_avg_fps() or 0.0)
            out = ([vr[i].asnumpy() for i in want], [(i - want[0]) / fps if fps else float(i) for i in want], len(vr))
        except ImportError:
            pass
    if out is None or not out[0]:
        raise RuntimeError(f"No frames decoded from video {path!r} (need PyAV, cv2 or decord)")
    _VIDEO_CACHE[key] = out
    _VIDEO_CACHE_ORDER.append(key)
    while len(_VIDEO_CACHE_ORDER) > VIDEO_CACHE_MAX:
        _VIDEO_CACHE.pop(_VIDEO_CACHE_ORDER.pop(0), None)
    return out


def _frames_from_video(path: str, n_anchor: int) -> List[np.ndarray]:
    """Back-compat: the `n_anchor` uniform anchor frames of a video (RGB uint8 HWC)."""
    return list(_decode_anchor_frames(path, n_anchor)[0])


def _rgb_arrays_to_tensor(
    frames: Sequence[np.ndarray], height: int, width: int, mean: Tuple[float, float, float], std: Tuple[float, float, float],
    hflip: bool = False,
) -> torch.Tensor:
    """Same PIL `BILINEAR` (antialiased on downscale) resize + normalization as training `_load_rgb_tensor`."""
    from PIL import Image

    imgs = [
        np.asarray(Image.fromarray(np.asarray(f, dtype=np.uint8)).convert("RGB").resize((width, height), resample=Image.BILINEAR), dtype=np.float32) / 255.0
        for f in frames
    ]
    arr = np.stack(imgs, axis=0)
    if hflip:
        arr = arr[:, :, ::-1, :]
    t = torch.from_numpy(np.ascontiguousarray(arr)).permute(0, 3, 1, 2).contiguous()
    m = torch.tensor(mean, dtype=torch.float32).view(1, 3, 1, 1)
    s = torch.tensor(std, dtype=torch.float32).view(1, 3, 1, 1)
    return (t - m) / s


def _load_paths_tensor(
    paths: Sequence[str], height: int, width: int, mean: Tuple[float, float, float], std: Tuple[float, float, float],
    hflip: bool = False,
) -> torch.Tensor:
    from .data_k1_local import _load_rgb_tensor

    t = _load_rgb_tensor(list(paths), height, width, mean, std)
    return torch.flip(t, dims=[-1]).contiguous() if hflip else t


# ---------------------------------------------------------------------------
# Counterfactual transforms + frame selection
# ---------------------------------------------------------------------------


def resolve_eval_transforms(model_input: Dict[str, Any]) -> List[str]:
    """Requested counterfactual transforms: explicit `eval_transforms`, else the DSI qid aug prefix.

    `dev_twins` twins (`chiral_180`, `rel_size_swap`, `motion_yaw_reversal`) are text counterfactuals over the
    same forward frames, so their pixel transform is the identity.
    """
    import re

    media = model_input.get("media") or {}
    explicit = model_input.get("eval_transforms", media.get("eval_transforms"))
    if explicit is not None:
        seq = [explicit] if isinstance(explicit, str) else list(explicit)
        out: List[str] = []
        for t in seq:
            for part in ([] if str(t) in ("", "std", "none") else str(t).split("_")):
                if part not in _TRANSFORMS:
                    raise ValueError(f"Unknown eval transform {t!r}; valid: reverse, hflip, reverse_hflip")
                if part not in out:
                    out.append(part)
        return out
    m = re.match(r"^(?:[^:]+:)?(std|reverse_hflip|reverse|hflip)__", str(model_input.get("qid", "")))
    if m and (str(media.get("dataset", "")).lower() in _DSI_DATASETS or str(model_input.get("benchmark", "")) == "dsi"):
        return [] if m.group(1) == "std" else m.group(1).split("_")
    return []


def _dsi_aug_of(model_input: Dict[str, Any]) -> Optional[str]:
    import re

    m = re.match(r"^(?:[^:]+:)?(std|reverse_hflip|reverse|hflip)__", str(model_input.get("qid", "")))
    return m.group(1) if m else None


def referenced_anchor_frames(question: str, n_anchor: int = K1_NUM_ANCHORS) -> List[int]:
    """0-indexed anchors named by the prompt (`frame 8 of 32`, `frame 17`); refs with another `of N` are ignored."""
    import re

    out: List[int] = []
    for m in re.finditer(r"\bframes?\s+(\d+)(?:\s+of\s+(\d+))?", str(question), re.IGNORECASE):
        k = int(m.group(1))
        tot = int(m.group(2)) if m.group(2) else None
        if tot is not None and tot != int(n_anchor):
            continue
        if 1 <= k <= int(n_anchor) and (k - 1) not in out:
            out.append(k - 1)
    return out


def select_anchor_views(n_anchor: int, num_views: int, required: Sequence[int] = ()) -> List[int]:
    """`num_views` sorted anchor positions in `0..n_anchor-1`: every required anchor, then a uniform fill."""
    req = sorted({int(r) for r in required if 0 <= int(r) < int(n_anchor)})
    if not req:
        return _uniform_indices(int(n_anchor), int(num_views))
    if len(req) >= int(num_views):
        return [req[i] for i in _uniform_indices(len(req), int(num_views))]
    rest = [i for i in range(int(n_anchor)) if i not in set(req)]
    fill = [rest[i] for i in _uniform_indices(len(rest), int(num_views) - len(req))]
    return sorted(req + fill)


def _per_camera_endpoints(cams: Sequence[Optional[str]], times: Optional[Sequence[float]]) -> List[int]:
    """For multi-camera frame lists: every camera's first and last frame (by capture time, else list order)."""
    if len({c for c in cams if c is not None}) <= 1:
        return []
    by_cam: Dict[str, List[int]] = {}
    for i, c in enumerate(cams):
        if c is not None:
            by_cam.setdefault(str(c), []).append(i)
    out: List[int] = []
    for idxs in by_cam.values():
        if times is not None:
            first = min(idxs, key=lambda i: (float(times[i]), i))
            last = max(idxs, key=lambda i: (float(times[i]), -i))
        else:
            first, last = idxs[0], idxs[-1]
        out.extend([first, last])
    return sorted(set(out))


def _fmt_mmss(t: float) -> str:
    """Seconds -> `MM:SS.s` (the format egoexo4d_2ab questions use, e.g. `00:58.2`)."""
    t = round(max(0.0, float(t)), 1)
    m = int(t // 60)
    return f"{m:02d}:{t - 60 * m:04.1f}"


def format_camera_view_prompt(prompt: str, view_cams: Sequence[Optional[str]], view_secs: Optional[Sequence[float]]) -> str:
    """Multi-camera header: `Views (1-indexed): [1: aria03@00:58.2, 2: cam01@00:58.2, ...]` + prompt.

    Used only for camera-labelled frame lists (`media.frames`, e.g. egoexo4d_2ab), so a question that names a camera
    and an `MM:SS.s` time can be grounded to a view. Every other benchmark keeps `format_frame_index_prompt`.
    """
    parts = []
    for j, c in enumerate(view_cams):
        lab = str(c) if c is not None else "view"
        if view_secs is not None:
            lab += "@" + _fmt_mmss(view_secs[j])
        parts.append(f"{j + 1}: {lab}")
    return f"Views (1-indexed): [{', '.join(parts)}]\n{str(prompt).strip()}"


def _norm_ts(ts: Sequence[float]) -> List[float]:
    lo, hi = min(ts), max(ts)
    den = max(hi - lo, 1e-6)
    return [(float(t) - lo) / den for t in ts]


def select_zero_tool_eval_views(
    model_input: Dict[str, Any],
    media_root: Optional[str] = None,
    num_views: int = 16,
    num_anchor_frames: int = K1_NUM_ANCHORS,
    timestamp_mode: str = "anchor_norm",
) -> Dict[str, Any]:
    """Model-independent half of the zero-tool eval builder: media -> 32-anchor grid -> `num_views` views + prompt.

    Shared by `build_zero_tool_eval_inputs` (sealed Spatial-V2 bundles) and the HF-baseline adapter in
    `eval_7bench_qa.py`, so both see the same resolved media, transforms, selected anchors, and prompt text.
    Returns `res`, `applied`, `baked`, `anchor_paths` | `anchor_frames`, `sel`, `do_hflip`, `prompt`
    (frame-index prefix + question + options), `ts_all` (per-anchor, `timestamp_mode`), `ts_sec`, `n_anchor`,
    `n_dense`, `contact`, `refs`, `media`.
    """
    n_anchor_max = int(num_anchor_frames)

    res = resolve_eval_media(model_input, media_root)
    requested = resolve_eval_transforms(model_input)
    if res.get("pre_transformed"):
        applied: List[str] = []
        baked = list(requested)
        aug = _dsi_aug_of(model_input)
        rel = res.get("dsi_relpath")
        if aug and rel and str(rel).split("/", 1)[0] != aug:
            raise ValueError(f"DSI qid aug {aug!r} != resolved clip {rel!r} for {model_input.get('qid')!r}")
    else:
        applied, baked = list(requested), []

    # Anchor grid (paths or decoded frames) + per-anchor raw timestamps.
    ts_sec: Optional[List[float]] = None
    pinned_anchor_pos: List[int] = []
    cam_end_anchor_pos: List[int] = []
    anchor_cams: Optional[List[Optional[str]]] = None
    anchor_true_sec: Optional[List[float]] = None
    anchor_paths: Optional[List[str]] = None
    anchor_frames: Optional[List[np.ndarray]] = None
    if res["kind"] == "frames":
        dense = list(res["paths"])
        if not dense:
            raise EvalMediaNotFound(f"Empty frame list for {model_input.get('qid')!r}")
        pins = [int(i) for i in (res.get("pinned_indices") or []) if 0 <= int(i) < len(dense)]
        fcams = res.get("frame_cameras")
        fcams = list(fcams) if isinstance(fcams, (list, tuple)) and len(fcams) == len(dense) and any(c is not None for c in fcams) else None
        raw_ts0 = res.get("timestamps")
        fsec = ([float(t) for t in raw_ts0] if isinstance(raw_ts0, (list, tuple)) and len(raw_ts0) == len(dense)
                and res.get("timestamps_are_sec", True) else None)
        cam_ends = _per_camera_endpoints(fcams, fsec) if fcams is not None else []
        keep = sorted(set(pins) | set(cam_ends))
        a_idx = select_anchor_views(len(dense), n_anchor_max, required=keep) if len(dense) > n_anchor_max else list(range(len(dense)))
        pinned_anchor_pos = [a_idx.index(i) for i in pins if i in a_idx]
        cam_end_anchor_pos = [a_idx.index(i) for i in cam_ends if i in a_idx]
        if fcams is not None:
            anchor_cams = [fcams[i] for i in a_idx]
            anchor_true_sec = [fsec[i] for i in a_idx] if fsec is not None else None
        anchor_paths = [dense[i] for i in a_idx]
        raw_ts = res.get("timestamps")
        fps = res.get("fps")
        if isinstance(raw_ts, (list, tuple)) and len(raw_ts) == len(dense):
            ts_raw = [float(raw_ts[i]) for i in a_idx]
            ts_sec = ts_raw if res.get("timestamps_are_sec", True) else None
        elif isinstance(raw_ts, (list, tuple)) and len(raw_ts) == len(anchor_paths):
            ts_raw = [float(t) for t in raw_ts]
            ts_sec = ts_raw if res.get("timestamps_are_sec", True) else None
        elif fps:
            ts_raw = [float(i) / float(fps) for i in a_idx]
            ts_sec = ts_raw
        else:
            ts_raw = [float(i) for i in a_idx]
        n_dense = len(dense)
    else:
        frames, pts, n_dense = _decode_anchor_frames(str(res["video"]), n_anchor_max)
        anchor_frames = list(frames)
        ts_raw = list(pts)
        ts_sec = list(pts)
    n_anchor = len(anchor_paths) if anchor_paths is not None else len(anchor_frames)  # type: ignore[arg-type]

    if "reverse" in applied:
        pinned_anchor_pos = [n_anchor - 1 - p for p in pinned_anchor_pos]
        cam_end_anchor_pos = [n_anchor - 1 - p for p in cam_end_anchor_pos]
        if anchor_cams is not None:
            anchor_cams = anchor_cams[::-1]
        if anchor_true_sec is not None:
            anchor_true_sec = anchor_true_sec[::-1]
        if anchor_paths is not None:
            anchor_paths = anchor_paths[::-1]
        if anchor_frames is not None:
            anchor_frames = anchor_frames[::-1]
        hi = max(ts_raw)
        ts_raw = [hi - t for t in ts_raw[::-1]]
        ts_sec = [hi - t for t in ts_sec[::-1]] if ts_sec is not None else None
    do_hflip = "hflip" in applied

    question = str(model_input.get("question") or model_input.get("prompt") or "").strip()
    if not question:
        raise ValueError("model_input has an empty question/prompt")
    media = model_input.get("media") or {}
    contact = [int(x) for x in (media.get("contact_frames_0idx") or []) if 0 <= int(x) < n_anchor]
    refs = referenced_anchor_frames(question, n_anchor=K1_NUM_ANCHORS) if n_anchor == K1_NUM_ANCHORS else []
    sel = select_anchor_views(n_anchor, int(num_views), required=contact + refs + pinned_anchor_pos + cam_end_anchor_pos)
    if sel and max(sel) >= n_anchor_max:
        raise AssertionError(f"frame_indices {sel} exceed the {n_anchor_max}-anchor grid")

    opts = model_input.get("options")
    if opts:
        letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
        question = question + "\n" + "\n".join(f"{letters[i]}. {_strip_option_prefix(o)}" for i, o in enumerate(opts))
    from .stage2_data import format_frame_index_prompt

    if anchor_cams is not None:  # camera-labelled frame list (egoexo4d_2ab): per-view camera@MM:SS.s labels
        prompt = format_camera_view_prompt(question, [anchor_cams[i] for i in sel],
                                           [anchor_true_sec[i] for i in sel] if anchor_true_sec is not None else None)
    else:
        prompt = format_frame_index_prompt(question, sel)
    for mk in TOOL_MARKERS:
        if mk in prompt:
            raise ZeroToolViolation(f"Tool marker {mk!r} in eval prompt")

    if timestamp_mode == "seconds":
        if ts_sec is None:
            raise ValueError("timestamp_mode='seconds' needs video PTS, media fps, or media timestamps")
        ts_all = ts_sec
    elif timestamp_mode == "anchor_norm":
        ts_all = _norm_ts(ts_raw)
    else:
        raise ValueError(f"Unknown timestamp_mode {timestamp_mode!r}")
    return {"res": res, "applied": applied, "baked": baked, "anchor_paths": anchor_paths, "anchor_frames": anchor_frames,
            "sel": sel, "do_hflip": do_hflip, "prompt": prompt, "ts_all": ts_all, "ts_sec": ts_sec, "n_anchor": n_anchor,
            "n_dense": n_dense, "contact": contact, "refs": refs, "media": media,
            "view_cameras": [anchor_cams[i] for i in sel] if anchor_cams is not None else None,
            "camera_endpoint_anchors": sorted(cam_end_anchor_pos)}


def load_selected_view_images(views: Dict[str, Any], height: int, width: int) -> List[Any]:
    """The selected views as RGB PIL images, resized exactly like the bundle builder's `rgb_qwen` path.

    PIL `BILINEAR` resize to `(width, height)` (as `_load_rgb_tensor` / `_rgb_arrays_to_tensor`), then the
    width-axis flip when `hflip` applies (flip after resize, same order as the bundle builder).
    """
    from PIL import Image

    sel = views["sel"]
    out: List[Any] = []
    if views["anchor_paths"] is not None:
        for i in sel:
            with Image.open(views["anchor_paths"][i]) as im:
                out.append(im.convert("RGB").resize((width, height), resample=Image.BILINEAR))
    else:
        for i in sel:
            f = views["anchor_frames"][i]
            out.append(Image.fromarray(np.asarray(f, dtype=np.uint8)).convert("RGB").resize((width, height), resample=Image.BILINEAR))
    if views["do_hflip"]:
        out = [im.transpose(Image.FLIP_LEFT_RIGHT) for im in out]
    return out


def zero_tool_eval_media_meta(model_input: Dict[str, Any], views: Dict[str, Any], timestamp_mode: str) -> Dict[str, Any]:
    """Gold-free provenance block (`eval_media_meta`) for one built eval item."""
    res, sel, ts_sec = views["res"], views["sel"], views["ts_sec"]
    return {
        "source": str(res.get("source")),
        "kind": res["kind"],
        "n_dense_frames": int(views["n_dense"]),
        "n_anchor": int(views["n_anchor"]),
        "applied_transforms": views["applied"],
        "baked_transforms": views["baked"],
        "pre_transformed": bool(res.get("pre_transformed")),
        "required_anchors": sorted(set(views["contact"] + views["refs"])),
        "timestamp_mode": timestamp_mode,
        "timestamps_sec": [round(float(ts_sec[i]), 6) for i in sel] if ts_sec is not None else None,
        "twin_type": model_input.get("twin_type"),
        "twin_pixel_transform": "identity" if model_input.get("twin_type") else None,
        **({"view_cameras": list(views["view_cameras"])} if views.get("view_cameras") is not None else {}),
    }


def build_zero_tool_eval_inputs(
    model_input: Dict[str, Any],
    tokenizer: Any = None,
    model: Any = None,
    device: Any = "cpu",
    media_root: Optional[str] = None,
    num_views: int = 16,
    grid_hw: Optional[Tuple[int, int]] = None,
    num_anchor_frames: int = K1_NUM_ANCHORS,
    timestamp_mode: str = "anchor_norm",
    return_meta: bool = False,
) -> Dict[str, Any]:
    """Gold-free `EvalItem.model_input` -> `model.generate_zero_tool(**kwargs)` inputs.

    1. `resolve_eval_media` maps the item to staged frames or a video (fail closed, never text-only).
    2. Media maps onto the 32-anchor grid (`0..31`, K1's `anchor_slots`): videos decode the 32 uniform anchor
       frames with real PTS; dense frame dirs (`M > 32`) subsample to 32 anchors; `M <= 32` keeps every frame.
    3. Counterfactual transforms (`resolve_eval_transforms`: explicit `eval_transforms` or DSI qid prefix) apply
       to non-pre-transformed media only: `reverse` reverses the anchor sequence (`frames[::-1]`, PTS mirrored),
       `hflip` flips the image width axis (and `cx -> W - cx` on supplied intrinsics). DSI-Bench media are the
       benchmark's own per-aug clips, so their aug is recorded as `baked_transforms` and never applied twice.
    4. `num_views` anchors are chosen to include `contact_frames_0idx` and prompt frame references (`frame 8 of
       32`), uniform fill otherwise; `frame_indices` are anchor positions (always `< num_anchor_frames`).
    5. Training PIL bilinear resize + Qwen / ImageNet normalization; the training frame-index prefix; the exact
       training ChatML user prefix. `timestamps` are the anchors' PTS min-max normalized over the 32-anchor grid
       (`timestamp_mode="anchor_norm"`, K1 training parity) or raw PTS seconds (`"seconds"`).
    Returns `rgb_da3`, `rgb_qwen`, `input_ids`, `attention_mask`, `frame_indices`, `timestamps`, `view_mask`,
    `tokenizer`, `eos_token_id`, `pad_token_id`, optional `K_supplied`/`K_ref_hw` (all `generate_zero_tool` kwargs),
    plus gold-free `eval_media_meta` when `return_meta=True` (callers pop it before generation).
    """
    from .data_k1_local import IMAGENET_MEAN, IMAGENET_STD, QWEN_MEAN, QWEN_STD

    if tokenizer is None:
        raise ValueError("build_zero_tool_eval_inputs requires the bundle tokenizer")
    if grid_hw is None:
        grid_hw = (8, 8) if bool(getattr(model, "tiny", False)) else (20, 20)
    gh, gw = int(grid_hw[0]), int(grid_hw[1])

    views = select_zero_tool_eval_views(model_input, media_root=media_root, num_views=num_views,
                                        num_anchor_frames=num_anchor_frames, timestamp_mode=timestamp_mode)
    sel, applied, do_hflip = views["sel"], views["applied"], views["do_hflip"]
    anchor_paths, anchor_frames, n_anchor = views["anchor_paths"], views["anchor_frames"], views["n_anchor"]
    media, ts_all = views["media"], views["ts_all"]

    if anchor_paths is not None:
        sel_paths = [anchor_paths[i] for i in sel]
        rgb_q = _load_paths_tensor(sel_paths, gh * 16, gw * 16, QWEN_MEAN, QWEN_STD, hflip=do_hflip)
        rgb_d = _load_paths_tensor(sel_paths, gh * 14, gw * 14, IMAGENET_MEAN, IMAGENET_STD, hflip=do_hflip)
    else:
        picked = [anchor_frames[i] for i in sel]  # type: ignore[index]
        rgb_q = _rgb_arrays_to_tensor(picked, gh * 16, gw * 16, QWEN_MEAN, QWEN_STD, hflip=do_hflip)
        rgb_d = _rgb_arrays_to_tensor(picked, gh * 14, gw * 14, IMAGENET_MEAN, IMAGENET_STD, hflip=do_hflip)

    prefix = render_zero_tool_user_prefix(views["prompt"], tokenizer)
    ids = [int(x) for x in tokenizer.encode(prefix, add_special_tokens=False)]

    ts = torch.tensor([float(ts_all[i]) for i in sel], dtype=torch.float32)

    dev = torch.device(device) if not isinstance(device, torch.device) else device
    p_dtype = torch.float32
    if model is not None and hasattr(model, "lm"):
        p_dtype = next(model.lm.model.visual.parameters()).dtype
    n = len(sel)
    eos = getattr(tokenizer, "eos_token_id", None)
    pad = getattr(tokenizer, "pad_token_id", None)
    out: Dict[str, Any] = {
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
    K = media.get("K", model_input.get("K"))
    if K is not None:
        k_t = torch.as_tensor(np.asarray(K, dtype=np.float32))
        k_t = k_t.unsqueeze(0).expand(n_anchor, 3, 3).clone() if k_t.ndim == 2 else k_t.clone()
        if "reverse" in applied and k_t.shape[0] == n_anchor:
            k_t = torch.flip(k_t, dims=[0])
        ref_hw = media.get("K_ref_hw", model_input.get("K_ref_hw"))
        if ref_hw is None:
            raise ValueError("Intrinsics `K` need `K_ref_hw` (the pixel grid K refers to)")
        k_t = k_t[sel] if k_t.shape[0] == n_anchor else k_t
        if do_hflip:
            k_t[:, 0, 2] = float(ref_hw[1]) - k_t[:, 0, 2]
        out["K_supplied"] = k_t.unsqueeze(0).to(device=dev, dtype=torch.float32)
        out["K_ref_hw"] = (int(ref_hw[0]), int(ref_hw[1]))
    if not return_meta:
        return out
    out["eval_media_meta"] = zero_tool_eval_media_meta(model_input, views, timestamp_mode)
    return out
