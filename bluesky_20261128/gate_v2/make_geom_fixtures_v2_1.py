"""SYNTHETIC geometry fixtures for testing geom_compare_v2_1.py (addendum A1). Never a reading of any checkpoint.

Each fixture copies one real geometry directory (geom_summary.json, geom_k1_heldout.json, geom_hab90_per_episode.json if
present) and moves K1 delta1 down by a fixed amount on every clip (a uniform, consistent regression), recomputing the
K1 overall delta1 as fast_eval does (mean of finite per-clip values) so the per-unit validation (A1.3) still holds.
The summary's label and job are marked SYNTHETIC; the bundle sha is kept so the comparison script accepts the pairing.

Usage: python3 -B -I make_geom_fixtures_v2_1.py <source_geom_dir> <out_dir> <delta1_shift> [option ...]
Options:
  rename_first_clip      the first clip's capture_id becomes "SYNTHETIC/renamed" (a different cohort: A1.3 INVALID)
  scatter:<amp>          clip i also moves by +amp (even i) or -amp (odd i): paired SE about amp / sqrt(53) (A1.2 cap)
  nan_clips:<i,j,..|all> those clips' delta1 becomes NaN (coverage loss: A1.3 FAIL)
  frac_episode_id        the eighth Hab90 episode's id becomes 7.5 (a malformed id: A1.3 INVALID)
  hab_from:<dir>         take the Hab90 per-episode rows and reported Hab90 values from <dir> (to pair a v2 reading,
                         which has no per-episode rows, with complete Hab90 values for a K1-only test)
"""
import json
import math
import sys
from pathlib import Path

import numpy as np


def main():
    src, out, shift = Path(sys.argv[1]), Path(sys.argv[2]), float(sys.argv[3])
    opts = sys.argv[4:]
    out.mkdir(parents=True, exist_ok=False)
    k1 = json.loads((src / "geom_k1_heldout.json").read_text())
    pc = k1["native_k1_heldout"]["per_clip"]
    for r in pc:
        r["delta1"] = float(r["delta1"]) - shift
    for o in opts:
        if o == "rename_first_clip":
            pc[0]["capture_id"] = "SYNTHETIC/renamed"
        elif o.startswith("scatter:"):
            amp = float(o.split(":", 1)[1])
            for i, r in enumerate(pc):
                r["delta1"] = float(r["delta1"]) + (amp if i % 2 == 0 else -amp)
        elif o.startswith("nan_clips:"):
            spec = o.split(":", 1)[1]
            idx = range(len(pc)) if spec == "all" else [int(x) for x in spec.split(",")]
            for i in idx:
                pc[i]["delta1"] = float("nan")
    vals = [float(r["delta1"]) for r in pc if math.isfinite(float(r["delta1"]))]
    k1["native_k1_heldout"]["overall"]["delta1"] = float(np.mean(vals)) if vals else float("nan")
    (out / "geom_k1_heldout.json").write_text(json.dumps(k1, indent=2) + "\n")
    s = json.loads((src / "geom_summary.json").read_text())
    s["label"] = f"SYNTHETIC({s.get('label')} K1 delta1 -{shift:g} on every clip {' '.join(opts)})"
    s["job"] = "SYNTHETIC"
    s["current"]["k1_delta1"] = k1["native_k1_heldout"]["overall"]["delta1"]
    hab_src = src
    for o in opts:
        if o.startswith("hab_from:"):
            hab_src = Path(o.split(":", 1)[1])
            hs = json.loads((hab_src / "geom_summary.json").read_text())
            for key in ("hab90_fovfix_absrel", "hab90_fovfix_delta1"):
                s["current"][key] = hs["current"][key]
            s["hab90_num_episodes"], s["hab90_num_frames"] = hs["hab90_num_episodes"], hs["hab90_num_frames"]
    (out / "geom_summary.json").write_text(json.dumps(s, indent=2) + "\n")
    if (hab_src / "geom_hab90_per_episode.json").is_file():
        pe = json.loads((hab_src / "geom_hab90_per_episode.json").read_text())
        if "frac_episode_id" in opts:
            pe["episodes"][7]["episode_id"] = 7.5
        (out / "geom_hab90_per_episode.json").write_text(json.dumps(pe, indent=2) + "\n")
    print(f"SYNTHETIC fixture {out}: K1 delta1 {s['current']['k1_delta1']:.6f} (source shifted by -{shift:g}; {' '.join(opts) or 'no options'})")


if __name__ == "__main__":
    main()
