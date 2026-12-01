"""Check a DART smoke collection against the bar stated in reports/nav_exploration_plan.md before it ran.
Usage: python -I -B check_dart_smoke.py <local dir holding onpolicy_shard/ and w0_meta.json>
"""
import json
import sys
from pathlib import Path

import numpy as np

d = Path(sys.argv[1])
idx = json.loads((d / "onpolicy_shard" / "index.json").read_text())
meta = json.loads((d / "w0_meta.json").read_text()) if (d / "w0_meta.json").is_file() else {}
print("action_choice:", json.dumps(idx.get("meta", {}).get("action_choice") or idx.get("action_choice") or "see index"))
pc = (meta.get("parity_check") or {}).get("pass")
print(f"parity pass: {pc}; episodes {idx['num_episodes']}")
ok = [pc is True, idx["num_episodes"] == 2]
for e in idx["episodes"]:
    z = np.load(d / "onpolicy_shard" / e["shard_relpath"], allow_pickle=False)
    fol, pol = z["actions"], z["policy_actions"]
    fok = z["follower_ok"]
    geo = z["geodesic_m"]
    st = z["stop_target"]
    n = len(fol)
    differ = float(np.mean(pol != fol))
    follow = float(np.mean(pol == fol))
    turn_share = float(np.mean(np.isin(pol, (2, 3))))
    # bursts: executed turns that differ from the follower label, two or more in a row
    exe_turn_vs_label = (np.isin(pol, (2, 3))) & (pol != fol)
    runs = int(np.sum(exe_turn_vs_label[1:] & exe_turn_vs_label[:-1]))
    fol_stop = int(np.sum((fol == 0) & fok))
    print(f"ep {e['episode_id']}: states {n}, follower failures {int((~fok).sum())} ({(~fok).mean():.3f}), executed != label {differ:.3f}, "
          f"executed == label {follow:.3f}, executed turn share {turn_share:.3f}, burst-like turn pairs {runs}, STOP-target states {int((st > 0.5).sum())}, follower-STOP states {fol_stop}, "
          f"min geodesic {np.nanmin(geo):.2f} m, last geodesic {geo[-1]:.2f} m, blocked forwards {int(z['blocked_forward'].sum())}")
    ok += [(~fok).mean() <= 0.05, follow >= 0.60, turn_share >= 0.25, runs >= 1, int((st > 0.5).sum()) > 0, fol_stop >= 1, n == 150]
print("SMOKE", "PASS" if all(ok) else "FAIL", ok)
