"""Files-only analysis of banked vs rebuilt +Cam per-episode records (no scipy needed).
usage: ep_analysis.py BANKED_CELL_DIR REBUILT_CELL_DIR OUT_JSON
Per-episode key (task_id, trial). Worker sequence position is recomputed exactly as vl_eval.py does:
pairs = [(t, 0) for t in ids]; worker w takes pairs[w::15]."""
import collections, glob, json, math, os, re, sys

bdir, rdir, out = sys.argv[1:4]
ids = json.load(open(os.path.join(os.path.dirname(__file__), "..", "code_v3", "libero_env_parity", "kit", "plus_camera_ids.json")))["ids"]["libero_spatial"]


def load(d):
    rows = {}
    for f in sorted(glob.glob(d + "/w*.jsonl")):
        w = int(re.search(r"w(\d+)\.jsonl$", f).group(1))
        for i, l in enumerate(open(f)):
            r = json.loads(l); r["_w"] = w; r["_line"] = i
            k = (r["task_id"], r["trial"])
            assert k not in rows, k
            rows[k] = r
    return rows


A, B = load(bdir), load(rdir)
pairs = [(t, 0) for t in ids]
W = 15
pos = {}
for w in range(W):
    for j, pk in enumerate(pairs[w::W]):
        pos[pk] = (w, j)
keys = sorted(set(A) & set(B))
res = {"n_paired": len(keys)}

# worker / order consistency
bad_w = [k for k in keys if (A[k]["_w"], B[k]["_w"]) != (pos[k][0], pos[k][0])]
bad_line = [k for k in keys if A[k]["_line"] != pos[k][1] or B[k]["_line"] != pos[k][1]]
res["worker_mismatch"] = len(bad_w); res["file_order_differs_from_split_order"] = {"n": len(bad_line), "first": [list(k) for k in bad_line[:10]]}


def binom_two_sided(k, n):
    """exact two-sided sign test p for k successes of n at p=0.5"""
    if n == 0:
        return 1.0
    pk = [math.comb(n, i) / 2 ** n for i in range(n + 1)]
    obs = pk[k]
    return min(1.0, sum(p for p in pk if p <= obs * (1 + 1e-12)))


# both-success step differences
d = [B[k]["steps"] - A[k]["steps"] for k in keys if A[k]["success"] and B[k]["success"]]
same = sum(1 for x in d if x == 0); pos_ = sum(1 for x in d if x > 0); neg = sum(1 for x in d if x < 0)
ds = sorted(d)
res["both_success"] = {"n": len(d), "identical_steps": same, "rebuilt_slower": pos_, "rebuilt_faster": neg,
                       "sign_test_p": round(binom_two_sided(pos_, pos_ + neg), 6),
                       "mean_diff": round(sum(d) / len(d), 2), "median_diff": ds[len(ds) // 2],
                       "abs_diff_quartiles": [sorted(abs(x) for x in d)[int(q * (len(d) - 1))] for q in (0.25, 0.5, 0.75, 0.9)],
                       "mean_steps_banked": round(sum(A[k]["steps"] for k in keys if A[k]["success"] and B[k]["success"]) / len(d), 2),
                       "mean_steps_rebuilt": round(sum(B[k]["steps"] for k in keys if A[k]["success"] and B[k]["success"]) / len(d), 2)}
# Wilcoxon signed-rank normal approximation (ties dropped, average ranks)
nz = [x for x in d if x != 0]
order = sorted(range(len(nz)), key=lambda i: abs(nz[i]))
ranks = [0.0] * len(nz); i = 0
while i < len(order):
    j = i
    while j + 1 < len(order) and abs(nz[order[j + 1]]) == abs(nz[order[i]]):
        j += 1
    for t in range(i, j + 1):
        ranks[order[t]] = (i + j) / 2 + 1
    i = j + 1
wplus = sum(r for r, x in zip(ranks, nz) if x > 0); n = len(nz)
mu = n * (n + 1) / 4; sd = math.sqrt(n * (n + 1) * (2 * n + 1) / 24)
z = (wplus - mu) / sd
res["both_success"]["wilcoxon_z"] = round(z, 3); res["both_success"]["wilcoxon_p_approx"] = round(math.erfc(abs(z) / math.sqrt(2)), 6)
# per-episode first-step divergence proxy: |diff| histogram
hist = collections.Counter(min(abs(x), 50) // 5 * 5 for x in d)
res["both_success"]["abs_diff_hist_bin5"] = {str(k): v for k, v in sorted(hist.items())}

# flips by worker, sequence position, camera params, difficulty, base task
def flip(k):
    a, b = A[k]["success"], B[k]["success"]
    return "ok>fail" if a and not b else "fail>ok" if b and not a else "both_ok" if a else "both_fail"


def table(fn):
    t = collections.defaultdict(collections.Counter)
    for k in keys:
        t[fn(k)][flip(k)] += 1
    return {str(g): dict(c) for g, c in sorted(t.items(), key=lambda x: (str(type(x[0])), x[0]))}


res["by_worker"] = table(lambda k: pos[k][0])
res["by_position_bin"] = table(lambda k: min(pos[k][1] // 5, 3) * 5)
res["by_difficulty"] = table(lambda k: A[k].get("difficulty"))
res["by_base_task"] = table(lambda k: A[k]["lang"][:60])


def cam(k):
    m = re.search(r"_view_([\d_]+)_initstate_(\d+)$", A[k]["task"])
    return [int(x) for x in m.group(1).split("_")]


for j in range(5):
    res[f"by_view_param{j}"] = table(lambda k, j=j: cam(k)[j])
# success-rate change by first half / second half of each worker's sequence
half = collections.defaultdict(lambda: [0, 0, 0])
for k in keys:
    h = "early(pos<10)" if pos[k][1] < 10 else "late(pos>=10)"
    half[h][0] += 1; half[h][1] += A[k]["success"]; half[h][2] += B[k]["success"]
res["early_late"] = {h: {"n": v[0], "banked_ok": v[1], "rebuilt_ok": v[2]} for h, v in half.items()}
# timeouts: failures that hit the step limit
res["fail_steps"] = {"banked_fail_at_220": sum(1 for k in keys if not A[k]["success"] and A[k]["steps"] >= 220),
                     "banked_fail": sum(1 for k in keys if not A[k]["success"]),
                     "rebuilt_fail_at_220": sum(1 for k in keys if not B[k]["success"] and B[k]["steps"] >= 220),
                     "rebuilt_fail": sum(1 for k in keys if not B[k]["success"])}
res["flip_steps"] = {"ok>fail banked steps": sorted(A[k]["steps"] for k in keys if flip(k) == "ok>fail"),
                     "fail>ok rebuilt steps": sorted(B[k]["steps"] for k in keys if flip(k) == "fail>ok")}
res["seconds"] = {"banked_mean": round(sum(A[k]["seconds"] for k in keys) / len(keys), 1),
                  "rebuilt_mean": round(sum(B[k]["seconds"] for k in keys) / len(keys), 1),
                  "banked_sec_per_step": round(sum(A[k]["seconds"] for k in keys) / sum(A[k]["steps"] + 10 for k in keys), 3),
                  "rebuilt_sec_per_step": round(sum(B[k]["seconds"] for k in keys) / sum(B[k]["steps"] + 10 for k in keys), 3)}
json.dump(res, open(out, "w"), indent=1)
print(json.dumps({k: v for k, v in res.items() if not k.startswith("by_view")}, indent=1))
for j in range(5):
    print(f"by_view_param{j}", json.dumps(res[f"by_view_param{j}"]))
