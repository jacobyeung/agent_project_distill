# Per-dataset nearest non-matching ids + explicit uuid checks (identifiers only).
import json, collections, csv, re, sys
from pathlib import Path
H = Path(__file__).resolve().parent
d = json.load(open(H / "hits.json"))
import importlib.util
spec = importlib.util.spec_from_file_location("c", H / "compare.py")
ARK = {}
for r in csv.DictReader(open(H / "train/scratch/jjyeung/orch_n30/nvkey1/work/excl/arkit_3dod_metadata.csv")):
    ARK[r["video_id"]] = r["visit_id"]
RES = re.compile(r"^scene(\d{4})_\d{2}$")
def ids(path, col="canonical_scene"):
    return {json.loads(l)[col] for l in open(path)}
train = set()
k1 = json.load(open(H / "train/scratch/jjyeung/orch_n30/k1_ops3/work/manifest_v2/a40fbc19.json"))
train |= {c["canonical"] for c in k1["captures"]}
train |= ids(H / "train/e05_v3n_ids.jsonl") | ids(H / "train/e05_v2_ids.jsonl")
s1b = json.load(open(H / "train/scratch/jjyeung/orch_home_distill/stage1b_mask_targets/split_manifest.json"))
train |= set(s1b["train_captures"]) | set(s1b["train_dev_captures"])
train |= {c["canonical"] for c in json.load(open(H / "train/scratch/jjyeung/orch_n30/sb_kbox4/pinned_train.json"))["captures"]}
tr = collections.defaultdict(set)
for t in train:
    ds, s = t.split("/", 1); tr[ds].add(s)
tr_venues = {ARK[s] for s in tr["arkitscenes"] if ARK.get(s, "NA") != "NA"}
tr_scannet_rooms = {int(RES.match(s).group(1)) for s in tr["scannet"] if RES.match(s)}
DSN = {"ARKitScenes": "arkitscenes", "arkitscenes": "arkitscenes", "ScanNetv2": "scannet", "scannet": "scannet",
       "ScanNetPPv2": "scannetpp", "scannetpp": "scannetpp"}
out = {"training_union": {k: len(v) for k, v in tr.items()}, "training_arkit_venues": len(tr_venues),
       "training_scannet_rooms": len(tr_scannet_rooms)}
def lcp(a, b):
    n = 0
    while n < min(len(a), len(b)) and a[n] == b[n]: n += 1
    return n
for b in ("vsi5130", "revsi999", "vsti450", "r0_dev"):
    rows = list(csv.DictReader(open(H / f"ids/{b}.tsv"), delimiter="\t"))
    o = {}
    by = collections.defaultdict(list)
    for r in rows:
        sid = r["scene_id"].split("/", 1)[-1]; ds = DSN.get(r["dataset"])
        if ds: by[ds].append(sid)
    for ds, L in by.items():
        if ds == "arkitscenes":
            best = min(((abs(int(x) - int(y)), x, y) for x in L for y in tr[ds]))
            bv = {ARK[x] for x in L if ARK.get(x, "NA") != "NA"}
            o[ds] = dict(bench_videos=len(L), bench_venues=len(bv), train_venues=len(tr_venues), shared_venues=len(bv & tr_venues),
                         nearest_video_pair=[f"arkitscenes/{best[1]} (venue{ARK.get(best[1])})", f"arkitscenes/{best[2]} (venue{ARK.get(best[2])})", f"|id diff|={best[0]}"],
                         nearest_venue_gap=min(abs(int(a) - int(c)) for a in bv for c in tr_venues))
        elif ds == "scannet":
            br = {int(RES.match(x).group(1)) for x in L if RES.match(x)}
            g = min((abs(a - c), a, c) for a in br for c in tr_scannet_rooms)
            o[ds] = dict(bench_scans=len(L), bench_rooms=len(br), train_rooms=len(tr_scannet_rooms), shared_rooms=len(br & tr_scannet_rooms),
                         nearest_room_pair=[f"scene{g[1]:04d}", f"scene{g[2]:04d}", f"gap={g[0]}"],
                         bench_room_range=[min(br), max(br)], train_room_range=[min(tr_scannet_rooms), max(tr_scannet_rooms)])
        elif ds == "scannetpp":
            best = max(((lcp(x, y), x, y) for x in L for y in tr[ds]))
            o[ds] = dict(bench_scenes=len(L), train_scenes=len(tr[ds]), shared=len(set(L) & tr[ds]),
                         nearest_pair=[f"scannetpp/{best[1]}", f"scannetpp/{best[2]}", f"common_prefix={best[0]}"],
                         nonhex_ids=sorted(x for x in L if not re.fullmatch(r"[0-9a-f]{10}", x)))
    out[b] = o
# uuid namespaces: egoexo takes vs Dyn4D ids; dsi relpaths vs Dyn4D uris
dyn = [json.loads(l) for f in ("dyn4d_manifest.jsonl", "dyn4d_manifest_shard01.jsonl") for l in open(H / "train" / f)]
dyn_tok = set()
for x in dyn:
    for k in ("video_id", "scene_id", "subject_id"):
        if x.get(k): dyn_tok.add(str(x[k]))
    dyn_tok.add(Path(x.get("uri", "")).stem)
eg = list(csv.DictReader(open(H / "ids/egoexo4d_2ab.tsv"), delimiter="\t"))
eg_tok = {r["take_uid"] for r in eg} | {r["scene_id"] for r in eg} | {r["take_name"] for r in eg}
dsi_map = json.load(open("/scratch/jjyeung/repo_distill_push/spatial_v2/manifests/dsi_scene_to_relpath.json"))["scenes"]
dsi = list(csv.DictReader(open(H / "ids/dsi.tsv"), delimiter="\t"))
dsi_tok = set()
for r in dsi:
    rp = dsi_map.get(r["scene_id"], "")
    dsi_tok |= {p for p in re.split(r"[/.]", rp) if len(p) >= 6}
out["egoexo_vs_dyn4d_shared_tokens"] = sorted(eg_tok & dyn_tok)
out["egoexo_tokens"] = len(eg_tok); out["dyn4d_tokens"] = len(dyn_tok)
out["dsi_vs_dyn4d_shared_tokens"] = sorted(dsi_tok & dyn_tok)
out["dsi_sources"] = dict(collections.Counter(dsi_map.get(r["scene_id"], "?/?").split("/")[1] for r in dsi))
out["dyn4d_sources"] = dict(collections.Counter(x["source_dataset"] for x in dyn))
hab = [json.loads(l) for l in open(H / "train/scratch/jjyeung/orch_home_distill/work_hab_multifov_train/out/manifest.jsonl")]
out["hab_mp3d_scenes"] = len({h["scene_id"] for h in hab})
json.dump(out, open(H / "near_extra.json", "w"), indent=1)
print(json.dumps(out, indent=1))
