#!/usr/bin/env python3
"""L9 scene/venue overlap check (design_s3_redo_v2.md section 7). Identifiers only.

Inputs: ids/*.tsv (written by extract_ids.py: scene ids + per-scene item counts, no question fields),
training-side id files under train/, and E05 row-id extracts. Output: hits.json + summary.json.
"""
from __future__ import annotations

import collections
import csv
import hashlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
T = HERE / "train" / "scratch" / "jjyeung"
EXCL = T / "orch_n30/nvkey1/work/excl"
OUT = HERE

DS = {"d1": "scannet", "scannet": "scannet", "scannetv2": "scannet",
      "d2": "scannetpp", "scannetpp": "scannetpp", "scannetppv2": "scannetpp",
      "d3": "arkitscenes", "arkitscenes": "arkitscenes",
      "3rscan": "3rscan", "multiscan": "multiscan", "mp3d": "mp3d",
      "dsibench": "dsi", "egoexo4d": "egoexo4d"}
RESCAN = re.compile(r"^scene(\d{4})_\d{2}$")

# ---------------- ARKit venue authority ----------------
ARK: dict[str, str] = {}
ARK_FOLD: dict[str, str] = {}
with open(EXCL / "arkit_3dod_metadata.csv") as f:
    for r in csv.DictReader(f):
        ARK[r["video_id"].strip()] = r["visit_id"].strip()
        ARK_FOLD[r["video_id"].strip()] = r.get("fold", "").strip()
VENUE_VIDEOS: dict[str, list] = collections.defaultdict(list)
for v, s in ARK.items():
    if s and s != "NA":
        VENUE_VIDEOS[s].append(v)


def split_id(ds: str, sid: str):
    sid = sid.strip().replace("::", "/")
    if "/" in sid:
        pre, rest = sid.split("/", 1)
        if pre.lower() in DS:
            ds, sid = pre, rest
    return DS.get(ds.strip().lower(), ds.strip().lower()), sid


def keys(ds: str, sid: str):
    """Return (exact_key, physical_key, alias_status)."""
    ds, sid = split_id(ds, sid)
    exact = f"{ds}/{sid}"
    if ds == "scannet":
        m = RESCAN.match(sid)
        return exact, (f"scannet/scene{m.group(1)}" if m else exact), "rescan-stripped"
    if ds == "arkitscenes":
        if sid.startswith("venue"):
            return exact, exact, "venue-given"
        v = ARK.get(sid)
        if v is None:
            return exact, f"arkitscenes/video{sid}", "video-not-in-metadata"
        if v == "NA":
            return exact, f"arkitscenes/video{sid}", "visit-NA"
        return exact, f"arkitscenes/venue{v}", "venue-mapped"
    return exact, exact, "own-namespace"


def numeric_forms(sid: str):
    """ScanNet++ ids that a numeric parser could have rewritten (leading zeros, 'NNNeM' floats)."""
    out = set()
    try:
        x = float(sid)
        if x == x and abs(x) < 1e18 and x == int(x):
            out.add(int(x))
    except ValueError:
        pass
    return out


# ---------------- training streams ----------------
def load_rows_ids(path: Path):
    cnt = collections.Counter()
    room_field = {}
    for line in open(path):
        if not line.strip():
            continue
        r = json.loads(line)
        cnt[r["canonical_scene"]] += 1
        room_field[r["canonical_scene"]] = r.get("canonical_room", "")
    return cnt, room_field


streams: dict[str, list] = {}   # name -> list of dict(raw, exact, phys, status, n_rows, note)
stream_meta: dict[str, dict] = {}


def add_stream(name, items, meta):
    rows = []
    for raw, ds, n, note in items:
        e, p, st = keys(ds, raw)
        rows.append(dict(raw=raw, exact=e, phys=p, alias=st, n=n, note=note))
    streams[name] = rows
    stream_meta[name] = meta


# E05 v3n (the file Stage-3 v1.2 trains on, minus dev_twins at launch)
v3n_path = Path(sys.argv[1])
v3n_cnt, v3n_room = load_rows_ids(v3n_path)
dt_scenes = [l.split("#", 1)[0].strip() for l in open(HERE / "dev_twins_30_scenes.txt")]
dt_scenes = sorted({s for s in dt_scenes if s})
add_stream("E05_v3n", [(s, "", n, "") for s, n in v3n_cnt.items()],
           {"file": str(v3n_path), "ids_file_sha256": hashlib.sha256(v3n_path.read_bytes()).hexdigest(),
            "source_sha256": sys.argv[3] if len(sys.argv) > 3 else None,
            "rows": sum(v3n_cnt.values()), "captures": len(v3n_cnt)})
# E05 v2 rows (Stage-2 and Stage-3 v1.1 QA stream; already trained)
v2_path = Path(sys.argv[2])
v2_cnt, v2_room = load_rows_ids(v2_path)
add_stream("E05_v2", [(s, "", n, "") for s, n in v2_cnt.items()],
           {"file": "gs://.../stage2_data_v1/e05_v2_all_verified.jsonl (ids extracted)", "rows": sum(v2_cnt.values()),
            "captures": len(v2_cnt)})
# K1 manifest a40fbc19 (geometry stream in Stage-1B/2/3; heldout captures = Stage-2 validation only)
k1 = json.loads((T / "orch_n30/k1_ops3/work/manifest_v2/a40fbc19.json").read_bytes())
k1_room = {c["canonical"]: c["room"] for c in k1["captures"]}
k1_split = {c["canonical"]: c.get("k1_split", c.get("split")) for c in k1["captures"]}
add_stream("K1_train", [(c["canonical"], "", 1, c["room"]) for c in k1["captures"] if k1_split[c["canonical"]] == "train"],
           {"file": "trinity-2-28:/scratch/jjyeung/orch_n30/k1_ops3/work/manifest_v2/a40fbc19.json",
            "sha256": hashlib.sha256((T / "orch_n30/k1_ops3/work/manifest_v2/a40fbc19.json").read_bytes()).hexdigest()})
add_stream("K1_heldout_valonly", [(c["canonical"], "", 1, c["room"]) for c in k1["captures"] if k1_split[c["canonical"]] != "train"],
           {"note": "Stage-2 validation captures; not trained on"})
pinned = json.loads((T / "orch_n30/sb_kbox4/pinned_train.json").read_bytes())
add_stream("E05_factory_pinned_train", [(c["canonical"], "", 1, c.get("room", "")) for c in pinned["captures"]],
           {"file": "trinity-2-28:/scratch/jjyeung/orch_n30/sb_kbox4/pinned_train.json", "captures": len(pinned["captures"])})
s1b = json.loads((T / "orch_home_distill/stage1b_mask_targets/split_manifest.json").read_bytes())
add_stream("Stage1B_QMG_masks", [(c, "", 1, "train") for c in s1b["train_captures"]] +
           [(c, "", 1, "train_dev") for c in s1b["train_dev_captures"]],
           {"file": "trinity-2-28:/scratch/jjyeung/orch_home_distill/stage1b_mask_targets/split_manifest.json",
            "note": "QMG trainer (work_qwen_micro_grounder/train_eval.py) reads only manifest_train/_train_dev of this split"})
hab = [json.loads(l) for l in open(T / "orch_home_distill/work_hab_multifov_train/out/manifest.jsonl")]
add_stream("HabMultiFov", [(s, "mp3d", n, "") for s, n in collections.Counter(h["scene_id"] for h in hab).items()],
           {"clips": len(hab)})
dyn = [json.loads(l) for f in ("dyn4d_manifest.jsonl", "dyn4d_manifest_shard01.jsonl") for l in open(HERE / "train" / f)]
add_stream("Dyn4D", [(d["video_id"], d["source_dataset"], 1, d.get("scene_id", "")) for d in dyn],
           {"clips": len(dyn), "datasets": dict(collections.Counter(d["source_dataset"] for d in dyn))})
dyn_ids = set()
for d in dyn:
    for k in ("video_id", "scene_id", "subject_id", "clip_id"):
        if d.get(k):
            dyn_ids.add(str(d[k]).split("_", 1)[-1] if k == "clip_id" else str(d[k]))

# Alias verification: K1 room field vs. our ARKit venue mapping and ScanNet rescan strip
alias_check = collections.Counter()
alias_mismatch = []
for c in k1["captures"]:
    e, p, st = keys("", c["canonical"])
    r = c["room"].replace("::", "/")
    if p == r:
        alias_check[f"{e.split('/')[0]}:agree"] += 1
    else:
        alias_check[f"{e.split('/')[0]}:differ"] += 1
        alias_mismatch.append((c["canonical"], c["room"], p))
for s, r in list(v3n_room.items()) + list(v2_room.items()):
    e, p, st = keys("", s)
    alias_check[f"e05_room_field:{'agree' if p == r.replace('::', '/') else 'differ'}"] += 1

# ---------------- benchmarks ----------------
BENCH = ["vsi5130", "revsi999", "vsti450", "dsi", "egoexo4d_2ab", "dev_twins", "r0_dev"]
bench: dict[str, list] = {}
for b in BENCH:
    rows = []
    with open(HERE / "ids" / f"{b}.tsv") as f:
        for r in csv.DictReader(f, delimiter="\t"):
            e, p, st = keys(r["dataset"], r["scene_id"])
            rows.append(dict(raw=r["scene_id"], ds=split_id(r["dataset"], r["scene_id"])[0], exact=e, phys=p, alias=st,
                             n=int(r["n_items"]), take=r["take_uid"]))
    bench[b] = rows

# ---------------- guard list (H3) ----------------
bx = json.loads((EXCL / "benchmark_scene_exclusions.json").read_bytes())
guard_phys = set()
for g in bx["physical_groups"]:
    guard_phys.add(keys("", g)[1])
for s in bx["scenes"]:
    guard_phys.add(keys("", s)[1])
other = bx["other_corpora"]
other_sets = {k: set(v) for k, v in other.items()}
dsi_map = json.loads(Path("/scratch/jjyeung/repo_distill_push/spatial_v2/manifests/dsi_scene_to_relpath.json").read_bytes())["scenes"]
dsi_all_other = set().union(*[v for k, v in other_sets.items() if k.startswith("dsi_")])
r0_rooms = {keys("", l.strip())[1] for l in open(EXCL / "R0_ROOMS.txt") if l.strip()}


def dsi_relpath_stripped(h):
    rp = dsi_map.get(h)
    if rp is None:
        return None
    return rp.split("/", 1)[1] if rp.split("/", 1)[0] in ("std", "hflip", "reverse", "reverse_hflip") else rp


def in_guard(row):
    ds = row["ds"]
    if ds in ("scannet", "scannetpp", "arkitscenes"):
        return row["phys"] in guard_phys
    if ds == "3rscan":
        return row["raw"] in other_sets.get("3rscan", set())
    if ds == "multiscan":
        return row["raw"] in other_sets.get("multiscan", set())
    if ds == "dsi":
        rp = dsi_relpath_stripped(row["raw"])
        return None if rp is None else rp in dsi_all_other
    return None  # no guard section for this corpus


# ---------------- comparison ----------------
train_exact = collections.defaultdict(list)
train_phys = collections.defaultdict(list)
train_bare = collections.defaultdict(list)
train_numeric = collections.defaultdict(list)
for sname, rows in streams.items():
    for r in rows:
        train_exact[r["exact"]].append((sname, r))
        train_phys[r["phys"]].append((sname, r))
        train_bare[r["exact"].split("/", 1)[1]].append((sname, r))
        if r["exact"].startswith("scannetpp/"):
            for x in numeric_forms(r["exact"].split("/", 1)[1]):
                train_numeric[x].append((sname, r))
# Dyn4D secondary ids (scene/subject uuids) for exact checks against uuid namespaces
for x in dyn_ids:
    train_bare.setdefault(x, train_bare.get(x, []))

dt_exact = {keys("", s)[0] for s in dt_scenes}
dt_phys = {keys("", s)[1] for s in dt_scenes}
hits = []
summary = {}
for b, rows in bench.items():
    s = dict(scenes=len(rows), items=sum(r["n"] for r in rows),
             datasets=dict(collections.Counter(r["ds"] for r in rows)),
             alias_status=dict(collections.Counter(r["alias"] for r in rows)),
             phys_keys=len({r["phys"] for r in rows}),
             H1=collections.Counter(), H2=collections.Counter(), H1_items=collections.Counter(), H2_items=collections.Counter(),
             H3_missing_from_guard=0, H3_items=0, H3_not_applicable=0, bare_id_crossdataset=0, numeric_alias_hits=0)
    for r in rows:
        bare = r["exact"].split("/", 1)[1]
        seen = set()
        for sname, t in train_exact.get(r["exact"], []):
            cls = "H1"
            hits.append(dict(benchmark=b, cls=cls, bench_id=r["exact"], train_id=t["exact"], phys=r["phys"], dataset=r["ds"],
                             stream=sname, train_rows=t["n"], bench_items=r["n"],
                             dev_twins_scene=r["exact"] in dt_exact or r["phys"] in dt_phys))
            seen.add(sname)
            s["H1"][sname] += 1
            s["H1_items"][sname] += r["n"]
        if r["alias"] not in ("own-namespace",) or r["ds"] in ("scannet",):
            for sname, t in train_phys.get(r["phys"], []):
                if t["exact"] == r["exact"]:
                    continue
                hits.append(dict(benchmark=b, cls="H2", bench_id=r["exact"], train_id=t["exact"], phys=r["phys"], dataset=r["ds"],
                                 stream=sname, train_rows=t["n"], bench_items=r["n"],
                                 dev_twins_scene=r["exact"] in dt_exact or r["phys"] in dt_phys))
                s["H2"][sname] += 1
                s["H2_items"][sname] += r["n"]
        for sname, t in train_bare.get(bare, []):
            if t["exact"] != r["exact"]:
                s["bare_id_crossdataset"] += 1
                hits.append(dict(benchmark=b, cls="BARE_ID_CROSS_DATASET", bench_id=r["exact"], train_id=t["exact"], stream=sname,
                                 bench_items=r["n"]))
        if r["ds"] == "scannetpp":
            for x in numeric_forms(bare):
                for sname, t in train_numeric.get(x, []):
                    if t["exact"] != r["exact"]:
                        s["numeric_alias_hits"] += 1
                        hits.append(dict(benchmark=b, cls="NUMERIC_ALIAS", bench_id=r["exact"], train_id=t["exact"], stream=sname,
                                         bench_items=r["n"]))
        if b == "r0_dev":
            g = r["phys"] in r0_rooms
        elif b == "dev_twins":
            g = "n/a"
        else:
            g = in_guard(r)
        if g is None:
            s["H3_not_applicable"] += 1
        elif g is False:
            s["H3_missing_from_guard"] += 1
            s["H3_items"] += r["n"]
            hits.append(dict(benchmark=b, cls="H3", bench_id=r["exact"], phys=r["phys"], dataset=r["ds"], bench_items=r["n"]))
    for k in ("H1", "H2", "H1_items", "H2_items"):
        s[k] = dict(s[k])
    summary[b] = s

# Nearest non-matching identifiers (proof the comparison ran)
train_by_ds = collections.defaultdict(set)
for sname, rows in streams.items():
    if sname in ("K1_train", "E05_v3n", "E05_v2", "Stage1B_QMG_masks", "E05_factory_pinned_train", "K1_heldout_valonly"):
        for r in rows:
            train_by_ds[r["exact"].split("/")[0]].add(r["exact"].split("/", 1)[1])
nearest = {}
for b, rows in bench.items():
    out = []
    for r in rows:
        ds, bare = r["ds"], r["exact"].split("/", 1)[1]
        pool = train_by_ds.get(ds)
        if not pool or r["exact"] in train_exact:
            continue
        if ds == "arkitscenes" and bare.isdigit():
            near = min(pool, key=lambda x: abs(int(x) - int(bare)) if x.isdigit() else 1 << 62)
            out.append((abs(int(near) - int(bare)), r["exact"], f"arkitscenes/{near}", keys('', f"arkitscenes/{bare}")[1],
                        keys('', f"arkitscenes/{near}")[1]))
        elif ds == "scannet":
            m = RESCAN.match(bare)
            if m:
                near = min(pool, key=lambda x: abs(int(x[5:9]) - int(m.group(1))) if RESCAN.match(x) else 1 << 30)
                out.append((abs(int(near[5:9]) - int(m.group(1))), r["exact"], f"scannet/{near}", "", ""))
        elif ds == "scannetpp":
            def lcp(a, c):
                n = 0
                while n < min(len(a), len(c)) and a[n] == c[n]:
                    n += 1
                return n
            near = max(pool, key=lambda x: lcp(x, bare))
            out.append((-lcp(near, bare), r["exact"], f"scannetpp/{near}", "", ""))
    out.sort()
    nearest[b] = [dict(gap=o[0] if o[0] >= 0 else f"common_prefix={-o[0]}", bench=o[1], nearest_train=o[2],
                       bench_phys=o[3], train_phys=o[4]) for o in out[:4]]

# dev_twins expected overlap
dt = dict(scenes=dt_scenes, n=len(dt_scenes), phys=sorted(dt_phys))
dt["v3n_rows_on_dt_scenes"] = sum(n for s, n in v3n_cnt.items() if keys("", s)[0] in dt_exact)
dt["v3n_rows_on_dt_phys"] = sum(n for s, n in v3n_cnt.items() if keys("", s)[1] in dt_phys)
dt["v3n_rows_outside_dt_phys"] = sum(n for s, n in v3n_cnt.items() if keys("", s)[1] not in dt_phys)
dt["v3n_captures_on_dt_phys"] = sorted(s for s in v3n_cnt if keys("", s)[1] in dt_phys)
dt["v2_rows_on_dt_scenes"] = sum(n for s, n in v2_cnt.items() if keys("", s)[0] in dt_exact)
dt["k1_train_on_dt_phys"] = sorted(r["exact"] for r in streams["K1_train"] if r["phys"] in dt_phys)

# Known case: ARKit venue 381879
known = {v: dict(visit=ARK.get(v), fold=ARK_FOLD.get(v),
                 in_streams=sorted({sn for sn, rows in streams.items() for r in rows if r["exact"] == f"arkitscenes/{v}"}),
                 in_bench=sorted({b for b, rows in bench.items() for r in rows if r["exact"] == f"arkitscenes/{v}"}))
         for v in sorted(VENUE_VIDEOS.get("381879", []))}

res = dict(summary=summary, streams={k: dict(meta=stream_meta[k], ids=len(v), phys_keys=len({r['phys'] for r in v}),
                                             datasets=dict(collections.Counter(r['exact'].split('/')[0] for r in v)),
                                             alias=dict(collections.Counter(r['alias'] for r in v)))
                                     for k, v in streams.items()},
           alias_check=dict(alias_check), alias_mismatch=alias_mismatch[:20], n_alias_mismatch=len(alias_mismatch),
           nearest_nonmatching=nearest, dev_twins=dt, known_case_venue381879=known,
           arkit_metadata=dict(videos=len(ARK), with_visit=sum(1 for v in ARK.values() if v and v != "NA")),
           guard_phys_keys=len(guard_phys))
json.dump(dict(hits=hits, **res), open(OUT / "hits.json", "w"), indent=1, default=str)
print(json.dumps(res, indent=1, default=str)[:20000])
print("n_hits_by_class", collections.Counter(h["cls"] for h in hits))
