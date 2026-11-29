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

import ast
import hashlib
import json
import math
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Literal, Optional, Sequence, Tuple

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
    "gt_box",
    "gt_depth",
    "gt_pose",
    "gt_scale",
    "gt_trans",
    "gt_rot",
    "gt_gravity",
    "tool_obs",
    "tool_response",
    "teacher_tag",
    "slot_id",
)
_PRIVILEGED_KEY_NAMES = frozenset(
    {
        "box_1000",
        "gt_box",
        "gt_depth",
        "gt_pose",
        "gt_scale",
        "gt_trans",
        "gt_rot",
        "gt_gravity",
        "tool_obs",
        "tool_response",
        "visible_targets",
        "teacher_trace",
        "teacher_tag",
        "slot_id",
        "geo",
    }
)
_PRIVILEGED_INLINE_RE = re.compile(
    r"\b(?:visible_targets|box_1000|teacher_trace|gt_box|gt_depth|gt_pose|gt_scale|gt_trans|gt_rot|gt_gravity|teacher_tag|tool_obs|tool_response|slot_id)\b"
    r"|</?(?:geo|tool_obs|tool_response|gt_box|teacher_tag)>",
    re.IGNORECASE,
)
_PRIVILEGED_KV_RE = re.compile(
    r"""(?:["']?\b(?:visible_targets|box_1000|teacher_trace|gt_box|gt_depth|gt_pose|gt_scale|gt_trans|gt_rot|gt_gravity|teacher_tag|tool_obs|tool_response|slot_id)\b["']?\s*[:=]\s*(?:\[[^\]]*\]|\{[^\{\}]*\}|"[^"]*"|'[^']*'|[^\s,;\}\]]+))""",
    re.IGNORECASE,
)


CANONICAL_K1_EXCL_DIR_SHA256 = "0285de23c752026222724bf8c61a356a33ef55054ab0d91a7e5b10d83fd305b8"
CANONICAL_E05_V2_EXCLUSION_SHA256 = "a86f177cc34fa9eea0eab2de80a4b80dea719fa55d8c79ef2f1da8dea71e111b"
_EXCL_REQUIRED_FILES = (
    "R0_ROOMS.txt",
    "dev_scene_exclusions.json",
    "benchmark_scene_exclusions.json",
    "WITHHELD_ROOMS_80.json",
    "K1_SPLIT.json",
)


class Stage2RoomExclusionGuard(RoomExclusionGuard):
    """Extends RoomExclusionGuard with ReSTI ScanNet 0000..0149 blocklist, sealed digest & hard train assertion."""

    def __init__(self, excl_dir: str | Path = DEFAULT_EXCL_DIR) -> None:
        self.resti_scannet: set[str] = {f"scannet/scene{i:04d}" for i in range(150)}
        super().__init__(excl_dir=excl_dir)
        self.blocklists["ReSTI_ScanNet"] = set()
        self._add_many("ReSTI_ScanNet", self.resti_scannet)
        # Verify ReSTI ScanNet canary with synthetic rescan suffix
        if "ReSTI_ScanNet" not in self.hits_for_capture("scannet/scene0042_99", "scannet/scene0042"):
            raise RuntimeError("ReSTI_ScanNet canary check failed for scannet/scene0042_99")
        self.excl_dir_sha256: str = self._compute_excl_dir_sha256()
        self.expected_e05_exclusion_sha256: str = self._resolve_expected_e05_exclusion_sha256()

    def _compute_excl_dir_sha256(self) -> str:
        h = hashlib.sha256()
        for fname in _EXCL_REQUIRED_FILES:
            raw = (self.excl_dir / fname).read_bytes()
            fh = hashlib.sha256(raw).hexdigest()
            h.update(f"{fname}:{fh}\n".encode("utf-8"))
        return h.hexdigest()

    def _resolve_expected_e05_exclusion_sha256(self) -> str:
        pin_file = self.excl_dir / "EXCLUSION_SHA256.txt"
        if pin_file.is_file():
            val = pin_file.read_text(encoding="utf-8").strip().lower()
            if _HEX64_RE.match(val):
                return val
        if self.excl_dir_sha256 == CANONICAL_K1_EXCL_DIR_SHA256:
            return CANONICAL_E05_V2_EXCLUSION_SHA256
        return self.excl_dir_sha256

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
    prompt_attention_mask: Optional[torch.Tensor] = None  # [seq_len] long (1 ONLY on prompt tokens strictly before assistant)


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


def _strip_privileged_structured_obj(obj: Any) -> Any:
    """Recursively remove ALL privileged keys AND their entire payload values from structured dicts/lists."""
    if isinstance(obj, dict):
        cleaned_dict: Dict[Any, Any] = {}
        for k, v in obj.items():
            if str(k).strip().lower() in _PRIVILEGED_KEY_NAMES:
                # Drop BOTH the key and its entire nested payload value!
                continue
            cv = _strip_privileged_structured_obj(v)
            if cv is None:
                continue
            if isinstance(cv, str) and not cv.strip():
                continue
            if isinstance(cv, (dict, list)) and len(cv) == 0:
                continue
            cleaned_dict[k] = cv
        return cleaned_dict if cleaned_dict else None
    if isinstance(obj, (list, tuple)):
        cleaned_list = []
        for item in obj:
            ci = _strip_privileged_structured_obj(item)
            if ci is None:
                continue
            if isinstance(ci, str) and not ci.strip():
                continue
            if isinstance(ci, (dict, list)) and len(ci) == 0:
                continue
            cleaned_list.append(ci)
        return cleaned_list if cleaned_list else None
    if isinstance(obj, str):
        s = strip_privileged_text(obj)
        return s if s else None
    return obj


def _strip_embedded_privileged_braces(text: str) -> str:
    """Scan balanced `{...}` JSON/dict spans in text and strip privileged keys AND their full subtrees."""
    out_parts: List[str] = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == "{":
            # Find matching closing brace accounting for string literals
            depth = 0
            in_str: Optional[str] = None
            esc = False
            j = i
            while j < n:
                ch = text[j]
                if in_str is not None:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == in_str:
                        in_str = None
                else:
                    if ch in ('"', "'"):
                        in_str = ch
                    elif ch == "{":
                        depth += 1
                    elif ch == "}":
                        depth -= 1
                        if depth == 0:
                            break
                j += 1
            if depth == 0 and j < n:
                span = text[i : j + 1]
                if _PRIVILEGED_INLINE_RE.search(span):
                    parsed: Any = None
                    parse_ok = False
                    for parser in (json.loads, ast.literal_eval):
                        try:
                            parsed = parser(span)
                            parse_ok = True
                            break
                        except Exception:
                            continue
                    if parse_ok:
                        cleaned = _strip_privileged_structured_obj(parsed)
                        if cleaned is not None:
                            if isinstance(cleaned, str):
                                out_parts.append(cleaned)
                            else:
                                out_parts.append(json.dumps(cleaned, ensure_ascii=False))
                    # If parse failed on a brace block containing privileged keys, drop the entire block!
                    i = j + 1
                    continue
        out_parts.append(text[i])
        i += 1
    return "".join(out_parts)


_PRIVILEGED_KV_PREFIX_RE = re.compile(
    r"""["']?\b(?:visible_targets|box_1000|teacher_trace|gt_box|gt_depth|gt_pose|gt_scale|gt_trans|gt_rot|gt_gravity|teacher_tag|tool_obs|tool_response|slot_id)\b["']?\s*[:=]\s*""",
    re.IGNORECASE,
)


def _strip_privileged_nested_kv(text: str) -> str:
    """Strip inline `privileged_key = {nested...}` or `privileged_key: [nested...]` payloads of arbitrary depth."""
    out_parts: List[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        m = _PRIVILEGED_KV_PREFIX_RE.search(text, pos)
        if m is None:
            out_parts.append(text[pos:])
            break
        val_start = m.end()
        if val_start < n and text[val_start] in ("{", "["):
            open_ch = text[val_start]
            close_ch = "}" if open_ch == "{" else "]"
            depth = 0
            in_str: Optional[str] = None
            esc = False
            j = val_start
            while j < n:
                ch = text[j]
                if in_str is not None:
                    if esc:
                        esc = False
                    elif ch == "\\":
                        esc = True
                    elif ch == in_str:
                        in_str = None
                else:
                    if ch in ('"', "'"):
                        in_str = ch
                    elif ch == open_ch:
                        depth += 1
                    elif ch == close_ch:
                        depth -= 1
                        if depth == 0:
                            break
                j += 1
            if depth == 0 and j < n:
                out_parts.append(text[pos : m.start()])
                pos = j + 1
                continue
        out_parts.append(text[pos : m.end()])
        pos = m.end()
    return "".join(out_parts)


def strip_privileged_text(text: str) -> str:
    """Physically remove all privileged tool observations, GT boxes, structured payloads, and teacher tags."""
    # 1. Remove full XML privileged blocks first (<geo>...</geo>, <tool_response>...</tool_response>, etc.)
    cleaned = _PRIVILEGED_TAG_RE.sub("", text)
    # 2. Parse balanced JSON/dict payloads mentioning privileged keys and drop keys + ENTIRE nested values!
    cleaned = _strip_embedded_privileged_braces(cleaned)
    # 3. Strip arbitrarily nested inline `key={...}` / `key=[...]` privileged payloads
    cleaned = _strip_privileged_nested_kv(cleaned)
    # 4. Strip inline scalar `key: value` / `key=value` privileged payloads
    cleaned = _PRIVILEGED_KV_RE.sub("", cleaned)
    # 5. Strip any remaining bare privileged marker words or stray tags
    cleaned = _PRIVILEGED_INLINE_RE.sub("", cleaned)
    # Collapse excessive whitespace/blank lines left by removed blocks
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return cleaned


def _clean_text_field(
    val: Any,
    field_name: str,
    strip_privileged: bool = True,
    reject_structured_text_fields: bool = False,
) -> str:
    """Validate allowed field types and strip structured privileged payloads BEFORE rendering."""
    if val is None:
        return ""
    if isinstance(val, (dict, list, tuple)):
        if reject_structured_text_fields:
            raise TypeError(
                f"Structured {type(val).__name__} is disallowed in text field {field_name!r}; expected str."
            )
        if strip_privileged:
            cleaned_obj = _strip_privileged_structured_obj(val)
            if cleaned_obj is None:
                return ""
            if isinstance(cleaned_obj, str):
                return cleaned_obj.strip()
            return strip_privileged_text(json.dumps(cleaned_obj, ensure_ascii=False)).strip()
        return json.dumps(val, ensure_ascii=False).strip()
    if not isinstance(val, (str, int, float)):
        raise TypeError(f"Unsupported type {type(val).__name__} in text field {field_name!r}.")
    s = str(val).strip()
    return strip_privileged_text(s) if strip_privileged else s


_TOOL_TELEMETRY_RE = re.compile(
    r"\bs\d{2,}\b"
    r"|\bf\d{1,2}\b"
    r"|\b(?:reproj(?:ection)?|parallax|box_1000|tool_response|tool_obs|visible_targets|"
    r"teacher_trace|teacher_tag|slot_id|first_t|best_t|vis_f|obb_lwh|pose_cond|"
    r"margin_top2|baseline_ratio|ego_polar|surface_gap|gt_box|gt_depth|gt_pose|"
    r"gt_scale|gt_trans|gt_rot|gt_gravity)\b"
    r"|</?(?:geo|tool_obs|tool_response|gt_box|teacher_tag|think|verify)>",
    re.IGNORECASE,
)
_HEX64_RE = re.compile(r"^[0-9a-fA-F]{64}$")
_HEX16_RE = re.compile(r"^[0-9a-fA-F]{16}$")


def format_frame_index_prompt(prompt: str, frame_ids_0idx: Sequence[int]) -> str:
    """Embed compact 1-indexed anchor frame mapping into multi-view student prompts so frame references are grounded."""
    p = str(prompt).strip()
    if not frame_ids_0idx or "Frame indices (1-indexed):" in p:
        return p
    idx_1 = ", ".join(str(int(f) + 1) for f in frame_ids_0idx)
    return f"Frame indices (1-indexed): [{idx_1}]\n{p}"


def assert_no_privileged_tokens(wire_text: str) -> None:
    """Fail closed if any privileged tool/GT/teacher markup remains in student input text."""
    lower = wire_text.lower()
    for marker in _PRIVILEGED_MARKERS:
        if marker.lower() in lower:
            raise ValueError(f"Privileged marker {marker!r} physically present in student input sequence!")


def assert_no_tool_telemetry(text: str, field_name: str = "student_text") -> None:
    """Fail closed if ANY teacher tool-calling telemetry (slot IDs, parallax, reproj, <geo>, <think>, etc.) leaks (P0.7)."""
    assert_no_privileged_tokens(text)
    m = _TOOL_TELEMETRY_RE.search(text)
    if m is not None:
        raise ValueError(
            f"Teacher tool telemetry {m.group(0)!r} detected in zero-tool {field_name!r}; failing closed!"
        )


def is_e05_v2_row(row: Dict[str, object]) -> bool:
    """Identify real E05 v2 capture-level QA rows (`gt_solver`, `exclusion_sha256`, `contact_frames_1idx`)."""
    gt_solver = row.get("gt_solver")
    return (
        isinstance(gt_solver, dict)
        and "canonical_answer" in gt_solver
        and "exclusion_sha256" in row
        and "contact_frames_1idx" in row
    )


def _normalize_room_identity(room: str) -> str:
    return str(room).strip().replace("::", "/")


def verify_e05_v2_capture_join(
    row: Dict[str, object],
    rec: CaptureRecord,
    guard: Stage2RoomExclusionGuard,
    num_views: int,
    expected_exclusion_sha256: Optional[str] = None,
    expected_crop_k_hash: Optional[str] = None,
    expected_timestamps: Optional[Sequence[float]] = None,
    ts_tol: float = 1e-2,
    allow_deferred_crop_k_hash: bool = False,
) -> Tuple[int, ...]:
    """Fail-closed exact capture-level join for real E05 v2 schema (P0.6 & P0.7).

    Validates:
      1. Exact `(canonical_scene, canonical_room, dataset)` match against leak-checked K1 train capture
         (comparing `canonical_room` strictly against `rec.room` without mixing in `canonical_scene`!).
      2. Hard `Stage2RoomExclusionGuard` check on BOTH row and capture.
      3. Valid 64-hex `exclusion_sha256` matching the canonical expected exclusion digest from `guard`
         (or explicit `expected_exclusion_sha256`) — NEVER accepts arbitrary 64-hex digests!
      4. Strict validation of BOTH `contact_frames_1idx` AND `frame_ids` (whenever present): every entry
         must be integer & in bounds `[0, len(rec.anchor_frame_paths))`, `contact_frames_1idx` must be a
         subset of `frame_ids` when both are present, and unique required frame count `<= num_views`.
      5. Fail-closed validation of `crop_k_hash` and `timestamps`/`timestamp` whenever present in `row`
         (rejecting malformed/mismatched hashes and non-finite or mismatched timestamps!).
      6. Capture-level vs instance-grounded separation: explicitly instance-grounded rows fail closed.
      7. Non-empty clean `prompt` and `gt_solver['canonical_answer']` passing `assert_no_tool_telemetry`.
    """
    row_scene = str(row.get("canonical_capture", row.get("canonical_scene", row.get("canonical", "")))).strip()
    row_room = str(row.get("canonical_room", row.get("room", ""))).strip()
    if not row_scene or row_scene != rec.canonical:
        raise ValueError(f"Mismatched canonical_scene in E05 v2 join: row={row_scene!r} != capture={rec.canonical!r}")

    row_ds = row.get("dataset")
    if row_ds is not None and str(row_ds).strip() != "" and str(row_ds).strip() != rec.dataset:
        raise ValueError(f"Mismatched dataset in E05 v2 join for {rec.canonical!r}: row={row_ds!r} != {rec.dataset!r}")

    if not row_room:
        raise ValueError(f"Missing canonical_room in E05 v2 join for {rec.canonical!r}; failing closed.")
    if _normalize_room_identity(row_room) != _normalize_room_identity(rec.room):
        raise ValueError(
            f"Mismatched canonical_room in E05 v2 join for {rec.canonical!r}: row={row_room!r} != capture={rec.room!r}"
        )

    guard.assert_room_allowed_for_train(rec.canonical, rec.room, k1_split=rec.k1_split)
    guard.assert_room_allowed_for_train(row_scene, row_room)

    # Validate exclusion_sha256 strictly against expected canonical digest (NEVER format-only!)
    excl_sha = str(row.get("exclusion_sha256", "")).strip()
    if not _HEX64_RE.match(excl_sha):
        raise ValueError(f"Missing or malformed exclusion_sha256 in E05 v2 join for {rec.canonical!r}: {excl_sha!r}")
    exp_excl = (
        str(expected_exclusion_sha256).strip()
        if expected_exclusion_sha256 is not None
        else str(getattr(guard, "expected_e05_exclusion_sha256", "")).strip()
    )
    if not exp_excl or not _HEX64_RE.match(exp_excl):
        raise ValueError(
            f"Missing canonical expected_exclusion_sha256 for E05 v2 join on {rec.canonical!r}; failing closed."
        )
    if excl_sha.lower() != exp_excl.lower():
        raise ValueError(
            f"Mismatched exclusion_sha256 in E05 v2 join for {rec.canonical!r}: "
            f"row={excl_sha!r} != expected={exp_excl!r}"
        )

    # Separate capture-level QA rows from explicitly instance-grounded rows (still fail closed on instance mismatch!)
    row_inst = row.get("instance_id")
    if bool(row.get("instance_grounded", False)) or (row_inst is not None and str(row_inst).strip() != ""):
        raise ValueError(
            f"Instance-grounded E05 v2 row (instance_id={row_inst!r}) cannot join capture-level K1 record {rec.canonical!r}; failing closed."
        )

    # Validate BOTH contact_frames_1idx AND frame_ids (whenever present) strictly within capture frame count!
    n_cap_frames = len(rec.anchor_frame_paths)
    if n_cap_frames <= 0:
        raise ValueError(f"Capture {rec.canonical!r} has 0 anchor frames.")

    cf0_raw = _parse_contact_frames_0idx(row, rec.canonical)
    for f0 in cf0_raw:
        if f0 < 0 or f0 >= n_cap_frames:
            raise ValueError(
                f"Out-of-bounds contact_frames_1idx entry ({f0 + 1}) for capture {rec.canonical!r} (n_frames={n_cap_frames})"
            )
    all_frames_0 = _extract_row_frame_ids_0idx(row, rec.canonical)
    for f0 in all_frames_0:
        if f0 < 0 or f0 >= n_cap_frames:
            raise ValueError(
                f"Out-of-bounds frame_ids entry ({f0}) for capture {rec.canonical!r} (n_frames={n_cap_frames})"
            )

    cf0 = tuple(sorted(set(cf0_raw)))
    if len(cf0) > num_views:
        raise ValueError(
            f"contact_frames_exceed_num_views: row requires {len(cf0)} contact frames > num_views={num_views} for {rec.canonical!r}"
        )

    # Validate optional crop_k_hash strictly whenever present (NEVER silently ignored!)
    if "crop_k_hash" in row and row["crop_k_hash"] is not None:
        row_crop_hash = str(row["crop_k_hash"]).strip()
        if not _HEX16_RE.match(row_crop_hash):
            raise ValueError(
                f"Malformed crop_k_hash in E05 v2 join for {rec.canonical!r}: {row_crop_hash!r}"
            )
        if expected_crop_k_hash is not None:
            if row_crop_hash.lower() != str(expected_crop_k_hash).strip().lower():
                raise ValueError(
                    f"Mismatched crop_k_hash in E05 v2 join for {rec.canonical!r}: "
                    f"row={row_crop_hash!r} != capture={expected_crop_k_hash!r}"
                )
        elif not allow_deferred_crop_k_hash:
            raise ValueError(
                f"Unverified crop_k_hash={row_crop_hash!r} supplied in E05 v2 join for {rec.canonical!r} "
                "without expected_crop_k_hash; failing closed."
            )

    # Validate optional timestamps / timestamp strictly whenever present (reject NaN/Inf and mismatches!)
    ref_ts = (
        tuple(float(t) for t in expected_timestamps)
        if expected_timestamps is not None
        else tuple(float(rec.anchor_timestamps[f]) for f in all_frames_0)
    )
    if any(not math.isfinite(t) for t in ref_ts):
        raise ValueError(f"Non-finite capture timestamps for {rec.canonical!r}: {ref_ts}")

    if "timestamp" in row and row["timestamp"] is not None:
        try:
            ts_val = float(row["timestamp"])  # type: ignore[arg-type]
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid scalar timestamp in E05 v2 join for {rec.canonical!r}: {row['timestamp']!r}") from exc
        if not math.isfinite(ts_val):
            raise ValueError(f"Non-finite timestamp in E05 v2 join for {rec.canonical!r}: {ts_val}")
        if not any(abs(ts_val - t) <= ts_tol for t in ref_ts):
            raise ValueError(
                f"Mismatched timestamp in E05 v2 join for {rec.canonical!r}: row={ts_val} not in capture timestamps {ref_ts}"
            )

    if "timestamps" in row and row["timestamps"] is not None:
        raw_ts = row["timestamps"]
        if not isinstance(raw_ts, (list, tuple)) or len(raw_ts) == 0:
            raise ValueError(f"Empty/invalid timestamps sequence in E05 v2 join for {rec.canonical!r}: {raw_ts!r}")
        try:
            row_ts = tuple(float(x) for x in raw_ts)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Non-numeric timestamps in E05 v2 join for {rec.canonical!r}: {raw_ts!r}") from exc
        if any(not math.isfinite(x) for x in row_ts):
            raise ValueError(f"Non-finite timestamps in E05 v2 join for {rec.canonical!r}: {row_ts}")
        if len(row_ts) != len(ref_ts) or any(abs(a - b) > ts_tol for a, b in zip(row_ts, ref_ts)):
            raise ValueError(
                f"Mismatched timestamps sequence in E05 v2 join for {rec.canonical!r}: row={row_ts} != capture={ref_ts}"
            )

    # Validate zero-tool prompt and gt_solver.canonical_answer (NEVER reads teacher trace_turns prose!)
    gt_solver = row.get("gt_solver")
    if not isinstance(gt_solver, dict):
        raise ValueError(f"Missing gt_solver dict in E05 v2 row for {rec.canonical!r}")
    canon_ans = str(gt_solver.get("canonical_answer", "")).strip()
    if not canon_ans:
        raise ValueError(f"Empty gt_solver.canonical_answer in E05 v2 row for {rec.canonical!r}")
    prompt_str = str(row.get("prompt", "")).strip()
    if not prompt_str:
        raise ValueError(f"Empty prompt in E05 v2 row for {rec.canonical!r}")

    assert_no_tool_telemetry(prompt_str, field_name="e05_v2.prompt")
    assert_no_tool_telemetry(canon_ans, field_name="e05_v2.canonical_answer")
    return cf0


def encode_e05_student_qa(
    prompt: str,
    canonical_answer: str,
    tokenizer: Optional[object] = None,
    max_seq_len: int = 512,
    vocab_size: int = 248320,
    allow_surrogate_tokenizer: bool = False,
    reject_truncated_answer: bool = True,
) -> EncodedEpistemicTrace:
    """Zero-tool Spatial-V2 student QA encoder strictly from `(prompt, gt_solver.canonical_answer)` (P0.7).

    NEVER includes teacher tool-calling `trace_turns[*]['think']`, `<verify>`, `<think>`, `<geo>`,
    `<tool_response>`, or `<tool_obs>` prose in student `input_ids` or `labels`.
    Enforces fail-closed telemetry checks on BOTH rendered wire text AND decoded token IDs!
    """
    if tokenizer is None:
        if not allow_surrogate_tokenizer:
            raise ValueError(
                "Real checkpoint tokenizer is required by default (`allow_surrogate_tokenizer=False`). "
                "Pass a loaded checkpoint tokenizer or explicitly set `allow_surrogate_tokenizer=True` "
                "ONLY in tiny CPU unit tests."
            )
        tok: object = DeterministicTraceTokenizer(vocab_size=vocab_size)
    else:
        if isinstance(tokenizer, DeterministicTraceTokenizer) and not allow_surrogate_tokenizer:
            raise ValueError(
                "DeterministicTraceTokenizer surrogate is forbidden when `allow_surrogate_tokenizer=False`."
            )
        tok = tokenizer

    if not isinstance(prompt, str) or not prompt.strip():
        raise ValueError("Zero-tool student QA requires non-empty string prompt.")
    if not isinstance(canonical_answer, str) or not canonical_answer.strip():
        raise ValueError("Zero-tool student QA requires non-empty string canonical_answer.")

    prompt_clean = prompt.strip()
    ans_clean = canonical_answer.strip()
    assert_no_tool_telemetry(prompt_clean, field_name="student_prompt")
    assert_no_tool_telemetry(ans_clean, field_name="student_canonical_answer")

    if hasattr(tok, "apply_chat_template") and getattr(tok, "chat_template", None):
        user_prefix = str(
            tok.apply_chat_template(
                [{"role": "user", "content": prompt_clean}],
                tokenize=False,
                add_generation_prompt=True,
            )
        )
        # Qwen3.5's chat_template auto-appends `<think>\n` (or empty `<think>\n\n</think>\n\n`)
        # after `<|im_start|>assistant\n`; strip that empty template stub so zero-tool student
        # inputs/labels contain ZERO `<think>` markup while preserving exact ChatML framing!
        user_prefix = re.sub(r"<think>\s*(?:</think>\s*)?$", "", user_prefix)
    else:
        user_prefix = f"<|im_start|>user\n{prompt_clean}<|im_end|>\n<|im_start|>assistant\n"

    asst_text = f"<answer>{ans_clean}</answer><|im_end|>\n"
    wire_text = user_prefix + asst_text
    assert_no_tool_telemetry(wire_text, field_name="student_wire_text")

    def _enc(s: str) -> List[int]:
        if hasattr(tok, "encode"):
            return list(tok.encode(s, add_special_tokens=False))
        return list(tok(s, add_special_tokens=False)["input_ids"])

    u_ids = _enc(user_prefix)
    a_ids = _enc(asst_text)
    if len(a_ids) == 0:
        raise ValueError(f"Zero assistant tokens encoded for canonical_answer={ans_clean!r}")

    input_ids = u_ids + a_ids
    labels = [-100] * len(u_ids) + a_ids
    prompt_mask_list = [1] * len(u_ids) + [0] * len(a_ids)
    answer_end_idx = len(input_ids)

    if len(input_ids) > max_seq_len:
        if reject_truncated_answer and answer_end_idx > max_seq_len:
            raise ValueError(
                f"Truncated answer rejected: answer ends at token {answer_end_idx} > max_seq_len={max_seq_len}."
            )
        input_ids = input_ids[:max_seq_len]
        labels = labels[:max_seq_len]
        prompt_mask_list = prompt_mask_list[:max_seq_len]

    valid_len = len(input_ids)
    attn_mask = [1] * valid_len
    pad_id = int(getattr(tok, "pad_token_id", 0) or 0)
    if valid_len < max_seq_len:
        pad_n = max_seq_len - valid_len
        input_ids.extend([pad_id] * pad_n)
        labels.extend([-100] * pad_n)
        attn_mask.extend([0] * pad_n)
        prompt_mask_list.extend([0] * pad_n)

    # Verify decoded student tokens (BOTH full input_ids AND supervised labels) contain ZERO tool telemetry!
    if hasattr(tok, "decode"):
        decoded_full = str(tok.decode(input_ids[:valid_len], skip_special_tokens=False))
        assert_no_tool_telemetry(decoded_full, field_name="decoded_student_input_ids")
        sup_ids = [tid for tid, lbl in zip(input_ids, labels) if lbl != -100]
        decoded_sup = str(tok.decode(sup_ids, skip_special_tokens=False))
        assert_no_tool_telemetry(decoded_sup, field_name="decoded_student_labels")

    ids_t = torch.tensor(input_ids, dtype=torch.long)
    attn_t = torch.tensor(attn_mask, dtype=torch.long)
    lbl_t = torch.tensor(labels, dtype=torch.long)
    pmask_t = torch.tensor(prompt_mask_list, dtype=torch.long)
    asst_cnt = int((lbl_t != -100).sum().item())
    masked_cnt = int(((lbl_t == -100) & (attn_t == 1)).sum().item())
    return EncodedEpistemicTrace(
        input_ids=ids_t,
        attention_mask=attn_t,
        labels=lbl_t,
        assistant_token_count=asst_cnt,
        masked_token_count=masked_cnt,
        wire_text=wire_text,
        prompt_attention_mask=pmask_t,
    )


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


def _parse_contact_frames_0idx(row: Dict[str, object], canonical: str) -> Tuple[int, ...]:
    """Parse and strictly validate 1-indexed `contact_frames_1idx` -> 0-indexed tuple."""
    raw = row.get("contact_frames_1idx")
    if not isinstance(raw, (list, tuple)) or len(raw) == 0:
        raise ValueError(f"Empty or invalid contact_frames_1idx in trace join for {canonical!r}: {raw!r}")
    out: List[int] = []
    for x in raw:
        if isinstance(x, bool) or not isinstance(x, (int, np.integer)):
            raise ValueError(f"Non-integer contact_frames_1idx entry {x!r} in trace join for {canonical!r}")
        ix = int(x)
        if ix < 1:
            raise ValueError(f"1-indexed contact_frames_1idx entry must be >= 1, got {ix} for {canonical!r}")
        out.append(ix - 1)
    return tuple(out)


def _extract_row_frame_ids_0idx(row: Dict[str, object], canonical: str) -> Tuple[int, ...]:
    """Extract 0-indexed frame IDs validating BOTH `frame_ids` and `contact_frames_1idx` whenever present."""
    has_fids = ("frame_ids" in row) and (row["frame_ids"] is not None)
    has_cf = ("contact_frames_1idx" in row) and (row["contact_frames_1idx"] is not None)

    fids_0: Optional[Tuple[int, ...]] = None
    if has_fids:
        raw = row["frame_ids"]
        if not isinstance(raw, (list, tuple)) or len(raw) == 0:
            raise ValueError(f"Empty or invalid frame_ids in trace join for {canonical!r}: {raw!r}")
        out_f: List[int] = []
        for x in raw:
            if isinstance(x, bool) or not isinstance(x, (int, np.integer)):
                raise ValueError(f"Non-integer frame_id {x!r} in trace join for {canonical!r}")
            ix = int(x)
            if ix < 0:
                raise ValueError(f"Negative frame_id {ix} in trace join for {canonical!r}")
            out_f.append(ix)
        fids_0 = tuple(out_f)

    cf_0: Optional[Tuple[int, ...]] = _parse_contact_frames_0idx(row, canonical) if has_cf else None

    if fids_0 is not None and cf_0 is not None:
        if not set(cf_0).issubset(set(fids_0)):
            raise ValueError(
                f"Contradictory frame_ids and contact_frames_1idx in trace join for {canonical!r}: "
                f"contact_frames_0idx={cf_0} not subset of frame_ids={fids_0}"
            )
        return fids_0
    if fids_0 is not None:
        return fids_0
    if cf_0 is not None:
        return cf_0

    raise ValueError(
        f"Missing required frame_ids (or contact_frames_1idx) in trace join for {canonical!r}; failing closed."
    )


def verify_exact_trace_join(
    row: Dict[str, object],
    expected: ExactJoinKey,
    ts_tol: float = 1e-2,
    require_crop_k_hash: bool = True,
    require_timestamps: bool = True,
) -> None:
    """Fail-closed exact `(canonical_capture, frame_ids, crop/K, instance, timestamp)` join.

    Raises `ValueError` on ANY missing required evidence, non-finite timestamp, or mismatch —
    never silently pairs different views/crops/instances/rooms under an 'exact' join.
    """
    row_cap = str(row.get("canonical_capture", row.get("canonical_scene", row.get("canonical", ""))))
    if not row_cap or row_cap != expected.canonical_capture:
        raise ValueError(
            f"Mismatched canonical_capture in trace join: row={row_cap!r} != capture={expected.canonical_capture!r}"
        )

    # 1. Required frame_ids (accepting explicit 1-indexed -> 0-indexed conversion for E05 v2 `contact_frames_1idx`)
    row_frames = _extract_row_frame_ids_0idx(row, expected.canonical_capture)
    if row_frames != expected.frame_ids:
        raise ValueError(
            f"Mismatched frame_ids in trace join for {expected.canonical_capture!r}: "
            f"row={row_frames} != capture={expected.frame_ids}"
        )

    # 2. Required crop/K hash
    row_crop_hash = row.get("crop_k_hash")
    if require_crop_k_hash:
        if row_crop_hash is None or not str(row_crop_hash).strip():
            raise ValueError(
                f"Missing required crop_k_hash in trace join for {expected.canonical_capture!r}; failing closed."
            )
    if row_crop_hash is not None:
        if str(row_crop_hash) != expected.crop_k_hash:
            raise ValueError(
                f"Mismatched crop_k_hash in trace join for {expected.canonical_capture!r}: "
                f"row={row_crop_hash!r} != capture={expected.crop_k_hash!r}"
            )

    # 3. Instance ID (fail closed when either side is instance-grounded)
    row_inst = row.get("instance_id")
    is_row_inst_grounded = bool(row.get("instance_grounded", False)) or (row_inst is not None and str(row_inst).strip() != "")
    if expected.instance_id is not None:
        if row_inst is None or not str(row_inst).strip():
            raise ValueError(
                f"Missing required instance_id in trace join for {expected.canonical_capture!r} "
                f"(expected {expected.instance_id!r}); failing closed."
            )
        if str(row_inst) != expected.instance_id:
            raise ValueError(
                f"Mismatched instance_id in trace join for {expected.canonical_capture!r}: "
                f"row={row_inst!r} != capture={expected.instance_id!r}"
            )
    elif is_row_inst_grounded:
        raise ValueError(
            f"Instance-grounded trace (instance_id={row_inst!r}) cannot join capture {expected.canonical_capture!r} "
            "without an expected instance_id; failing closed."
        )

    # 4. Timestamps (fail closed if absent when expected, and strictly reject NaN / inf!)
    if expected.timestamps is not None:
        if any(not math.isfinite(float(t)) for t in expected.timestamps):
            raise ValueError(f"Non-finite expected timestamps for {expected.canonical_capture!r}: {expected.timestamps}")
        has_ts_seq = ("timestamps" in row) and (row["timestamps"] is not None)
        has_ts_scalar = ("timestamp" in row) and (row["timestamp"] is not None)
        if require_timestamps and not (has_ts_seq or has_ts_scalar):
            raise ValueError(
                f"Missing required timestamps/timestamp in trace join for {expected.canonical_capture!r}; failing closed."
            )
        if has_ts_scalar:
            ts_val = float(row["timestamp"])  # type: ignore[arg-type]
            if not math.isfinite(ts_val):
                raise ValueError(f"Non-finite timestamp in trace join for {expected.canonical_capture!r}: {ts_val}")
            if not any(abs(ts_val - t) <= ts_tol for t in expected.timestamps):
                raise ValueError(
                    f"Mismatched timestamp in trace join for {expected.canonical_capture!r}: "
                    f"row={ts_val} not in capture timestamps {expected.timestamps}"
                )
        if has_ts_seq:
            raw_ts = row["timestamps"]
            if not isinstance(raw_ts, (list, tuple)) or len(raw_ts) == 0:
                raise ValueError(f"Empty/invalid timestamps sequence for {expected.canonical_capture!r}: {raw_ts!r}")
            row_ts = tuple(float(x) for x in raw_ts)
            if any(not math.isfinite(x) for x in row_ts):
                raise ValueError(f"Non-finite timestamps in trace join for {expected.canonical_capture!r}: {row_ts}")
            if len(row_ts) != len(expected.timestamps) or any(
                abs(a - b) > ts_tol for a, b in zip(row_ts, expected.timestamps)
            ):
                raise ValueError(
                    f"Mismatched timestamps sequence in trace join for {expected.canonical_capture!r}: "
                    f"row={row_ts} != capture={expected.timestamps}"
                )


def build_spans_from_e05_row(
    prompt: Any,
    trace_turns: Optional[Sequence[Dict[str, object]]] = None,
    wire_xml: Optional[str] = None,
    strip_privileged: bool = True,
    tokenizer: Optional[object] = None,
    reject_structured_text_fields: bool = False,
) -> List[Tuple[Literal["user", "assistant", "tool"], str]]:
    """Convert an E05 row into role-tagged spans, physically stripping privileged tool/GT payloads by default.

    When `strip_privileged=True` (default for all student training):
      - Sanitizes BOTH user prompts and assistant turns (`verify`, `think`, `answer`), recursively
        removing privileged keys AND their entire payload values (`box_1000`, `gt_box`, `tool_obs`,
        `tool_response`, `visible_targets`, `teacher_trace`, `teacher_tag`, `slot_id`, `<geo>...</geo>`,
        `<tool_obs>...</tool_obs>`, `<tool_response>...</tool_response>`).
      - Uses the checkpoint tokenizer's chat template when available.
    """
    prompt_clean = _clean_text_field(
        prompt,
        field_name="prompt",
        strip_privileged=strip_privileged,
        reject_structured_text_fields=reject_structured_text_fields,
    )

    if tokenizer is not None and hasattr(tokenizer, "apply_chat_template") and getattr(tokenizer, "chat_template", None):
        user_prefix = str(
            tokenizer.apply_chat_template(
                [{"role": "user", "content": prompt_clean}],
                tokenize=False,
                add_generation_prompt=True,
            )
        )
        if strip_privileged:
            user_prefix = re.sub(r"<think>\s*(?:</think>\s*)?$", "", user_prefix)
    else:
        user_prefix = f"<|im_start|>user\n{prompt_clean}<|im_end|>\n<|im_start|>assistant\n"

    spans: List[Tuple[Literal["user", "assistant", "tool"], str]] = [("user", user_prefix)]

    if trace_turns:
        for turn in trace_turns:
            if "verify" in turn and turn["verify"] is not None:
                v_txt = _clean_text_field(
                    turn["verify"],
                    field_name="verify",
                    strip_privileged=strip_privileged,
                    reject_structured_text_fields=reject_structured_text_fields,
                )
                if v_txt:
                    if not v_txt.startswith("<verify>"):
                        v_txt = f"<verify>{v_txt}</verify>"
                    spans.append(("assistant", v_txt + "\n"))
            if "think" in turn and turn["think"] is not None:
                t_txt = _clean_text_field(
                    turn["think"],
                    field_name="think",
                    strip_privileged=strip_privileged,
                    reject_structured_text_fields=reject_structured_text_fields,
                )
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
                ans = _clean_text_field(
                    turn["answer"],
                    field_name="answer",
                    strip_privileged=strip_privileged,
                    reject_structured_text_fields=reject_structured_text_fields,
                )
                if ans:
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
    prompt: Any,
    trace_turns: Optional[Sequence[Dict[str, object]]] = None,
    wire_xml: Optional[str] = None,
    tokenizer: Optional[object] = None,
    max_seq_len: int = 512,
    vocab_size: int = 248320,
    strip_privileged: bool = True,
    allow_surrogate_tokenizer: bool = False,
    reject_truncated_answer: bool = True,
    reject_structured_text_fields: bool = False,
    gt_solver: Optional[Dict[str, object]] = None,
    student_answer_only: bool = True,
) -> EncodedEpistemicTrace:
    """Encode an E05 trace with real checkpoint tokenizer default, zero-tool student targets, and truncation guard."""
    # P0.7: Whenever `strip_privileged=True` and a verified `gt_solver.canonical_answer` is supplied,
    # NEVER encode teacher tool-calling `trace_turns[*]['think']` prose into student `input_ids` or `labels`!
    if strip_privileged and isinstance(gt_solver, dict) and str(gt_solver.get("canonical_answer", "")).strip():
        prompt_clean = _clean_text_field(
            prompt,
            field_name="prompt",
            strip_privileged=True,
            reject_structured_text_fields=reject_structured_text_fields,
        )
        return encode_e05_student_qa(
            prompt=prompt_clean,
            canonical_answer=str(gt_solver["canonical_answer"]).strip(),
            tokenizer=tokenizer,
            max_seq_len=max_seq_len,
            vocab_size=vocab_size,
            allow_surrogate_tokenizer=allow_surrogate_tokenizer,
            reject_truncated_answer=reject_truncated_answer,
        )

    if tokenizer is None:
        if not allow_surrogate_tokenizer:
            raise ValueError(
                "Real checkpoint tokenizer is required by default (`allow_surrogate_tokenizer=False`). "
                "Pass a loaded checkpoint tokenizer or explicitly set `allow_surrogate_tokenizer=True` "
                "ONLY in tiny CPU unit tests."
            )
        tok: object = DeterministicTraceTokenizer(vocab_size=vocab_size)
    else:
        if isinstance(tokenizer, DeterministicTraceTokenizer) and not allow_surrogate_tokenizer:
            raise ValueError(
                "DeterministicTraceTokenizer surrogate is forbidden when `allow_surrogate_tokenizer=False`."
            )
        tok = tokenizer

    # In zero-tool student mode (`strip_privileged=True` & `student_answer_only=True`), drop teacher
    # `verify`/`think` prose whenever an explicit `answer` exists so tool measurements never leak!
    eff_turns = trace_turns
    eff_wire = wire_xml
    if strip_privileged and student_answer_only:
        if trace_turns:
            if reject_structured_text_fields:
                for turn in trace_turns:
                    for fk in ("verify", "think", "answer"):
                        if fk in turn and isinstance(turn[fk], (dict, list, tuple)):
                            raise TypeError(
                                f"Structured {type(turn[fk]).__name__} is disallowed in text field {fk!r}; expected str."
                            )
            ans_turns = [
                {"answer": turn["answer"]}
                for turn in trace_turns
                if ("answer" in turn and turn["answer"] is not None and str(turn["answer"]).strip() != "")
            ]
            if ans_turns:
                eff_turns = [ans_turns[-1]]
        elif wire_xml:
            ans_matches = _ANSWER_SPAN_RE.findall(wire_xml)
            if ans_matches:
                eff_wire = ans_matches[-1]

    spans = build_spans_from_e05_row(
        prompt=prompt,
        trace_turns=eff_turns,
        wire_xml=eff_wire,
        strip_privileged=strip_privileged,
        tokenizer=tok,
        reject_structured_text_fields=reject_structured_text_fields,
    )

    input_ids: List[int] = []
    labels: List[int] = []
    prompt_mask_list: List[int] = []
    wire_chunks: List[str] = []
    answer_end_idx: Optional[int] = None
    seen_assistant = False

    for role, text in spans:
        wire_chunks.append(text)
        if hasattr(tok, "encode"):
            piece_ids = list(tok.encode(text, add_special_tokens=False))
        else:
            piece_ids = list(tok(text, add_special_tokens=False)["input_ids"])
        input_ids.extend(piece_ids)
        if role == "assistant":
            seen_assistant = True
            labels.extend(piece_ids)
            prompt_mask_list.extend([0] * len(piece_ids))
            if "<answer>" in text:
                answer_end_idx = len(input_ids)
        else:
            labels.extend([-100] * len(piece_ids))
            # Only user prompt tokens strictly BEFORE any assistant turn are inference-available prompt tokens
            prompt_mask_list.extend(([1] if (role == "user" and not seen_assistant) else [0]) * len(piece_ids))

    wire_text = "".join(wire_chunks)
    if strip_privileged:
        assert_no_privileged_tokens(wire_text)
        if student_answer_only:
            assert_no_tool_telemetry(wire_text, field_name="student_wire_text")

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
            prompt_mask_list = prompt_mask_list[:keep_prompt] + prompt_mask_list[first_asst : first_asst + keep_rest]
        else:
            input_ids = input_ids[:max_seq_len]
            labels = labels[:max_seq_len]
            prompt_mask_list = prompt_mask_list[:max_seq_len]

    valid_len = len(input_ids)
    attn_mask = [1] * valid_len
    pad_id = int(getattr(tok, "pad_token_id", 0) or 0)
    if valid_len < max_seq_len:
        pad_n = max_seq_len - valid_len
        input_ids.extend([pad_id] * pad_n)
        labels.extend([-100] * pad_n)
        attn_mask.extend([0] * pad_n)
        prompt_mask_list.extend([0] * pad_n)

    ids_t = torch.tensor(input_ids, dtype=torch.long)
    attn_t = torch.tensor(attn_mask, dtype=torch.long)
    lbl_t = torch.tensor(labels, dtype=torch.long)
    pmask_t = torch.tensor(prompt_mask_list, dtype=torch.long)
    asst_cnt = int((lbl_t != -100).sum().item())
    masked_cnt = int(((lbl_t == -100) & (attn_t == 1)).sum().item())

    return EncodedEpistemicTrace(
        input_ids=ids_t,
        attention_mask=attn_t,
        labels=lbl_t,
        assistant_token_count=asst_cnt,
        masked_token_count=masked_cnt,
        wire_text=wire_text,
        prompt_attention_mask=pmask_t,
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
        prompt_attention_mask=torch.tensor(attn, dtype=torch.long),
    )


def load_clean_e05_traces(
    jsonl_path: str | Path = DEFAULT_E05_JSONL,
    guard: Optional[Stage2RoomExclusionGuard] = None,
    missing_ok: bool = False,
) -> Tuple[List[Dict[str, object]], Dict[str, List[Dict[str, object]]]]:
    """Load E05 multi-turn traces and verify zero held-out/benchmark room leakage."""
    active_guard = guard if guard is not None else Stage2RoomExclusionGuard()
    rows: List[Dict[str, object]] = []
    by_scene: Dict[str, List[Dict[str, object]]] = {}

    path = Path(jsonl_path)
    if not path.is_file():
        if missing_ok:
            return rows, by_scene
        raise FileNotFoundError(f"E05 trace JSONL not found: {path}")

    with path.open("r", encoding="utf-8") as f:
        for line_no, line in enumerate(f, start=1):
            s = line.strip()
            if not s:
                continue
            row = json.loads(s)
            scene = str(row.get("canonical_capture", row.get("canonical_scene", row.get("canonical", ""))))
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
        gt_root: Optional[str | Path] = None,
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
        return_gauge_twin_pair: bool = False,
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
        self.allow_surrogate_tokenizer_flag = bool(allow_surrogate_tokenizer)
        self.use_gauge_twins = bool(use_gauge_twins)
        self.gauge_twin_modes = tuple(gauge_twin_modes)
        self.return_gauge_twin_pair = bool(return_gauge_twin_pair)
        self.join_stats: Dict[str, Any] = {
            "matched": 0,
            "rejected": 0,
            "geometry_only": 0,
            "rejection_reasons": {},
        }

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
                gt_root=gt_root,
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
        self.verified_e05_v2_by_scene: Dict[str, List[Tuple[Dict[str, object], Tuple[int, ...]]]] = {}
        if split == "train" and e05_jsonl is not None:
            e05_p = Path(e05_jsonl)
            if not e05_p.is_file():
                raise FileNotFoundError(
                    f"E05 trace JSONL path does not exist (refusing to silently disable LM stream; pass e05_jsonl=None for geometry-only mode): {e05_p}"
                )
            self.e05_rows, self.e05_by_scene = load_clean_e05_traces(e05_p, guard=self.guard, missing_ok=False)

        # Deterministic pre-validation of ALL E05 rows on the main process BEFORE DataLoader workers spawn (P0.6)
        self._prevalidate_e05_joins()

    def _prevalidate_e05_joins(self) -> None:
        """Compute deterministic join_stats at __init__ on the main process (never lost inside worker forks)."""
        rec_by_scene = {r.canonical: r for r in self.records}
        matched_rows = 0
        rejected_rows = 0
        reasons: Dict[str, int] = {}
        self.verified_e05_v2_by_scene = {}
        legacy_by_scene: Dict[str, List[Dict[str, object]]] = {}

        for row in self.e05_rows:
            scene = str(row.get("canonical_capture", row.get("canonical_scene", row.get("canonical", "")))).strip()
            rec = rec_by_scene.get(scene)
            if rec is None:
                rejected_rows += 1
                reasons["scene_not_in_split"] = reasons.get("scene_not_in_split", 0) + 1
                continue
            if is_e05_v2_row(row):
                try:
                    cf0 = verify_e05_v2_capture_join(
                        row=row,
                        rec=rec,
                        guard=self.guard,
                        num_views=self.num_views,
                        expected_exclusion_sha256=self.guard.expected_e05_exclusion_sha256,
                        allow_deferred_crop_k_hash=True,
                    )
                except ValueError as exc:
                    rejected_rows += 1
                    bucket = str(exc).split(":")[0].strip()[:80]
                    reasons[bucket] = reasons.get(bucket, 0) + 1
                    continue
                self.verified_e05_v2_by_scene.setdefault(scene, []).append((row, cf0))
                matched_rows += 1
            else:
                # Non-v2 explicit-key rows require crop_k_hash + timestamps + frame_ids verified at __getitem__
                has_hash = bool(str(row.get("crop_k_hash", "")).strip())
                has_ts = (row.get("timestamps") is not None) or (row.get("timestamp") is not None)
                has_fr = (row.get("frame_ids") is not None) or (row.get("contact_frames_1idx") is not None)
                if has_hash and has_ts and has_fr:
                    legacy_by_scene.setdefault(scene, []).append(row)
                    matched_rows += 1
                else:
                    rejected_rows += 1
                    missing_f = (
                        "missing_crop_k_hash" if not has_hash else ("missing_timestamps" if not has_ts else "missing_frame_ids")
                    )
                    reasons[missing_f] = reasons.get(missing_f, 0) + 1

        self.e05_by_scene = legacy_by_scene
        matched_captures = len(set(self.verified_e05_v2_by_scene.keys()) | set(legacy_by_scene.keys()))
        self.join_stats = {
            "total_e05_rows": len(self.e05_rows),
            "matched": matched_rows,
            "matched_captures": matched_captures,
            "rejected": rejected_rows,
            "geometry_only": max(0, len(self.records) - matched_captures),
            "rejection_reasons": reasons,
        }

    def set_epoch(self, epoch: int) -> None:
        self.epoch = int(epoch)

    def __len__(self) -> int:
        return len(self.records)

    def _select_indices_with_contact_frames(
        self,
        canonical: str,
        valid_flags: np.ndarray,
        contact_frames_0idx: Tuple[int, ...],
    ) -> np.ndarray:
        """Anchor all `contact_frames_0idx` in the N sampled views, filling remaining slots uniformly in sorted order."""
        n_total = len(valid_flags)
        cf_set = set(int(f) for f in contact_frames_0idx)
        if len(cf_set) > self.num_views:
            raise ValueError(
                f"Contact frame count {len(cf_set)} exceeds num_views={self.num_views} for {canonical!r}"
            )
        for f0 in cf_set:
            if f0 < 0 or f0 >= n_total:
                raise ValueError(f"Contact frame {f0} out of bounds [0, {n_total}) for {canonical!r}")
            if not bool(valid_flags[f0]):
                raise ValueError(f"Contact frame {f0} has invalid/non-finite pose or depth for {canonical!r}")

        need = self.num_views - len(cf_set)
        if need == 0:
            sel = np.asarray(sorted(cf_set), dtype=np.int64)
            return sel

        valid_rem = np.asarray([i for i in range(n_total) if bool(valid_flags[i]) and i not in cf_set], dtype=np.int64)
        rem_pool = (
            valid_rem
            if len(valid_rem) >= need
            else np.asarray([i for i in range(n_total) if i not in cf_set], dtype=np.int64)
        )
        if len(rem_pool) == need:
            extra = rem_pool
        elif len(rem_pool) > need:
            if self.random_subsample:
                key_str = f"{canonical}::cf={sorted(cf_set)}::seed={self.seed}::epoch={self.epoch}"
                sub_seed = int.from_bytes(hashlib.sha256(key_str.encode("utf-8")).digest()[:8], "little")
                local_rng = np.random.default_rng(sub_seed)
                edges = np.linspace(0, len(rem_pool), need + 1)
                extra_list = []
                for i in range(need):
                    lo = int(math.floor(edges[i]))
                    hi = min(max(lo + 1, int(math.floor(edges[i + 1]))), len(rem_pool))
                    extra_list.append(int(rem_pool[int(local_rng.integers(lo, hi))]))
                extra = np.asarray(extra_list, dtype=np.int64)
            else:
                pos = np.linspace(0, len(rem_pool) - 1, need).round().astype(np.int64)
                extra = rem_pool[pos].astype(np.int64)
        else:
            # Capture shorter than num_views: pad deterministically with uniform draws from valid frames
            pad_pool = np.where(valid_flags)[0]
            if len(pad_pool) == 0:
                pad_pool = np.arange(n_total, dtype=np.int64)
            pad_pos = np.linspace(0, len(pad_pool) - 1, need - len(rem_pool)).round().astype(np.int64)
            extra = np.concatenate([rem_pool, pad_pool[pad_pos].astype(np.int64)])

        sel = np.sort(np.concatenate([np.asarray(sorted(cf_set), dtype=np.int64), extra]))
        assert cf_set.issubset(set(int(x) for x in sel.tolist()))
        return sel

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

    def _record_join_rejection(self, reason: str) -> None:
        self.join_stats["rejected"] = int(self.join_stats["rejected"]) + 1
        reasons = self.join_stats["rejection_reasons"]
        bucket = reason.split(":")[0].strip()[:80]
        reasons[bucket] = int(reasons.get(bucket, 0)) + 1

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
                prompt=explicit_row["prompt"],
                trace_turns=explicit_row.get("trace_turns"),  # type: ignore[arg-type]
                wire_xml=explicit_row.get("wire_xml"),  # type: ignore[arg-type]
                tokenizer=self.tokenizer,
                max_seq_len=self.max_seq_len,
                vocab_size=self.vocab_size,
                strip_privileged=self.strip_privileged,
                allow_surrogate_tokenizer=False,
                reject_truncated_answer=True,
            )
            self.join_stats["matched"] = int(self.join_stats["matched"]) + 1
            return enc, True

        scene_rows = self.e05_by_scene.get(rec.canonical)
        if scene_rows:
            # Find an exact-matching trace for this capture (never silently borrow another room or mismatched join!)
            ordered = [scene_rows[(idx + self.epoch + offset) % len(scene_rows)] for offset in range(len(scene_rows))]
            for row in ordered:
                try:
                    verify_exact_trace_join(row, expected_key)
                except ValueError as exc:
                    self._record_join_rejection(str(exc))
                    if self.strict_exact_joins:
                        continue
                    raise
                enc = encode_e05_epistemic_trace(
                    prompt=row["prompt"],
                    trace_turns=row.get("trace_turns"),  # type: ignore[arg-type]
                    wire_xml=row.get("wire_xml"),  # type: ignore[arg-type]
                    tokenizer=self.tokenizer,
                    max_seq_len=self.max_seq_len,
                    vocab_size=self.vocab_size,
                    strip_privileged=self.strip_privileged,
                    allow_surrogate_tokenizer=False,
                    reject_truncated_answer=True,
                )
                self.join_stats["matched"] = int(self.join_stats["matched"]) + 1
                return enc, True

        # Missing exact match -> clean geometry-only example (labels = all -100, zero cross-room contamination!)
        self.join_stats["geometry_only"] = int(self.join_stats["geometry_only"]) + 1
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
        valid_joint = valid_all & finite_pose

        # If capture has pre-verified E05 v2 row(s), anchor sampled views on ALL contact_frames_1idx!
        selected_v2_row: Optional[Dict[str, object]] = None
        selected_v2_cf0: Optional[Tuple[int, ...]] = None
        sel: Optional[np.ndarray] = None
        v2_candidates = self.verified_e05_v2_by_scene.get(rec.canonical)
        if v2_candidates:
            n_cand = len(v2_candidates)
            for offset in range(n_cand):
                cand_row, cand_cf0 = v2_candidates[(idx + self.epoch + offset) % n_cand]
                try:
                    sel = self._select_indices_with_contact_frames(rec.canonical, valid_joint, cand_cf0)
                    selected_v2_row = cand_row
                    selected_v2_cf0 = cand_cf0
                    break
                except ValueError:
                    continue
        if sel is None:
            sel = self._select_indices_deterministic(rec.canonical, valid_joint)

        depth_sel = depth_all[sel]
        K_sel = K_all[sel]
        c2w_sel = c2w_all[sel].astype(np.float64)
        vm_sel = valid_joint[sel]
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
        crop_k_hash = compute_crop_k_hash(K_fine, (self.grid_h, self.grid_w))

        if selected_v2_row is not None and selected_v2_cf0 is not None:
            if not bool(torch.isfinite(timestamps).all()):
                raise ValueError(f"Non-finite timestamps on joined E05 v2 capture {rec.canonical!r}")
            sampled_set = {int(i) for i in sel.tolist()}
            if not set(selected_v2_cf0).issubset(sampled_set):
                raise RuntimeError(
                    f"Contact frames {selected_v2_cf0} missing from sampled frame_ids {sorted(sampled_set)} for {rec.canonical!r}"
                )
            # Re-verify optional crop_k_hash / timestamps strictly against sampled view geometry
            verify_e05_v2_capture_join(
                row=selected_v2_row,
                rec=rec,
                guard=self.guard,
                num_views=self.num_views,
                expected_exclusion_sha256=self.guard.expected_e05_exclusion_sha256,
                expected_crop_k_hash=crop_k_hash,
                expected_timestamps=tuple(float(t) for t in timestamps.tolist()),
            )
            gt_solver = selected_v2_row["gt_solver"]
            assert isinstance(gt_solver, dict)
            grounded_prompt = format_frame_index_prompt(str(selected_v2_row["prompt"]), sel.tolist())
            trace = encode_e05_student_qa(
                prompt=grounded_prompt,
                canonical_answer=str(gt_solver["canonical_answer"]),
                tokenizer=self.tokenizer,
                max_seq_len=self.max_seq_len,
                vocab_size=self.vocab_size,
                allow_surrogate_tokenizer=isinstance(self.tokenizer, DeterministicTraceTokenizer)
                and self.allow_surrogate_tokenizer_flag,
                reject_truncated_answer=True,
            )
            has_lm_target = True
        else:
            trace, has_lm_target = self._build_trace_for_capture(
                rec, idx, sel, K_fine, timestamps, depth_gt, depth_valid_t, trans_gt
            )
        n_horiz = len(self.flow_horizons)
        prompt_mask = (
            trace.prompt_attention_mask
            if trace.prompt_attention_mask is not None
            else (trace.attention_mask & (trace.labels == -100)).long()
        )

        sample: Dict[str, object] = {
            "rgb_qwen": _load_rgb_tensor(frame_paths, self.grid_h * 16, self.grid_w * 16, QWEN_MEAN, QWEN_STD),
            "rgb_da3": _load_rgb_tensor(frame_paths, self.grid_h * 14, self.grid_w * 14, IMAGENET_MEAN, IMAGENET_STD),
            "input_ids": trace.input_ids,
            "attention_mask": trace.attention_mask,
            "prompt_attention_mask": prompt_mask,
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
            "crop_k_hash": crop_k_hash,
            "contact_frames_0idx": list(selected_v2_cf0) if selected_v2_cf0 is not None else [],
            "capture_id": rec.canonical,
            "room_id": rec.room,
            "dataset": rec.dataset,
        }
        if self.use_gauge_twins and self.split == "train" and len(self.gauge_twin_modes) > 0:
            key_str = f"gauge_twin::{rec.canonical}::seed={self.seed}::epoch={self.epoch}::idx={idx}"
            h_val = int.from_bytes(hashlib.sha256(key_str.encode("utf-8")).digest()[:4], "little")
            mode = self.gauge_twin_modes[h_val % len(self.gauge_twin_modes)]
            twin = apply_gauge_twin(
                sample,
                mode=mode,  # type: ignore[arg-type]
                flow_horizons=self.flow_horizons,
            )
            if self.return_gauge_twin_pair:
                sample["gauge_twin_mode"] = "original"
                return {"__gauge_twin_pair__": True, "original": sample, "twin": twin}
            sample = twin
        return sample


def collate_stage2_batch(items: Sequence[Dict[str, object]]) -> Dict[str, object]:
    flat_items: List[Dict[str, object]] = []
    for it in items:
        if isinstance(it, dict) and it.get("__gauge_twin_pair__") is True:
            flat_items.append(it["original"])  # type: ignore[arg-type]
            flat_items.append(it["twin"])  # type: ignore[arg-type]
        else:
            flat_items.append(it)
    out: Dict[str, object] = {}
    for k in flat_items[0].keys():
        v0 = flat_items[0][k]
        if torch.is_tensor(v0):
            out[k] = torch.stack([it[k] for it in flat_items], dim=0)
        else:
            out[k] = [it[k] for it in flat_items]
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
    vla_chunk_size: int = 8,
    vla_action_dim: int = 7,
    vla_proprio_dim: int = 8,
    vla_head_mode: str = "qwen_oft",
    nav_num_actions: int = 4,
    tokenizer: Optional[object] = None,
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
        tokenizer=tokenizer,
        max_seq_len=seq_len,
        vocab_size=vocab_size,
        strip_privileged=True,
        allow_surrogate_tokenizer=(tokenizer is None),
        reject_truncated_answer=False,
    )
    input_ids = trace.input_ids.unsqueeze(0).expand(batch_size, -1).clone()
    attention_mask = trace.attention_mask.unsqueeze(0).expand(batch_size, -1).clone()
    labels = trace.labels.unsqueeze(0).expand(batch_size, -1).clone()
    prompt_attention_mask = (
        trace.prompt_attention_mask.unsqueeze(0).expand(batch_size, -1).clone()
        if trace.prompt_attention_mask is not None
        else ((attention_mask == 1) & (labels == -100)).long()
    )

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
        "prompt_attention_mask": prompt_attention_mask,
        "labels": labels,
        "depth_gt": depth_gt,
        "depth_valid": depth_valid,
        "rot_gt": rot_gt,
        "trans_gt": trans_gt,
        "gravity_gt": gravity_gt,
        "log_fx_w_gt": log_fx_w_gt,
        "log_fy_h_gt": log_fy_h_gt,
        "K_fine": K_fine,
        "K_merged": K_merged,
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
        if vla_head_mode == "nav_head":
            batch["nav_action_gt"] = torch.randint(0, max(int(nav_num_actions), 2), (batch_size,), generator=gen, dtype=torch.long)
            batch["polar_subgoal_gt"] = torch.randn((batch_size, 3), generator=gen, dtype=dtype)
        else:
            batch["actions_gt"] = torch.randn((batch_size, int(vla_chunk_size), int(vla_action_dim)), generator=gen, dtype=dtype)
            batch["proprio"] = torch.randn((batch_size, int(vla_proprio_dim)), generator=gen, dtype=dtype)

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
    chiral_text_invariant: bool = False,
    temporal_text_invariant: bool = False,
) -> Dict[str, object]:
    """Generate an exact matched GaugeTwin sample with physically consistent geometry.

    Supports all 4 Astra 6.2 Round-2 GaugeTwin transforms:
      - `intrinsics`: exact unified crop box anchored on coarsest `(hm, wm)` grid so normalized
        crop bounds match IDENTICALLY across `rgb_qwen`, `rgb_da3`, `depth_gt`, `depth_valid`,
        `y_stat_gt`, `delta_p_gt`, `flow_valid`, `K_fine`, and `K_merged`.
      - `mirror`: horizontal image/depth/4D flip; masks chiral text (`labels`) and marks chiral
        VLA actions (`vla_valid=False`) unless explicitly invariant.
      - `reversal`: reverses view order `n -> N-1-n`, recomputes canonical gravity-leveled poses
        from reordered absolute poses, reverses timestamps, swaps symmetric flow `(-k, +k)`, and
        masks asymmetric horizons.
      - `reference_change`: shifts reference view `0 -> ref_shift`, reorders views so `ref_shift`
        becomes view 0, recomputes canonical poses/pmap/Plucker, and invalidates any 4D flow
        horizon crossing the cyclic wrap boundary (`order[i + h] != order[i] + h`).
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
        # Anchor ONE unified crop box on the coarsest (hm, wm) grid so every higher-res grid
        # (depth h2=2*hm, rgb_da3 28*hm, rgb_qwen 32*hm) gets the EXACT same normalized box!
        ch_m = max(1, min(hm, int(round(hm * s))))
        cw_m = max(1, min(wm, int(round(wm * s))))
        y0_m = (hm - ch_m) // 2
        x0_m = (wm - cw_m) // 2
        y0_norm = float(y0_m) / float(hm)
        x0_norm = float(x0_m) / float(wm)
        sy = float(hm) / float(ch_m)
        sx = float(wm) / float(cw_m)

        def _unified_crop_resize(img: torch.Tensor, nearest: bool = False) -> torch.Tensor:
            h_in, w_in = img.shape[-2], img.shape[-1]
            # Exact integer scaling from coarsest (hm, wm) grid whenever divisible
            if h_in % hm == 0 and w_in % wm == 0:
                rh = h_in // hm
                rw = w_in // wm
                y0 = y0_m * rh
                ch = ch_m * rh
                x0 = x0_m * rw
                cw = cw_m * rw
            else:
                y0 = int(round(y0_norm * h_in))
                ch = max(1, int(round(h_in / sy)))
                x0 = int(round(x0_norm * w_in))
                cw = max(1, int(round(w_in / sx)))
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

        out["rgb_qwen"] = _unified_crop_resize(rgb_q, nearest=False)
        out["rgb_da3"] = _unified_crop_resize(rgb_d, nearest=False)
        depth_new = _unified_crop_resize(depth_gt, nearest=True)
        valid_new = _unified_crop_resize(depth_valid.float(), nearest=True) > 0.5

        if "y_stat_gt" in out and torch.is_tensor(out["y_stat_gt"]):
            out["y_stat_gt"] = _unified_crop_resize(out["y_stat_gt"], nearest=True)
        if "flow_valid" in out and torch.is_tensor(out["flow_valid"]):
            # [N, H, W, L] -> [N, L, H, W] -> crop/resize -> [N, H, W, L]
            fv = out["flow_valid"].permute(0, 3, 1, 2).float()
            out["flow_valid"] = (_unified_crop_resize(fv, nearest=True) > 0.5).permute(0, 2, 3, 1)
        if "delta_p_gt" in out and torch.is_tensor(out["delta_p_gt"]):
            # [N, H, W, L, 3] -> [N, L*3, H, W] -> crop/resize -> [N, H, W, L, 3]
            dp = out["delta_p_gt"]
            n_v, h_d, w_d, l_h, c_d = dp.shape
            dp_ch = dp.permute(0, 3, 4, 1, 2).reshape(n_v, l_h * c_d, h_d, w_d)
            dp_res = _unified_crop_resize(dp_ch, nearest=True)
            out["delta_p_gt"] = dp_res.view(n_v, l_h, c_d, h_d, w_d).permute(0, 3, 4, 1, 2).contiguous()

        # Exact intrinsics update from the SAME normalized crop box (y0_norm, x0_norm, sy, sx)
        def _crop_K(K: torch.Tensor, h_k: int, w_k: int) -> torch.Tensor:
            y0_k = y0_norm * float(h_k)
            x0_k = x0_norm * float(w_k)
            Kn = K.float().clone()
            Kn[..., 0, 0] = Kn[..., 0, 0] * sx
            Kn[..., 1, 1] = Kn[..., 1, 1] * sy
            Kn[..., 0, 2] = (Kn[..., 0, 2] - x0_k) * sx
            Kn[..., 1, 2] = (Kn[..., 1, 2] - y0_k) * sy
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

        # Chiral safety: horizontal mirroring flips left/right semantics in text & actions.
        # Mask chiral LM supervision unless explicitly invariant, and invalidate chiral VLA targets.
        if not chiral_text_invariant:
            if "labels" in out and torch.is_tensor(out["labels"]):
                out["labels"] = torch.full_like(out["labels"], -100)
            out["has_lm_target"] = torch.tensor(False, dtype=torch.bool)
        if any(k in out for k in ("actions_gt", "nav_action_gt", "polar_subgoal_gt")):
            # Mark chiral VLA targets invalid so unremapped left/right actions are never supervised
            out["vla_valid"] = torch.tensor(False, dtype=torch.bool)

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
                else torch.ones(dp_rot.shape[:4], dtype=torch.bool, device=dp_rot.device)
            )
            if mode == "reversal":
                # Swap symmetric temporal horizons (-k <-> +k) and mask horizons without a symmetric partner
                horiz_to_idx = {h: i for i, h in enumerate(flow_horizons)}
                dp_rev = torch.zeros_like(dp_rot)
                fv_rev = torch.zeros_like(fv_ord)
                for i, h in enumerate(flow_horizons):
                    if -h in horiz_to_idx:
                        j = horiz_to_idx[-h]
                        dp_rev[..., i, :] = dp_rot[..., j, :]
                        fv_rev[..., i] = fv_ord[..., j]
                out["delta_p_gt"] = dp_rev
                out["flow_valid"] = fv_rev
            else:
                # reference_change rolls views cyclically: invalidate ANY (view i, horizon h) that
                # crosses the cyclic wrap boundary so flow targets never jump across the sequence seam!
                order_list = [int(x) for x in order.tolist()]
                for i in range(n_views):
                    orig_i = order_list[i]
                    for h_idx, h in enumerate(flow_horizons):
                        j = i + int(h)
                        if not (0 <= j < n_views) or (order_list[j] != orig_i + int(h)):
                            fv_ord[i, :, :, h_idx] = False
                            dp_rot[i, :, :, h_idx, :] = 0.0
                out["delta_p_gt"] = dp_rot
                out["flow_valid"] = fv_ord

        # Temporal-order safety (P1.4): reordering observations via reversal/reference_change invalidates
        # temporal-order QA targets ("which appeared first?") and action sequences unless explicitly invariant!
        if not temporal_text_invariant:
            if "labels" in out and torch.is_tensor(out["labels"]):
                out["labels"] = torch.full_like(out["labels"], -100)
            out["has_lm_target"] = torch.tensor(False, dtype=torch.bool)
        if any(k in out for k in ("actions_gt", "nav_action_gt", "polar_subgoal_gt")):
            out["vla_valid"] = torch.tensor(False, dtype=torch.bool)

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

