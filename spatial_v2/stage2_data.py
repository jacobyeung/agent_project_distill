"""Spatial-V2 Stage-2 Data Pipeline: RoomExclusionGuard + K1 3D + E05 Multi-Turn Epistemic Traces + 4D Masking.

Enforces:
  1. Fail-closed `Stage2RoomExclusionGuard` across all 6 canonical lab blocklists (`R0`, `dev-S1`,
     `BENCH_v2`, `withheld-80`, `K1-heldout`, and `ReSTI_ScanNet` `scene0000..0149`) on BOTH 3D capture
     records AND `E05` trace JSONL rows. Refuses to load any held-out room into training.
  2. Multi-turn `E05` epistemic trace tokenization (`<verify>`, `<think>`, `<geo>`, `<tool_response>`,
     `<tool_obs>`, `<answer>`) with loss strictly on assistant turns (`labels != -100`) and `-100`
     masking on user prompts, visual tokens, `<tool_response>`, and `<tool_obs>`.
  3. Capture/epoch-keyed deterministic view selection + dedicated DataLoader generator (fixing Codex
     Stage-1A item #2 so Arm B and Arm C receive identical sample & frame ordering under the same seed).
  4. `has_4d_teacher` dynamic 4D teacher tensor schema (`y_stat_gt`, `delta_p_gt`, `flow_valid`) so
     static 3D rooms and dynamic 4D clips train in the same batch.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Literal, Optional, Sequence, Tuple

import numpy as np
import torch
from torch.utils.data import Dataset

from .data_k1_local import (
    DEFAULT_EXCL_DIR,
    DEFAULT_FRAMES_ROOT,
    DEFAULT_MANIFEST_PATH,
    IMAGENET_MEAN,
    IMAGENET_STD,
    QWEN_MEAN,
    QWEN_STD,
    CaptureRecord,
    RoomExclusionGuard,
    _load_rgb_tensor,
    _masked_downsample_depth,
    _scale_intrinsics,
    build_clean_k1_splits,
    canonical_room_keys,
)
from .geo_heads import (
    build_intrinsics_matrix,
    compute_gravity_leveled_poses,
    compute_plucker_rays,
    so3_exp,
    unproject_depth,
)

DEFAULT_E05_JSONL = "/scratch/jjyeung/orch_home_distill/e05_api_factory/pilot0_smoke.jsonl"

_SPAN_TAG_RE = re.compile(
    r"(<(?:verify|think|geo|tool_response|tool_obs|gt_box|teacher_tag|answer)>.*?</(?:verify|think|geo|tool_response|tool_obs|gt_box|teacher_tag|answer)>)",
    re.DOTALL,
)
_PRIVILEGED_TAG_RE = re.compile(
    r"<(?:tool_response|tool_obs|gt_box|teacher_tag|geo)>.*?</(?:tool_response|tool_obs|gt_box|teacher_tag|geo)>",
    re.DOTALL,
)
_ANSWER_SPAN_RE = re.compile(r"<answer>.*?</answer>", re.DOTALL)
_ASSISTANT_TAGS = ("<verify>", "<think>", "<geo>", "<answer>")
_STUDENT_ASSISTANT_TAGS = ("<verify>", "<think>", "<answer>")
_TOOL_TAGS = ("<tool_response>", "<tool_obs>", "<gt_box>", "<teacher_tag>")
_PRIVILEGED_MARKERS = (
    "<geo>",
    "</geo>",
    "<tool_obs>",
    "</tool_obs>",
    "<tool_response>",
    "</tool_response>",
    "<gt_box>",
    "</gt_box>",
    "<teacher_tag>",
    "</teacher_tag>",
    "visible_targets",
    "box_1000",
    "teacher_trace",
)
_PRIVILEGED_INLINE_RE = re.compile(
    r"\b(?:visible_targets|box_1000|teacher_trace|gt_box|teacher_tag)\b|</?(?:geo|tool_obs|tool_response|gt_box|teacher_tag)>",
    re.IGNORECASE,
)


class Stage2RoomExclusionGuard(RoomExclusionGuard):
    """Extends RoomExclusionGuard with ReSTI ScanNet 0000..0149 blocklist & hard train assertion."""

    def __init__(self, excl_dir: str | Path = DEFAULT_EXCL_DIR) -> None:
        self.resti_scannet: set[str] = {f"scannet/scene{i:04d}" for i in range(150)}
        super().__init__(excl_dir=excl_dir)
        self.blocklists["ReSTI_ScanNet"] = set()
        self._add_many("ReSTI_ScanNet", self.resti_scannet)
        # Verify ReSTI ScanNet canary with synthetic rescan suffix
        if "ReSTI_ScanNet" not in self.hits_for_capture("scannet/scene0042_99", "scannet/scene0042"):
            raise RuntimeError("ReSTI_ScanNet canary check failed for scannet/scene0042_99")

    def assert_room_allowed_for_train(
        self, canonical: str, room: Optional[str] = None, k1_split: Optional[str] = None
    ) -> None:
        hits = self.hits_for_capture(canonical, room, k1_split=k1_split)
        if hits:
            raise RuntimeError(
                f"RoomExclusionGuard REFUSED held-out/forbidden room in Stage-2 train: "
                f"canonical={canonical!r}, room={room!r}, hits={hits}"
            )


# ---------------------------------------------------------------------------
# E05 Multi-Turn Epistemic Trace Formatting & Assistant-Only Loss Masking
# ---------------------------------------------------------------------------


@dataclass
class EncodedEpistemicTrace:
    input_ids: torch.Tensor  # [seq_len] long
    attention_mask: torch.Tensor  # [seq_len] long
    labels: torch.Tensor  # [seq_len] long (-100 on prompt & tool_response/tool_obs; token_id on assistant turns)
    assistant_token_count: int
    masked_token_count: int
    wire_text: str


class DeterministicTraceTokenizer:
    """Self-contained deterministic word/XML tokenizer for offline tests & zero-disk VRAM smoke runs."""

    def __init__(self, vocab_size: int = 248320, pad_token_id: int = 0, eos_token_id: int = 2) -> None:
        self.vocab_size = vocab_size
        self.pad_token_id = pad_token_id
        self.eos_token_id = eos_token_id
        self._special = {
            "<pad>": 0,
            "<bos>": 1,
            "<eos>": 2,
            "<verify>": 10,
            "</verify>": 11,
            "<think>": 12,
            "</think>": 13,
            "<geo>": 14,
            "</geo>": 15,
            "<tool_response>": 16,
            "</tool_response>": 17,
            "<tool_obs>": 18,
            "</tool_obs>": 19,
            "<answer>": 20,
            "</answer>": 21,
        }
        self._tok_re = re.compile(r"</?[a-z_]+>|[A-Za-z0-9_.\-]+|[^\sA-Za-z0-9_.\-]")

    def encode(self, text: str, add_special_tokens: bool = False) -> List[int]:
        tokens = self._tok_re.findall(text)
        ids: List[int] = []
        mod = max(self.vocab_size - 64, 256)
        for tok in tokens:
            if tok in self._special:
                ids.append(self._special[tok])
            else:
                h = int.from_bytes(hashlib.md5(tok.encode("utf-8")).digest()[:4], "little")
                ids.append(64 + (h % mod))
        if add_special_tokens:
            ids.append(self.eos_token_id)
        return ids


def load_checkpoint_tokenizer(
    tokenizer_path: str | Path,
    local_files_only: bool = True,
) -> object:
    """Load real HuggingFace checkpoint tokenizer offline (zero network calls)."""
    from transformers import AutoTokenizer

    p = Path(tokenizer_path)
    if local_files_only and not p.exists():
        raise FileNotFoundError(f"Checkpoint tokenizer directory not found: {p}")
    tok = AutoTokenizer.from_pretrained(str(p), local_files_only=local_files_only, trust_remote_code=False)
    if getattr(tok, "pad_token_id", None) is None and getattr(tok, "eos_token_id", None) is not None:
        tok.pad_token = tok.eos_token
    return tok


def strip_privileged_text(text: str) -> str:
    """Physically remove all privileged tool observations, GT boxes, and teacher tags/tokens from text."""
    cleaned = _PRIVILEGED_TAG_RE.sub("", text)
    cleaned = _PRIVILEGED_INLINE_RE.sub("", cleaned)
    # Collapse excessive whitespace/blank lines left by removed blocks
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def assert_no_privileged_tokens(wire_text: str) -> None:
    """Fail closed if any privileged tool/GT/teacher markup remains in student input text."""
    for marker in _PRIVILEGED_MARKERS:
        if marker in wire_text:
            raise ValueError(f"Privileged marker {marker!r} physically present in student input sequence!")


@dataclass(frozen=True)
class ExactJoinKey:
    """Exact join contract between a trace row and an RGB/geometry capture."""

    canonical_capture: str
    frame_ids: Tuple[int, ...]
    crop_k_hash: str
    instance_id: Optional[str] = None
    timestamps: Optional[Tuple[float, ...]] = None


def compute_crop_k_hash(K: torch.Tensor | np.ndarray, grid_hw: Tuple[int, int]) -> str:
    """Deterministic digest of camera intrinsics + raster size for exact trace/RGB join checks."""
    arr = K.detach().cpu().numpy() if torch.is_tensor(K) else np.asarray(K)
    arr_q = np.round(arr.astype(np.float64), decimals=4)
    h = hashlib.sha256()
    h.update(f"{int(grid_hw[0])}x{int(grid_hw[1])}".encode("utf-8"))
    h.update(arr_q.tobytes())
    return h.hexdigest()[:16]


def verify_exact_trace_join(row: Dict[str, object], expected: ExactJoinKey, ts_tol: float = 1e-2) -> None:
    """Require exact `(canonical_capture, frame_ids, crop/K, instance, timestamp)` join.

    Raises `ValueError` on ANY mismatch — never silently pairs room A's trace with room B's RGB.
    """
    row_cap = str(row.get("canonical_capture", row.get("canonical_scene", row.get("canonical", ""))))
    if not row_cap or row_cap != expected.canonical_capture:
        raise ValueError(
            f"Mismatched canonical_capture in trace join: row={row_cap!r} != capture={expected.canonical_capture!r}"
        )

    if "frame_ids" in row and row["frame_ids"] is not None:
        row_frames = tuple(int(x) for x in row["frame_ids"])  # type: ignore[union-attr]
        if row_frames != expected.frame_ids:
            raise ValueError(
                f"Mismatched frame_ids in trace join for {expected.canonical_capture!r}: "
                f"row={row_frames} != capture={expected.frame_ids}"
            )

    if "crop_k_hash" in row and row["crop_k_hash"] is not None:
        if str(row["crop_k_hash"]) != expected.crop_k_hash:
            raise ValueError(
                f"Mismatched crop_k_hash in trace join for {expected.canonical_capture!r}: "
                f"row={row['crop_k_hash']!r} != capture={expected.crop_k_hash!r}"
            )

    if "instance_id" in row and row["instance_id"] is not None and expected.instance_id is not None:
        if str(row["instance_id"]) != expected.instance_id:
            raise ValueError(
                f"Mismatched instance_id in trace join for {expected.canonical_capture!r}: "
                f"row={row['instance_id']!r} != capture={expected.instance_id!r}"
            )

    if "timestamp" in row and row["timestamp"] is not None and expected.timestamps is not None:
        ts_val = float(row["timestamp"])  # type: ignore[arg-type]
        if not any(abs(ts_val - t) <= ts_tol for t in expected.timestamps):
            raise ValueError(
                f"Mismatched timestamp in trace join for {expected.canonical_capture!r}: "
                f"row={ts_val} not in capture timestamps {expected.timestamps}"
            )
    if "timestamps" in row and row["timestamps"] is not None and expected.timestamps is not None:
        row_ts = tuple(float(x) for x in row["timestamps"])  # type: ignore[union-attr]
        if len(row_ts) != len(expected.timestamps) or any(
            abs(a - b) > ts_tol for a, b in zip(row_ts, expected.timestamps)
        ):
            raise ValueError(
                f"Mismatched timestamps sequence in trace join for {expected.canonical_capture!r}: "
                f"row={row_ts} != capture={expected.timestamps}"
            )


def build_spans_from_e05_row(
    prompt: str,
    trace_turns: Optional[Sequence[Dict[str, object]]] = None,
    wire_xml: Optional[str] = None,
    strip_privileged: bool = True,
    tokenizer: Optional[object] = None,
) -> List[Tuple[Literal["user", "assistant", "tool"], str]]:
    """Convert an E05 row into role-tagged spans, physically stripping privileged tool/GT spans by default.

    When `strip_privileged=True` (default for all student training):
      - Physically removes `<tool_response>`, `<tool_obs>`, `<gt_box>`, `<teacher_tag>`, and `<geo>`
        tool calls so privileged observations are NEVER present in student `input_ids` or attention.
      - Uses the checkpoint tokenizer's chat template when available.
    """
    if tokenizer is not None and hasattr(tokenizer, "apply_chat_template") and getattr(tokenizer, "chat_template", None):
        user_prefix = str(
            tokenizer.apply_chat_template(
                [{"role": "user", "content": prompt.strip()}],
                tokenize=False,
                add_generation_prompt=True,
            )
        )
    else:
        user_prefix = f"<|im_start|>user\n{prompt.strip()}<|im_end|>\n<|im_start|>assistant\n"

    spans: List[Tuple[Literal["user", "assistant", "tool"], str]] = [("user", user_prefix)]

    if trace_turns:
        for turn in trace_turns:
            if "verify" in turn and turn["verify"]:
                v_txt = str(turn["verify"]).strip()
                if strip_privileged:
                    v_txt = strip_privileged_text(v_txt)
                if v_txt:
                    if not v_txt.startswith("<verify>"):
                        v_txt = f"<verify>{v_txt}</verify>"
                    spans.append(("assistant", v_txt + "\n"))
            if "think" in turn and turn["think"]:
                t_txt = str(turn["think"]).strip()
                if strip_privileged:
                    t_txt = strip_privileged_text(t_txt)
                if t_txt:
                    if not t_txt.startswith("<think>"):
                        t_txt = f"<think>{t_txt}</think>"
                    spans.append(("assistant", t_txt + "\n"))
            if not strip_privileged:
                call_txt = turn.get("call") or turn.get("geo")
                if call_txt:
                    c_str = str(call_txt).strip()
                    if not c_str.startswith("<geo>"):
                        c_str = f"<geo>{c_str}</geo>"
                    spans.append(("assistant", c_str + "\n"))
                if "tool_response" in turn and turn["tool_response"] is not None:
                    tr = str(turn["tool_response"]).strip()
                    if not tr.startswith("<tool_response>"):
                        tr = f"<tool_response>{tr}</tool_response>"
                    spans.append(("tool", tr + "\n"))
                if "tool_obs" in turn and turn["tool_obs"] is not None:
                    to = str(turn["tool_obs"]).strip()
                    if not to.startswith("<tool_obs>"):
                        to = f"<tool_obs>{to}</tool_obs>"
                    spans.append(("tool", to + "\n"))
            if "answer" in turn and turn["answer"] is not None:
                ans = str(turn["answer"]).strip()
                if strip_privileged:
                    ans = strip_privileged_text(ans)
                if not ans.startswith("<answer>"):
                    ans = f"<answer>{ans}</answer>"
                spans.append(("assistant", ans + "<|im_end|>\n"))
        return spans

    if wire_xml:
        src_xml = strip_privileged_text(wire_xml) if strip_privileged else wire_xml
        parts = _SPAN_TAG_RE.split(src_xml.strip())
        for part in parts:
            s = part.strip()
            if not s:
                continue
            if any(s.startswith(tag) for tag in _TOOL_TAGS):
                if not strip_privileged:
                    spans.append(("tool", s + "\n"))
            elif s.startswith("<geo>"):
                if not strip_privileged:
                    spans.append(("assistant", s + "\n"))
            elif any(s.startswith(tag) for tag in _STUDENT_ASSISTANT_TAGS):
                suffix = "<|im_end|>\n" if s.startswith("<answer>") else "\n"
                spans.append(("assistant", s + suffix))
            else:
                spans.append(("assistant", s + "\n"))
        return spans

    raise ValueError("E05 trace row must provide either trace_turns or wire_xml")


def encode_e05_epistemic_trace(
    prompt: str,
    trace_turns: Optional[Sequence[Dict[str, object]]] = None,
    wire_xml: Optional[str] = None,
    tokenizer: Optional[object] = None,
    max_seq_len: int = 512,
    vocab_size: int = 248320,
    strip_privileged: bool = True,
    allow_surrogate_tokenizer: bool = False,
    reject_truncated_answer: bool = True,
) -> EncodedEpistemicTrace:
    """Encode an E05 trace with real checkpoint tokenizer default, privileged stripping, and truncation guard."""
    if tokenizer is None:
        if not allow_surrogate_tokenizer:
            raise ValueError(
                "Real checkpoint tokenizer is required by default (`allow_surrogate_tokenizer=False`). "
                "Pass a loaded checkpoint tokenizer or explicitly set `allow_surrogate_tokenizer=True` "
                "ONLY in tiny CPU unit tests."
            )
        tok: object = DeterministicTraceTokenizer(vocab_size=vocab_size)
    else:
        tok = tokenizer

    spans = build_spans_from_e05_row(
        prompt=prompt,
        trace_turns=trace_turns,
        wire_xml=wire_xml,
        strip_privileged=strip_privileged,
        tokenizer=tok,
    )

    input_ids: List[int] = []
    labels: List[int] = []
    wire_chunks: List[str] = []
    answer_end_idx: Optional[int] = None

    for role, text in spans:
        wire_chunks.append(text)
        if hasattr(tok, "encode"):
            piece_ids = list(tok.encode(text, add_special_tokens=False))
        else:
            piece_ids = list(tok(text, add_special_tokens=False)["input_ids"])
        input_ids.extend(piece_ids)
        if role == "assistant":
            labels.extend(piece_ids)
            if "<answer>" in text:
                answer_end_idx = len(input_ids)
        else:
            labels.extend([-100] * len(piece_ids))

    wire_text = "".join(wire_chunks)
    if strip_privileged:
        assert_no_privileged_tokens(wire_text)

    if len(input_ids) > max_seq_len:
        if reject_truncated_answer and answer_end_idx is not None and answer_end_idx > max_seq_len:
            raise ValueError(
                f"Truncated answer rejected: answer ends at token {answer_end_idx} > max_seq_len={max_seq_len}."
            )
        if all(l == -100 for l in labels[:max_seq_len]) and any(l != -100 for l in labels):
            if reject_truncated_answer:
                raise ValueError(
                    f"Truncated assistant span rejected: prompt exceeds max_seq_len={max_seq_len}."
                )
            first_asst = next(i for i, l in enumerate(labels) if l != -100)
            keep_prompt = max(1, min(first_asst, max_seq_len // 3))
            keep_rest = max_seq_len - keep_prompt
            input_ids = input_ids[:keep_prompt] + input_ids[first_asst : first_asst + keep_rest]
            labels = labels[:keep_prompt] + labels[first_asst : first_asst + keep_rest]
        else:
            input_ids = input_ids[:max_seq_len]
            labels = labels[:max_seq_len]

    valid_len = len(input_ids)
    attn_mask = [1] * valid_len
    pad_id = int(getattr(tok, "pad_token_id", 0) or 0)
    if valid_len < max_seq_len:
        pad_n = max_seq_len - valid_len
        input_ids.extend([pad_id] * pad_n)
        labels.extend([-100] * pad_n)
        attn_mask.extend([0] * pad_n)

    ids_t = torch.tensor(input_ids, dtype=torch.long)
    attn_t = torch.tensor(attn_mask, dtype=torch.long)
    lbl_t = torch.tensor(labels, dtype=torch.long)
    asst_cnt = int((lbl_t != -100).sum().item())
    masked_cnt = int(((lbl_t == -100) & (attn_t == 1)).sum().item())

    return EncodedEpistemicTrace(
        input_ids=ids_t,
        attention_mask=attn_t,
        labels=lbl_t,
        assistant_token_count=asst_cnt,
        masked_token_count=masked_cnt,
        wire_text=wire_text,
    )


def encode_geometry_only_placeholder(
    tokenizer: object,
    max_seq_len: int = 256,
) -> EncodedEpistemicTrace:
    """Geometry-only example emitted when a capture has no exact-matching trace (never borrows another room!)."""
    prompt = "<|im_start|>user\nEstimate dense 3D scene geometry.<|im_end|>\n"
    if hasattr(tokenizer, "encode"):
        ids = list(tokenizer.encode(prompt, add_special_tokens=False))[:max_seq_len]
    else:
        ids = list(tokenizer(prompt, add_special_tokens=False)["input_ids"])[:max_seq_len]
    valid_len = len(ids)
    pad_id = int(getattr(tokenizer, "pad_token_id", 0) or 0)
    attn = [1] * valid_len + [0] * (max_seq_len - valid_len)
    ids = ids + [pad_id] * (max_seq_len - valid_len)
    labels = [-100] * max_seq_len
    return EncodedEpistemicTrace(
        input_ids=torch.tensor(ids, dtype=torch.long),
        attention_mask=torch.tensor(attn, dtype=torch.long),
        labels=torch.tensor(labels, dtype=torch.long),
        assistant_token_count=0,
        masked_token_count=valid_len,
        wire_text=prompt,
    )


def load_clean_e05_traces(
    jsonl_path: str | Path = DEFAULT_E05_JSONL,
    guard: Optional[Stage2RoomExclusionGuard] = None,
) -> Tuple[List[Dict[str, object]], Dict[str, List[Dict[str, object]]]]:
    """Load E05 multi-turn traces and verify zero held-out/benchmark room leakage."""
    active_guard = guard if guard is not None else Stage2RoomExclusionGuard()
    rows: List[Dict[str, object]] = []
    by_scene: Dict[str, List[Dict[str, object]]] = {}

    path = Path(jsonl_path)
    if not path.is_file():
        return rows, by_scene

    with path.open("r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, start=1):
            s = line.strip()
            if not s:
                continue
            row = json.loads(s)
            scene = str(row.get("canonical_scene", row.get("canonical", "")))
            room = str(row.get("canonical_room", row.get("room", scene)))
            # Hard assertion: refuse any row belonging to a held-out or benchmark room
            active_guard.assert_room_allowed_for_train(scene, room)
            rows.append(row)
            by_scene.setdefault(scene, []).append(row)
    return rows, by_scene


# ---------------------------------------------------------------------------
# Stage-2 Unified Spatial Dataset (K1 3D + E05 Multi-Turn Traces + 4D Masking)
# ---------------------------------------------------------------------------


class Stage2SpatialDataset(Dataset):
    """Stage-2 dataset combining clean K1 3D captures, E05 multi-turn traces, and 4D teacher masking."""

    def __init__(
        self,
        split: Literal["train", "val"] = "train",
        num_views: int = 8,
        grid_h: int = 20,
        grid_w: int = 20,
        max_seq_len: int = 256,
        vocab_size: int = 248320,
        flow_horizons: Tuple[int, ...] = (-1, 1, 4, 16),
        manifest_path: str | Path = DEFAULT_MANIFEST_PATH,
        frames_root: str | Path = DEFAULT_FRAMES_ROOT,
        excl_dir: str | Path = DEFAULT_EXCL_DIR,
        e05_jsonl: Optional[str | Path] = DEFAULT_E05_JSONL,
        records_override: Optional[Sequence[CaptureRecord]] = None,
        random_subsample: bool = False,
        seed: int = 20261128,
        max_captures: Optional[int] = None,
        tokenizer: Optional[object] = None,
        tokenizer_path: Optional[str | Path] = None,
        allow_surrogate_tokenizer: bool = False,
        strip_privileged: bool = True,
        strict_exact_joins: bool = True,
        use_gauge_twins: bool = False,
        gauge_twin_modes: Tuple[str, ...] = ("intrinsics", "mirror", "reversal", "reference_change"),
    ) -> None:
        super().__init__()
        if grid_h % 2 != 0 or grid_w % 2 != 0:
            raise ValueError(f"grid_h and grid_w must be even, got {(grid_h, grid_w)}")

        self.guard = Stage2RoomExclusionGuard(excl_dir=excl_dir)
        self.split = split
        self.num_views = num_views
        self.grid_h = grid_h
        self.grid_w = grid_w
        self.hm = grid_h // 2
        self.wm = grid_w // 2
        self.max_seq_len = max_seq_len
        self.vocab_size = vocab_size
        self.flow_horizons = tuple(flow_horizons)
        self.random_subsample = random_subsample and (split == "train")
        self.seed = seed
        self.epoch = 0
        self.strip_privileged = bool(strip_privileged)
        self.strict_exact_joins = bool(strict_exact_joins)
        self.use_gauge_twins = bool(use_gauge_twins)
        self.gauge_twin_modes = tuple(gauge_twin_modes)

        if tokenizer is not None:
            self.tokenizer: object = tokenizer
        elif tokenizer_path is not None:
            self.tokenizer = load_checkpoint_tokenizer(tokenizer_path, local_files_only=True)
        elif allow_surrogate_tokenizer:
            self.tokenizer = DeterministicTraceTokenizer(vocab_size=vocab_size)
        else:
            raise ValueError(
                "Stage2SpatialDataset requires a real checkpoint tokenizer (`tokenizer` or `tokenizer_path`). "
                "Set `allow_surrogate_tokenizer=True` ONLY in tiny CPU unit tests."
            )

        if records_override is not None:
            recs = list(records_override)
        else:
            train_recs, val_recs, _, summary = build_clean_k1_splits(
                manifest_path=manifest_path,
                frames_root=frames_root,
                excl_dir=excl_dir,
            )
            self.split_summary = summary
            recs = train_recs if split == "train" else val_recs

        # Enforce hard RoomExclusionGuard verification on every training capture
        if split == "train":
            for r in recs:
                self.guard.assert_room_allowed_for_train(r.canonical, r.room, k1_split=r.k1_split)

        if max_captures is not None:
            recs = recs[:max_captures]
        self.records: List[CaptureRecord] = recs

        self.e05_rows: List[Dict[str, object]] = []
        self.e05_by_scene: Dict[str, List[Dict[str, object]]] = {}
        if split == "train" and e05_jsonl is not None and Path(e05_jsonl).is_file():
            self.e05_rows, self.e05_by_scene = load_clean_e05_traces(e05_jsonl, guard=self.guard)

    def set_epoch(self, epoch: int) -> None:
        self.epoch = int(epoch)

    def __len__(self) -> int:
        return len(self.records)

    def _select_indices_deterministic(self, canonical: str, valid_flags: np.ndarray) -> np.ndarray:
        """Capture/epoch-keyed view sampling (fixes Codex Stage-1A item #2)."""
        n_total = len(valid_flags)
        valid_idx = np.where(valid_flags)[0]
        pool = valid_idx if len(valid_idx) >= self.num_views else np.arange(n_total)
        if len(pool) == self.num_views:
            return pool.astype(np.int64)
        if self.random_subsample and len(pool) > self.num_views:
            key_str = f"{canonical}::seed={self.seed}::epoch={self.epoch}"
            sub_seed = int.from_bytes(hashlib.sha256(key_str.encode("utf-8")).digest()[:8], "little")
            local_rng = np.random.default_rng(sub_seed)
            edges = np.linspace(0, len(pool), self.num_views + 1)
            chosen = []
            for i in range(self.num_views):
                lo = int(math.floor(edges[i]))
                hi = min(max(lo + 1, int(math.floor(edges[i + 1]))), len(pool))
                chosen.append(pool[int(local_rng.integers(lo, hi))])
            return np.asarray(chosen, dtype=np.int64)
        pos = np.linspace(0, len(pool) - 1, self.num_views).round().astype(np.int64)
        return pool[pos].astype(np.int64)

    def _build_trace_for_capture(
        self,
        rec: CaptureRecord,
        idx: int,
        sel_indices: np.ndarray,
        K_fine: torch.Tensor,
        timestamps: torch.Tensor,
        depth_gt: torch.Tensor,
        depth_valid: torch.Tensor,
        trans_gt: torch.Tensor,
        explicit_row: Optional[Dict[str, object]] = None,
    ) -> Tuple[EncodedEpistemicTrace, bool]:
        """Exact-join trace lookup; missing match -> geometry-only example (NEVER pairs another room's trace!)."""
        expected_key = ExactJoinKey(
            canonical_capture=rec.canonical,
            frame_ids=tuple(int(i) for i in sel_indices.tolist()),
            crop_k_hash=compute_crop_k_hash(K_fine, (self.grid_h, self.grid_w)),
            timestamps=tuple(float(t) for t in timestamps.tolist()),
        )

        if explicit_row is not None:
            verify_exact_trace_join(explicit_row, expected_key)
            enc = encode_e05_epistemic_trace(
                prompt=str(explicit_row["prompt"]),
                trace_turns=explicit_row.get("trace_turns"),  # type: ignore[arg-type]
                wire_xml=explicit_row.get("wire_xml"),  # type: ignore[arg-type]
                tokenizer=self.tokenizer,
                max_seq_len=self.max_seq_len,
                vocab_size=self.vocab_size,
                strip_privileged=self.strip_privileged,
                allow_surrogate_tokenizer=True,
                reject_truncated_answer=True,
            )
            return enc, True

        scene_rows = self.e05_by_scene.get(rec.canonical)
        if scene_rows:
            # Find an exact-matching trace for this capture (never silently borrow another room or mismatched join!)
            ordered = [scene_rows[(idx + self.epoch + offset) % len(scene_rows)] for offset in range(len(scene_rows))]
            for row in ordered:
                try:
                    verify_exact_trace_join(row, expected_key)
                except ValueError:
                    if self.strict_exact_joins:
                        continue
                    raise
                enc = encode_e05_epistemic_trace(
                    prompt=str(row["prompt"]),
                    trace_turns=row.get("trace_turns"),  # type: ignore[arg-type]
                    wire_xml=row.get("wire_xml"),  # type: ignore[arg-type]
                    tokenizer=self.tokenizer,
                    max_seq_len=self.max_seq_len,
                    vocab_size=self.vocab_size,
                    strip_privileged=self.strip_privileged,
                    allow_surrogate_tokenizer=True,
                    reject_truncated_answer=True,
                )
                return enc, True

        # Missing exact match -> clean geometry-only example (labels = all -100, zero cross-room contamination!)
        return encode_geometry_only_placeholder(self.tokenizer, max_seq_len=self.max_seq_len), False

    def __getitem__(self, idx: int) -> Dict[str, object]:
        rec = self.records[idx]
        if self.split == "train":
            self.guard.assert_room_allowed_for_train(rec.canonical, rec.room, k1_split=rec.k1_split)

        with np.load(rec.gt_path, allow_pickle=False) as z:
            depth_all = z["depth"]
            K_all = z["K_frames"] if "K_frames" in z.files else np.broadcast_to(z["K"], (32, 3, 3)).copy()
            c2w_all = z["c2w"]
            valid_all = z["valid"].astype(bool)

        finite_pose = np.isfinite(c2w_all).all(axis=(1, 2)) & np.isfinite(K_all).all(axis=(1, 2))
        sel = self._select_indices_deterministic(rec.canonical, valid_all & finite_pose)

        depth_sel = depth_all[sel]
        K_sel = K_all[sel]
        c2w_sel = c2w_all[sel].astype(np.float64)
        vm_sel = (valid_all & finite_pose)[sel]
        src_h, src_w = depth_sel.shape[1], depth_sel.shape[2]

        R_c2w = c2w_sel[:, :3, :3]
        t_c2w = c2w_sel[:, :3, 3]
        R_w2c = np.swapaxes(R_c2w, -1, -2)
        t_w2c = -np.einsum("nij,nj->ni", R_w2c, t_c2w)

        z_world = np.array([0.0, 0.0, 1.0], dtype=np.float64)
        grav_cam = np.einsum("nij,j->ni", R_w2c, z_world)
        grav_cam = grav_cam / np.linalg.norm(grav_cam, axis=-1, keepdims=True).clip(min=1e-7)

        rot_t = torch.from_numpy(R_w2c.astype(np.float32)).unsqueeze(0)
        trans_t = torch.from_numpy(t_w2c.astype(np.float32)).unsqueeze(0)
        grav_t = torch.from_numpy(grav_cam.astype(np.float32)).unsqueeze(0)
        rot_canon, trans_canon = compute_gravity_leveled_poses(rot_t, trans_t, grav_t[:, 0])
        rot_gt = rot_canon.squeeze(0)
        trans_gt = trans_canon.squeeze(0)
        gravity_gt = grav_t.squeeze(0)

        fx_w = np.clip(np.abs(K_sel[:, 0, 0]) / float(src_w), 0.1, 10.0)
        fy_h = np.clip(np.abs(K_sel[:, 1, 1]) / float(src_h), 0.1, 10.0)
        log_fx_w_gt = torch.from_numpy(np.log(fx_w).astype(np.float32))
        log_fy_h_gt = torch.from_numpy(np.log(fy_h).astype(np.float32))

        depth_fine, depth_valid = _masked_downsample_depth(depth_sel, self.grid_h, self.grid_w)
        depth_gt = torch.from_numpy(depth_fine)
        depth_valid_t = torch.from_numpy(depth_valid) & torch.from_numpy(vm_sel)[:, None, None]

        K_fine = torch.from_numpy(_scale_intrinsics(K_sel, src_h, src_w, self.grid_h, self.grid_w))
        K_merged = torch.from_numpy(_scale_intrinsics(K_sel, src_h, src_w, self.hm, self.wm))

        plucker_gt = compute_plucker_rays(K_merged, rot_gt, trans_gt, self.hm, self.wm)
        pmap_gt = unproject_depth(depth_gt, K_fine, rot_gt, trans_gt)
        pmap_gt = torch.where(depth_valid_t.unsqueeze(-1), pmap_gt, torch.zeros_like(pmap_gt))

        frame_paths = [rec.anchor_frame_paths[int(i)] for i in sel]
        timestamps = torch.tensor([rec.anchor_timestamps[int(i)] for i in sel], dtype=torch.float32)

        trace, has_lm_target = self._build_trace_for_capture(
            rec, idx, sel, K_fine, timestamps, depth_gt, depth_valid_t, trans_gt
        )
        n_horiz = len(self.flow_horizons)

        sample: Dict[str, object] = {
            "rgb_qwen": _load_rgb_tensor(frame_paths, self.grid_h * 16, self.grid_w * 16, QWEN_MEAN, QWEN_STD),
            "rgb_da3": _load_rgb_tensor(frame_paths, self.grid_h * 14, self.grid_w * 14, IMAGENET_MEAN, IMAGENET_STD),
            "input_ids": trace.input_ids,
            "attention_mask": trace.attention_mask,
            "labels": trace.labels,
            "has_lm_target": torch.tensor(has_lm_target, dtype=torch.bool),
            "depth_gt": depth_gt,
            "depth_valid": depth_valid_t,
            "rot_gt": rot_gt,
            "trans_gt": trans_gt,
            "gravity_gt": gravity_gt,
            "log_fx_w_gt": log_fx_w_gt,
            "log_fy_h_gt": log_fy_h_gt,
            "K_fine": K_fine,
            "K_merged": K_merged,
            "plucker_gt": plucker_gt,
            "pmap_gt": pmap_gt,
            "metric_scale_locked": torch.tensor(1.0, dtype=torch.float32),
            "has_4d_teacher": torch.tensor(False, dtype=torch.bool),
            "y_stat_gt": torch.ones((self.num_views, self.grid_h, self.grid_w), dtype=torch.float32),
            "delta_p_gt": torch.zeros((self.num_views, self.grid_h, self.grid_w, n_horiz, 3), dtype=torch.float32),
            "flow_valid": torch.zeros((self.num_views, self.grid_h, self.grid_w, n_horiz), dtype=torch.bool),
            "view_mask": torch.from_numpy(vm_sel.astype(bool)),
            "timestamps": timestamps,
            "frame_ids": torch.from_numpy(sel.astype(np.int64)),
            "capture_id": rec.canonical,
            "room_id": rec.room,
            "dataset": rec.dataset,
        }
        return sample


def collate_stage2_batch(items: Sequence[Dict[str, object]]) -> Dict[str, object]:
    out: Dict[str, object] = {}
    for k in items[0].keys():
        v0 = items[0][k]
        if torch.is_tensor(v0):
            out[k] = torch.stack([it[k] for it in items], dim=0)
        else:
            out[k] = [it[k] for it in items]
    return out


def build_synthetic_stage2_batch(
    batch_size: int = 1,
    num_views: int = 8,
    grid_h: int = 20,
    grid_w: int = 20,
    seq_len: int = 128,
    vocab_size: int = 248320,
    teacher_dim: int = 3072,
    flow_horizons: Tuple[int, ...] = (-1, 1, 4, 16),
    has_4d_teacher: bool = True,
    include_vla: bool = False,
    device: Optional[torch.device] = None,
    dtype: torch.dtype = torch.float32,
    seed: int = 42,
) -> Tuple[Dict[str, torch.Tensor], torch.Tensor]:
    """Build an exact-shape synthetic Stage-2 batch + teacher features (`0 GB` disk footprint)."""
    gen = torch.Generator(device="cpu").manual_seed(seed)
    hm, wm = grid_h // 2, grid_w // 2
    n_horiz = len(flow_horizons)

    rgb_qwen = torch.randn((batch_size, num_views, 3, grid_h * 16, grid_w * 16), generator=gen, dtype=dtype)
    rgb_da3 = torch.randn((batch_size, num_views, 3, grid_h * 14, grid_w * 14), generator=gen, dtype=dtype)

    # Encode a realistic student-clean trace (privileged tool observations physically stripped!)
    trace = encode_e05_epistemic_trace(
        prompt="In meters, compute the shortest unobstructed 3D surface gap between the chair and table.",
        trace_turns=[
            {
                "verify": "Verify wide-baseline parallax >= 15 deg across visible views.",
                "think": "Locate chair and table in canonical +Z-up coordinates and compute surface gap.",
                "answer": "1.42",
            },
        ],
        max_seq_len=seq_len,
        vocab_size=vocab_size,
        strip_privileged=True,
        allow_surrogate_tokenizer=True,
        reject_truncated_answer=False,
    )
    input_ids = trace.input_ids.unsqueeze(0).expand(batch_size, -1).clone()
    attention_mask = trace.attention_mask.unsqueeze(0).expand(batch_size, -1).clone()
    labels = trace.labels.unsqueeze(0).expand(batch_size, -1).clone()

    depth_gt = torch.empty((batch_size, num_views, grid_h, grid_w), dtype=torch.float32).uniform_(0.8, 4.5, generator=gen)
    depth_valid = torch.ones((batch_size, num_views, grid_h, grid_w), dtype=torch.bool)
    w_rot = torch.randn((batch_size, num_views, 3), generator=gen, dtype=torch.float32) * 0.15
    w_rot[:, 0] = 0.0
    rot_gt = so3_exp(w_rot)
    trans_gt = torch.randn((batch_size, num_views, 3), generator=gen, dtype=torch.float32) * 0.4
    trans_gt[:, 0] = 0.0
    gravity_gt = torch.tensor([0.0, 0.0, 1.0], dtype=torch.float32).view(1, 1, 3).expand(batch_size, num_views, 3).clone()
    rot_gt, trans_gt = compute_gravity_leveled_poses(rot_gt, trans_gt, gravity_gt[:, 0])

    log_fx_w_gt = torch.zeros((batch_size, num_views), dtype=torch.float32)
    log_fy_h_gt = torch.zeros((batch_size, num_views), dtype=torch.float32)
    K_fine = build_intrinsics_matrix(log_fx_w_gt, log_fy_h_gt, width=grid_w, height=grid_h)
    K_merged = build_intrinsics_matrix(log_fx_w_gt, log_fy_h_gt, width=wm, height=hm)
    plucker_gt = compute_plucker_rays(K_merged, rot_gt, trans_gt, hm, wm)
    pmap_gt = unproject_depth(depth_gt, K_fine, rot_gt, trans_gt)

    batch: Dict[str, torch.Tensor] = {
        "rgb_qwen": rgb_qwen,
        "rgb_da3": rgb_da3,
        "input_ids": input_ids,
        "attention_mask": attention_mask,
        "labels": labels,
        "depth_gt": depth_gt,
        "depth_valid": depth_valid,
        "rot_gt": rot_gt,
        "trans_gt": trans_gt,
        "gravity_gt": gravity_gt,
        "log_fx_w_gt": log_fx_w_gt,
        "log_fy_h_gt": log_fy_h_gt,
        "plucker_gt": plucker_gt,
        "pmap_gt": pmap_gt,
        "metric_scale_locked": torch.ones((batch_size,), dtype=torch.float32),
        "has_4d_teacher": torch.full((batch_size,), bool(has_4d_teacher), dtype=torch.bool),
        "y_stat_gt": (torch.rand((batch_size, num_views, grid_h, grid_w), generator=gen) > 0.2).float(),
        "delta_p_gt": torch.randn((batch_size, num_views, grid_h, grid_w, n_horiz, 3), generator=gen) * 0.05,
        "flow_valid": torch.ones((batch_size, num_views, grid_h, grid_w, n_horiz), dtype=torch.bool),
        "view_mask": torch.ones((batch_size, num_views), dtype=torch.bool),
        "timestamps": torch.linspace(0.0, 1.0, num_views).unsqueeze(0).expand(batch_size, -1).clone(),
    }
    if include_vla:
        batch["actions_gt"] = torch.randn((batch_size, 8, 7), generator=gen, dtype=dtype)
        batch["proprio"] = torch.randn((batch_size, 8), generator=gen, dtype=dtype)

    teacher_feats = torch.randn((batch_size, num_views, hm * wm, teacher_dim), generator=gen, dtype=dtype)

    if device is not None:
        batch = {k: v.to(device, non_blocking=True) for k, v in batch.items()}
        teacher_feats = teacher_feats.to(device, non_blocking=True)
    return batch, teacher_feats


# ---------------------------------------------------------------------------
# Modular GaugeTwin Paired Augmentations (intrinsics, mirror, reversal, ref)
# ---------------------------------------------------------------------------

GaugeTwinMode = Literal["intrinsics", "mirror", "reversal", "reference_change"]


def apply_gauge_twin(
    sample: Dict[str, object],
    mode: GaugeTwinMode,
    crop_scale: float = 0.80,
    ref_shift: int = 1,
    flow_horizons: Tuple[int, ...] = (-1, 1, 4, 16),
    mirror_signed_fx_only: bool = False,
) -> Dict[str, object]:
    """Generate an exact matched GaugeTwin sample with physically consistent geometry.

    Supports all 4 Astra 6.2 Round-2 GaugeTwin transforms:
      - `intrinsics`: exact center-crop & zoom updating `(fx, fy, cx, cy)`, `K_fine`, `K_merged`,
        `log_fx_w_gt`, `log_fy_h_gt`, `plucker_gt`, and `pmap_gt`.
      - `mirror`: horizontal image/depth flip.
          - Default (`mirror_signed_fx_only=False`): physical 3D scene reflection `M = diag(-1, 1, 1)`
            where polar vectors transform as `v' = M v`, axial vectors / rotations transform as
            `R' = M R M` (`so3_log(R') = det(M) M so3_log(R)`), Plucker moments transform as
            `det(M) M moment`, and `cx' = W - cx` (signed `fx` preserved once).
          - Optional (`mirror_signed_fx_only=True`): keeps 3D world fixed and maps signed intrinsics
            `fx' = -fx, cx' = W - cx` once (MuJoCo mirrored camera parity).
      - `reversal`: reverses view order `n -> N-1-n`, recomputes canonical gravity-leveled poses
        from reordered absolute poses, reverses timestamps, swaps/negates symmetric flow `(-1, +1)`
        and masks asymmetric horizons.
      - `reference_change`: shifts reference view `0 -> ref_shift`, reorders views so `ref_shift`
        becomes view 0, and recomputes canonical poses, `pmap_gt`, and `plucker_gt`.
    """
    out = {k: (v.clone() if torch.is_tensor(v) else v) for k, v in sample.items()}
    rgb_q = out["rgb_qwen"]
    rgb_d = out["rgb_da3"]
    depth_gt = out["depth_gt"]
    depth_valid = out["depth_valid"]
    rot_gt = out["rot_gt"]
    trans_gt = out["trans_gt"]
    gravity_gt = out["gravity_gt"]
    K_fine = out.get("K_fine")
    K_merged = out.get("K_merged")
    assert (
        torch.is_tensor(rgb_q)
        and torch.is_tensor(rgb_d)
        and torch.is_tensor(depth_gt)
        and torch.is_tensor(depth_valid)
        and torch.is_tensor(rot_gt)
        and torch.is_tensor(trans_gt)
        and torch.is_tensor(gravity_gt)
    )

    n_views, h2, w2 = depth_gt.shape
    hm, wm = h2 // 2, w2 // 2
    if not torch.is_tensor(K_fine):
        K_fine = build_intrinsics_matrix(
            out["log_fx_w_gt"],  # type: ignore[arg-type]
            out["log_fy_h_gt"],  # type: ignore[arg-type]
            width=w2,
            height=h2,
        )
    if not torch.is_tensor(K_merged):
        K_merged = build_intrinsics_matrix(
            out["log_fx_w_gt"],  # type: ignore[arg-type]
            out["log_fy_h_gt"],  # type: ignore[arg-type]
            width=wm,
            height=hm,
        )

    if mode == "intrinsics":
        s = float(max(0.5, min(crop_scale, 0.98)))

        def _center_crop_resize(img: torch.Tensor, nearest: bool = False) -> torch.Tensor:
            h_in, w_in = img.shape[-2], img.shape[-1]
            ch = max(2, int(round(h_in * s)))
            cw = max(2, int(round(w_in * s)))
            y0 = (h_in - ch) // 2
            x0 = (w_in - cw) // 2
            cropped = img[..., y0 : y0 + ch, x0 : x0 + cw]
            if cropped.ndim == 3:
                return torch.nn.functional.interpolate(
                    cropped.unsqueeze(1).float(),
                    size=(h_in, w_in),
                    mode="nearest" if nearest else "bilinear",
                    align_corners=None if nearest else False,
                ).squeeze(1).to(img.dtype)
            return torch.nn.functional.interpolate(
                cropped.float(),
                size=(h_in, w_in),
                mode="nearest" if nearest else "bilinear",
                align_corners=None if nearest else False,
            ).to(img.dtype)

        out["rgb_qwen"] = _center_crop_resize(rgb_q, nearest=False)
        out["rgb_da3"] = _center_crop_resize(rgb_d, nearest=False)
        depth_new = _center_crop_resize(depth_gt, nearest=True)
        valid_new = _center_crop_resize(depth_valid.float(), nearest=True) > 0.5

        # Exact intrinsics update for center crop by factor s then resize back to (H, W)
        def _crop_K(K: torch.Tensor, h_k: int, w_k: int) -> torch.Tensor:
            ch = max(2, int(round(h_k * s)))
            cw = max(2, int(round(w_k * s)))
            y0 = (h_k - ch) // 2
            x0 = (w_k - cw) // 2
            sx = float(w_k) / float(cw)
            sy = float(h_k) / float(ch)
            Kn = K.float().clone()
            Kn[..., 0, 0] = Kn[..., 0, 0] * sx
            Kn[..., 1, 1] = Kn[..., 1, 1] * sy
            Kn[..., 0, 2] = (Kn[..., 0, 2] - float(x0)) * sx
            Kn[..., 1, 2] = (Kn[..., 1, 2] - float(y0)) * sy
            return Kn

        K_fine_new = _crop_K(K_fine, h2, w2)
        K_merged_new = _crop_K(K_merged, hm, wm)

        out["depth_gt"] = depth_new
        out["depth_valid"] = valid_new
        out["K_fine"] = K_fine_new
        out["K_merged"] = K_merged_new
        out["log_fx_w_gt"] = torch.log((K_fine_new[:, 0, 0].abs() / float(w2)).clamp(min=1e-3, max=20.0))
        out["log_fy_h_gt"] = torch.log((K_fine_new[:, 1, 1].abs() / float(h2)).clamp(min=1e-3, max=20.0))
        out["plucker_gt"] = compute_plucker_rays(K_merged_new, rot_gt, trans_gt, hm, wm)
        pmap_new = unproject_depth(depth_new, K_fine_new, rot_gt, trans_gt)
        out["pmap_gt"] = torch.where(valid_new.unsqueeze(-1), pmap_new, torch.zeros_like(pmap_new))
        out["gauge_twin_mode"] = "intrinsics"
        return out

    if mode == "mirror":
        out["rgb_qwen"] = torch.flip(rgb_q, dims=[-1])
        out["rgb_da3"] = torch.flip(rgb_d, dims=[-1])
        depth_new = torch.flip(depth_gt, dims=[-1])
        valid_new = torch.flip(depth_valid, dims=[-1])
        out["depth_gt"] = depth_new
        out["depth_valid"] = valid_new

        K_fine_new = K_fine.float().clone()
        K_merged_new = K_merged.float().clone()
        K_fine_new[:, 0, 2] = float(w2) - K_fine_new[:, 0, 2]
        K_merged_new[:, 0, 2] = float(wm) - K_merged_new[:, 0, 2]

        if mirror_signed_fx_only:
            # Map signed intrinsics once (fx -> -fx), keeping 3D world poses fixed
            K_fine_new[:, 0, 0] = -K_fine_new[:, 0, 0]
            K_merged_new[:, 0, 0] = -K_merged_new[:, 0, 0]
            rot_new = rot_gt.float().clone()
            trans_new = trans_gt.float().clone()
            grav_new = gravity_gt.float().clone()
            if "delta_p_gt" in out and torch.is_tensor(out["delta_p_gt"]):
                out["delta_p_gt"] = torch.flip(out["delta_p_gt"], dims=[2])
        else:
            # Physical 3D reflection M = diag(-1, 1, 1):
            # Polar vectors: v' = M v; proper rotations (axial): R' = M R M (det(R') = +1)
            M = torch.diag(torch.tensor([-1.0, 1.0, 1.0], device=rot_gt.device, dtype=torch.float32))
            rot_new = M @ rot_gt.float() @ M
            trans_new = torch.einsum("ij,nj->ni", M, trans_gt.float())
            grav_new = torch.einsum("ij,nj->ni", M, gravity_gt.float())
            if "delta_p_gt" in out and torch.is_tensor(out["delta_p_gt"]):
                dp_flip = torch.flip(out["delta_p_gt"].float(), dims=[2])
                out["delta_p_gt"] = torch.einsum("ij,nhwlj->nhwli", M, dp_flip)

        if "y_stat_gt" in out and torch.is_tensor(out["y_stat_gt"]):
            out["y_stat_gt"] = torch.flip(out["y_stat_gt"], dims=[-1])
        if "flow_valid" in out and torch.is_tensor(out["flow_valid"]):
            out["flow_valid"] = torch.flip(out["flow_valid"], dims=[2])

        out["rot_gt"] = rot_new
        out["trans_gt"] = trans_new
        out["gravity_gt"] = grav_new
        out["K_fine"] = K_fine_new
        out["K_merged"] = K_merged_new
        out["log_fx_w_gt"] = torch.log((K_fine_new[:, 0, 0].abs() / float(w2)).clamp(min=1e-3, max=20.0))
        out["log_fy_h_gt"] = torch.log((K_fine_new[:, 1, 1].abs() / float(h2)).clamp(min=1e-3, max=20.0))
        out["plucker_gt"] = compute_plucker_rays(K_merged_new, rot_new, trans_new, hm, wm)
        pmap_new = unproject_depth(depth_new, K_fine_new, rot_new, trans_new)
        out["pmap_gt"] = torch.where(valid_new.unsqueeze(-1), pmap_new, torch.zeros_like(pmap_new))
        out["gauge_twin_mode"] = "mirror"
        return out

    if mode in ("reversal", "reference_change"):
        if mode == "reversal":
            order = torch.arange(n_views - 1, -1, -1, device=rot_gt.device)
        else:
            shift = int(ref_shift) % max(n_views, 1)
            order = torch.roll(torch.arange(n_views, device=rot_gt.device), shifts=-shift)

        out["rgb_qwen"] = rgb_q[order]
        out["rgb_da3"] = rgb_d[order]
        depth_new = depth_gt[order]
        valid_new = depth_valid[order]
        K_fine_new = K_fine[order]
        K_merged_new = K_merged[order]
        grav_ord = gravity_gt[order]

        # Recompute canonical gravity-leveled poses cleanly from reordered absolute poses!
        rot_new_b, trans_new_b = compute_gravity_leveled_poses(
            rot_gt[order].unsqueeze(0),
            trans_gt[order].unsqueeze(0),
            grav_ord[0:1],
        )
        rot_new = rot_new_b.squeeze(0)
        trans_new = trans_new_b.squeeze(0)

        out["depth_gt"] = depth_new
        out["depth_valid"] = valid_new
        out["rot_gt"] = rot_new
        out["trans_gt"] = trans_new
        out["gravity_gt"] = grav_ord
        out["K_fine"] = K_fine_new
        out["K_merged"] = K_merged_new
        out["log_fx_w_gt"] = out["log_fx_w_gt"][order]  # type: ignore[index]
        out["log_fy_h_gt"] = out["log_fy_h_gt"][order]  # type: ignore[index]
        out["plucker_gt"] = compute_plucker_rays(K_merged_new, rot_new, trans_new, hm, wm)
        pmap_new = unproject_depth(depth_new, K_fine_new, rot_new, trans_new)
        out["pmap_gt"] = torch.where(valid_new.unsqueeze(-1), pmap_new, torch.zeros_like(pmap_new))

        if "view_mask" in out and torch.is_tensor(out["view_mask"]):
            out["view_mask"] = out["view_mask"][order]
        if "frame_ids" in out and torch.is_tensor(out["frame_ids"]):
            out["frame_ids"] = out["frame_ids"][order]
        if "timestamps" in out and torch.is_tensor(out["timestamps"]):
            ts_ord = out["timestamps"][order]
            out["timestamps"] = (ts_ord.max() - ts_ord) if mode == "reversal" else ts_ord
        if "y_stat_gt" in out and torch.is_tensor(out["y_stat_gt"]):
            out["y_stat_gt"] = out["y_stat_gt"][order]

        # Transform world-frame flow vectors into the new canonical world orientation R_new[0] @ R_old[order[0]]^T
        if "delta_p_gt" in out and torch.is_tensor(out["delta_p_gt"]):
            # R_old[order[0]] maps old_world -> cam(order[0]); R_new[0] maps new_world -> cam(order[0])
            # Therefore new_world = R_new[0]^T @ R_old[order[0]] @ old_world
            R_nw_from_ow = rot_new[0].float().transpose(-1, -2) @ rot_gt[order[0]].float()
            dp_ord = out["delta_p_gt"][order].float()
            dp_rot = torch.einsum("ij,nhwlj->nhwli", R_nw_from_ow, dp_ord)
            fv_ord = (
                out["flow_valid"][order].clone()
                if ("flow_valid" in out and torch.is_tensor(out["flow_valid"]))
                else None
            )
            if mode == "reversal":
                # Swap symmetric temporal horizons (-k <-> +k) and mask horizons without a symmetric partner
                horiz_to_idx = {h: i for i, h in enumerate(flow_horizons)}
                dp_rev = torch.zeros_like(dp_rot)
                fv_rev = torch.zeros_like(fv_ord) if fv_ord is not None else None
                for i, h in enumerate(flow_horizons):
                    if -h in horiz_to_idx:
                        j = horiz_to_idx[-h]
                        dp_rev[..., i, :] = dp_rot[..., j, :]
                        if fv_rev is not None and fv_ord is not None:
                            fv_rev[..., i] = fv_ord[..., j]
                out["delta_p_gt"] = dp_rev
                if fv_rev is not None:
                    out["flow_valid"] = fv_rev
            else:
                out["delta_p_gt"] = dp_rot
                if fv_ord is not None:
                    out["flow_valid"] = fv_ord

        out["gauge_twin_mode"] = mode
        return out

    raise ValueError(f"Unsupported GaugeTwin mode={mode!r}")


def make_gauge_twin_pair(
    sample: Dict[str, object],
    mode: GaugeTwinMode = "mirror",
    **kwargs: object,
) -> Tuple[Dict[str, object], Dict[str, object]]:
    """Return an exact matched `(original, twin)` pair for GaugeTwin paired training."""
    twin = apply_gauge_twin(sample, mode=mode, **kwargs)  # type: ignore[arg-type]
    return sample, twin

