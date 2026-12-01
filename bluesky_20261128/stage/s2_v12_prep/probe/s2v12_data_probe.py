"""CPU-only Stage-2 data-path probe for s2_v12_lm (no model is loaded).

Uses the Stage-2 loader's own classes and functions from the sha256-verified code tar
(spatial_v2_code_v11.tar.zst, f22c174e...) on the exact staged inputs the launcher builds.

argv: DATA_ROOT E05_JSONL TOKENIZER_DIR CODE_ROOT EXPECT_ROWS
"""
import collections
import hashlib
import json
import sys
import time
from pathlib import Path

import numpy as np
import torch

from spatial_v2.stage2_data import (
    Stage2SpatialDataset,
    encode_e05_student_qa,
    format_frame_index_prompt,
)

data = Path(sys.argv[1])
e05 = Path(sys.argv[2])
tok_dir = Path(sys.argv[3])
code_root = Path(sys.argv[4])
expect_rows = int(sys.argv[5])
t0 = time.time()


def say(msg):
    print(msg, flush=True)


cfg = json.loads((tok_dir / "config.json").read_text())
vocab = int(cfg.get("text_config", cfg).get("vocab_size"))

# Same constructor arguments as train_stage2.py:1462-1481 with the launcher's settings for s2_v11_full1000
# (NUM_VIEWS=16 GRID 20x20 SEQ_LEN=512 SEED=17 --random-subsample USE_GAUGE_TWINS=0 + stage1b mask dir).
ds = Stage2SpatialDataset(
    split="train",
    num_views=16,
    grid_h=20,
    grid_w=20,
    max_seq_len=512,
    vocab_size=vocab,
    manifest_path=data / "manifest_train_clean.json",
    frames_root=data / "frames",
    excl_dir=data / "exclusions",
    gt_root=data / "gt",
    e05_jsonl=str(e05),
    random_subsample=True,
    seed=17,
    tokenizer_path=str(tok_dir),
    allow_surrogate_tokenizer=False,
    use_gauge_twins=False,
    stage1b_mask_dir=data / "stage1b_mask_targets",
)
js = ds.join_stats
say(f"S2V12_INIT_S {time.time() - t0:.1f}")
say(f"S2V12_SPLIT {json.dumps(getattr(ds, 'split_summary', {}))}")
say(f"S2V12_JOIN {json.dumps(js)}")
# load_clean_e05_traces ran Stage2RoomExclusionGuard.assert_room_allowed_for_train on every row (fail-closed raise);
# reaching here means zero guard hits.
say(
    f"S2V12_GUARD rows_checked={len(ds.e05_rows)} hits=0 expected_exclusion_sha256={ds.guard.expected_e05_exclusion_sha256}"
)

# dev_twins: the 30 scenes of manifests/dev_twins_30_scenes.txt plus every capture sharing a room with them
# (the same rule as Stage-3's exclude_same_room).
dt_file = code_root / "spatial_v2" / "manifests" / "dev_twins_30_scenes.txt"
dt = sorted({ln.split("#", 1)[0].strip() for ln in dt_file.read_text().splitlines() if ln.split("#", 1)[0].strip()})
rec_by = {r.canonical: r for r in ds.records}
dt_rooms = {rec_by[s].room for s in dt if s in rec_by}
dt_caps = sorted(r.canonical for r in ds.records if r.canonical in set(dt) or r.room in dt_rooms)
n_dt_rows = 0
for row in ds.e05_rows:
    s = str(row.get("canonical_capture", row.get("canonical_scene", row.get("canonical", "")))).strip()
    rec = rec_by.get(s)
    if s in set(dt) or (rec is not None and rec.room in dt_rooms):
        n_dt_rows += 1
say(
    f"S2V12_DEVTWINS scenes={len(dt)} in_split={sum(s in rec_by for s in dt)} captures_incl_siblings={len(dt_caps)} "
    f"siblings={[c for c in dt_caps if c not in set(dt)]} rows_on_devtwins={n_dt_rows}"
)

startup = {
    "k1_captures": len(ds),
    "e05_matched_rows": int(js.get("matched", 0)),
    "e05_matched_captures": int(js.get("matched_captures", 0)),
    "qmg_mask_k1_matched_captures": int(ds.stage1b_mask_stats.get("k1_matched_captures", 0)),
    "qmg_mask_k1_matched_rows": int(ds.stage1b_mask_stats.get("k1_matched_rows", 0)),
}
say(f"S2V12_EXPECT_STARTUP {json.dumps(startup)}")

# Every verified row: contact frames selectable (valid pose/depth) and the student QA encodes at SEQ_LEN=512
# with the sampled frame line, reject_truncated_answer=True (as __getitem__ does).
fam_of = {}
by_fam = collections.defaultdict(list)
n_sel_fail = 0
n_enc_fail = 0
max_len = 0
enc_fail_examples = []
valid_cache = {}
for scene, lst in ds.verified_e05_v2_by_scene.items():
    rec = rec_by[scene]
    if scene not in valid_cache:
        with np.load(rec.gt_path, allow_pickle=False) as z:
            K_all = z["K_frames"] if "K_frames" in z.files else np.broadcast_to(z["K"], (32, 3, 3)).copy()
            c2w = z["c2w"]
            valid = z["valid"].astype(bool)
        valid_cache[scene] = valid & np.isfinite(c2w).all(axis=(1, 2)) & np.isfinite(K_all).all(axis=(1, 2))
    vj = valid_cache[scene]
    for j, (row, cf0) in enumerate(lst):
        fam = str(row.get("task_family"))
        fam_of[row["row_id"]] = fam
        by_fam[fam].append((hashlib.sha256(str(row["row_id"]).encode()).hexdigest(), scene, j))
        try:
            sel = ds._select_indices_with_contact_frames(scene, vj, cf0)
        except ValueError as exc:
            n_sel_fail += 1
            if len(enc_fail_examples) < 5:
                enc_fail_examples.append(("select", row["row_id"], str(exc)[:160]))
            continue
        try:
            enc = encode_e05_student_qa(
                prompt=format_frame_index_prompt(str(row["prompt"]), sel.tolist()),
                canonical_answer=str(row["gt_solver"]["canonical_answer"]),
                tokenizer=ds.tokenizer,
                max_seq_len=512,
                vocab_size=vocab,
                allow_surrogate_tokenizer=False,
                reject_truncated_answer=True,
            )
            max_len = max(max_len, int(enc.attention_mask.sum().item()))
        except Exception as exc:  # noqa: BLE001
            n_enc_fail += 1
            if len(enc_fail_examples) < 5:
                enc_fail_examples.append(("encode", row["row_id"], f"{type(exc).__name__}: {str(exc)[:160]}"))
say(
    f"S2V12_ALLROWS verified={sum(len(v) for v in ds.verified_e05_v2_by_scene.values())} "
    f"contact_select_fail={n_sel_fail} encode_fail={n_enc_fail} max_tokens={max_len} examples={enc_fail_examples}"
)
say(f"S2V12_FAMILIES {json.dumps({k: len(v) for k, v in sorted(by_fam.items())})}")

# Build real training examples through Stage2SpatialDataset.__getitem__ for 4 rows per family
# (lowest sha256(row_id) first); set_epoch pins the capture's candidate pointer to that row.
idx_of = {r.canonical: i for i, r in enumerate(ds.records)}
tok = ds.tokenizer
fam_ok = {}
bad = []
for fam, items in sorted(by_fam.items()):
    items = sorted(items)[:4]
    ok = 0
    for _, scene, j in items:
        idx = idx_of[scene]
        n = len(ds.verified_e05_v2_by_scene[scene])
        ds.set_epoch((j - idx) % n)
        row = ds.verified_e05_v2_by_scene[scene][j][0]
        try:
            it = ds[idx]
            lbl = it["labels"]
            sup = [int(t) for t, l in zip(it["input_ids"].tolist(), lbl.tolist()) if l != -100]
            dec = tok.decode(sup, skip_special_tokens=False)
            want = f"<answer>{str(row['gt_solver']['canonical_answer']).strip()}</answer>"
            checks = {
                "has_lm_target": bool(it["has_lm_target"]),
                "answer": dec.startswith(want),
                "ids512": tuple(it["input_ids"].shape) == (512,),
                "rgb_qwen": tuple(it["rgb_qwen"].shape)[0] == 16 and bool(torch.isfinite(it["rgb_qwen"]).all()),
                "rgb_da3": bool(torch.isfinite(it["rgb_da3"]).all()),
                "depth": bool(torch.isfinite(it["depth_gt"]).all()),
            }
            if all(checks.values()):
                ok += 1
            else:
                bad.append((fam, row["row_id"], checks, dec[:80]))
        except Exception as exc:  # noqa: BLE001
            bad.append((fam, row["row_id"], f"{type(exc).__name__}: {str(exc)[:200]}"))
    fam_ok[fam] = f"{ok}/{len(items)}"
    say(f"S2V12_BUILD family={fam} built_ok={ok}/{len(items)}")
ds.set_epoch(0)
say(f"S2V12_BUILD_BAD {bad}")

ok_all = (
    len(ds.e05_rows) == expect_rows
    and int(js.get("matched", -1)) == expect_rows
    and int(js.get("rejected", -1)) == 0
    and n_dt_rows == 0
    and n_sel_fail == 0
    and n_enc_fail == 0
    and not bad
    and all(v.split("/")[0] == v.split("/")[1] and v != "0/0" for v in fam_ok.values())
)
say(f"S2V12_ELAPSED_S {time.time() - t0:.1f}")
if ok_all:
    say(f"S2V12_DATA_OK rows={int(js['matched'])}")
else:
    say(f"S2V12_DATA_FAIL rows={int(js.get('matched', 0))}")
    sys.exit(3)
