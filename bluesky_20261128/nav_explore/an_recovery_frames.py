"""Lane nav_explore_1201, analysis 6: were the wall-recovery shards rendered through the same image pipeline as the
demonstration shards? Streams the recovery tar (stdin, already zstd-decoded), reads index.json and the first N
episode npz files in memory (nothing extracted), decodes their stored JPEG frames and reports stored size and a texture
statistic (mean absolute gradient after decoding to 256 px, the statistic the diagnosis used: native 256 px render 6.05,
training pipeline 5.60). Compares with the demonstration frames in a local shard dir.
Usage: zstd -dc rec.tar.zst | python -I -B an_recovery_frames.py <demo_shard_dir> [N]
"""
import io
import json
import sys
import tarfile
from pathlib import Path

import numpy as np
from PIL import Image

demo_dir = Path(sys.argv[1])
N = int(sys.argv[2]) if len(sys.argv) > 2 else 40


def grad_stat(img256):
    a = np.asarray(img256, dtype=np.float32).mean(-1)
    gx = np.abs(np.diff(a, axis=1)).mean()
    gy = np.abs(np.diff(a, axis=0)).mean()
    return float(gx + gy) / 2.0


def frames_of(npz_bytes_or_path, max_frames=6):
    z = np.load(io.BytesIO(npz_bytes_or_path) if isinstance(npz_bytes_or_path, bytes) else npz_bytes_or_path,
                allow_pickle=False)
    jb, off = z["jpeg_bytes"], z["jpeg_offsets"]
    tm = z["train_mask"] if "train_mask" in z.files else None
    out = []
    n = len(off) - 1
    picks = list(range(n)) if tm is None else [i for i in range(n) if bool(tm[i])]
    for i in picks[:max_frames]:
        im = Image.open(io.BytesIO(jb[off[i]:off[i + 1]].tobytes())).convert("RGB")
        size = im.size
        if size != (256, 256):
            im = im.resize((256, 256), resample=Image.BILINEAR)
        out.append((size, grad_stat(im)))
    return out


rec = []
index = None
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as tf:
    for m in tf:
        if not m.isfile():
            continue
        base = m.name.rsplit("/", 1)[-1]
        if base == "index.json":
            index = json.loads(tf.extractfile(m).read().decode())
        elif base.endswith(".npz") and len(rec) < N:
            rec.extend(frames_of(tf.extractfile(m).read()))
if index is not None:
    print("recovery index header:", {k: v for k, v in index.items() if k != "episodes"})
sizes = sorted({s for s, _ in rec})
print(f"recovery labelled frames read: {len(rec)}; stored sizes {sizes}; grad stat median {np.median([g for _, g in rec]):.2f}")
demo = []
for p in sorted((demo_dir / "episodes").glob("*.npz")):
    demo.extend(frames_of(p, max_frames=12))
print(f"demonstration frames: {len(demo)}; stored sizes {sorted({s for s, _ in demo})}; grad stat median {np.median([g for _, g in demo]):.2f}")
