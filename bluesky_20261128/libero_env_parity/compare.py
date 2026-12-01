#!/usr/bin/env python3
"""Pair two LIBERO evaluation runs episode by episode and report per-cell agreement.

Each run root holds the kit layout written by kit/eval_ckpt.sh:
  <root>/step_10000/libero_spatial/w*.jsonl                       (LIBERO-Spatial, 500 episodes)
  <root>/step_10000_plus/plus_camera_libero_spatial/w*.jsonl      (LIBERO-Plus camera shift, 376 episodes)
A root may also point directly at a directory that contains those two cell directories at any depth <= 3.

Episode key: (cell, task_id, trial). task_id is the suite task index (0-9 for LIBERO-Spatial, the LIBERO-Plus task index
for +Cam, which fixes the camera variant); trial is the init-state index. The task name must agree between runs.

Per cell it prints both success rates, flips in each direction, the exact two-sided McNemar p-value (binomial test on
the discordant pairs) and, for +Cam, a table per base instruction and per difficulty level. Always fails closed (exit 2)
when a key repeats or a task name disagrees. Also fails closed when key sets differ, unless --allow-partial is given
(then only shared keys are compared and the missing keys are counted).

usage: compare.py A_ROOT B_ROOT [--a-label banked] [--b-label rerun] [--json out.json] [--allow-partial] [--list-flips]
"""
from __future__ import annotations

import argparse
import collections
import glob
import json
import math
import os
import sys

CELLS = {
    "libero_spatial": ("step_10000/libero_spatial", 500),
    "plus_camera": ("step_10000_plus/plus_camera_libero_spatial", 376),
}


def find_cell_dir(root: str, rel: str) -> str | None:
    for depth in range(0, 4):
        pat = os.path.join(root, *(["*"] * depth), rel)
        hits = sorted(d for d in glob.glob(pat) if os.path.isdir(d))
        if hits:
            if len(hits) > 1:
                raise SystemExit(f"ambiguous: {len(hits)} matches for {rel} under {root}: {hits}")
            return hits[0]
    return None


def load_cell(d: str):
    rows, dups = {}, []
    for f in sorted(glob.glob(os.path.join(d, "w*.jsonl"))):
        with open(f) as fh:
            for ln, line in enumerate(fh, 1):
                line = line.strip()
                if not line:
                    continue
                try:
                    r = json.loads(line)
                except ValueError:
                    raise SystemExit(f"{f}:{ln}: malformed JSON line")
                k = (int(r["task_id"]), int(r["trial"]))
                if k in rows:
                    dups.append(k)
                rows[k] = r
    return rows, dups


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar p-value: binomial(n=b+c, p=0.5), doubled smaller tail, capped at 1."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    tail = sum(math.comb(n, i) for i in range(0, k + 1)) / (2 ** n)
    return min(1.0, 2.0 * tail)


def pct(s: int, n: int) -> str:
    return f"{100.0 * s / n:.2f}%" if n else "n/a"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("a_root")
    ap.add_argument("b_root")
    ap.add_argument("--a-label", default="A")
    ap.add_argument("--b-label", default="B")
    ap.add_argument("--json", default="")
    ap.add_argument("--allow-partial", action="store_true")
    ap.add_argument("--list-flips", action="store_true")
    ap.add_argument("--cells", default="libero_spatial,plus_camera")
    a = ap.parse_args()

    out, bad = {"a": a.a_root, "b": a.b_root, "a_label": a.a_label, "b_label": a.b_label, "cells": {}}, False
    for cell in [c for c in a.cells.split(",") if c]:
        rel, expect = CELLS[cell]
        da, db = find_cell_dir(a.a_root, rel), find_cell_dir(a.b_root, rel)
        print(f"\n=== {cell} (expected {expect} episodes)")
        if da is None or db is None:
            print(f"  MISSING cell dir: {a.a_label}={da} {a.b_label}={db}")
            bad = True
            continue
        ra, dupa = load_cell(da)
        rb, dupb = load_cell(db)
        ka, kb = set(ra), set(rb)
        shared = sorted(ka & kb)
        only_a, only_b = sorted(ka - kb), sorted(kb - ka)
        name_mismatch = [k for k in shared if ra[k].get("task") != rb[k].get("task")]
        print(f"  {a.a_label}: {da}  rows={len(ra)} dup_keys={len(dupa)}")
        print(f"  {a.b_label}: {db}  rows={len(rb)} dup_keys={len(dupb)}")
        print(f"  shared keys={len(shared)} only_{a.a_label}={len(only_a)} only_{a.b_label}={len(only_b)} task_name_mismatch={len(name_mismatch)}")
        fatal = []  # never compared, with or without --allow-partial
        if dupa or dupb:
            fatal.append(f"duplicate keys ({a.a_label} {len(dupa)}, {a.b_label} {len(dupb)}; first {(dupa or dupb)[:3]})")
        if name_mismatch:
            fatal.append(f"task name mismatch on {len(name_mismatch)} keys (first {name_mismatch[:3]})")
        if fatal:
            print(f"  FAIL-CLOSED: {', '.join(fatal)} (--allow-partial does not apply)")
            bad = True
            continue
        problems = []
        if only_a or only_b:
            problems.append("key sets differ")
        if len(shared) != expect:
            problems.append(f"shared {len(shared)} != expected {expect}")
        if problems and not a.allow_partial:
            print(f"  FAIL-CLOSED: {', '.join(problems)} (use --allow-partial to compare shared keys)")
            bad = True
            continue
        if problems:
            print(f"  PARTIAL: {', '.join(problems)}")
        sa = sum(bool(ra[k]["success"]) for k in shared)
        sb = sum(bool(rb[k]["success"]) for k in shared)
        a_only = [k for k in shared if ra[k]["success"] and not rb[k]["success"]]
        b_only = [k for k in shared if rb[k]["success"] and not ra[k]["success"]]
        both = sum(1 for k in shared if ra[k]["success"] and rb[k]["success"])
        neither = len(shared) - both - len(a_only) - len(b_only)
        p = mcnemar_exact(len(a_only), len(b_only))
        n = len(shared)
        print(f"  success {a.a_label} {sa}/{n} = {pct(sa, n)}   {a.b_label} {sb}/{n} = {pct(sb, n)}   delta {100.0 * (sb - sa) / max(n, 1):+.2f} pp")
        print(f"  flips: {a.a_label}-ok->{a.b_label}-fail {len(a_only)}   {a.a_label}-fail->{a.b_label}-ok {len(b_only)}   "
              f"both-ok {both}   both-fail {neither}   changed {len(a_only) + len(b_only)}/{n} = {pct(len(a_only) + len(b_only), n)}")
        print(f"  exact McNemar p (two-sided) = {p:.4g}")
        # also report against the full-run denominators when partial
        if problems:
            print(f"  full-run rates: {a.a_label} {sum(bool(r['success']) for r in ra.values())}/{len(ra)}  "
                  f"{a.b_label} {sum(bool(r['success']) for r in rb.values())}/{len(rb)}")
        cell_out = {"n": n, "a_success": sa, "b_success": sb, "a_rate": sa / max(n, 1), "b_rate": sb / max(n, 1),
                    "a_ok_b_fail": len(a_only), "a_fail_b_ok": len(b_only), "both_ok": both, "both_fail": neither,
                    "mcnemar_exact_p": p, "problems": problems, "only_a": len(only_a), "only_b": len(only_b),
                    "flips_a_ok_b_fail": [list(k) for k in a_only], "flips_a_fail_b_ok": [list(k) for k in b_only]}
        if a.list_flips:
            for tag, ks in ((f"{a.a_label}-ok->{a.b_label}-fail", a_only), (f"{a.a_label}-fail->{a.b_label}-ok", b_only)):
                for k in ks:
                    print(f"    {tag} task_id={k[0]} trial={k[1]} {ra[k].get('task')}")
        if cell == "plus_camera":
            for group, keyf in (("instruction", lambda r: r.get("lang", "?")), ("difficulty", lambda r: str(r.get("difficulty")))):
                tab = collections.OrderedDict()
                for k in sorted(shared, key=lambda k: (str(keyf(ra[k])), k)):
                    g = keyf(ra[k])
                    t = tab.setdefault(g, [0, 0, 0, 0, 0])
                    t[0] += 1
                    t[1] += bool(ra[k]["success"])
                    t[2] += bool(rb[k]["success"])
                    t[3] += bool(ra[k]["success"] and not rb[k]["success"])
                    t[4] += bool(rb[k]["success"] and not ra[k]["success"])
                print(f"  per {group} (+Cam):")
                print(f"    {'n':>4} {a.a_label[:10]:>10} {a.b_label[:10]:>10} {'A>B':>4} {'B>A':>4}  {group}")
                for g, t in tab.items():
                    print(f"    {t[0]:>4} {pct(t[1], t[0]):>10} {pct(t[2], t[0]):>10} {t[3]:>4} {t[4]:>4}  {g}")
                cell_out[f"per_{group}"] = {g: dict(zip(["n", "a_success", "b_success", "a_ok_b_fail", "a_fail_b_ok"], t)) for g, t in tab.items()}
        out["cells"][cell] = cell_out
    if a.json:
        with open(a.json, "w") as fh:
            json.dump(out, fh, indent=1)
    print("\nRESULT", "FAIL" if bad else "OK")
    return 2 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
