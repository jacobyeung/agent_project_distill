"""Compare two render_probe.py outputs (same episodes, two environment variants).
usage: compare_renders.py A.npz B.npz LABEL_A LABEL_B OUT_DIR [N_PNG=6]
Writes OUT_DIR/compare_<A>_vs_<B>.json (per-episode and overall statistics) and PNG strips
[A | B | |A-B| x8] for the N_PNG episodes with the largest agent-view difference, plus the first episode."""
import json, os, sys
import numpy as np
from PIL import Image

a_path, b_path, la, lb, od = sys.argv[1:6]
n_png = int(sys.argv[6]) if len(sys.argv) > 6 else 6
os.makedirs(od, exist_ok=True)
A, B = np.load(a_path), np.load(b_path)
ka, kb = [tuple(int(v) for v in k) for k in A["keys"]], [tuple(int(v) for v in k) for k in B["keys"]]
common = [k for k in ka if k in kb]
ia, ib = {k: i for i, k in enumerate(ka)}, {k: i for i, k in enumerate(kb)}
fa = {tuple(int(v) for v in f["key"]): f for f in json.loads(str(A["info"]))["fingerprints"]}
fb = {tuple(int(v) for v in f["key"]): f for f in json.loads(str(B["info"]))["fingerprints"]}


def stats(x, y):
    d = x.astype(np.int16) - y.astype(np.int16)
    ad = np.abs(d)
    mse = float((d.astype(np.float64) ** 2).mean())
    return {"mae": round(float(ad.mean()), 4), "max": int(ad.max()), "frac_px_diff": round(float((ad.max(-1) > 0).mean()), 4),
            "frac_px_gt8": round(float((ad.max(-1) > 8).mean()), 4), "mean_signed_rgb": [round(float(v), 3) for v in d.reshape(-1, 3).mean(0)],
            "psnr": (round(10 * np.log10(255 ** 2 / mse), 2) if mse > 0 else None), "identical": bool(ad.max() == 0)}


rows = []
for k in common:
    r = {"key": list(k)}
    for view in ("agent0", "agent", "wrist"):
        r[view] = stats(A[view][ia[k]], B[view][ib[k]])
    r["fingerprints_equal"] = {f: fa[k].get(f) == fb[k].get(f) for f in ("body_pos", "body_quat", "cam_pos", "cam_quat", "cam_fovy", "rng_after_reset", "sim_state_after_wait")}
    rows.append(r)
summ = {}
for view in ("agent0", "agent", "wrist"):
    v = [r[view] for r in rows]
    summ[view] = {"episodes": len(v), "identical": sum(x["identical"] for x in v), "mae_mean": round(float(np.mean([x["mae"] for x in v])), 4),
                  "mae_max": max(x["mae"] for x in v), "max_abs": max(x["max"] for x in v),
                  "frac_px_diff_mean": round(float(np.mean([x["frac_px_diff"] for x in v])), 4),
                  "frac_px_gt8_mean": round(float(np.mean([x["frac_px_gt8"] for x in v])), 4),
                  "mean_signed_rgb": [round(float(np.mean([x["mean_signed_rgb"][c] for x in v])), 3) for c in range(3)]}
summ["fingerprints_all_equal"] = {f: all(r["fingerprints_equal"][f] for r in rows) for f in rows[0]["fingerprints_equal"]} if rows else {}
summ["gl_a"], summ["gl_b"] = json.loads(str(A["info"]))["gl"], json.loads(str(B["info"]))["gl"]
res = {"a": la, "b": lb, "a_path": a_path, "b_path": b_path, "summary": summ, "episodes": rows}
tag = f"{la}_vs_{lb}"
json.dump(res, open(os.path.join(od, f"compare_{tag}.json"), "w"), indent=1)
order = sorted(range(len(rows)), key=lambda i: -rows[i]["agent"]["mae"])
pick = ([0] if rows else []) + [i for i in order[:n_png] if i != 0]
for i in pick:
    k = tuple(rows[i]["key"])
    strips = []
    for view in ("agent", "wrist"):
        x, y = A[view][ia[k]], B[view][ib[k]]
        d = np.clip(np.abs(x.astype(np.int16) - y.astype(np.int16)) * 8, 0, 255).astype(np.uint8)
        strips.append(np.concatenate([x, y, d], axis=1))
    Image.fromarray(np.concatenate(strips, axis=0)).save(os.path.join(od, f"strip_{tag}_t{k[0]}_k{k[1]}.png"))
print(json.dumps({"compare": tag, "summary": summ}, indent=1))
