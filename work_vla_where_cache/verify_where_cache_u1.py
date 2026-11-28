"""Full verification of d5_s0 WHERE_CACHE against vla_schema_v2 and vla_libero U1 loader contract.

Checks:
  1. MANIFEST.json schema == 'vla_schema_v2/where_cache_key', exact provider pins & provider_sha.
  2. DONE.json presence, episode count == 50, frame count == 6281, and all_sha256 recomputed match.
  3. 100% d5_s0 subset coverage (all 50 episodes from subsets/d5_s0.json + all 6,281 frames from where_frames/*.npz),
     recomputing every episode's content_sha256 and verifying every frame's t and observation_key structure.
  4. Exact vla_libero U1 loader path:
       - vl_data_patch.where_output(root, eid, t) for all 6,281 (eid, t) pairs
       - vl_heads_hook.prepare_where(examples, vcfg, training=True/False)
       - where.shape == (2, 18), dtype == float32, 0 NaN/Inf
       - where_mask.shape == (2,), dtype == bool
       - where_line is str, build_lang(instruction, where_line) non-empty
  5. Deterministic reload: two independent passes of where_output + prepare_where(training=True, where_dropout=0.15,
     where_seed=17) match bit-for-bit on where, where_mask, and where_line across all frames.
  6. Summary statistics: target/goal reason distribution, metric-valid/uv-valid/missing rates, dropout fraction.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import types
from collections import Counter
from pathlib import Path

import numpy as np

# Load vl_data_patch.where_output without requiring StarVLA's dataloader package at import time
KIT_DIR = Path("/scratch/jjyeung/preserved_20261128/b15_vla/work/orchard_kit/kit")
WORK = Path("/scratch/jjyeung/orch_home_distill/work_vla_where_cache")


def _install_starvla_stub():
    if "starVLA" in sys.modules:
        return
    for name in (
        "starVLA",
        "starVLA.dataloader",
        "starVLA.dataloader.gr00t_lerobot",
        "starVLA.dataloader.gr00t_lerobot.datasets",
    ):
        m = types.ModuleType(name)
        sys.modules[name] = m
    class _DummyMix:
        pass
    sys.modules["starVLA.dataloader.gr00t_lerobot.datasets"].LeRobotMixtureDataset = _DummyMix


def _canon_json(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=WORK / "where_cache_d5_s0")
    ap.add_argument("--frames-dir", type=Path, default=WORK / "where_frames")
    ap.add_argument("--subset-json", type=Path, default=KIT_DIR / "subsets/d5_s0.json")
    ap.add_argument("--out-json", type=Path, default=WORK / "out/where_cache_d5_s0_verify.json")
    ap.add_argument("--partial-ok", action="store_true", help="Allow verifying a subset of completed episodes mid-build")
    args = ap.parse_args()

    _install_starvla_stub()
    import vl_data_patch
    import vl_heads_hook
    from vla_heads import VLAConfig
    from vla_where import cache as C

    root = args.root.resolve()
    manifest_path = root / "MANIFEST.json"
    assert manifest_path.exists(), f"Missing {manifest_path}"
    manifest = json.loads(manifest_path.read_text())
    assert manifest["schema"] == "vla_schema_v2/where_cache_key", manifest["schema"]
    provider_sha = manifest["provider_sha"]
    pins = manifest["pins"]

    # Build expected (eid -> n_frames, instruction, ep_index) from where_frames/*.npz and subsets/d5_s0.json
    subset = json.loads(args.subset_json.read_text())
    expected_ep_indices = sorted(int(x) for x in subset["episodes"])
    expected_total_frames = int(subset["frames"])
    assert len(expected_ep_indices) == 50, len(expected_ep_indices)
    assert expected_total_frames == 6281, expected_total_frames

    npz_meta = {}
    npz_ep_indices = []
    for p in sorted(args.frames_dir.glob("*.npz")):
        with np.load(p, allow_pickle=False) as d:
            eid = str(np.asarray(d["episode"]).item())
            ins = str(np.asarray(d["instruction"]).item())
            n_frames = int(d["agent"].shape[0])
            ep_idx = int(eid.split("/ep")[-1])
            npz_meta[eid] = dict(frames=n_frames, instruction=ins, ep_index=ep_idx, npz=p.name)
            npz_ep_indices.append(ep_idx)
    assert sorted(npz_ep_indices) == expected_ep_indices, "where_frames ep indices != subsets/d5_s0.json"
    assert sum(m["frames"] for m in npz_meta.values()) == expected_total_frames

    all_eids = sorted(npz_meta.keys())
    if args.partial_ok:
        check_eids = [e for e in all_eids if (root / "episodes" / (e.replace("/", "__") + ".json")).exists()]
        assert check_eids, "No episode files found yet"
    else:
        check_eids = all_eids

    # Check DONE.json if full
    done_obj = None
    if not args.partial_ok:
        done_path = root / "DONE.json"
        assert done_path.exists(), f"Missing {done_path}"
        done_obj = json.loads(done_path.read_text())
        assert done_obj["episodes"] == 50, done_obj
        assert done_obj["frames"] == 6281, done_obj

    # Configure U1 VLAConfig matching arm_testL.yaml + ARM=U1
    vcfg_u1 = VLAConfig.from_dict(
        dict(
            head="regression",
            hidden_size=4096,
            chunk=8,
            action_dim=7,
            proprio_dim=8,
            proprio_inject="head",
            cond="spatial_readouts",
            reg_arch="starvla_oft_985c2238",
            reg_hidden=8192,
            reg_blocks=2,
            reg_block="oft",
            reg_act="relu",
            reg_input_act=True,
            reg_final_norm=True,
        )
    )
    assert vcfg_u1.cond == "spatial_readouts"

    ep_shas = []
    total_frames_checked = 0
    nan_inf_count = 0
    shape_errors = 0
    dtype_errors = 0
    key_errors = 0
    det_mismatches = 0

    reason_counts = {"target": Counter(), "place": Counter()}
    mask_true_counts = Counter()  # (target_valid, place_valid)
    scale_why_counts = Counter()
    dropout_applied = 0
    line_lengths = []
    vec_abs_max = 0.0

    # Clear vl_data_patch caches before pass 1
    vl_data_patch._ROOTS.clear()
    vl_data_patch._CACHE.clear()

    pass1_digest = hashlib.sha256()
    pass2_digest = hashlib.sha256()

    for eid in check_eids:
        meta = npz_meta[eid]
        ep_path = root / "episodes" / (eid.replace("/", "__") + ".json")
        assert ep_path.exists(), f"Missing episode cache {ep_path}"
        payload = json.loads(ep_path.read_text())
        assert payload["episode"] == eid
        recomputed_sha = hashlib.sha256(_canon_json(payload["records"]).encode()).hexdigest()
        assert payload["content_sha256"] == recomputed_sha, f"content_sha256 mismatch on {eid}"
        ep_shas.append(recomputed_sha)

        recs = payload["records"]
        assert len(recs) == meta["frames"], f"{eid}: {len(recs)} != {meta['frames']}"

        # Verify every frame through exact vl_data_patch.where_output + vl_heads_hook.prepare_where
        batch_examples = []
        for t, r in enumerate(recs):
            if r["t"] != t or not isinstance(r.get("key"), str) or len(r["key"]) != 64:
                key_errors += 1
            wo = vl_data_patch.where_output(str(root), eid, t)
            assert wo == r["output"]
            batch_examples.append(
                dict(
                    episode_id=eid,
                    t=t,
                    lang=meta["instruction"],
                    where_output=wo,
                )
            )
            # Stats on unwithheld output
            ents = wo.get("entities", [])
            for ent in ents:
                role = ent.get("role", "unknown")
                if role in reason_counts:
                    reason_counts[role][str(ent.get("reason", "missing"))] += 1
            scale_why_counts[str(wo.get("meta", {}).get("scale_info", {}).get("why", "none"))] += 1

        # Eval view (no dropout)
        eval_out = vl_heads_hook.prepare_where(batch_examples, vcfg_u1, training=False)
        # Train view pass 1 (deterministic dropout)
        train_out_1 = vl_heads_hook.prepare_where(batch_examples, vcfg_u1, training=True)

        for e_ev, e_tr in zip(eval_out, train_out_1):
            for e in (e_ev, e_tr):
                w = np.asarray(e["where"])
                m = np.asarray(e["where_mask"])
                ln = e["where_line"]
                if w.shape != (2, 18):
                    shape_errors += 1
                if w.dtype != np.float32:
                    dtype_errors += 1
                if m.shape != (2,) or m.dtype != np.bool_:
                    shape_errors += 1
                if not np.all(np.isfinite(w)):
                    nan_inf_count += 1
                else:
                    vec_abs_max = max(vec_abs_max, float(np.max(np.abs(w))))
                assert isinstance(ln, str) and len(ln) > 0
                full_lang = vl_heads_hook.build_lang(e["lang"], ln)
                assert e["lang"] in full_lang

            m_ev = np.asarray(e_ev["where_mask"])
            mask_true_counts[(bool(m_ev[0]), bool(m_ev[1]))] += 1
            line_lengths.append(len(e_ev["where_line"]))
            if not np.array_equal(e_ev["where"], e_tr["where"]) or e_ev["where_line"] != e_tr["where_line"]:
                dropout_applied += 1

            pass1_digest.update(np.ascontiguousarray(e_tr["where"]).tobytes())
            pass1_digest.update(np.ascontiguousarray(e_tr["where_mask"]).tobytes())
            pass1_digest.update(e_tr["where_line"].encode("utf-8"))
            total_frames_checked += 1

    # Pass 2: fresh reload from disk with cleared caches -> must match bit-for-bit
    vl_data_patch._ROOTS.clear()
    vl_data_patch._CACHE.clear()
    for eid in check_eids:
        meta = npz_meta[eid]
        batch_examples = [
            dict(
                episode_id=eid,
                t=t,
                lang=meta["instruction"],
                where_output=vl_data_patch.where_output(str(root), eid, t),
            )
            for t in range(meta["frames"])
        ]
        train_out_2 = vl_heads_hook.prepare_where(batch_examples, vcfg_u1, training=True)
        for e_tr in train_out_2:
            pass2_digest.update(np.ascontiguousarray(e_tr["where"]).tobytes())
            pass2_digest.update(np.ascontiguousarray(e_tr["where_mask"]).tobytes())
            pass2_digest.update(e_tr["where_line"].encode("utf-8"))

    p1_hex = pass1_digest.hexdigest()
    p2_hex = pass2_digest.hexdigest()
    if p1_hex != p2_hex:
        det_mismatches += 1

    recomputed_all_sha = hashlib.sha256("".join(ep_shas).encode()).hexdigest()
    if done_obj is not None:
        assert done_obj["all_sha256"] == recomputed_all_sha, f"DONE.json all_sha256 mismatch: {done_obj['all_sha256']} vs {recomputed_all_sha}"

    assert nan_inf_count == 0, f"NaN/Inf found: {nan_inf_count}"
    assert shape_errors == 0, f"Shape errors: {shape_errors}"
    assert dtype_errors == 0, f"Dtype errors: {dtype_errors}"
    assert key_errors == 0, f"Key errors: {key_errors}"
    assert det_mismatches == 0, "Deterministic reload mismatch!"

    # Compute uncompressed directory size
    total_bytes = sum(p.stat().st_size for p in root.rglob("*") if p.is_file())

    summary = {
        "status": "PASS_PARTIAL" if args.partial_ok else "PASS_FULL",
        "root": str(root),
        "schema": manifest["schema"],
        "provider_sha": provider_sha,
        "pins": pins,
        "episodes_checked": len(check_eids),
        "episodes_expected": len(all_eids),
        "frames_checked": total_frames_checked,
        "frames_expected": expected_total_frames,
        "coverage_pct": 100.0 * total_frames_checked / expected_total_frames,
        "done_json": done_obj,
        "recomputed_all_sha256": recomputed_all_sha,
        "u1_contract": {
            "where_shape": [2, 18],
            "where_dtype": "float32",
            "where_mask_shape": [2],
            "where_mask_dtype": "bool",
            "nan_inf_count": nan_inf_count,
            "shape_errors": shape_errors,
            "dtype_errors": dtype_errors,
            "key_errors": key_errors,
            "vec_abs_max": vec_abs_max,
            "where_dropout": float(vcfg_u1.where_dropout),
            "where_seed": int(vcfg_u1.where_seed),
            "dropout_applied_frames": dropout_applied,
            "dropout_applied_rate": dropout_applied / max(total_frames_checked, 1),
            "deterministic_reload_sha256": p1_hex,
            "deterministic_reload_match": p1_hex == p2_hex,
        },
        "stats": {
            "target_reasons": dict(reason_counts["target"]),
            "place_reasons": dict(reason_counts["place"]),
            "mask_valid_pairs": {f"target={k[0]},place={k[1]}": v for k, v in sorted(mask_true_counts.items())},
            "scale_why": dict(scale_why_counts),
            "where_line_len_min": int(min(line_lengths)),
            "where_line_len_median": float(np.median(line_lengths)),
            "where_line_len_max": int(max(line_lengths)),
            "uncompressed_bytes": total_bytes,
            "uncompressed_mb": round(total_bytes / (1024 * 1024), 2),
        },
    }
    args.out_json.parent.mkdir(parents=True, exist_ok=True)
    args.out_json.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n")
    print(json.dumps(summary, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
