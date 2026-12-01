"""Stream a tar (stdin, already zstd-decoded) and save the first member whose name ends with the given suffix; stop
reading right after it (the upstream pipe closes). Writes only the named output file.
Usage: ... | python -I -B extract_train_json.py <suffix> <out_file>
"""
import sys
import tarfile

suffix, out = sys.argv[1], sys.argv[2]
with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as tf:
    for m in tf:
        if m.isfile() and m.name.endswith(suffix):
            data = tf.extractfile(m).read()
            open(out, "wb").write(data)
            print(f"saved {m.name} ({len(data)} bytes) -> {out}")
            sys.exit(0)
print("not found")
sys.exit(1)
