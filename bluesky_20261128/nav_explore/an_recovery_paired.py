"""Lane nav_explore_1201, analysis 6b: PAIRED check of the wall-recovery shards' image pipeline.

Each recovery episode replays its source demonstration up to a branch point before perturbing it, so its first frames
show exactly the poses of the same steps in the demonstration shard. Comparing those frame pairs (same pose, same step)
separates the image pipeline from scene content: the diagnosis measured PSNR 29.9 dB for native 256 px renders vs
training frames and 44.9 dB for 512 px + training resize/JPEG.
Pass 1 (stdin = recovery tar stream): keep the first K pre-branch frames of every recovery episode (by source id).
Pass 2 (second file argument = path of a FIFO/stream of the 10% shard tar): decode the same steps of the same episodes.
Usage: python -I -B an_recovery_paired.py <recovery_tar_stream_path> <demo_tar_stream_path> [K]
"""
import io
import json
import math
import sys
import tarfile

import numpy as np
from PIL import Image

rec_path, demo_path = sys.argv[1], sys.argv[2]
K = int(sys.argv[3]) if len(sys.argv) > 3 else 3


def dec(jb, off, i):
    im = Image.open(io.BytesIO(jb[off[i]:off[i + 1]].tobytes())).convert("RGB")
    return np.asarray(im, dtype=np.uint8), im.size


def grad(a):
    g = a.astype(np.float32).mean(-1)
    return float((np.abs(np.diff(g, axis=1)).mean() + np.abs(np.diff(g, axis=0)).mean()) / 2)


rec = {}  # source episode id -> list of (step, frame)
index = None
with open(rec_path, "rb") as fh, tarfile.open(fileobj=fh, mode="r|") as tf:
    pending = {}
    for m in tf:
        if not m.isfile():
            continue
        base = m.name.rsplit("/", 1)[-1]
        if base == "index.json":
            index = json.loads(tf.extractfile(m).read().decode())
        elif base.endswith(".npz") and base.startswith("rec_"):
            z = np.load(io.BytesIO(tf.extractfile(m).read()), allow_pickle=False)
            tm = z["train_mask"]
            pre = [i for i in range(len(tm)) if not bool(tm[i])][:K]
            src = base[4:-4].rsplit("_", 1)[0]
            pending[src] = [(i, dec(z["jpeg_bytes"], z["jpeg_offsets"], i)) for i in pre]
    rec = pending
print(f"recovery episodes read: {len(rec)}; index source ids: {len(index['episodes']) if index else 'n/a'}")
pairs = []
with open(demo_path, "rb") as fh, tarfile.open(fileobj=fh, mode="r|") as tf:
    for m in tf:
        if not m.isfile():
            continue
        base = m.name.rsplit("/", 1)[-1]
        if base.startswith("ep_") and base.endswith(".npz") and base[3:-4] in rec:
            z = np.load(io.BytesIO(tf.extractfile(m).read()), allow_pickle=False)
            for i, (fr, size) in rec[base[3:-4]]:
                d, dsize = dec(z["jpeg_bytes"], z["jpeg_offsets"], i)
                if d.shape != fr.shape:
                    continue
                mse = float(np.mean((d.astype(np.float32) - fr.astype(np.float32)) ** 2))
                pairs.append((10 * math.log10(255.0 ** 2 / max(mse, 1e-6)), grad(fr), grad(d), size, dsize))
if not pairs:
    print("no paired frames found")
    sys.exit(1)
ps = np.array([p[0] for p in pairs])
gr = np.array([p[1] for p in pairs])
gd = np.array([p[2] for p in pairs])
print(f"paired frames {len(pairs)} (same episode, same step, same pose): PSNR recovery vs demonstration median {np.median(ps):.1f} dB "
      f"(p10 {np.percentile(ps, 10):.1f}, p90 {np.percentile(ps, 90):.1f}); texture statistic recovery {np.median(gr):.2f} vs "
      f"demonstration {np.median(gd):.2f} (paired median ratio {np.median(gr / np.maximum(gd, 1e-6)):.3f}); stored sizes "
      f"recovery {sorted({p[3] for p in pairs})} demonstration {sorted({p[4] for p in pairs})}")
print("reference (diagnosis E2): native 256 px render vs training frame 29.9 dB; 512 px + training resize/JPEG 44.9 dB")
