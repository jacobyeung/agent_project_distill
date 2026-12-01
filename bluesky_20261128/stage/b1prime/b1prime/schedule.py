"""Exact replay of the QA samples the Spatial-V2 language model sees in Stage-2 and Stage-3.

B1' trains the plain backbone on the same QA samples, in the same steps, with the same frames, prompt text and
answer text as the Spatial-V2 LM stream. This module rebuilds that sample list on CPU from the Spatial-V2 classes
themselves (imported from the sha256-verified code tar `spatial_v2_code_s3_v11.tar.zst`, 159e269e...):

* Stage-2 (phase 1, settings of `s2_v12_lm` = `s2_v11_full1000` with the new rows file):
  `Stage2SpatialDataset` (16 views, 20x20, SEQ_LEN 512, seed 17, random subsample, no gauge twins) inside
  `MultiStreamStage2Dataset` (Hab-MultiFOV 120 clips at p=0.20, Dyn4D 400 clips at p=0.15, seed 17), a
  `DistributedSampler` per rank (4 ranks, shuffle, seed 17), batch 1 x grad_accum 4, 1,000 steps, epoch rollover
  as `EpochRolloverIterator` does it. A K1 item whose capture has QA rows carries the row the dataset's own
  rotation picks (`(idx + epoch + offset) % n`); Hab, Dyn4D and geometry-only K1 items carry no LM loss.
* Stage-3 (phase 2, settings of `s3_v12b_cov`): `Stage3ZeroToolQADataset` (SEQ_LEN 192, dev_twins scenes and
  same-room siblings excluded, 7,289 rows expected) inside `Stage3MixedDataset` (replay_frac 0.25, seed 17), same
  sampler and accumulation, 1,000 steps. Replay items carry no LM loss.

Only the replay streams' lengths enter the schedule (they seed the permutations); their content never does, so
small length-only stubs stand in for them. Images are never loaded, except in `spot_check_real_getitem`, which
rebuilds a sample of entries through the real `__getitem__` and requires identical frames and token ids.

No evaluation file, R0-dev file or benchmark statistic is read: the inputs are the rows file, the K1 training
bundle, the B0 tokenizer and the code tar.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch
from torch.utils.data import Dataset
from torch.utils.data.distributed import DistributedSampler

from spatial_v2.stage2_data import (
    MultiStreamStage2Dataset,
    Stage2SpatialDataset,
    encode_e05_student_qa,
    format_frame_index_prompt,
)
from spatial_v2.stage3_data import Stage3MixedDataset, Stage3ZeroToolQADataset, load_scene_exclusions

ROWS_SHA256 = "42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792"
ROWS_EXPECTED = 7289

# Settings of the Spatial-V2 runs being matched (launcher defaults + submit exports; see COMPARISON/receipt).
PHASES: Dict[int, Dict[str, Any]] = {
    1: dict(name="stage2_lm", steps=1000, warmup=50, lm_lr=2e-6, seq_len=512, num_views=16, grid=20, seed=17,
            world=4, grad_accum=4, batch=1, hab_len=120, dyn_len=400, hab_p=0.20, dyn_p=0.15),
    2: dict(name="stage3_qa", steps=1000, warmup=30, lm_lr=2e-6, seq_len=192, num_views=16, grid=20, seed=17,
            world=4, grad_accum=4, batch=1, replay_frac=0.25),
}
SLOTS_PER_STEP = 16  # batch 1 x grad_accum 4 x 4 ranks in both stages


def say(msg: str) -> None:
    print(msg, flush=True)


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class _LenStub(Dataset):
    """Length-only stand-in for a replay stream: only `len()` enters the schedule's permutations."""

    def __init__(self, n: int) -> None:
        self.n = int(n)
        self.epoch = 0
        self.emit_qmg_schema = False
        self.qmg_query_len = 16

    def __len__(self) -> int:
        return self.n

    def set_epoch(self, epoch: int) -> None:
        self.epoch = int(epoch)

    def __getitem__(self, idx: int) -> Any:  # pragma: no cover - never called
        raise RuntimeError("length-only replay stub was indexed")


def valid_joint_flags(rec: Any) -> np.ndarray:
    """`Stage2SpatialDataset.__getitem__`'s `valid_joint` (valid & finite pose & finite K)."""
    with np.load(rec.gt_path, allow_pickle=False) as z:
        K_all = z["K_frames"] if "K_frames" in z.files else np.broadcast_to(z["K"], (32, 3, 3)).copy()
        c2w_all = z["c2w"]
        valid_all = z["valid"].astype(bool)
    finite_pose = np.isfinite(c2w_all).all(axis=(1, 2)) & np.isfinite(K_all).all(axis=(1, 2))
    return valid_all & finite_pose


def dev_twins_captures(code_root: Path, records: Sequence[Any]) -> Tuple[List[str], List[str]]:
    dt_file = code_root / "spatial_v2" / "manifests" / "dev_twins_30_scenes.txt"
    dt = load_scene_exclusions(str(dt_file))
    rec_by = {r.canonical: r for r in records}
    rooms = {rec_by[s].room for s in dt if s in rec_by}
    caps = sorted(r.canonical for r in records if r.canonical in set(dt) or r.room in rooms)
    return dt, caps


def _vocab(tok_dir: Path) -> int:
    cfg = json.loads((tok_dir / "config.json").read_text())
    return int(cfg.get("text_config", cfg)["vocab_size"])


def build_stage2_k1(data: Path, e05: Path, tok_dir: Path) -> Stage2SpatialDataset:
    p = PHASES[1]
    return Stage2SpatialDataset(
        split="train", num_views=p["num_views"], grid_h=p["grid"], grid_w=p["grid"], max_seq_len=p["seq_len"],
        vocab_size=_vocab(tok_dir), manifest_path=data / "manifest_train_clean.json", frames_root=data / "frames",
        excl_dir=data / "exclusions", gt_root=data / "gt", e05_jsonl=str(e05), random_subsample=True, seed=p["seed"],
        tokenizer_path=str(tok_dir), allow_surrogate_tokenizer=False, use_gauge_twins=False,
    )


def build_stage3_qa(data: Path, e05: Path, tok_dir: Path, code_root: Path, expect_rows: Optional[int]) -> Stage3ZeroToolQADataset:
    p = PHASES[2]
    excl = load_scene_exclusions(str(code_root / "spatial_v2" / "manifests" / "dev_twins_30_scenes.txt"))
    if len(excl) != 30:
        raise RuntimeError(f"dev_twins list has {len(excl)} scenes, expected 30")
    return Stage3ZeroToolQADataset(
        split="train", num_views=p["num_views"], grid_h=p["grid"], grid_w=p["grid"], max_seq_len=p["seq_len"],
        vocab_size=_vocab(tok_dir), manifest_path=data / "manifest_train_clean.json", frames_root=data / "frames",
        excl_dir=data / "exclusions", gt_root=data / "gt", e05_jsonl=str(e05), random_subsample=True, seed=p["seed"],
        tokenizer_path=str(tok_dir), allow_surrogate_tokenizer=False, use_gauge_twins=False,
        return_gauge_twin_pair=False, expected_matched_rows=expect_rows, exclude_scenes=excl, exclude_row_ids=[],
        exclude_same_room=True,
    )


def _rank_streams(ds: Dataset, world: int, seed: int, n_micro: int) -> Tuple[Dict[int, List[Tuple[int, int]]], int]:
    """Per rank, the (epoch, dataset index) of micro-batches 0..n_micro-1 (batch 1, epoch rollover)."""
    samplers = [DistributedSampler(ds, num_replicas=world, rank=r, shuffle=True, seed=seed) for r in range(world)]
    per_epoch = len(samplers[0])
    n_epochs = int(math.ceil(n_micro / per_epoch))
    out: Dict[int, List[Tuple[int, int]]] = {r: [] for r in range(world)}
    for e in range(n_epochs):
        for r, s in enumerate(samplers):
            s.set_epoch(e)
            out[r].extend((e, int(i)) for i in iter(s))
    return out, per_epoch


def _entry(phase: int, step: int, rank: int, micro: int, epoch: int, row: Dict[str, Any], rec: Any, sel: np.ndarray,
           data: Path, cf0: Sequence[int]) -> Dict[str, Any]:
    sel_l = [int(i) for i in sel.tolist()]
    return {
        "phase": phase, "step": step, "rank": rank, "micro": micro, "epoch": epoch,
        "row_id": str(row["row_id"]), "canonical": rec.canonical, "family": str(row.get("task_family")),
        "frame_ids": sel_l,
        "frame_paths": [os.path.relpath(rec.anchor_frame_paths[i], str(data)) for i in sel_l],
        "prompt": format_frame_index_prompt(str(row["prompt"]), sel_l),
        "answer": str(row["gt_solver"]["canonical_answer"]).strip(),
        "raw_prompt": str(row["prompt"]).strip(),
        "contact_frames_0idx": [int(c) for c in cf0],
    }


def stage2_schedule(k1: Stage2SpatialDataset, data: Path, steps: Optional[int] = None) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    p = PHASES[1]
    steps = int(steps or p["steps"])
    ms = MultiStreamStage2Dataset(k1_ds=k1, hab_ds=_LenStub(p["hab_len"]), dyn4d_ds=_LenStub(p["dyn_len"]),
                                  hab_mix_prob=p["hab_p"], dyn4d_mix_prob=p["dyn_p"], seed=p["seed"])
    n_micro = steps * p["grad_accum"] * p["batch"]
    streams, per_epoch = _rank_streams(ms, p["world"], p["seed"], n_micro)
    n_epochs = max(e for r in streams for e, _ in streams[r]) + 1
    scheds: List[List[Tuple[str, int]]] = []
    for e in range(n_epochs):
        ms.set_epoch(e)
        scheds.append(list(ms.schedule))
    vj_cache: Dict[str, np.ndarray] = {}
    entries: List[Dict[str, Any]] = []
    counts = {"k1": 0, "hab": 0, "dyn4d": 0, "k1_geometry_only": 0, "qa": 0}
    for step in range(1, steps + 1):
        for r in range(p["world"]):
            for m in range(p["grad_accum"]):
                e, i = streams[r][(step - 1) * p["grad_accum"] + m]
                stream, sub = scheds[e][i]
                counts[stream] += 1
                if stream != "k1":
                    continue
                rec = k1.records[sub]
                cands = k1.verified_e05_v2_by_scene.get(rec.canonical)
                if not cands:
                    counts["k1_geometry_only"] += 1
                    continue
                if rec.canonical not in vj_cache:
                    vj_cache[rec.canonical] = valid_joint_flags(rec)
                k1.set_epoch(e)
                picked = None
                n = len(cands)
                for off in range(n):  # Stage2SpatialDataset.__getitem__ candidate rotation
                    row, cf0 = cands[(sub + e + off) % n]
                    try:
                        sel = k1._select_indices_with_contact_frames(rec.canonical, vj_cache[rec.canonical], cf0)
                    except ValueError:
                        continue
                    picked = (row, sel, cf0)
                    break
                if picked is None:
                    counts["k1_geometry_only"] += 1
                    continue
                counts["qa"] += 1
                entries.append(_entry(1, step, r, m, e, picked[0], rec, picked[1], data, picked[2]))
    k1.set_epoch(0)
    info = {"steps": steps, "slots": steps * SLOTS_PER_STEP, "per_rank_epoch_len": per_epoch, "epochs_touched": n_epochs,
            "stream_slot_counts": counts, "last_epoch_stream_counts": ms.stream_summary()["epoch_stream_counts"]}
    return entries, info


def stage3_schedule(qa: Stage3ZeroToolQADataset, data: Path, steps: Optional[int] = None) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
    p = PHASES[2]
    steps = int(steps or p["steps"])
    n_replay_src = len(qa.records)  # train_stage3: replay = MultiStream(k1_geo on qa_ds.records); len == n_k1
    mixed = Stage3MixedDataset(qa, replay_ds=_LenStub(n_replay_src), replay_frac=p["replay_frac"], seed=p["seed"])
    n_micro = steps * p["grad_accum"] * p["batch"]
    streams, per_epoch = _rank_streams(mixed, p["world"], p["seed"], n_micro)
    n_epochs = max(e for r in streams for e, _ in streams[r]) + 1
    scheds: List[List[Tuple[str, int]]] = []
    for e in range(n_epochs):
        mixed.set_epoch(e)
        scheds.append(list(mixed.schedule))
    vj_cache: Dict[str, np.ndarray] = {}
    entries: List[Dict[str, Any]] = []
    counts = {"qa": 0, "replay": 0}
    for step in range(1, steps + 1):
        for r in range(p["world"]):
            for m in range(p["grad_accum"]):
                e, i = streams[r][(step - 1) * p["grad_accum"] + m]
                stream, j = scheds[e][i]
                counts[stream] += 1
                if stream != "qa":
                    continue
                cap_idx, jj = qa.qa_index[j]
                rec = qa.records[cap_idx]
                row, cf0 = qa.verified_e05_v2_by_scene[rec.canonical][jj]
                if rec.canonical not in vj_cache:
                    vj_cache[rec.canonical] = valid_joint_flags(rec)
                qa.set_epoch(e)
                # Stage-3 pins the capture's candidate list to this one row; a selection failure would fall back to
                # geometry-only and Stage3ZeroToolQADataset raises, so it cannot occur in the run being matched.
                sel = qa._select_indices_with_contact_frames(rec.canonical, vj_cache[rec.canonical], cf0)
                entries.append(_entry(2, step, r, m, e, row, rec, sel, data, cf0))
    qa.set_epoch(0)
    info = {"steps": steps, "slots": steps * SLOTS_PER_STEP, "per_rank_epoch_len": per_epoch, "epochs_touched": n_epochs,
            "stream_slot_counts": counts, "n_qa": mixed.n_qa, "n_total": mixed.n_total, "n_replay_src": n_replay_src}
    return entries, info


def verify_all_rows(k1: Stage2SpatialDataset, qa: Stage3ZeroToolQADataset, e05: Path, code_root: Path) -> Dict[str, Any]:
    """Every row: guard-clean join, contact frames selectable, student QA encodes at both SEQ_LENs, no dev_twins row."""
    js = dict(k1.join_stats)
    dt, dt_caps = dev_twins_captures(code_root, k1.records)
    rec_by = {r.canonical: r for r in k1.records}
    n_dt_rows = 0
    rows_by_id: Dict[str, int] = {}
    for row in k1.e05_rows:
        s = str(row.get("canonical_capture", row.get("canonical_scene", row.get("canonical", "")))).strip()
        rid = str(row.get("row_id"))
        rows_by_id[rid] = rows_by_id.get(rid, 0) + 1
        if s in set(dt_caps):
            n_dt_rows += 1
    dup_ids = sorted(k for k, v in rows_by_id.items() if v > 1)
    n_sel_fail = n_enc_fail = 0
    max_tok = 0
    fails: List[Any] = []
    for scene, lst in k1.verified_e05_v2_by_scene.items():
        vj = valid_joint_flags(rec_by[scene])
        for row, cf0 in lst:
            try:
                sel = k1._select_indices_with_contact_frames(scene, vj, cf0)
            except ValueError as exc:
                n_sel_fail += 1
                fails.append(("select", row.get("row_id"), str(exc)[:120]))
                continue
            for L in (PHASES[1]["seq_len"], PHASES[2]["seq_len"]):
                try:
                    enc = encode_e05_student_qa(prompt=format_frame_index_prompt(str(row["prompt"]), sel.tolist()),
                                                canonical_answer=str(row["gt_solver"]["canonical_answer"]),
                                                tokenizer=k1.tokenizer, max_seq_len=L, allow_surrogate_tokenizer=False,
                                                reject_truncated_answer=True)
                    max_tok = max(max_tok, int(enc.attention_mask.sum().item()))
                except Exception as exc:  # noqa: BLE001
                    n_enc_fail += 1
                    fails.append(("encode", row.get("row_id"), L, f"{type(exc).__name__}: {str(exc)[:120]}"))
    s3 = dict(qa.exclusion_stats)
    return {
        "rows_in_file": len(k1.e05_rows), "joined": int(js.get("matched", -1)), "rejected": int(js.get("rejected", -1)),
        "rejection_reasons": js.get("rejection_reasons"), "matched_captures": int(js.get("matched_captures", -1)),
        "k1_captures": len(k1.records), "guard_rows_checked": len(k1.e05_rows), "guard_hits": 0,
        "guard_exclusion_sha256": k1.guard.expected_e05_exclusion_sha256,
        "dev_twins_scenes": len(dt), "dev_twins_captures_incl_siblings": len(dt_caps), "rows_on_dev_twins": n_dt_rows,
        "duplicate_row_ids": dup_ids[:5], "n_duplicate_row_ids": len(dup_ids),
        "contact_select_fail": n_sel_fail, "encode_fail": n_enc_fail, "max_text_tokens": max_tok, "fail_examples": fails[:5],
        "stage3_qa_rows": len(qa), "stage3_exclusion_dropped_qa_rows": int(s3.get("dropped_qa_rows", 0)),
        "stage3_captures_after_exclusion": len(qa.records),
    }


def spot_check_real_getitem(k1: Stage2SpatialDataset, qa: Stage3ZeroToolQADataset, e1: List[Dict[str, Any]],
                            e2: List[Dict[str, Any]], n_each: int = 12) -> Dict[str, Any]:
    """Rebuild sampled schedule entries through the real `__getitem__` (images loaded); frames and ids must agree."""
    p1, p2 = PHASES[1], PHASES[2]
    ms = MultiStreamStage2Dataset(k1_ds=k1, hab_ds=_LenStub(p1["hab_len"]), dyn4d_ds=_LenStub(p1["dyn_len"]),
                                  hab_mix_prob=p1["hab_p"], dyn4d_mix_prob=p1["dyn_p"], seed=p1["seed"])
    mixed = Stage3MixedDataset(qa, replay_ds=_LenStub(len(qa.records)), replay_frac=p2["replay_frac"], seed=p2["seed"])
    rng = np.random.default_rng(20261201)
    bad: List[Any] = []
    ok = 0
    for phase, ents, ds, L in ((1, e1, ms, p1["seq_len"]), (2, e2, mixed, p2["seq_len"])):
        pick = sorted(set(rng.choice(len(ents), size=min(n_each, len(ents)), replace=False).tolist()))
        # Recover each entry's dataset index from the sampler replay (independent recomputation).
        world, ga, seed = PHASES[phase]["world"], PHASES[phase]["grad_accum"], PHASES[phase]["seed"]
        need = max(ents[k]["step"] for k in pick) * ga
        streams, _ = _rank_streams(ds, world, seed, need)
        for k in pick:
            ent = ents[k]
            e, i = streams[ent["rank"]][(ent["step"] - 1) * ga + ent["micro"]]
            ds.set_epoch(e)
            item = ds[i]
            sup = [int(t) for t, l in zip(item["input_ids"].tolist(), item["labels"].tolist()) if l != -100]
            ref = encode_e05_student_qa(prompt=ent["prompt"], canonical_answer=ent["answer"], tokenizer=k1.tokenizer,
                                        max_seq_len=L, allow_surrogate_tokenizer=False, reject_truncated_answer=True)
            checks = {
                "frames": [int(x) for x in item["frame_ids"].tolist()] == ent["frame_ids"],
                "capture": str(item["capture_id"]) == ent["canonical"],
                "has_lm_target": bool(item["has_lm_target"]),
                "input_ids": bool(torch.equal(item["input_ids"], ref.input_ids)),
                "labels": bool(torch.equal(item["labels"], ref.labels)),
                "answer": k1.tokenizer.decode(sup, skip_special_tokens=False) == f"<answer>{ent['answer']}</answer><|im_end|>\n",
            }
            if phase == 2:
                checks["row_id"] = str(item.get("stage3_row_id")) == ent["row_id"]
            if all(checks.values()):
                ok += 1
            else:
                bad.append((phase, ent["step"], ent["rank"], ent["micro"], ent["row_id"], checks))
        ds.set_epoch(0)
    return {"checked": ok + len(bad), "ok": ok, "bad": bad}


def stage3_order_check(data: Path, all_rows_file: Path, tok_dir: Path, code_root: Path, qa: Stage3ZeroToolQADataset) -> Dict[str, Any]:
    """Stage-3's own loader on the full file with its dev_twins exclusion must yield the same rows in the same order."""
    full = build_stage3_qa(data, all_rows_file, tok_dir, code_root, expect_rows=ROWS_EXPECTED)

    def order(ds: Stage3ZeroToolQADataset) -> List[str]:
        out = []
        for cap_idx, j in ds.qa_index:
            rec = ds.records[cap_idx]
            out.append(str(ds.verified_e05_v2_by_scene[rec.canonical][j][0]["row_id"]))
        return out

    a, b = order(qa), order(full)
    return {"n_nodt": len(a), "n_full_after_exclusion": len(b), "same_order": a == b, "same_set": set(a) == set(b),
            "full_dropped_qa_rows": int(full.exclusion_stats.get("dropped_qa_rows", -1)),
            "records_equal": [r.canonical for r in qa.records] == [r.canonical for r in full.records]}


def write_jsonl(path: Path, rows: Sequence[Dict[str, Any]]) -> str:
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n")
    return sha256_file(path)


def main(argv: Optional[Sequence[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--data-root", required=True, help="extracted k1_stage2_bundle.tar")
    ap.add_argument("--rows", required=True, help="e05_v3n_r2_s2_nodt.jsonl")
    ap.add_argument("--tokenizer-dir", required=True, help="B0 snapshot (tokenizer + config)")
    ap.add_argument("--code-root", required=True, help="extracted spatial_v2 code tar root")
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--expect-rows-sha256", default=ROWS_SHA256)
    ap.add_argument("--expect-rows", type=int, default=ROWS_EXPECTED)
    ap.add_argument("--spot-check", type=int, default=0, help="entries per phase rebuilt through real __getitem__")
    ap.add_argument("--stage3-order-file", default="", help="optional: full rows file for the Stage-3 order check")
    ap.add_argument("--expect-schedule-sha256", default="", help="p1,p2 schedule sha256 pins (fail on mismatch)")
    args = ap.parse_args(argv)
    t0 = time.time()
    data, rows, tok, code_root, out = (Path(args.data_root), Path(args.rows), Path(args.tokenizer_dir),
                                       Path(args.code_root), Path(args.out_dir))
    out.mkdir(parents=True, exist_ok=True)
    got = sha256_file(rows)
    n_lines = sum(1 for ln in open(rows, encoding="utf-8") if ln.strip())
    say(f"B1PRIME_ROWS rows={n_lines} sha256={got} expected_sha256={args.expect_rows_sha256} file={rows}")
    if got != args.expect_rows_sha256 or n_lines != args.expect_rows:
        say("B1PRIME_DATA_FAIL stage=rows_hash")
        return 3
    k1 = build_stage2_k1(data, rows, tok)
    qa = build_stage3_qa(data, rows, tok, code_root, expect_rows=args.expect_rows)
    say(f"B1PRIME_INIT_S {time.time() - t0:.1f}")
    rep = verify_all_rows(k1, qa, rows, code_root)
    say(f"B1PRIME_ALLROWS {json.dumps(rep, default=str)}")
    e1, i1 = stage2_schedule(k1, data)
    e2, i2 = stage3_schedule(qa, data)
    h1 = write_jsonl(out / "schedule_p1.jsonl", e1)
    h2 = write_jsonl(out / "schedule_p2.jsonl", e2)
    rows_seen = {1: len({e["row_id"] for e in e1}), 2: len({e["row_id"] for e in e2})}
    say(f"B1PRIME_SCHEDULE phase=1 steps={i1['steps']} qa_samples={len(e1)} distinct_rows={rows_seen[1]} "
        f"qa_per_step={len(e1) / i1['steps']:.3f} sha256={h1} info={json.dumps(i1)}")
    say(f"B1PRIME_SCHEDULE phase=2 steps={i2['steps']} qa_samples={len(e2)} distinct_rows={rows_seen[2]} "
        f"qa_per_step={len(e2) / i2['steps']:.3f} sha256={h2} info={json.dumps(i2)}")
    fam = {}
    for ph, ents in ((1, e1), (2, e2)):
        c: Dict[str, int] = {}
        for e in ents:
            c[e["family"]] = c.get(e["family"], 0) + 1
        fam[ph] = dict(sorted(c.items()))
    say(f"B1PRIME_FAMILY_SAMPLES {json.dumps(fam)}")
    spot: Dict[str, Any] = {}
    if args.spot_check > 0:
        spot = spot_check_real_getitem(k1, qa, e1, e2, n_each=args.spot_check)
        say(f"B1PRIME_SPOTCHECK {json.dumps(spot, default=str)}")
    order: Dict[str, Any] = {}
    if args.stage3_order_file:
        order = stage3_order_check(data, Path(args.stage3_order_file), tok, code_root, qa)
        say(f"B1PRIME_S3_ORDER {json.dumps(order)}")
    pins_ok = True
    if args.expect_schedule_sha256:
        want = args.expect_schedule_sha256.split(",")
        pins_ok = (len(want) == 2 and want[0] == h1 and want[1] == h2)
        say(f"B1PRIME_SCHEDULE_PIN ok={pins_ok} want={want} got={[h1, h2]}")
    report = {"rows": rep, "phase1": {**i1, "qa_samples": len(e1), "distinct_rows": rows_seen[1], "sha256": h1},
              "phase2": {**i2, "qa_samples": len(e2), "distinct_rows": rows_seen[2], "sha256": h2},
              "family_samples": fam, "spot_check": spot, "stage3_order": order, "rows_sha256": got,
              "elapsed_s": round(time.time() - t0, 1)}
    (out / "schedule_report.json").write_text(json.dumps(report, indent=2, default=str) + "\n")
    ok = (
        rep["rows_in_file"] == args.expect_rows and rep["joined"] == args.expect_rows and rep["rejected"] == 0
        and rep["rows_on_dev_twins"] == 0 and rep["contact_select_fail"] == 0 and rep["encode_fail"] == 0
        and rep["n_duplicate_row_ids"] == 0 and rep["stage3_qa_rows"] == args.expect_rows
        and rep["stage3_exclusion_dropped_qa_rows"] == 0 and len(e1) > 0 and len(e2) > 0
        and (not spot or (spot["ok"] == spot["checked"] and not spot["bad"]))
        and (not order or (order["same_order"] and order["records_equal"]))
        and pins_ok
    )
    say(f"B1PRIME_ELAPSED_S {time.time() - t0:.1f}")
    if ok:
        say(f"B1PRIME_DATA_OK rows={rep['joined']}")
        return 0
    say(f"B1PRIME_DATA_FAIL rows={rep['joined']}")
    return 3


if __name__ == "__main__":
    sys.exit(main())
