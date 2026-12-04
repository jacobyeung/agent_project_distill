"""Claim-path tests of the derived read-out stage/n3m05_gate/gate_v3t/gate_readout_v3t.py under native_ok(a) (lane
spatial_v2_v11/n3m05_gate_prep). Derived from stage/n3_gate/test_v3s_claim_paths.py (sha256 1a45ae006225803ecf0b1ad54fc713387843c01c461807c2d656c84d83d86d91): the same in-memory
constructed sets and receipts tar (nothing answer-bearing reaches disk), with the candidate's identity rewritten in memory to
n3m05's sha 3c1d7039..., label n3m05_native, --native-ruled and --constructed-test; the assertions check the merged-recipe
wording (MERGE_CLAIM_RULING), the four disclosures on every outcome path and inside both claim sentences, and that no
geometry sentence or geometry-sentence line is ever printed. Not part of FROZEN_MANIFEST_V3T.sha256.
Usage: python -B test_v3t_claim_paths.py <out_dir>
"""
import contextlib
import copy
import hashlib
import importlib.util
import io
import json
import sys
import tarfile
from pathlib import Path

WS = Path("/scratch/jjyeung/orch_home_distill/bluesky_20261128")
SG = WS / "stage/gate_v3"
N3 = "3c1d7039b7b026219d8d42d60a3caa86027a5ab5d8211f78186364cc3c0cb129"   # the candidate n3m05 (name kept from the v3s test)
LABEL = "n3m05_native"


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, str(path))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


G = load("gr3t_claimpaths", WS / "stage/n3m05_gate/gate_v3t/gate_readout_v3t.py")
M = load("mk3_claimpaths", SG / "make_constructed_v3.py")
OUT = Path(sys.argv[1])
OUT.mkdir(parents=True, exist_ok=True)
SETS = M.build()
E = G.load_scorer(G.DEFAULT_SCORER)
N = SETS["GOLD"]["expected"]["n_items"]
ROWS_SHA = "42678fed74853d5b40322536ffad2c766fbd49349efe88c32d56ae6805cd4792"
MICROS4 = ["lr2e-6_primary=52.83", "lr2e-6_secondary=48.85", "lr1e-5_primary=50.0", "lr1e-5_secondary=47.0"]
PIN2 = "1aaaf5c3104640d4567a2f818e4a194202295a9c43d4c475111841dd8c92be89"
passed = fails = 0

# ---- in-memory tars served to the read-out (test hook; replaces fetch_bytes for these keys only)
TARS = {}
_orig_fetch = G.fetch_bytes


def _fetch(uri):
    if uri in TARS:
        return TARS[uri]
    return _orig_fetch(uri)


G.fetch_bytes = _fetch


def check(name, got, want):
    global passed, fails
    ok = got == want
    passed += 1 if ok else 0
    fails += 0 if ok else 1
    print(f"{'ok  ' if ok else 'FAIL'} {name}: got {got!r}, want {want!r}")


def tables(rows):
    return {"r1_dev": E.aggregate(rows, macro_benchmarks=["r1_dev"])["r1_dev"]}


def reg(name, src="bundle", proto="bundle", hf_model_id="B1prime/b1prime_v1_lr2e-6"):
    key = f"mem:{name}|{src}|{proto}"
    G.MEM_PREDS[key] = (M.header(name, src, proto), SETS[name]["rows"])
    rc = M.receipt(name, src, proto, N, hf_model_id)
    rc["tables"] = tables(SETS[name]["rows"])
    G.MEM_RECEIPTS[key + "#receipt"] = rc
    return {"p": key, "r": key + "#receipt", "id": M.ident(name, src, proto), "set": name}


def B(name):
    return reg(name)


def P(name):
    return reg(name, "hf_baseline", "primary")


def S(name):
    return reg(name, "hf_baseline", "secondary")


def cand_tar(name, bkw=None):
    """The candidate's constructed set as an in-memory receipts tar under the N3 identity (one shard, ruled builder_kwargs)."""
    rows = SETS[name]["rows"]
    hdr = M.header(name, "bundle", "bundle")
    hdr["bundle_sha256"] = hdr["model_identity_sha256"] = N3
    jl = ("\n".join([json.dumps({"_header": hdr})] + [json.dumps(r, sort_keys=True) for r in rows]) + "\n").encode()
    mr = M.receipt(name, "bundle", "bundle", N)
    mr["model_identity_sha256"] = mr["bundle_sha256"] = N3
    mr["tables"] = tables(rows)
    mr["num_shards"] = 1
    mr["shard_receipts"] = ["receipt_shard00of01.json"]
    sr = {"kind": "eval_7bench_qa_shard", "shard_idx": 0, "num_shards": 1, "model_identity_sha256": N3,
          "bundle_sha256": N3, "full_item_set_sha256": mr["full_item_set_sha256"], "zero_tool": {"runtime_guard": True},
          "builder_kwargs": dict(bkw if bkw is not None else G.NATIVE_BKW),
          "preds_file": "preds_shard00of01.jsonl", "preds_sha256": hashlib.sha256(jl).hexdigest()}
    files = {"out/merged_preds.jsonl": jl, "out/merged_receipt.json": json.dumps(mr).encode(),
             "out/receipt_shard00of01.json": json.dumps(sr).encode(), "out/preds_shard00of01.jsonl": jl}
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tf_:
        for k, v in files.items():
            ti = tarfile.TarInfo(k)
            ti.size = len(v)
            tf_.addfile(ti, io.BytesIO(v))
    key = f"memtar:{name}|n3"
    TARS[key] = buf.getvalue()
    return {"tar": key, "id": N3, "set": name}


def verdict_files(sdir, cand_id, v11_id, geom="PASS", slot="PASS"):
    g, s = sdir / "geom_verdict.json", sdir / "slot_verdict.json"
    g.write_text(json.dumps({"kind": "gate_v2_1_geom_verdict", "verdict": geom, "candidate_bundle_sha256": cand_id,
                             "v11_bundle_sha256": v11_id, "reasons": [], "problems": [], "synthetic": True}))
    s.write_text(json.dumps({"kind": "gate_v2_slot_verdict", "verdict": slot, "candidate_bundle_sha256": cand_id,
                             "v11_bundle_sha256": v11_id, "problems": [], "synthetic": True, "candidate_drop_pp": 1.5,
                             "v11_drop_pp": 1.72}))
    return ["--geom-verdict", str(g), "--slot-verdict", str(s)]


def attestation(sdir):
    f = sdir / "attestation.json"
    f.write_text(json.dumps({"weights_sha256": N3, "qa_rows_sha256_stage2": ROWS_SHA, "qa_rows_sha256_stage3": ROWS_SHA,
                             "design_file": "SYNTHETIC", "design_sha256": "0" * 64,
                             "training_finished_et": "2026-12-03 12:26:13 EST", "attested_by": "test_v3t_claim_paths.py"}))
    return str(f)


def job_log(sdir, n, uri):
    f = sdir / f"job_{n}.log"
    f.write_text(f"B1P_STAGE_OK 2026-12-02T10:00:00Z elapsed_s=1 sha256={PIN2} shards=4 (SYNTHETIC)\n"
                 f"[2026-12-02T10:00:01Z] DONE: {uri}/merged_receipt.json (hf_baseline SYNTHETIC)\n")
    return str(f)


def run(sname, cand, v11, b0, b1p, micros=MICROS4, geom="PASS", slot="PASS", shards=1):
    sdir = OUT / sname
    sdir.mkdir(exist_ok=True)
    argv = ["gate_readout_v3t.py", "--constructed-test", "--native-ruled", "--candidate-tar", cand["tar"],
            "--candidate-sha", N3, "--candidate-label", LABEL, "--candidate-attestation", attestation(sdir),
            "--v11", v11["p"], "--v11-receipt", v11["r"]]
    if shards is not None:   # N3M05_NATIVE_BINDING_RULING (4): the shard count the registration note records
        argv += ["--native-shards", str(shards)]
    if b0 is not None:
        argv += ["--b0", b0["p"], "--b0-receipt", b0["r"]]
    for n, d in b1p.items():
        uri = f"gs://synthetic/{sname}/{n}"
        argv += ["--b1p", f"{n}={d['p']}", "--b1p-receipt", f"{n}={d['r']}", "--b1p-uri", f"{n}={uri}",
                 "--b1p-livelog", f"{n}={job_log(sdir, n, uri)}"]
    for m in micros:
        argv += ["--b1p-r0dev-micro", m]
    argv += verdict_files(sdir, N3, v11["id"], geom, slot)
    buf, rc = io.StringIO(), 0
    old = sys.argv
    sys.argv = argv
    try:
        with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
            G.main()
    except SystemExit as e:
        rc = 0 if e.code in (None, 0) else 1
        buf.write(f"\nSystemExit: {e.code}\n")
    except ValueError as e:   # a read-out stop on the candidate's tar (the shell sees a non-zero exit and labels the report)
        rc = 1
        buf.write(f"\nValueError: {e}\n")
    finally:
        sys.argv = old
    text = buf.getvalue()
    (sdir / "readout.md").write_text(text)
    return rc, text


def outcome_line(text):
    ls = [l for l in text.splitlines() if l.startswith("OUTCOME: ")]
    return ls[-1] if ls else ""


DISCLOSURES = ("- Third candidate (N3M05_NATIVE_BINDING_RULING; USER_THIRD_LOOK_RULING): this candidate is the third one",
               "- Merged recipe (MERGE_CLAIM_RULING): half of this checkpoint's language model is the matched control's own weights",
               "- Selected on development data: interpolation strength 0.5",
               "- Development rule fixed beforehand (N3M05_DEV_RULING): INCONCLUSIVE", "- Two readers:", "- Inference configuration:",
               "- Slot use (SLOT_REUSE_RULING): the development rule used", "- Room size on R0-dev:")
GENERIC_1S = "the geometry stages, as trained, improve question answering on R1-dev"
CLAIM = ("- Claim wording (V2.5, MERGE_CLAIM_RULING; N3M05_NATIVE_CLAIM_RULING), on R1-dev: one Spatial-V2 checkpoint, whose "
         "language model averages the Spatial-V2 and the matched-control weights")
TAIL_PHRASES = ("the third checkpoint read on R1-dev, read after two verdicts were known",
                "half of its language model is the matched control's own weights, so this is a comparison with one of its own two "
                "parents, not between independent models", "interpolation strength 0.5 was kept among three read on development data",
                "the development rule fixed beforehand was INCONCLUSIVE", "15.32% against a ceiling of 15.00%; the control reads 15.58%",
                "no sentence about the geometry stages or the geometry pathway")
PARENTS = ("e58af63c1efccd3ec880a541c1e109102a2cfb368a2401cbc31406c42b35c428", "1aaaf5c3104640d4567a2f818e4a194202295a9c43d4c475111841dd8c92be89")


def common(sname, rc, text, want_outcome):
    o = outcome_line(text)
    ls = text.splitlines()
    check(f"{sname}: exit code", rc, 0)
    check(f"{sname}: outcome labelled CONSTRUCTED TEST and is {want_outcome}",
          ("CONSTRUCTED TEST" in o, o.split("): ", 1)[-1].split(" ")[0] if "): " in o else o), (True, want_outcome))
    for d in DISCLOSURES:
        check(f"{sname}: disclosure line present: {d[:60]!r}", any(l.startswith(d) for l in ls), True)
    m = [l for l in ls if l.startswith(DISCLOSURES[1])]
    check(f"{sname}: the merged-recipe line names both parents' full sha256 and 'not between independent models'",
          bool(m) and all(p in m[0] for p in PARENTS) and "not between independent models" in m[0], True)
    check(f"{sname}: no line asserts the geometry claim, and no geometry-sentence line", 
          [l for l in ls if GENERIC_1S in l or l.startswith("- Geometry sentence")], [])
    check(f"{sname}: no frozen generic claim wording (V2.5) line", [l for l in ls if l.startswith("- Claim wording (V2.5):")], [])
    return o


def after_outcome(text, prefix):
    ls = text.splitlines()
    idx = [i for i, l in enumerate(ls) if l.startswith("OUTCOME: ")]
    return bool(idx) and any(l.startswith(prefix) for l in ls[idx[-1]:])


SCOPE = "- Merged-recipe scope (MERGE_CLAIM_RULING; N3M05_NATIVE_CLAIM_RULING)"
# (a) gold candidate against references that flip 10%: BEATS -> 1S
rc, t = run("A_gold_beats_1S", cand_tar("GOLD"), B("FLIP100"), S("FLIP100"), {"lr2e-6_primary": P("FLIP100")})
common("A", rc, t, "1S")
c1 = [l for l in t.splitlines() if l.startswith(CLAIM)]
check("A: one merged 1S claim line, 'is above the matched control on R1-dev', with and without room size",
      (len(c1), bool(c1) and "is above the matched control on R1-dev (" in c1[0] and "with and without room size" in c1[0]), (1, True))
for ph in TAIL_PHRASES:
    check(f"A: the 1S claim line carries {ph[:50]!r}", bool(c1) and ph in c1[0], True)
check("A: the 1S claim names both parents (16-hex prefixes)", bool(c1) and all(p[:16] in c1[0] for p in PARENTS), True)
check("A: Scope line after the OUTCOME", after_outcome(t, SCOPE), True)
check("A: no 1W wording on a 1S", any("no more than" in l and l.startswith(CLAIM) for l in t.splitlines()), False)
# (b) identical answers to B1': [0, 0] -> MATCHES with the 1-point wording -> 1W
rc, t = run("B_identical_1W", cand_tar("FLIP100"), B("FLIP120"), S("FLIP120"), {"lr2e-6_primary": P("FLIP100")})
common("B", rc, t, "1W")
w = [l for l in t.splitlines() if l.startswith(CLAIM)]
check("B: one merged 1W claim line with the one-sided 1-point bound", (len(w), bool(w) and "no more than 1 point below the matched control" in w[0]
                                                                        and "one-sided 97.5%" in w[0]), (1, True))
for ph in TAIL_PHRASES:
    check(f"B: the 1W claim line carries {ph[:50]!r}", bool(w) and ph in w[0], True)
check("B: never 'matches' or 'no cost' as a claim", bool(w) and " matches " not in w[0] and ("no cost" not in w[0] or "not 'no cost'" in w[0]), True)
check("B: Scope line after the OUTCOME", after_outcome(t, SCOPE), True)
# (c) 0.5 behind -> MATCHES -> 1W
rc, t = run("C_half_behind_1W", cand_tar("FLIP105"), B("FLIP120"), S("FLIP120"), {"lr2e-6_primary": P("FLIP100")})
common("C", rc, t, "1W")
w = [l for l in t.splitlines() if l.startswith(CLAIM)]
check("C: one merged 1W claim line with a one-sided 'no more than N point(s) below' bound",
      (len(w), bool(w) and ("no more than 1 point below" in w[0] or "no more than 2 points below" in w[0])), (1, True))
check("C: Scope line after the OUTCOME", after_outcome(t, SCOPE), True)
# (d1) 4 points behind: a LOSS -> 3; no claim line at all
rc, t = run("D1_loss_3", cand_tar("FLIP140"), B("FLIP160"), S("FLIP160"), {"lr2e-6_primary": P("FLIP100")})
common("D1", rc, t, "3")
check("D1: no claim wording and no Scope line on outcome 3",
      (any(l.startswith("- Claim wording") for l in t.splitlines()), any(l.startswith("- Merged-recipe scope") for l in t.splitlines())), (False, False))
# (d2) B1'-hi readings missing -> choice PENDING -> PENDING; disclosure still printed
rc, t = run("D2_pending", cand_tar("GOLD"), B("FLIP100"), S("FLIP100"), {"lr2e-6_primary": P("FLIP100")}, micros=MICROS4[:2])
common("D2", rc, t, "PENDING")
check("D2: no claim wording on PENDING", any(l.startswith("- Claim wording") for l in t.splitlines()), False)
# (d3) geometry FAIL -> 2 (BEATS on QA); no claim wording
rc, t = run("D3_geometry_fail_2", cand_tar("GOLD"), B("FLIP100"), S("FLIP100"), {"lr2e-6_primary": P("FLIP100")}, geom="FAIL")
common("D3", rc, t, "2")
check("D3: no claim wording on outcome 2", any(l.startswith("- Claim wording") for l in t.splitlines()), False)
# (e) the ruled-configuration check fires on a shard receipt without the switches (exit 3, never an outcome)
rc, t = run("E_bkw_off", cand_tar("GOLD", bkw={"num_views": 16}), B("FLIP100"), S("FLIP100"), {"lr2e-6_primary": P("FLIP100")})
check("E: a candidate tar without the ruled builder_kwargs stops with NATIVE_CONFIGURATION_MISMATCH and no OUTCOME",
      ("NATIVE_CONFIGURATION_MISMATCH" in t, outcome_line(t)), (True, ""))
# (f) the registration note's shard count must equal the receipts'
rc, t = run("F_four_shards_note", cand_tar("GOLD"), B("FLIP100"), S("FLIP100"), {"lr2e-6_primary": P("FLIP100")}, shards=4)
check("F: --native-shards 4 over a 1-shard tar stops with the shard-count message and no OUTCOME",
      ("not the 4 shard(s) the registration note records" in t, outcome_line(t)), (True, ""))
# (g) no shard count given: the read-out refuses as well
rc, t = run("G_no_shards_note", cand_tar("GOLD"), B("FLIP100"), S("FLIP100"), {"lr2e-6_primary": P("FLIP100")}, shards=None)
check("G: no --native-shards over a 1-shard tar stops and prints no OUTCOME", ("shard(s) the registration note records" in t, outcome_line(t)), (True, ""))
# (h) the no-QA path: the disclosures are printed there too
buf = __import__("io").StringIO()
old = sys.argv
sys.argv = ["gate_readout_v3t.py", "--constructed-test", "--native-ruled", "--no-qa", "constructed", "--candidate-sha", N3,
            "--candidate-label", LABEL]
try:
    with contextlib.redirect_stdout(buf):
        G.main()
except SystemExit:
    pass
finally:
    sys.argv = old
(OUT / "H_no_qa.md").write_text(buf.getvalue())
for d in DISCLOSURES[:4]:
    check(f"H (no-QA path): disclosure line present: {d[:60]!r}", any(l.startswith(d) for l in buf.getvalue().splitlines()), True)
print(f"CLAIM_PATH_TESTS_PASS {passed}" if fails == 0 else f"CLAIM_PATH_TESTS_FAIL ({fails} of {passed + fails})")
sys.exit(0 if fails == 0 else 1)
