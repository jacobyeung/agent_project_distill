"""Check a DART collection (smoke or full shard) of the v6c tar (lane nav_explore_followup).

Usage: python -I -B check_dart_collect_v2.py <local dir holding onpolicy_shard/, w0_meta.json, w0_parity_check.json>
                                            <manifest dir (code_v6c/work_nav_e2e_vla/manifests)> [smoke]

Prints, in order:
  1. the smoke bar stated in reports/nav_exploration_plan.md section 3 before anything ran, computed exactly as
     stage/nav_explore/check_dart_smoke.py does (only with the 'smoke' argument);
  2. scenes: every shard scene in the 56-scene collection manifest and none in the 5 train_cal_dev scenes;
  3. label alignment: stop_target equals the v4 rule on the stored geodesic distance; on unblocked forward steps whose
     executed action is the follower's forward, the geodesic distance of the NEXT state is lower; with a reference
     directory (third argument ref=<dir>, the CPU Habitat run of the same episodes whose labels were checked by exact
     replay in localtest/dart_habitat/test_dart_collect_habitat.py), the executed actions, positions, geodesic distances,
     follower labels and STOP targets of shared episodes are compared array by array (DART actions do not depend on the
     rendered frames, so they must be identical);
  4. state proportions (post-goal = at or after the first follower STOP; off path = > 1 m / > 3 m from the reference
     path; STOP targets; blocked forwards), beside the v5 on-policy slice's numbers;
  5. the parity record (frames equal the training frame pipeline's).
Read-only.
"""
import json
import sys
from pathlib import Path

import numpy as np

d, mdir = Path(sys.argv[1]), Path(sys.argv[2])
smoke = "smoke" in sys.argv[3:]
ref = next((Path(a[4:]) for a in sys.argv[3:] if a.startswith("ref=")), None)
idx = json.loads((d / "onpolicy_shard" / "index.json").read_text())
meta = json.loads((d / "w0_meta.json").read_text()) if (d / "w0_meta.json").is_file() else {}
pcj = json.loads((d / "w0_parity_check.json").read_text()) if (d / "w0_parity_check.json").is_file() else {}
coll = idx.get("collection") or {}
onp = json.loads((mdir / "r2rce_train_onpolicy_v5_manifest.json").read_text())["splits"]["train_onpolicy_v5"]
cal = json.loads((mdir / "r2rce_train_cal_dev_manifest.json").read_text())["splits"]["train_cal_dev"]
lc = lambda xs: {str(x).split("/")[-1].split(".")[0].lower() for x in xs}
import re  # noqa: E402
src = (mdir.parent / "nav_v5_onpolicy.py").read_text()
train56 = lc(re.findall(r'"([0-9A-Za-z]{11})"', src[src.index("TRAIN56_SCENES = ("):src.index("_TRAIN56_LC")]))
assert len(train56) == 56, len(train56)
held5 = lc(cal["scene_ids"])
assert len(held5) == 5 and not (train56 & held5) and lc(onp["scene_ids"]) <= train56
print(f"scene lists: 56 training scenes (nav_v5_onpolicy.TRAIN56_SCENES), 5 held-out (train_cal_dev), collection manifest "
      f"{len(lc(onp['scene_ids']))} scenes / {len(onp['episode_ids'])} episodes")
cal_ids = {str(x) for x in cal["episode_ids"]}

print("action_choice:", coll.get("action_choice"))
print("episode_end:", coll.get("episode_end"), "| blank_frame_end_episodes:", coll.get("blank_frame_end_episodes"))
pc = (meta.get("parity_check") or {}).get("pass") if meta else pcj.get("pass")
eps = idx["episodes"]
ok_smoke = [pc is True, idx["num_episodes"] == 2]
T = {k: 0 for k in ("states", "post_goal", "stop_target", "off1m", "off3m", "blocked", "forward_exec", "fol_fail",
                    "exec_eq_label", "exec_eq_label_pregoal", "pregoal", "turn_exec", "align_n", "align_dec",
                    "ref_eps", "ref_identical", "stop_rule_mismatch", "follower_stop")}
for e in eps:
    z = np.load(d / "onpolicy_shard" / e["shard_relpath"], allow_pickle=False)
    fol, ex, fok = z["actions"], z["policy_actions"], z["follower_ok"]
    geo, st, blk, dev = z["geodesic_m"].astype(np.float64), z["stop_target"], z["blocked_forward"], z["ref_path_dev_m"]
    n = len(fol)
    # 1. pre-stated smoke bar (check_dart_smoke.py, unchanged)
    follow = float(np.mean(ex == fol))
    turn_share = float(np.mean(np.isin(ex, (2, 3))))
    exturn = np.isin(ex, (2, 3)) & (ex != fol)
    runs = int(np.sum(exturn[1:] & exturn[:-1]))
    fol_stop = int(np.sum((fol == 0) & fok))
    ok_smoke += [(~fok).mean() <= 0.05, follow >= 0.60, turn_share >= 0.25, runs >= 1, int((st > 0.5).sum()) > 0,
                 fol_stop >= 1, n == 150]
    # post-goal split
    fs = next((t for t in range(n) if fok[t] and fol[t] == 0), None)
    post = np.zeros(n, bool) if fs is None else (np.arange(n) >= fs)
    pre = ~post
    # 3. alignment
    rule = ((geo <= 1.0) | (fol == 0)) & fok
    fwd_ok = (ex[:-1] == 1) & (fol[:-1] == 1) & (~blk[:-1]) & np.isfinite(geo[:-1]) & np.isfinite(geo[1:])
    dec = geo[1:] < geo[:-1] - 0.05
    T["states"] += n
    T["post_goal"] += int(post.sum())
    T["pregoal"] += int(pre.sum())
    T["stop_target"] += int((st > 0.5).sum())
    T["follower_stop"] += fol_stop
    T["off1m"] += int((dev > 1.0).sum())
    T["off3m"] += int((dev > 3.0).sum())
    T["blocked"] += int(blk.sum())
    T["forward_exec"] += int((ex == 1).sum())
    T["fol_fail"] += int((~fok).sum())
    T["exec_eq_label"] += int((ex == fol).sum())
    T["exec_eq_label_pregoal"] += int(((ex == fol) & pre).sum())
    T["turn_exec"] += int(np.isin(ex, (2, 3)).sum())
    T["align_n"] += int(fwd_ok.sum())
    T["align_dec"] += int((fwd_ok & dec).sum())
    if ref is not None and (ref / "onpolicy_shard" / e["shard_relpath"]).is_file():
        zr = np.load(ref / "onpolicy_shard" / e["shard_relpath"], allow_pickle=False)
        same = {k: bool(np.array_equal(z[k], zr[k], equal_nan=(z[k].dtype.kind == "f")) if z[k].shape == zr[k].shape else False)
                for k in ("policy_actions", "actions", "follower_ok", "stop_target")}
        same["positions_maxdiff_m"] = float(np.max(np.abs(z["positions"] - zr["positions"]))) if z["positions"].shape == zr["positions"].shape else None
        same["geodesic_maxdiff_m"] = float(np.nanmax(np.abs(z["geodesic_m"] - zr["geodesic_m"]))) if z["geodesic_m"].shape == zr["geodesic_m"].shape else None
        print(f"   vs CPU replay-checked run, ep {e['episode_id']}: {json.dumps(same)}")
        T["ref_eps"] += 1
        T["ref_identical"] += int(all(v is True for k, v in same.items() if not k.endswith("_m"))
                                  and (same["positions_maxdiff_m"] or 0) < 1e-3 and (same["geodesic_maxdiff_m"] or 0) < 1e-3)
    T["stop_rule_mismatch"] += int(np.sum(((st > 0.5) != rule) & fok))
    in_cal = str(e["episode_id"]) in cal_ids
    if smoke or len(eps) <= 5:
        print(f"ep {e['episode_id']} scene {e.get('scene')}: states {n}, follower failures {int((~fok).sum())}, executed == label {follow:.3f} "
              f"(pre-goal {float(np.mean((ex == fol)[pre])) if pre.any() else float('nan'):.3f}), executed turn share {turn_share:.3f}, "
              f"burst-like turn pairs {runs}, first follower STOP at {fs}, post-goal states {int(post.sum())}, STOP-target states "
              f"{int((st > 0.5).sum())}, follower-STOP states {fol_stop}, off path >1 m {int((dev > 1.0).sum())}, blocked forwards "
              f"{int(blk.sum())}, max geodesic after goal {float(np.nanmax(geo[post])) if post.any() else float('nan'):.2f} m, train_cal_dev id {in_cal}")
if smoke:
    print("1. SMOKE (pre-stated bar, plan section 3):", "PASS" if all(ok_smoke) else "FAIL", ok_smoke)
scenes = lc(idx["scenes"])
print(f"2. SCENES: {len(scenes)} scenes; all in the 56 collection scenes: {scenes <= train56}; any of the 5 held-out scenes: "
      f"{bool(scenes & held5)}; any train_cal_dev episode id: {any(str(e['episode_id']) in cal_ids for e in eps)}")
S = T["states"]
print(f"3. ALIGNMENT: stop_target != v4 rule on {T['stop_rule_mismatch']} valid states; unblocked follower-forward steps "
      f"with the next state's geodesic lower by > 5 cm: {T['align_dec']}/{T['align_n']} ({T['align_dec'] / max(1, T['align_n']):.3f}); "
      f"identical to the CPU replay-checked run on {T['ref_identical']}/{T['ref_eps']} shared episodes")
print(f"4. PROPORTIONS over {S} states, {len(eps)} episodes: post-goal {T['post_goal'] / S:.3f}; STOP target {T['stop_target'] / S:.3f} "
      f"(v5 slice 0.014); follower STOP {T['follower_stop'] / S:.3f}; off path >1 m {T['off1m'] / S:.3f} (v5 0.687), >3 m "
      f"{T['off3m'] / S:.3f}; blocked forwards {T['blocked'] / S:.3f} of states (v5 0.378); executed forward {T['forward_exec'] / S:.3f}, "
      f"turn {T['turn_exec'] / S:.3f}; executed == follower label {T['exec_eq_label'] / S:.3f} (pre-goal "
      f"{T['exec_eq_label_pregoal'] / max(1, T['pregoal']):.3f}); follower failures {T['fol_fail'] / S:.3f}")
pr = pcj or (meta.get("parity_check") or {})
print("5. PARITY:", json.dumps({k: pr.get(k) for k in ("pass", "frames", "episodes", "psnr_median_db", "abs_dstop_logit_median",
                                                       "abs_dstop_logit_p90", "move_agreement", "pos_err_max_m", "episode_ids",
                                                       "frame_pipeline", "failed")}))
print("TOTALS", json.dumps(T))
