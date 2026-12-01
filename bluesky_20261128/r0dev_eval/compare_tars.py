import difflib, hashlib, json, sys, tarfile
a = tarfile.open(sys.argv[1]); b = tarfile.open(sys.argv[2])
ma = {m.name: m for m in a.getmembers()}; mb = {m.name: m for m in b.getmembers()}
rep = {"only_in_sealed": sorted(set(ma) - set(mb)), "only_in_new": sorted(set(mb) - set(ma)), "members": len(ma), "differ": {}}
assert [m.name for m in a.getmembers()] == [m.name for m in b.getmembers()], "member order differs"
for n in ma:
    x, y = ma[n], mb[n]
    meta = {k: (getattr(x, k), getattr(y, k)) for k in ("mode", "uid", "gid", "uname", "gname", "type", "size", "mtime", "linkname") if getattr(x, k) != getattr(y, k)}
    dx = a.extractfile(x).read() if x.isfile() else b""; dy = b.extractfile(y).read() if y.isfile() else b""
    if meta or dx != dy:
        diff = list(difflib.unified_diff(dx.decode().splitlines(), dy.decode().splitlines(), lineterm="", n=0))
        rep["differ"][n] = {"meta": {k: list(v) for k, v in meta.items()},
                            "removed_lines": [l for l in diff if l.startswith("-") and not l.startswith("---")],
                            "added_lines": [l for l in diff if l.startswith("+") and not l.startswith("+++")]}
print(json.dumps(rep, indent=1))
