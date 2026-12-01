"""Rebuild the sealed eval code tar member-by-member, swapping in only the edited files (new size + mtime)."""
import io, sys, tarfile, time
sealed_tar, code_root, out_tar = sys.argv[1], sys.argv[2], sys.argv[3]
CHANGED = {"spatial_v2/eval_7bench_qa.py", "spatial_v2/orchard_eval_qa_launch.sh"}
now = int(time.time())
with tarfile.open(sealed_tar, "r:") as src:
    fmt = tarfile.PAX_FORMAT  # sealed tar has POSIX "ustar\0" "00" magic
    with tarfile.open(out_tar, "w:", format=fmt) as dst:
        for m in src.getmembers():
            if m.isfile():
                if m.name in CHANGED:
                    data = open(f"{code_root}/{m.name}", "rb").read()
                    m2 = src.getmember(m.name)
                    m2.size = len(data); m2.mtime = now
                    dst.addfile(m2, io.BytesIO(data))
                else:
                    dst.addfile(m, src.extractfile(m))
            else:
                dst.addfile(m)
print("ok", fmt)
