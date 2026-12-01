import hashlib, json, os, sys
root = sys.argv[1]
need = [l.strip() for l in open(sys.argv[2]) if l.strip().startswith("frames/")]
mans = {}
out = {"n_needed": len(need), "missing": [], "bad_sha": [], "manifest_sha": {}}
for p in need:
    _, ds, scene, fn = p.split("/")
    if scene not in mans:
        mp = os.path.join(root, "out/frame_manifests", scene + ".json")
        b = open(mp, "rb").read()
        out["manifest_sha"][f"{ds}/{scene}"] = hashlib.sha256(b).hexdigest()
        mans[scene] = json.loads(b)["frames"]
    fp = os.path.join(root, p)
    if not os.path.isfile(fp):
        out["missing"].append(p); continue
    h = hashlib.sha256(open(fp, "rb").read()).hexdigest()
    if mans[scene].get(str(int(fn[:-4]))) != h:
        out["bad_sha"].append(p)
tot = sum(os.path.getsize(os.path.join(root, p)) for p in need if os.path.isfile(os.path.join(root, p)))
out["bytes"] = tot
json.dump(out, open(sys.argv[3], "w"), indent=1, sort_keys=True)
print(json.dumps({k: (len(v) if isinstance(v, (list, dict)) else v) for k, v in out.items()}))
