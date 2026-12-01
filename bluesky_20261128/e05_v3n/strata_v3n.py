#!/usr/bin/env python3
"""Strata and the water-filling draw of the L1 sampling notice (design_s3_redo/l1_sampling_notice.md)."""
from __future__ import annotations

from typing import Any, Dict, List, Sequence, Tuple

from v3n_common import DIRECTION_FRAMES, TRANSLATION_OPTIONS, TURN_OPTIONS, TARGET_PER_FAMILY

COUNT_STRATA = ("1", "2", "3-4", "5-8", "9-16", "17+")
SIZE_STRATA = ("[0,0.25)", "[0.25,0.5)", "[0.5,1)", "[1,2)", "[2,inf)")
DIR_STRATA = tuple(f"{fr}|{lab}" for fr in ("quadrant", "diagonal") for lab in DIRECTION_FRAMES[fr][0])
CAM_STRATA = tuple(f"translation|{l}" for l in TRANSLATION_OPTIONS) + tuple(f"turn|{l}" for l in TURN_OPTIONS)
CHIRAL_STRATA = ("front", "right", "back", "left")
CHIRAL_FAMILIES = ("chiral_direction_toward", "chiral_direction_away")
CHIRAL_TARGETS = {"chiral_direction_toward": 460, "chiral_direction_away": 447}

STRATA: Dict[str, Tuple[str, ...]] = {
    "count_natural": COUNT_STRATA,
    "object_size_natural": SIZE_STRATA,
    "mc_rel_direction": DIR_STRATA,
    "mc_camera_motion": CAM_STRATA,
    "chiral_direction_toward": CHIRAL_STRATA,
    "chiral_direction_away": CHIRAL_STRATA,
}


def target_of(fam: str) -> int:
    return CHIRAL_TARGETS.get(fam, TARGET_PER_FAMILY)


def strata_of(fam: str) -> Tuple[str, ...]:
    return STRATA.get(fam, ("all",))


def stratum(fam: str, row: Dict[str, Any]) -> str:
    g = row["gt_solver"]
    if fam == "count_natural":
        n = int(g["exact_val"])
        return "1" if n == 1 else "2" if n == 2 else "3-4" if n <= 4 else "5-8" if n <= 8 else "9-16" if n <= 16 else "17+"
    if fam == "object_size_natural":
        m = float(g["raw_m"])
        return SIZE_STRATA[0] if m < 0.25 else SIZE_STRATA[1] if m < 0.5 else SIZE_STRATA[2] if m < 1 else SIZE_STRATA[3] if m < 2 else SIZE_STRATA[4]
    if fam == "mc_rel_direction":
        return f"{row['gt_detail']['frame']}|{row['correct_option'] if 'correct_option' in row else g['correct_option']}"
    if fam == "mc_camera_motion":
        return f"{row['gt_detail']['kind']}|{row['correct_option'] if 'correct_option' in row else g['correct_option']}"
    if fam in CHIRAL_FAMILIES:
        return str(g["canonical_answer"])
    return "all"


def water_level(n: Sequence[int], T: int) -> int:
    """Largest q with sum min(n_s, q) <= T (only meaningful when sum(n) > T)."""
    lo, hi = 0, max(n)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if sum(min(x, mid) for x in n) <= T:
            lo = mid
        else:
            hi = mid - 1
    return lo


def water_fill(n: Sequence[int], T: int) -> List[int]:
    """Notice steps 1-2: largest q with sum min(n_s, q) <= T; quota = min(n_s, q); leftover R one each
    to strata with n_s > q in listed order."""
    if sum(n) <= T:
        return list(n)
    lo, hi = 0, max(n)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if sum(min(x, mid) for x in n) <= T:
            lo = mid
        else:
            hi = mid - 1
    q = lo
    quota = [min(x, q) for x in n]
    R = T - sum(quota)
    for i, x in enumerate(n):
        if R <= 0:
            break
        if x > q:
            quota[i] += 1
            R -= 1
    return quota
