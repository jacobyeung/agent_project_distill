#!/usr/bin/env python3
"""Fail-closed Zero-Leak Split Guard & Room-Disjoint Train/Train-Dev Splitter for Stage-1B.

Enforces ZERO overlap against ALL held-out benchmarks via belt-and-suspenders dual guards:
  1. `e05_api_factory.exclusions.RoomExclusionGuard` (SHA256-pinned):
     - BENCH_v2 (VSI-Bench, ReVSI, VSTI-450 [142 ScanNet rooms], STI-Bench/ReSTI, MindCube-Tiny, other_corpora)
     - ReSTI_ScanNet explicit scene0000..scene0149 trap (all visits/rescans _NN)
     - R0_dev (100 rooms) & R0_rl (272 rooms)
     - dev_S1 (100 rooms)
     - K1_heldout (55+ rooms, incl. pinned K1_CAPTURES_HELDOUT_57.txt & K1_EXCLUSIONS.json)
     - withheld_80 (80 rooms)
  2. `spatial_v2.data_k1_local.RoomExclusionGuard` (5 canonical lab blocklists)
  3. Explicit `DEV-MASK 117` (`PROMPTS_J1.json`: 46 captures / 35 physical rooms)

Also builds a deterministic, physical-room-disjoint `train` (~90%) vs `train_dev` (~10%)
partition strictly INSIDE clean K1 train rooms for `Astra 6.2` G2 threshold calibration
("empty-frame FPR <= 5% at a train-dev-fixed threshold").
"""
from __future__ import annotations

import hashlib
import json
import random
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

ORCH_HOME = Path("/scratch/jjyeung/orch_home_distill")
J1_KIT = Path("/scratch/jjyeung/orch_n30/lever8/j1/kit")
for _p in (ORCH_HOME, J1_KIT):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from e05_api_factory.exclusions import LeakageFatalError, RoomExclusionGuard as E05Guard
from spatial_v2.data_k1_local import (
    CaptureRecord,
    RoomExclusionGuard as K1Guard,
    build_clean_k1_splits,
    canonical_room_keys,
)

DEFAULT_PROMPTS_J1 = Path("/scratch/jjyeung/orch_n30/lever8/j1/out/PROMPTS_J1.json")


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class ZeroLeakSplitGuard:
    """Fail-closed unified split guard blocking every held-out benchmark & dev set."""

    def __init__(self, prompts_j1_path: Path = DEFAULT_PROMPTS_J1) -> None:
        self.e05_guard = E05Guard()
        self.k1_guard = K1Guard()
        self.prompts_j1_path = Path(prompts_j1_path).resolve()
        if not self.prompts_j1_path.is_file():
            raise LeakageFatalError(f"Missing DEV-MASK 117 authority file: {self.prompts_j1_path}")

        raw_j1 = self.prompts_j1_path.read_bytes()
        self.prompts_j1_sha256 = _sha256_bytes(raw_j1)
        p_j1 = json.loads(raw_j1.decode("utf-8"))

        self.dev117_captures: Set[str] = {c["capture"] for c in p_j1["captures"]}
        self.dev117_room_keys: Set[str] = set()
        self.dev117_canonical_rooms: Set[str] = set()
        for cap in sorted(self.dev117_captures):
            self.dev117_room_keys.update(canonical_room_keys(cap))
            info = self.e05_guard.resolve(cap)
            self.dev117_canonical_rooms.add(info["canonical_room"])

        # Extract VSTI-450 member rooms from BENCH v2 authority for explicit canary coverage
        self.vsti_rooms: Set[str] = set()
        lists_dir = self.e05_guard.exclusion_base / "lists"
        manifest = json.loads((lists_dir / "manifest.json").read_text())
        bench_doc = json.loads((lists_dir / manifest["lists"]["BENCH v2"]["path"]).read_text())
        for room_key, bms in bench_doc.get("members", {}).items():
            if isinstance(bms, list) and any("vsti" in str(b).lower() for b in bms):
                self.vsti_rooms.add(self.e05_guard._room_from_list_entry(room_key))
        # Fallback if members has different structure: VSTI rooms are ScanNet val rooms inside BENCH_v2
        if not self.vsti_rooms:
            self.vsti_rooms = {
                r for r in self.e05_guard.sets["BENCH_v2"]
                if r.startswith("scannet/scene") and int(r.split("scene", 1)[1]) >= 150
            }

        self.guard_sha256 = _sha256_bytes(
            json.dumps(
                {
                    "e05_manifest_sha256": self.e05_guard.manifest_sha256,
                    "prompts_j1_sha256": self.prompts_j1_sha256,
                    "dev117_captures": len(self.dev117_captures),
                    "dev117_rooms": len(self.dev117_canonical_rooms),
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        )

    def resolve_physical_room(self, capture_id: str) -> str:
        """Return canonical physical room string (e.g. scannet/scene0540, arkitscenes/venue12345)."""
        return self.e05_guard.resolve(capture_id)["canonical_room"]

    def check(
        self,
        capture_id: str,
        room_id: Optional[str] = None,
        k1_split: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Return detailed check verdict (raises LeakageFatalError on malformed/unknown IDs)."""
        e05_verdict = self.e05_guard.check(capture_id)
        hits: Set[str] = set(e05_verdict["hits"])

        k1_hits = self.k1_guard.hits_for_capture(capture_id, room_id, k1_split=k1_split)
        hits.update(k1_hits)

        phys_room = e05_verdict["canonical_room"]
        if capture_id in self.dev117_captures or phys_room in self.dev117_canonical_rooms:
            hits.add("DEV_MASK_117")
        rkeys = canonical_room_keys(capture_id, room_id)
        if rkeys & self.dev117_room_keys:
            hits.add("DEV_MASK_117")

        return {
            "allowed": len(hits) == 0,
            "capture_id": e05_verdict["canonical_scene"],
            "room_id": phys_room,
            "dataset": e05_verdict["dataset"],
            "hits": sorted(hits),
            "guard_sha256": self.guard_sha256,
        }

    def assert_clean(
        self,
        capture_id: str,
        room_id: Optional[str] = None,
        k1_split: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Fail-closed admission check: raises LeakageFatalError on ANY overlap or invalid ID."""
        verdict = self.check(capture_id, room_id=room_id, k1_split=k1_split)
        if not verdict["allowed"]:
            raise LeakageFatalError(
                f"REFUSED excluded capture {verdict['capture_id']} (room={verdict['room_id']}) "
                f"hitting {verdict['hits']}"
            )
        return verdict

    def verify_all_canaries(self) -> Dict[str, Any]:
        """Run all E05 (11), K1 (5), DEV-MASK 117, and VSTI-450 canaries; raise on any miss."""
        e05_res = self.e05_guard.assert_canaries()
        k1_res = self.k1_guard.verify_canaries()

        extra_canaries: List[Tuple[str, str, str]] = [
            ("DEV_MASK_117_exact_capture", sorted(self.dev117_captures)[0], "DEV_MASK_117"),
            (
                "DEV_MASK_117_scannet_rescan",
                next(
                    (f"{r}_99" for r in sorted(self.dev117_canonical_rooms) if r.startswith("scannet/")),
                    sorted(self.dev117_captures)[-1],
                ),
                "DEV_MASK_117",
            ),
            ("VSTI_450_scannet_room", f"{sorted(self.vsti_rooms)[0]}_00", "BENCH_v2"),
            ("ReSTI_ScanNet_scene0000_rescan", "scannet/scene0000_99", "ReSTI_ScanNet"),
            ("ReSTI_ScanNet_scene0149_rescan", "scannet/scene0149_99", "ReSTI_ScanNet"),
        ]

        extra_results = {}
        for label, probe, expected_tag in extra_canaries:
            caught = False
            msg = ""
            try:
                self.assert_clean(probe)
            except LeakageFatalError as exc:
                caught = True
                msg = str(exc)
            if not caught or expected_tag not in msg:
                raise RuntimeError(
                    f"FATAL CANARY FAILURE on {label} ({probe!r}): caught={caught}, msg={msg!r}"
                )
            extra_results[label] = {"probe": probe, "blocked": True, "expected_tag": expected_tag}

        return {
            "e05_canaries_passed": e05_res["passed"],
            "e05_canaries_total": e05_res["total"],
            "k1_canaries_passed": len(k1_res),
            "extra_canaries_passed": len(extra_results),
            "extra_canaries": extra_results,
            "guard_sha256": self.guard_sha256,
            "e05_manifest_sha256": self.e05_guard.manifest_sha256,
            "prompts_j1_sha256": self.prompts_j1_sha256,
        }


def load_verified_k1_train_and_dev_split(
    dev_room_frac: float = 0.10,
    seed: int = 20261128,
) -> Dict[str, Any]:
    """Load clean K1 train captures (n=233 / 214 rooms), verify 0 leaks against ALL benchmarks,
    and build a deterministic physical-room-disjoint `train` (~90%) vs `train_dev` (~10%) split.
    """
    guard = ZeroLeakSplitGuard()
    canary_report = guard.verify_all_canaries()

    train_recs, val_recs, _, k1_audit = build_clean_k1_splits()

    # Fail-closed check on EVERY K1 train capture
    cap_to_rec: Dict[str, CaptureRecord] = {}
    cap_to_phys_room: Dict[str, str] = {}
    room_to_caps: Dict[str, List[str]] = defaultdict(list)
    room_to_dataset: Dict[str, str] = {}

    for rec in train_recs:
        verdict = guard.assert_clean(rec.canonical, room_id=rec.room, k1_split=rec.k1_split)
        phys_room = verdict["room_id"]
        cap_to_rec[rec.canonical] = rec
        cap_to_phys_room[rec.canonical] = phys_room
        room_to_caps[phys_room].append(rec.canonical)
        room_to_dataset[phys_room] = verdict["dataset"]

    # Also assert zero physical room overlap against K1-heldout val_recs
    val_phys_rooms = {guard.resolve_physical_room(r.canonical) for r in val_recs}
    train_all_phys_rooms = set(room_to_caps.keys())
    if train_all_phys_rooms & val_phys_rooms:
        raise LeakageFatalError(
            f"Physical room overlap between K1 train and K1-heldout: "
            f"{sorted(train_all_phys_rooms & val_phys_rooms)[:5]}"
        )
    if train_all_phys_rooms & guard.dev117_canonical_rooms:
        raise LeakageFatalError(
            f"Physical room overlap between K1 train and DEV-MASK 117: "
            f"{sorted(train_all_phys_rooms & guard.dev117_canonical_rooms)[:5]}"
        )

    # Stratified physical-room-disjoint split into `train` (~90%) and `train_dev` (~10%)
    rng = random.Random(seed)
    by_ds: Dict[str, List[str]] = defaultdict(list)
    for r, ds in room_to_dataset.items():
        by_ds[ds].append(r)

    train_dev_rooms: Set[str] = set()
    train_rooms: Set[str] = set()
    for ds in sorted(by_ds.keys()):
        rooms_ds = sorted(by_ds[ds])
        rng.shuffle(rooms_ds)
        n_dev = max(2, int(round(len(rooms_ds) * dev_room_frac)))
        train_dev_rooms.update(rooms_ds[:n_dev])
        train_rooms.update(rooms_ds[n_dev:])

    assert len(train_rooms & train_dev_rooms) == 0, "FATAL: train and train_dev rooms overlap!"
    assert (train_rooms | train_dev_rooms) == train_all_phys_rooms

    cap_to_split: Dict[str, str] = {}
    for phys_room, caps in room_to_caps.items():
        sp = "train_dev" if phys_room in train_dev_rooms else "train"
        for c in caps:
            cap_to_split[c] = sp

    split_payload = {
        "guard_sha256": guard.guard_sha256,
        "k1_split_sha256": k1_audit["split_sha256"],
        "dev_room_frac": dev_room_frac,
        "seed": seed,
        "train_rooms": sorted(train_rooms),
        "train_dev_rooms": sorted(train_dev_rooms),
    }
    split_guard_sha256 = _sha256_bytes(
        json.dumps(split_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    )

    train_caps = sorted(c for c, s in cap_to_split.items() if s == "train")
    train_dev_caps = sorted(c for c, s in cap_to_split.items() if s == "train_dev")

    return {
        "guard": guard,
        "canary_report": canary_report,
        "k1_audit": k1_audit,
        "cap_to_rec": cap_to_rec,
        "cap_to_phys_room": cap_to_phys_room,
        "cap_to_split": cap_to_split,
        "train_rooms": sorted(train_rooms),
        "train_dev_rooms": sorted(train_dev_rooms),
        "train_captures": train_caps,
        "train_dev_captures": train_dev_caps,
        "val_heldout_rooms": sorted(val_phys_rooms),
        "split_guard_sha256": split_guard_sha256,
        "by_dataset_rooms": {
            ds: {
                "train_rooms": sum(1 for r in by_ds[ds] if r in train_rooms),
                "train_dev_rooms": sum(1 for r in by_ds[ds] if r in train_dev_rooms),
            }
            for ds in sorted(by_ds.keys())
        },
    }
