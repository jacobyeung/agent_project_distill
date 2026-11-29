"""Single-checkpoint zero-tool official spatial QA evaluator for the 7 Spatial-V2 benchmarks.

Benchmarks: `vsi5130`, `revsi999`, `vsti450`, `resti_clean`, `dsi`, `egoexo4d_2ab`, `hd_epic`.

Subcommands:
  prepare   Convert one raw benchmark file (JSON list / JSONL / parquet) into the normalized JSONL schema.
  run       Evaluate one sealed consolidated bundle on one shard (`--shard-idx/--num-shards`).
  merge     Merge shard receipts into exact per-benchmark and per-category tables (`--merge-shards` alias).

Normalized item schema (one JSON object per line in `<data-root>/<benchmark>.jsonl`):
  qid, benchmark, category, question, options (list | null), answer_type ("mcq" | "numeric" | "label"),
  label_set (list | null), gold, scene_id, media (dict), lineage_clean (bool, optional).
The loader splits every row into a gold-free `model_input` and a scorer-only `gold`; the model never
sees `gold`, and `assert_no_gold_in_model_input` fails closed if any gold key reaches the model.

Scoring matches the lab scorer (`agent/evaluation/scoring.py`) and official VSIBench:
  - MCQ: strict canonical letter parse, exact letter match.
  - Numeric: Mean Relative Accuracy over C = {0.50, 0.55, ..., 0.95} (10 thresholds, `<=` comparison,
    target == 0 scores 0.0, unparseable or refused output scores 0.0).
  - Label: closed label-set whole-word parse (or normalized exact match when no label set is given).
VSIBench-style overall = mean over categories (`macro`); the item mean (`micro`) is reported beside it.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import importlib
import inspect
import json
import math
import os
import re
import socket
import struct
import subprocess
import sys
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Mapping, Optional, Sequence, Tuple

import numpy as np

# ---------------------------------------------------------------------------------------------------
# Benchmark registry
# ---------------------------------------------------------------------------------------------------

BENCHMARKS: Dict[str, Dict[str, Any]] = {
    "vsi5130": {"expected_count": 5130, "require_lineage": False, "macro_over_categories": True},
    "revsi999": {"expected_count": 999, "require_lineage": False, "macro_over_categories": True},
    "vsti450": {"expected_count": 450, "require_lineage": False, "macro_over_categories": True},
    "resti_clean": {"expected_count": None, "require_lineage": True, "macro_over_categories": True},
    "dsi": {"expected_count": 1000, "require_lineage": False, "macro_over_categories": True},
    "egoexo4d_2ab": {"expected_count": 205, "require_lineage": False, "macro_over_categories": True},
    "hd_epic": {"expected_count": None, "require_lineage": False, "macro_over_categories": True},
}
ALL_BENCHMARKS: Tuple[str, ...] = tuple(BENCHMARKS.keys())

# VSIBench multiple-choice question types (from agent/evaluation/scoring.py and the official release)
VSI_MCA_TYPES = {
    "object_rel_direction_easy",
    "object_rel_direction_medium",
    "object_rel_direction_hard",
    "object_rel_distance",
    "route_planning",
    "obj_appearance_order",
}

GOLD_KEYS = frozenset(
    {
        "gold",
        "answer",
        "ground_truth",
        "canonical_answer",
        "target_val",
        "target_cls",
        "gt",
        "gt_answer",
        "correct_option",
        "mc_answer",
        "solution",
        "answer_letter",
        "answer_index",
    }
)

MRA_START, MRA_END, MRA_INTERVAL = 0.50, 0.95, 0.05
LETTERS = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"

# ---------------------------------------------------------------------------------------------------
# Zero-tool assertions
# ---------------------------------------------------------------------------------------------------

TOOL_MARKER_RE = re.compile(
    r"<\|?/?\s*(?:tool_obs|tool_call|tool_calls|tool_response|tool_result|function_call|python_tag|planner_python)\b"
    r"|\"tool_calls\"\s*:",
    re.IGNORECASE,
)


class ZeroToolViolation(RuntimeError):
    """Raised when model output, model input, or the harness shows any external tool use."""


class GoldLeakError(RuntimeError):
    """Raised when a gold field would reach the model."""


class BundleVerificationError(RuntimeError):
    """Raised when a sealed bundle fails a fail-closed integrity check."""


def assert_zero_tool_text(text: str, where: str = "output") -> None:
    if text and TOOL_MARKER_RE.search(text):
        raise ZeroToolViolation(f"Tool marker found in {where}: {TOOL_MARKER_RE.search(text).group(0)!r}")


class NoExternalCallsGuard:
    """Fail-closed runtime guard: blocks subprocess spawns and AF_INET/AF_INET6 connects while active."""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = enabled
        self.violations: List[str] = []
        self.tool_calls: List[str] = []
        self.toolchain_calls: List[str] = []
        self._orig_popen_init: Optional[Callable[..., Any]] = None
        self._orig_connect: Optional[Callable[..., Any]] = None
        self._orig_connect_ex: Optional[Callable[..., Any]] = None

    _TOOLCHAIN_BINARIES = frozenset(
        {"ptxas", "cuobjdump", "nvdisasm", "gcc", "g++", "cc", "clang", "ld", "ldconfig"}
    )

    @classmethod
    def _is_triton_toolchain_call(cls, args: Any) -> bool:
        """True only for a compiler-toolchain binary spawned from a call stack that includes the triton package."""
        try:
            if isinstance(args, (str, bytes, os.PathLike)):
                first = os.fsdecode(args).split()[0] if os.fsdecode(args).strip() else ""
            else:
                first = os.fsdecode(list(args)[0])
        except Exception:
            return False
        if not first:
            return False
        base = os.path.basename(first)
        norm = first.replace("\\", "/")
        if base not in cls._TOOLCHAIN_BINARIES and "triton/backends/" not in norm:
            return False
        return any("/triton/" in f.filename or "\\triton\\" in f.filename for f in traceback.extract_stack())

    def __enter__(self) -> "NoExternalCallsGuard":
        if not self.enabled:
            return self
        guard = self
        self._orig_popen_init = subprocess.Popen.__init__
        self._orig_connect = socket.socket.connect
        self._orig_connect_ex = socket.socket.connect_ex

        orig_popen_init = self._orig_popen_init

        def _popen_block(popen_self: Any, *a: Any, **k: Any) -> None:
            args = a[0] if a else k.get("args")
            if guard._is_triton_toolchain_call(args):
                guard.toolchain_calls.append(f"subprocess:{args!r}")
                return orig_popen_init(popen_self, *a, **k)
            guard.violations.append(f"subprocess:{args!r}")
            raise ZeroToolViolation("External subprocess spawned during zero-tool generation")

        def _connect_block(sock_self: socket.socket, address: Any) -> Any:
            if sock_self.family in (socket.AF_INET, socket.AF_INET6):
                guard.violations.append(f"socket:{address!r}")
                raise ZeroToolViolation(f"Network connect during zero-tool generation: {address!r}")
            return guard._orig_connect(sock_self, address)  # type: ignore[misc]

        def _connect_ex_block(sock_self: socket.socket, address: Any) -> Any:
            if sock_self.family in (socket.AF_INET, socket.AF_INET6):
                guard.violations.append(f"socket:{address!r}")
                raise ZeroToolViolation(f"Network connect during zero-tool generation: {address!r}")
            return guard._orig_connect_ex(sock_self, address)  # type: ignore[misc]

        subprocess.Popen.__init__ = _popen_block  # type: ignore[method-assign]
        socket.socket.connect = _connect_block  # type: ignore[method-assign]
        socket.socket.connect_ex = _connect_ex_block  # type: ignore[method-assign]
        return self

    def __exit__(self, *exc: Any) -> None:
        if not self.enabled:
            return
        subprocess.Popen.__init__ = self._orig_popen_init  # type: ignore[method-assign]
        socket.socket.connect = self._orig_connect  # type: ignore[method-assign]
        socket.socket.connect_ex = self._orig_connect_ex  # type: ignore[method-assign]


# ---------------------------------------------------------------------------------------------------
# Canonical parsers and scorers
# ---------------------------------------------------------------------------------------------------

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_TAG_RE = re.compile(r"<(?:MCQ_)?answer>(.*?)</(?:MCQ_)?answer>", re.DOTALL | re.IGNORECASE)
_REFUSAL_RE = re.compile(
    r"\b(?:cannot|can't|can not|unable to|not able to|not sure|unknown|unclear|impossible to|"
    r"insufficient|no way to|i don't know|i do not know|refuse|n/a)\b",
    re.IGNORECASE,
)
_NUM_RE = re.compile(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|[-+]?\.\d+")
_WORD_NUMS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8,
    "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15,
    "sixteen": 16, "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20,
}


def _answer_segment(text: str) -> str:
    """Strip reasoning blocks and return the explicit `<answer>` payload when present."""
    t = _THINK_RE.sub(" ", str(text or ""))
    m = _TAG_RE.findall(t)
    if m:
        return m[-1].strip()
    return t.strip()


def _strip_option_prefix(opt: str) -> str:
    return re.sub(r"^\s*\(?[A-Za-z]\)?\s*[\.\):]\s*", "", str(opt)).strip()


def _norm_text(s: str) -> str:
    s = str(s).lower().replace("-", "").replace("_", " ")
    s = re.sub(r"[^\w\s\.]", " ", s)
    s = re.sub(r"\s+", " ", s).strip().rstrip(".").strip()
    s = re.sub(r"^(?:the|a|an)\s+", "", s)
    return s


def parse_mcq_letter(text: str, options: Optional[Sequence[str]] = None, num_options: Optional[int] = None) -> Optional[str]:
    """Strict canonical MCQ parser. Returns one valid letter or `None` (ambiguous, refused, malformed).

    Never reads gold. Accepted forms: `<answer>B</answer>`, `Answer: B`, `The answer is (B)`, `B`, `B.`,
    `(B)`, `**B**`, `B) 2.3 m`, or a response equal to exactly one option text.
    """
    n = num_options if num_options is not None else (len(options) if options else 26)
    valid = set(LETTERS[: max(1, min(26, n))])
    if not text or not str(text).strip():
        return None
    seg = _answer_segment(text)
    marker = re.findall(
        r"answer\s*(?:is)?\s*[:\-]?\s*\**\s*\(?\s*([A-Za-z])\s*\)?\**(?![A-Za-z])", seg, re.IGNORECASE
    )
    if marker:
        found = {x.upper() for x in marker if x.upper() in valid}
        return found.pop() if len(found) == 1 else None
    s = seg.strip().strip("*`'\" \t\n")
    m = re.match(r"^\(?([A-Za-z])\)?(?=[\.\):,]|\s|$)", s)
    if m and m.group(1).upper() in valid:
        letter = m.group(1)
        rest = s[m.end():]
        if re.match(r"^\s*[\.\):,]?\s*(?:or|and|/|,|&)\s*\(?[A-Za-z]\)?(?![A-Za-z])", rest, re.IGNORECASE):
            return None  # "A or B", "A, B", "A/B"
        if letter.islower() and s.rstrip(".") != letter:
            letter = ""  # lowercase article ("a chair") is not a letter answer
        elif re.match(r"^\s+[a-z]", rest) and not re.match(r"^[\.\):]", rest):
            letter = ""  # "A chair ..." is prose, not a letter answer
        if letter:
            return letter.upper()
    if options:
        ns = _norm_text(s)
        hits = [LETTERS[i] for i, o in enumerate(options) if ns and ns == _norm_text(_strip_option_prefix(o))]
        if len(hits) == 1 and hits[0] in valid:
            return hits[0]
    return None


def parse_number(text: Any) -> Optional[float]:
    """Canonical numeric parser (lab-scorer compatible: answer tag/marker first, then last number).

    Handles thousands separators, decimals, percentages (`45%` -> 45.0), and number words 0..20.
    Returns `None` for empty, refused, or number-free output.
    """
    if isinstance(text, bool):
        return None
    if isinstance(text, (int, float)):
        return float(text) if math.isfinite(float(text)) else None
    if not text or not str(text).strip():
        return None
    seg = _answer_segment(str(text))
    mk = re.split(r"answer\s*(?:is)?\s*[:\-]?", seg, flags=re.IGNORECASE)
    if len(mk) > 1:
        seg = mk[-1]
    nums = _NUM_RE.findall(seg)
    if nums:
        try:
            val = float(nums[-1].replace(",", ""))
        except ValueError:
            return None
        return val if math.isfinite(val) else None
    words = re.findall(r"[a-z]+", seg.lower())
    w = [_WORD_NUMS[x] for x in words if x in _WORD_NUMS]
    if w and not _REFUSAL_RE.search(seg):
        return float(w[-1])
    return None


def parse_label(text: str, label_set: Optional[Sequence[str]] = None) -> Optional[str]:
    """Closed label-set whole-word parser; open-label fallback returns the normalized answer text."""
    if not text or not str(text).strip():
        return None
    seg = _answer_segment(text)
    mk = re.split(r"answer\s*(?:is)?\s*[:\-]", seg, flags=re.IGNORECASE)
    if len(mk) > 1:
        seg = mk[-1]
    ns = _norm_text(seg)
    if not label_set:
        return ns or None
    spans: List[Tuple[int, int, str]] = []
    for lab in label_set:
        nl = _norm_text(lab)
        if not nl:
            continue
        for m in re.finditer(r"(?<!\w)" + re.escape(nl) + r"(?!\w)", ns):
            spans.append((m.start(), m.end(), nl))
    kept = [s for s in spans if not any((o[0] <= s[0] and s[1] <= o[1]) and (o[1] - o[0]) > (s[1] - s[0]) for o in spans)]
    labels = {s[2] for s in kept}
    if len(labels) != 1:
        return None
    return labels.pop()


def abs_dist_norm(pred: float, target: float) -> float:
    return abs(pred - target) / target if target != 0 else 0.0


def mean_relative_accuracy(pred: Optional[float], target: Optional[float]) -> float:
    """Official VSIBench MRA: mean over C={0.50,...,0.95} of 1[|pred-gt|/gt <= 1-theta]."""
    if pred is None or target is None or target == 0:
        return 0.0
    num_pts = (MRA_END - MRA_START) / MRA_INTERVAL + 2
    conf_intervs = np.linspace(MRA_START, MRA_END, int(num_pts))
    return float((abs_dist_norm(float(pred), float(target)) <= 1 - conf_intervs).mean())


def gold_letter(gold: Any, options: Optional[Sequence[str]]) -> Optional[str]:
    if gold is None:
        return None
    if isinstance(gold, int) and not isinstance(gold, bool) and options and 0 <= gold < len(options):
        return LETTERS[gold]
    g = str(gold).strip()
    if len(g) == 1 and g.upper() in LETTERS:
        return g.upper()
    m = re.match(r"^\(?([A-Za-z])\)?[\.\):]", g)
    if m:
        return m.group(1).upper()
    if options:
        ng = _norm_text(_strip_option_prefix(g))
        hits = [LETTERS[i] for i, o in enumerate(options) if ng == _norm_text(_strip_option_prefix(o))]
        if len(hits) == 1:
            return hits[0]
    return None


def score_prediction(answer_type: str, pred_text: str, gold: Any, options: Optional[Sequence[str]] = None,
                     label_set: Optional[Sequence[str]] = None) -> Tuple[float, Any]:
    """Return `(score in [0,1], parsed_prediction)`. Malformed output always scores 0.0."""
    if answer_type == "mcq":
        p = parse_mcq_letter(pred_text, options=options)
        g = gold_letter(gold, options)
        return (1.0 if (p is not None and g is not None and p == g) else 0.0), p
    if answer_type == "numeric":
        p = parse_number(pred_text)
        g = parse_number(gold)
        return mean_relative_accuracy(p, g), p
    if answer_type == "label":
        p = parse_label(pred_text, label_set)
        g = _norm_text(str(gold)) if gold is not None else None
        return (1.0 if (p is not None and g and p == g) else 0.0), p
    raise ValueError(f"Unknown answer_type {answer_type!r}")


def is_correct(answer_type: str, score: float) -> bool:
    """Binary correctness for paired twin statistics (numeric: MRA >= 0.5)."""
    return score >= 0.5 if answer_type == "numeric" else score >= 1.0


# ---------------------------------------------------------------------------------------------------
# Items, loading, normalization
# ---------------------------------------------------------------------------------------------------


@dataclass
class EvalItem:
    qid: str
    benchmark: str
    category: str
    answer_type: str
    model_input: Dict[str, Any]
    gold: Any
    options: Optional[List[str]] = None
    label_set: Optional[List[str]] = None
    extra: Dict[str, Any] = field(default_factory=dict)


def assert_no_gold_in_model_input(model_input: Mapping[str, Any], path: str = "model_input") -> None:
    for k, v in model_input.items():
        if str(k).lower() in GOLD_KEYS:
            raise GoldLeakError(f"Gold key {k!r} present in {path}")
        if isinstance(v, Mapping):
            assert_no_gold_in_model_input(v, f"{path}.{k}")


def _infer_answer_type(row: Mapping[str, Any]) -> str:
    at = row.get("answer_type")
    if at:
        return str(at)
    qt = str(row.get("question_type", row.get("category", "")))
    if row.get("options") or qt in VSI_MCA_TYPES:
        return "mcq"
    gold = next((row[k] for k in ("gold", "ground_truth", "answer", "canonical_answer") if k in row), None)
    return "numeric" if parse_number(gold) is not None and re.fullmatch(r"\s*[-+]?[\d\.,]+\s*%?\s*", str(gold)) else "label"


def normalize_row(benchmark: str, row: Mapping[str, Any], idx: int = 0) -> Dict[str, Any]:
    """Map common raw schemas (VSIBench/ReVSI/VSTI/STI/DSI/Ego-Exo/HD-EPIC) into the normalized schema."""
    qid = row.get("qid", row.get("question_id", row.get("id", row.get("row_id", idx))))
    gold = next((row[k] for k in ("gold", "ground_truth", "answer", "canonical_answer", "gt_answer", "mc_answer") if k in row), None)
    options = row.get("options", row.get("choices"))
    if options is not None and not isinstance(options, list):
        options = list(options) if hasattr(options, "__iter__") and not isinstance(options, str) else None
    out: Dict[str, Any] = {
        "qid": f"{benchmark}:{qid}",
        "benchmark": benchmark,
        "category": str(row.get("category", row.get("question_type", row.get("task_family", "default")))),
        "question": str(row.get("question", row.get("prompt", ""))),
        "options": [str(o) for o in options] if options else None,
        "answer_type": None,
        "label_set": row.get("label_set"),
        "gold": gold.item() if hasattr(gold, "item") else gold,
        "scene_id": str(row.get("scene_id", row.get("scene_name", row.get("canonical_scene", row.get("take_uid", ""))))),
        "media": dict(row.get("media") or {}),
    }
    for k in ("dataset", "num_frames", "video_path", "frame_paths", "contact_frames_0idx", "video_id", "sid"):
        if k in row and k not in out["media"]:
            v = row[k]
            out["media"][k] = v.tolist() if hasattr(v, "tolist") else v
    if "canonical_scene" in row and "canonical_scene" not in out["media"]:
        out["media"]["canonical_scene"] = str(row["canonical_scene"])
    if "lineage_clean" in row:
        out["lineage_clean"] = bool(row["lineage_clean"])
    aug = row.get("aug")
    if aug is not None and str(aug) in ("std", "reverse", "hflip", "reverse_hflip"):
        # DSI-Bench ships each aug as its own clip (scene_id = sha1(aug/relative_path)[:16]): record the
        # transform for the builder's provenance check; the media itself is already transformed.
        out["eval_transforms"] = [] if str(aug) == "std" else str(aug).split("_")
        out["media"].setdefault("pre_transformed", True)
    if "eval_transforms" in row and "eval_transforms" not in out:
        out["eval_transforms"] = list(row["eval_transforms"])
    out["answer_type"] = _infer_answer_type({**row, "options": out["options"]})
    return out


def _read_raw(path: Path) -> List[Dict[str, Any]]:
    if path.suffix == ".parquet":
        import pandas as pd  # local import: only `prepare` needs pandas

        return pd.read_parquet(path).to_dict(orient="records")
    text = path.read_text(encoding="utf-8")
    if path.suffix == ".jsonl":
        return [json.loads(l) for l in text.splitlines() if l.strip()]
    obj = json.loads(text)
    if isinstance(obj, dict):
        for key in ("questions", "rows", "data", "items"):
            if isinstance(obj.get(key), list):
                return obj[key]
        return [dict(v, id=k) if isinstance(v, dict) else {"id": k, "value": v} for k, v in obj.items()]
    return list(obj)


def load_items(jsonl_path: str | Path, benchmark: Optional[str] = None) -> List[EvalItem]:
    """Load normalized JSONL and split each row into gold-free model input and scorer-only gold."""
    items: List[EvalItem] = []
    seen: set[str] = set()
    for ln, line in enumerate(Path(jsonl_path).read_text(encoding="utf-8").splitlines()):
        if not line.strip():
            continue
        row = json.loads(line)
        if "_header" in row:
            continue
        qid = str(row["qid"])
        if qid in seen:
            raise ValueError(f"Duplicate qid {qid!r} in {jsonl_path}:{ln + 1}")
        seen.add(qid)
        bm = str(row.get("benchmark", benchmark or ""))
        at = str(row.get("answer_type") or _infer_answer_type(row))
        gold = next((row[k] for k in ("gold", "ground_truth", "answer", "canonical_answer") if k in row), None)
        # `label_set` is scorer-only (parse candidates); the model sees the question and MCQ options only
        model_input = {k: v for k, v in row.items() if str(k).lower() not in GOLD_KEYS and k != "label_set"}
        assert_no_gold_in_model_input(model_input)
        assert_zero_tool_text(str(model_input.get("question", "")), where=f"question {qid}")
        extra = {k: row[k] for k in ("twin_pair_id", "twin_role", "twin_type", "is_ordinary_non_twin", "lineage_clean", "scene_id") if k in row}
        items.append(
            EvalItem(
                qid=qid,
                benchmark=bm,
                category=str(row.get("category", "default")),
                answer_type=at,
                model_input=model_input,
                gold=gold,
                options=row.get("options"),
                label_set=row.get("label_set"),
                extra=extra,
            )
        )
    return items


def sha256_file(path: str | Path, chunk: int = 16 * 1024 * 1024) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        while True:
            b = f.read(chunk)
            if not b:
                break
            h.update(b)
    return h.hexdigest()


def item_set_sha256(items: Sequence[EvalItem]) -> str:
    h = hashlib.sha256()
    for qid in sorted(it.qid for it in items):
        h.update(qid.encode("utf-8") + b"\n")
    return h.hexdigest()


# ---------------------------------------------------------------------------------------------------
# Lineage-clean exclusion
# ---------------------------------------------------------------------------------------------------


def load_lineage_exclusions(path: Optional[str | Path]) -> Tuple[Dict[str, Dict[str, set]], Optional[str]]:
    if not path:
        return {}, None
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    out: Dict[str, Dict[str, set]] = {}
    for bm, spec in raw.items():
        if bm.startswith("_meta"):
            continue
        out[bm] = {"qids": {str(x) for x in spec.get("qids", [])}, "scene_ids": {str(x).lower() for x in spec.get("scene_ids", [])}}
    return out, sha256_file(path)


def apply_lineage_exclusions(items: List[EvalItem], excl: Mapping[str, Mapping[str, set]]) -> Tuple[List[EvalItem], Dict[str, int]]:
    kept: List[EvalItem] = []
    dropped: Dict[str, int] = {}
    for it in items:
        rules = [excl.get(it.benchmark, {}), excl.get("_all", {})]
        scene = str(it.model_input.get("scene_id", "")).lower()
        bad = it.extra.get("lineage_clean") is False or any(
            it.qid in r.get("qids", set()) or (scene and scene in r.get("scene_ids", set())) for r in rules
        )
        if bad:
            dropped[it.benchmark] = dropped.get(it.benchmark, 0) + 1
        else:
            kept.append(it)
    return kept, dropped


# ---------------------------------------------------------------------------------------------------
# Sealed bundle verification
# ---------------------------------------------------------------------------------------------------


def read_safetensors_header(path: str | Path) -> Dict[str, Any]:
    with Path(path).open("rb") as f:
        n = struct.unpack("<Q", f.read(8))[0]
        if n <= 0 or n > 512 * 1024 * 1024:
            raise BundleVerificationError(f"Implausible safetensors header length {n} in {path}")
        return json.loads(f.read(n).decode("utf-8"))


def verify_sealed_bundle(
    bundle_dir: str | Path,
    expected_sha256: Optional[str] = None,
    expected_fp32_gdn: Optional[int] = 72,
) -> Dict[str, Any]:
    """Fail-closed static checks on a consolidated bundle; returns the receipt header block."""
    bdir = Path(bundle_dir)
    cfg_p, man_p = bdir / "model_config.json", bdir / "dtype_manifest.json"
    if not cfg_p.is_file() or not man_p.is_file():
        raise BundleVerificationError(f"Missing model_config.json / dtype_manifest.json in {bdir}")
    cfg = json.loads(cfg_p.read_text())
    man = json.loads(man_p.read_text())
    wname = str(man.get("weights_file", ""))
    if wname != "model_consolidated.safetensors":
        raise BundleVerificationError(f"weights_file must be model_consolidated.safetensors, got {wname!r}")
    wpath = bdir / wname
    if not wpath.is_file():
        raise BundleVerificationError(f"Missing weights {wpath}")
    actual = sha256_file(wpath)
    if actual != str(man.get("weights_sha256")):
        raise BundleVerificationError(f"Bundle SHA-256 mismatch vs dtype_manifest: {actual} != {man.get('weights_sha256')}")
    if expected_sha256 and actual != expected_sha256.strip().lower():
        raise BundleVerificationError(f"Bundle SHA-256 mismatch vs --expected-bundle-sha256: {actual} != {expected_sha256}")
    header = read_safetensors_header(wpath)
    tensor_keys = [k for k in header if k != "__metadata__"]
    da3_keys = [k for k in tensor_keys if "da3_metric" in k]
    if da3_keys:
        raise BundleVerificationError(f"da3_metric teacher tensors exported in bundle: {da3_keys[:3]}")
    for src in (man, man.get("extra_metadata") or {}, man.get("metrics") or {}, cfg, cfg.get("extra_metadata") or {}):
        if isinstance(src, dict) and src.get("da3_metric_exported") not in (None, False):
            raise BundleVerificationError("Bundle metadata reports da3_metric_exported != False")
    if cfg.get("requires_teacher_files") not in (None, False) or man.get("requires_teacher_files") not in (None, False):
        raise BundleVerificationError("Bundle requires teacher files at inference")
    if cfg.get("external_tool_calls_at_inference") not in (None, False):
        raise BundleVerificationError("Bundle declares external tool calls at inference")
    gdn = dict(man.get("gated_deltanet_fp32_tensors") or {})
    gdn_count = int(man.get("gated_deltanet_fp32_count", -1))
    tiny = bool(cfg.get("tiny", False))
    want = None if tiny else expected_fp32_gdn
    if gdn_count != len(gdn) or (want is not None and gdn_count != want) or gdn_count <= 0:
        raise BundleVerificationError(f"GatedDeltaNet FP32 count {gdn_count} (manifest tensors {len(gdn)}, expected {want})")
    non_f32 = [k for k in gdn if k in header and header[k].get("dtype") != "F32"]
    missing = [k for k in gdn if k not in header]
    if non_f32 or missing:
        raise BundleVerificationError(f"GDN tensors not F32 in weights: non_f32={non_f32[:3]} missing={missing[:3]}")
    stage_manifest = {}
    if (bdir / "manifest.json").is_file():
        stage_manifest = json.loads((bdir / "manifest.json").read_text())
    return {
        "bundle_dir": str(bdir),
        "bundle_sha256": actual,
        "weights_file": wname,
        "num_tensors": len(tensor_keys),
        "da3_metric_exported": False,
        "gated_deltanet_fp32": f"{gdn_count}/{gdn_count if want is None else want}",
        "tiny": tiny,
        "stage": stage_manifest.get("stage"),
        "parent_bundle_sha256": stage_manifest.get("parent_bundle_sha256"),
        "external_tool_calls_at_inference": False,
    }


# ---------------------------------------------------------------------------------------------------
# Model adapters
# ---------------------------------------------------------------------------------------------------


@dataclass
class GenerationResult:
    text: str
    latency_ms: float
    prefill_ms: Optional[float] = None
    decode_ms: Optional[float] = None
    tool_calls: int = 0


def _resolve_callable(spec: str) -> Callable[..., Any]:
    mod_name, _, fn_name = spec.partition(":")
    mod = importlib.import_module(mod_name)
    if not fn_name or not hasattr(mod, fn_name):
        cands = [n for n in dir(mod) if callable(getattr(mod, n)) and ("eval" in n.lower() or "zero_tool" in n.lower())]
        raise AttributeError(f"{spec!r} not found; candidate callables in {mod_name}: {cands}")
    return getattr(mod, fn_name)


def _call_filtered(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return fn(*args, **kwargs)
    if any(p.kind == p.VAR_KEYWORD for p in params.values()):
        return fn(*args, **kwargs)
    return fn(*args, **{k: v for k, v in kwargs.items() if k in params})


def default_text_input_builder(model_input: Mapping[str, Any], **_: Any) -> Dict[str, Any]:
    """Text-only fallback builder for mock/tiny models: gold-free prompt text and options."""
    q = str(model_input.get("question", ""))
    opts = model_input.get("options")
    if opts:
        q = q + "\n" + "\n".join(f"{LETTERS[i]}. {_strip_option_prefix(o)}" for i, o in enumerate(opts))
    return {"prompt_text": q, "model_input": dict(model_input)}


class ZeroToolAdapter:
    """Calls `model.generate_zero_tool(**inputs, slot_intervention_mode=...)` for one gold-free item."""

    def __init__(
        self,
        model: Any,
        tokenizer: Any = None,
        input_builder: Optional[Callable[..., Dict[str, Any]]] = None,
        device: Any = "cpu",
        media_root: Optional[str] = None,
        max_new_tokens: int = 32,
        runtime_guard: bool = True,
        builder_kwargs: Optional[Mapping[str, Any]] = None,
    ) -> None:
        if not hasattr(model, "generate_zero_tool"):
            raise AttributeError("Model has no generate_zero_tool(); Stage-3 core (stage2_model.py) must provide it")
        self.model = model
        self.tokenizer = tokenizer
        self.input_builder = input_builder or default_text_input_builder
        self.device = device
        self.media_root = media_root
        self.max_new_tokens = max_new_tokens
        self.runtime_guard = runtime_guard
        self.builder_kwargs = dict(builder_kwargs or {})
        self.is_mock = bool(getattr(model, "is_mock", False))
        self.last_media_meta: Optional[Dict[str, Any]] = None

    def eval_state(self) -> Dict[str, Any]:
        training = bool(getattr(self.model, "training", False))
        if training:
            raise RuntimeError("Model is in train() mode at eval; WholeVisMask would be active")
        return {"model_training": training, "whole_vis_mask_eval": 0.0}

    def generate(self, model_input: Mapping[str, Any], slot_intervention_mode: str = "none", seed: int = 0) -> GenerationResult:
        assert_no_gold_in_model_input(model_input)
        inputs = _call_filtered(
            self.input_builder, dict(model_input), tokenizer=self.tokenizer, model=self.model,
            device=self.device, media_root=self.media_root, return_meta=True, **self.builder_kwargs,
        )
        if not isinstance(inputs, dict):
            raise TypeError("input builder must return a dict of generate_zero_tool kwargs")
        meta = inputs.pop("eval_media_meta", None)
        self.last_media_meta = dict(meta) if isinstance(meta, Mapping) else None
        assert_no_gold_in_model_input({k: v for k, v in inputs.items() if not hasattr(v, "shape")}, "builder_output")
        sync = _cuda_sync_fn(self.device)
        with NoExternalCallsGuard(self.runtime_guard) as guard:
            sync()
            t0 = time.perf_counter()
            out = _call_filtered(
                self.model.generate_zero_tool, **inputs, max_new_tokens=self.max_new_tokens, temperature=0.0,
                slot_intervention_mode=slot_intervention_mode, slot_shuffle_seed=seed,
            )
            sync()
            wall_ms = (time.perf_counter() - t0) * 1000.0
        if guard.violations:
            raise ZeroToolViolation(f"Runtime guard violations: {guard.violations}")
        texts = out.get("texts") if isinstance(out, dict) else None
        if texts:
            text = str(texts[0])
        elif isinstance(out, dict) and out.get("generated_ids") is not None and self.tokenizer is not None:
            ids = out["generated_ids"]
            ids = ids[0] if hasattr(ids, "dim") and ids.dim() > 1 else ids
            text = self.tokenizer.decode(ids, skip_special_tokens=True)
        else:
            raise RuntimeError("generate_zero_tool returned neither texts nor decodable generated_ids")
        tool_calls = int(out.get("tool_calls", 0)) if isinstance(out, dict) else 0
        if tool_calls:
            raise ZeroToolViolation(f"generate_zero_tool reported {tool_calls} tool calls")
        assert_zero_tool_text(text)
        pre = out.get("prefill_ms") if isinstance(out, dict) else None
        dec = out.get("decode_ms") if isinstance(out, dict) else None
        lat = float(pre) + float(dec) if (pre is not None and dec is not None) else wall_ms
        return GenerationResult(text=text, latency_ms=lat, prefill_ms=pre, decode_ms=dec, tool_calls=0)


def _cuda_sync_fn(device: Any) -> Callable[[], None]:
    if "cuda" in str(device):
        try:
            import torch

            return lambda: torch.cuda.synchronize()
        except Exception:  # pragma: no cover
            pass
    return lambda: None


def load_adapter(args: argparse.Namespace, bundle_info: Mapping[str, Any]) -> ZeroToolAdapter:
    """Mock factory (`--mock-model mod:fn`) or real cold-loaded consolidated bundle."""
    builder = _resolve_callable(args.input_builder) if getattr(args, "input_builder", None) else None
    bkw = builder_kwargs_from_args(args)
    if getattr(args, "mock_model", None):
        model = _call_filtered(_resolve_callable(args.mock_model), bundle_dir=args.bundle_dir)
        return ZeroToolAdapter(model, input_builder=builder, media_root=getattr(args, "media_root", None),
                               max_new_tokens=args.max_new_tokens, runtime_guard=not args.no_runtime_guard,
                               builder_kwargs=bkw)
    import torch

    from .train_stage2 import cold_load_consolidated_bundle

    tok = load_eval_tokenizer(args.bundle_dir, getattr(args, "tokenizer_path", None))  # fail closed before the cold load

    device = torch.device(args.device if args.device else ("cuda" if torch.cuda.is_available() else "cpu"))
    dtype = {"bf16": torch.bfloat16, "fp32": torch.float32, "fp16": torch.float16}[args.dtype]
    model, _meta = cold_load_consolidated_bundle(args.bundle_dir, device=device, dtype=dtype, offline=True, verify_sha256=False)
    model.eval()
    # `verify_fp32_deltanet` raises on any non-FP32 protected tensor or count mismatch; it returns
    # `(count, sorted_protected_names)`, so the name list is never a violation list.
    expected_fp32 = None if bundle_info.get("tiny") else 72
    try:
        cnt, _protected = model.verify_fp32_deltanet(expected_count=expected_fp32)
    except RuntimeError as e:
        raise BundleVerificationError(f"GDN FP32 check failed after cold load: {e}") from e
    if cnt <= 0 or (expected_fp32 is not None and cnt != expected_fp32):
        raise BundleVerificationError(f"GDN FP32 tensor count {cnt} after cold load != expected {expected_fp32}")
    if builder is None:
        builder = _resolve_callable(DEFAULT_INPUT_BUILDER)
    return ZeroToolAdapter(model, tokenizer=tok, input_builder=builder, device=device, media_root=args.media_root,
                           max_new_tokens=args.max_new_tokens, runtime_guard=not args.no_runtime_guard,
                           builder_kwargs=bkw)


DEFAULT_INPUT_BUILDER = "spatial_v2.stage3_data:build_zero_tool_eval_inputs"


def load_eval_tokenizer(bundle_dir: str | Path, tokenizer_path: Optional[str] = None) -> Any:
    """Bundle tokenizer (`<bundle>/tokenizer`) or `--tokenizer-path`; fail closed when neither exists."""
    cands = [Path(tokenizer_path)] if tokenizer_path else []
    cands.append(Path(bundle_dir) / "tokenizer")
    for d in cands:
        if d.is_dir() and ((d / "tokenizer.json").is_file() or (d / "tokenizer_config.json").is_file()):
            from transformers import AutoTokenizer

            tok = AutoTokenizer.from_pretrained(str(d), local_files_only=True)
            if tok is None:
                break
            return tok
    raise BundleVerificationError(
        f"No tokenizer for real bundle {bundle_dir} (tried {[str(c) for c in cands]}); pass --tokenizer-path"
    )


def builder_kwargs_from_args(args: argparse.Namespace) -> Dict[str, Any]:
    out: Dict[str, Any] = {}
    for k in ("num_views", "timestamp_mode", "num_anchor_frames"):
        v = getattr(args, k, None)
        if v is not None:
            out[k] = v
    return out


def preflight_media(items: Sequence["EvalItem"], media_root: Optional[str]) -> Dict[str, Any]:
    """Resolve every item's media before any model load; fail closed listing the missing items."""
    from .stage3_data import EvalMediaNotFound, resolve_eval_media

    missing: Dict[str, List[str]] = {}
    kinds: Dict[str, int] = {}
    for it in items:
        try:
            res = resolve_eval_media(dict(it.model_input), media_root)
        except EvalMediaNotFound:
            missing.setdefault(it.benchmark, []).append(it.qid)
            continue
        kinds[f"{it.benchmark}:{res['kind']}"] = kinds.get(f"{it.benchmark}:{res['kind']}", 0) + 1
    if missing:
        summary = {b: {"n_missing": len(q), "first": q[:5]} for b, q in sorted(missing.items())}
        raise FileNotFoundError(f"Media preflight: {sum(len(q) for q in missing.values())} items lack staged media: {summary}")
    return {"n_items": len(items), "kinds": dict(sorted(kinds.items()))}


# ---------------------------------------------------------------------------------------------------
# Evaluation core
# ---------------------------------------------------------------------------------------------------


def evaluate_items(adapter: ZeroToolAdapter, items: Sequence[EvalItem], slot_intervention_mode: str = "none",
                   seed: int = 0, log_every: int = 0) -> List[Dict[str, Any]]:
    rows: List[Dict[str, Any]] = []
    for i, it in enumerate(items):
        res = adapter.generate(it.model_input, slot_intervention_mode=slot_intervention_mode, seed=seed)
        score, parsed = score_prediction(it.answer_type, res.text, it.gold, it.options, it.label_set)
        mm = getattr(adapter, "last_media_meta", None) or {}
        rows.append(
            {
                "qid": it.qid,
                "benchmark": it.benchmark,
                "category": it.category,
                "answer_type": it.answer_type,
                "slot_intervention_mode": slot_intervention_mode,
                "pred_text": res.text,
                "parsed": parsed,
                "score": score,
                "correct": is_correct(it.answer_type, score),
                "latency_ms": round(res.latency_ms, 4),
                "prefill_ms": res.prefill_ms,
                "tool_calls": 0,
                **({"media_kind": mm.get("kind"), "applied_transforms": mm.get("applied_transforms"),
                    "baked_transforms": mm.get("baked_transforms")} if mm else {}),
                **{k: v for k, v in it.extra.items() if k != "lineage_clean"},
            }
        )
        if log_every and (i + 1) % log_every == 0:
            print(f"[eval] {slot_intervention_mode} {i + 1}/{len(items)}", flush=True)
    return rows


def aggregate(rows: Sequence[Mapping[str, Any]], macro_benchmarks: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """Exact deterministic aggregation (rows sorted by qid before summation)."""
    macro = set(macro_benchmarks if macro_benchmarks is not None else [b for b, s in BENCHMARKS.items() if s["macro_over_categories"]])
    by_bm: Dict[str, List[Mapping[str, Any]]] = {}
    for r in sorted(rows, key=lambda x: str(x["qid"])):
        by_bm.setdefault(str(r["benchmark"]), []).append(r)
    out: Dict[str, Any] = {}
    for bm, rs in sorted(by_bm.items()):
        cats: Dict[str, List[float]] = {}
        for r in rs:
            cats.setdefault(str(r["category"]), []).append(float(r["score"]))
        cat_tab = {c: {"n": len(v), "score_pct": round(100.0 * math.fsum(v) / len(v), 4)} for c, v in sorted(cats.items())}
        micro = 100.0 * math.fsum(float(r["score"]) for r in rs) / len(rs)
        macro_v = math.fsum(v["score_pct"] for v in cat_tab.values()) / len(cat_tab)
        out[bm] = {
            "n": len(rs),
            "micro_pct": round(micro, 4),
            "macro_over_categories_pct": round(macro_v, 4),
            "official_pct": round(macro_v if bm in macro else micro, 4),
            "per_category": cat_tab,
        }
    return out


def select_shard(items: Sequence[EvalItem], shard_idx: int, num_shards: int) -> List[EvalItem]:
    if num_shards < 1 or not (0 <= shard_idx < num_shards):
        raise ValueError(f"Invalid shard {shard_idx}/{num_shards}")
    ordered = sorted(items, key=lambda it: it.qid)
    return [it for i, it in enumerate(ordered) if i % num_shards == shard_idx]


def _parse_benchmarks(spec: str) -> List[str]:
    if spec.strip().lower() == "all":
        return list(ALL_BENCHMARKS)
    bms = [b.strip() for b in spec.split(",") if b.strip()]
    unknown = [b for b in bms if b not in BENCHMARKS]
    if unknown:
        raise ValueError(f"Unknown benchmarks {unknown}; valid: {ALL_BENCHMARKS}")
    return bms


def collect_items(args: argparse.Namespace) -> Tuple[List[EvalItem], Dict[str, Any]]:
    bms = _parse_benchmarks(args.benchmarks)
    excl, excl_sha = load_lineage_exclusions(args.lineage_exclusions)
    all_items: List[EvalItem] = []
    counts: Dict[str, Any] = {}
    for bm in bms:
        spec = BENCHMARKS[bm]
        path = Path(args.data_root) / f"{bm}.jsonl"
        if not path.is_file():
            raise FileNotFoundError(f"Missing normalized benchmark file {path}")
        items = load_items(path, benchmark=bm)
        bad_bm = [it.qid for it in items if it.benchmark != bm]
        if bad_bm:
            raise ValueError(f"{path} contains rows from other benchmarks: {bad_bm[:3]}")
        n_raw = len(items)
        if spec["expected_count"] is not None and n_raw != spec["expected_count"] and not args.allow_count_mismatch:
            raise ValueError(f"{bm}: {n_raw} items != expected {spec['expected_count']}")
        if spec["require_lineage"] and bm not in excl and not args.allow_missing_lineage:
            raise ValueError(f"{bm} requires a lineage exclusion entry in --lineage-exclusions (fail-closed)")
        items, dropped = apply_lineage_exclusions(items, excl)
        counts[bm] = {"n_raw": n_raw, "n_lineage_excluded": dropped.get(bm, 0), "n_eval": len(items),
                      "file_sha256": sha256_file(path)}
        all_items.extend(items)
    return all_items, {"benchmarks": bms, "counts": counts, "lineage_exclusions_sha256": excl_sha}


def write_jsonl(path: Path, header: Mapping[str, Any], rows: Iterable[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        f.write(json.dumps({"_header": dict(header)}, sort_keys=True) + "\n")
        for r in rows:
            f.write(json.dumps(r, sort_keys=True) + "\n")
    os.replace(tmp, path)


def write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def read_pred_jsonl(path: Path) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    header: Dict[str, Any] = {}
    rows: List[Dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        if "_header" in r:
            header = r["_header"]
        else:
            rows.append(r)
    return header, rows


def cmd_run(args: argparse.Namespace) -> Dict[str, Any]:
    bundle = verify_sealed_bundle(args.bundle_dir, args.expected_bundle_sha256, args.expected_fp32_gdn)
    items, meta = collect_items(args)
    full_sha = item_set_sha256(items)
    shard = select_shard(items, args.shard_idx, args.num_shards)
    media_check = None
    if not args.no_media_preflight and not (getattr(args, "mock_model", None) and not args.input_builder):
        media_check = preflight_media(shard, args.media_root)
    adapter = load_adapter(args, bundle)
    eval_state = adapter.eval_state()
    t0 = time.time()
    # Scene-grouped order keeps the video anchor cache hot; merge/aggregate re-sort by qid.
    ordered = sorted(shard, key=lambda it: (it.benchmark, str(it.model_input.get("scene_id", "")), it.qid))
    rows = evaluate_items(adapter, ordered, "none", log_every=args.log_every)
    out_dir = Path(args.out_dir)
    tag = f"shard{args.shard_idx:02d}of{args.num_shards:02d}"
    header = {
        "bundle_sha256": bundle["bundle_sha256"],
        "shard_idx": args.shard_idx,
        "num_shards": args.num_shards,
        "full_item_set_sha256": full_sha,
        "n_full_items": len(items),
        "n_shard_items": len(shard),
        "benchmarks": meta["benchmarks"],
    }
    write_jsonl(out_dir / f"preds_{tag}.jsonl", header, rows)
    lats = [r["latency_ms"] for r in rows]
    receipt = {
        **header,
        "kind": "eval_7bench_qa_shard",
        "bundle": bundle,
        "eval_state": eval_state,
        "zero_tool": {"tool_calls": 0, "runtime_guard": not args.no_runtime_guard, "tool_markers_found": 0},
        "model_source": "mock" if adapter.is_mock else "bundle",
        "dataset_meta": meta,
        "media_preflight": media_check,
        "builder_kwargs": adapter.builder_kwargs,
        "preds_file": f"preds_{tag}.jsonl",
        "preds_sha256": sha256_file(out_dir / f"preds_{tag}.jsonl"),
        "elapsed_sec": round(time.time() - t0, 3),
        "latency_ms_p50": round(float(np.percentile(lats, 50)), 4) if lats else None,
        "latency_ms_p95": round(float(np.percentile(lats, 95)), 4) if lats else None,
        "tables": aggregate(rows),
    }
    write_json(out_dir / f"receipt_{tag}.json", receipt)
    print(json.dumps({"shard": tag, "n": len(rows), "bundle_sha256": bundle["bundle_sha256"]}), flush=True)
    return receipt


def cmd_merge(args: argparse.Namespace) -> Dict[str, Any]:
    out_dir = Path(args.out_dir)
    receipts = sorted(out_dir.glob("receipt_shard*of*.json"))
    if not receipts:
        raise FileNotFoundError(f"No shard receipts in {out_dir}")
    recs = [json.loads(p.read_text()) for p in receipts]
    shas = {r["bundle_sha256"] for r in recs}
    nshards = {r["num_shards"] for r in recs}
    fulls = {r["full_item_set_sha256"] for r in recs}
    if len(shas) != 1 or len(nshards) != 1 or len(fulls) != 1:
        raise ValueError(f"Inconsistent shards: bundle_sha={shas} num_shards={nshards} item_sets={fulls}")
    n = nshards.pop()
    if args.num_shards is not None and n != args.num_shards:
        raise ValueError(f"Shard receipts report num_shards={n}, expected {args.num_shards}")
    idxs = sorted(r["shard_idx"] for r in recs)
    if idxs != list(range(n)):
        raise ValueError(f"Missing/duplicate shards: have {idxs}, need 0..{n - 1}")
    bundle_sha = shas.pop()
    if args.expected_bundle_sha256 and bundle_sha != args.expected_bundle_sha256:
        raise ValueError(f"Merged bundle SHA {bundle_sha} != expected {args.expected_bundle_sha256}")
    rows: List[Dict[str, Any]] = []
    for r in recs:
        pf = out_dir / r["preds_file"]
        if sha256_file(pf) != r["preds_sha256"]:
            raise ValueError(f"Predictions file hash mismatch for {pf}")
        hdr, rs = read_pred_jsonl(pf)
        if hdr.get("bundle_sha256") != bundle_sha or hdr.get("shard_idx") != r["shard_idx"]:
            raise ValueError(f"Prediction header mismatch in {pf}")
        rows.extend(rs)
    qids = [r["qid"] for r in rows]
    if len(qids) != len(set(qids)):
        raise ValueError("Duplicate qids across shards")
    h = hashlib.sha256()
    for q in sorted(qids):
        h.update(q.encode("utf-8") + b"\n")
    full_sha = fulls.pop()
    if h.hexdigest() != full_sha:
        raise ValueError("Union of shard qids does not equal the full item set")
    if any(int(r.get("tool_calls", 0)) for r in rows) or any(TOOL_MARKER_RE.search(str(r.get("pred_text", ""))) for r in rows):
        raise ZeroToolViolation("Tool use found in merged predictions")
    lats = [float(r["latency_ms"]) for r in rows]
    tables = aggregate(rows)
    merged = {
        "kind": "eval_7bench_qa_merged",
        "bundle_sha256": bundle_sha,
        "num_shards": n,
        "full_item_set_sha256": full_sha,
        "n_items": len(rows),
        "bundle": recs[0]["bundle"],
        "dataset_meta": recs[0]["dataset_meta"],
        "model_source": recs[0].get("model_source"),
        "zero_tool": {"tool_calls": 0, "tool_markers_found": 0},
        "latency_ms_p50": round(float(np.percentile(lats, 50)), 4) if lats else None,
        "latency_ms_p95": round(float(np.percentile(lats, 95)), 4) if lats else None,
        "tables": tables,
        "shard_receipts": [p.name for p in receipts],
    }
    write_json(out_dir / "merged_receipt.json", merged)
    write_jsonl(out_dir / "merged_preds.jsonl", {"bundle_sha256": bundle_sha, "full_item_set_sha256": full_sha},
                sorted(rows, key=lambda r: r["qid"]))
    (out_dir / "merged_tables.md").write_text(render_tables_md(merged), encoding="utf-8")
    print(render_tables_md(merged), flush=True)
    return merged


def render_tables_md(merged: Mapping[str, Any]) -> str:
    lines = [f"# 7-benchmark zero-tool QA (bundle `{merged['bundle_sha256'][:16]}`)", "",
             "| Benchmark | n | Official % | Micro % | Macro % |", "|---|---:|---:|---:|---:|"]
    for bm, t in merged["tables"].items():
        lines.append(f"| {bm} | {t['n']} | {t['official_pct']:.2f} | {t['micro_pct']:.2f} | {t['macro_over_categories_pct']:.2f} |")
    for bm, t in merged["tables"].items():
        lines += ["", f"## {bm}", "", "| Category | n | Score % |", "|---|---:|---:|"]
        for c, v in t["per_category"].items():
            lines.append(f"| {c} | {v['n']} | {v['score_pct']:.2f} |")
    return "\n".join(lines) + "\n"


def cmd_prepare(args: argparse.Namespace) -> None:
    rows = _read_raw(Path(args.raw))
    if args.id_filter:
        keep = {l.strip() for l in Path(args.id_filter).read_text().splitlines() if l.strip()}
        rows = [r for r in rows if str(r.get("id", r.get("qid", r.get("question_id")))) in keep]
    norm = [normalize_row(args.benchmark, r, i) for i, r in enumerate(rows)]
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", encoding="utf-8") as f:
        for r in norm:
            f.write(json.dumps(r, sort_keys=True, default=str) + "\n")
    print(json.dumps({"benchmark": args.benchmark, "n": len(norm), "out": str(out)}))


def add_model_args(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--bundle-dir", required=True)
    ap.add_argument("--expected-bundle-sha256", default=None)
    ap.add_argument("--expected-fp32-gdn", type=int, default=72)
    ap.add_argument("--mock-model", default=None, help="module:factory returning a mock model (tests only)")
    ap.add_argument("--input-builder", default=None, help="module:fn building generate_zero_tool kwargs from a gold-free item")
    ap.add_argument("--media-root", default=None,
                    help="Media root(s), os.pathsep/comma separated (extracted vsibench_videos/, 32_frame/, frames/, "
                         "DSI-Bench/videos/, k1 manifest_train_clean.json + frames/)")
    ap.add_argument("--tokenizer-path", default=None, help="Tokenizer dir when the bundle has no tokenizer/")
    ap.add_argument("--num-views", type=int, default=None, help="Builder views per item (default: builder's 16)")
    ap.add_argument("--num-anchor-frames", type=int, default=None, help="Anchor grid size (default 32)")
    ap.add_argument("--timestamp-mode", choices=("anchor_norm", "seconds"), default=None)
    ap.add_argument("--no-media-preflight", action="store_true")
    ap.add_argument("--device", default=None)
    ap.add_argument("--dtype", choices=("bf16", "fp32", "fp16"), default="bf16")
    ap.add_argument("--max-new-tokens", type=int, default=32)
    ap.add_argument("--no-runtime-guard", action="store_true")
    ap.add_argument("--log-every", type=int, default=0)


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Spatial-V2 7-benchmark zero-tool QA evaluator")
    ap.add_argument("--merge-shards", action="store_true", help="Alias for the `merge` subcommand")
    sub = ap.add_subparsers(dest="cmd")
    pr = sub.add_parser("prepare")
    pr.add_argument("--benchmark", required=True, choices=ALL_BENCHMARKS)
    pr.add_argument("--raw", required=True)
    pr.add_argument("--id-filter", default=None)
    pr.add_argument("--out", required=True)
    ru = sub.add_parser("run")
    add_model_args(ru)
    ru.add_argument("--benchmarks", default="all")
    ru.add_argument("--data-root", required=True)
    ru.add_argument("--out-dir", required=True)
    ru.add_argument("--shard-idx", type=int, default=0)
    ru.add_argument("--num-shards", type=int, default=1)
    ru.add_argument("--lineage-exclusions", default=None)
    ru.add_argument("--allow-missing-lineage", action="store_true")
    ru.add_argument("--allow-count-mismatch", action="store_true")
    me = sub.add_parser("merge")
    me.add_argument("--out-dir", required=True)
    me.add_argument("--num-shards", type=int, default=None)
    me.add_argument("--expected-bundle-sha256", default=None)
    return ap


def main(argv: Optional[Sequence[str]] = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if "--merge-shards" in argv:
        argv = ["merge"] + [a for a in argv if a != "--merge-shards"]
    args = build_parser().parse_args(argv)
    if args.cmd == "prepare":
        cmd_prepare(args)
    elif args.cmd == "run":
        cmd_run(args)
    elif args.cmd == "merge":
        cmd_merge(args)
    else:
        build_parser().print_help()
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
