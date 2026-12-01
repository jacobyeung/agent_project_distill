"""Unit tests of gate_readout_v2_1.py rules that no reference reading exercises (addendum A2.2, A3.1-A3.2, A4.6).

SYNTHETIC inputs only: a stub arm whose parsed answers are set by the test (no prediction file, no scoring, no gold read
except the manifest's categories that t3() uses to group items). Prints one line per case and UNIT_TESTS_PASS or
UNIT_TESTS_FAIL. Usage: python3 -B -I test_v2_1_units.py
"""
import importlib.util
import sys

GV = "/scratch/jjyeung/orch_home_distill/bluesky_20261128/stage/gate_v2/gate_readout_v2_1.py"
spec = importlib.util.spec_from_file_location("gr21", GV)
G = importlib.util.module_from_spec(spec)
spec.loader.exec_module(G)
fails = 0


def check(name, got, want):
    global fails
    ok = got == want
    fails += 0 if ok else 1
    print(f"{'ok  ' if ok else 'FAIL'} {name}: got {got!r}, want {want!r}")


# A3.1-A3.2 outcome mapping
for hs, v3, v4, want in (([], "PASS", "PASS", 1), ([], "FAIL", "PASS", 2), ([], "PASS", "FAIL", 2), (["T4(i)"], "PASS", "PASS", 3),
                         (["T3"], "FAIL", "PENDING", 2), (["T4(ii)"], "PENDING", "PASS", 3), ([], "PENDING", "PASS", None),
                         ([], "INVALID", "PASS", None), ([], "PASS", "INVALID", None), (["T3"], "INVALID", "INVALID", 3)):
    check(f"A3 outcome hs={hs} T4(iii)={v3} T4(iv)={v4}", G.decide_outcome(hs, v3, v4)[0], want)

# A2.2 allowance: min(max(m, 2 SE), 9)
for m, se, want in ((3, 1.0, 3.0), (3, 2.0, 4.0), (2, 4.4, 8.8), (3, 5.2, 9.0), (4, 6.0, 9.0)):
    check(f"A2.2 allowance m={m} SE={se}", G.qa_allowance(m, se), want)

# A4.6 boundary on the 385 counting items: 57 answers of 0 pass (14.81%), 58 fail (15.06%); an unparsed answer counts too
E = G.load_scorer(G.DEFAULT_SCORER)
man = G.load_manifest(G.DEFAULT_MANIFEST)
cq = [q for q in man if man[q]["category"] == G.CAT["count"]]


class Stub:
    def __init__(self, n_zero, n_unparsed=0):
        self.parsed = {q: None for q in man}
        self.letter = {q: None for q in man if man[q].get("options")}
        self.oor = {q: None for q in man if man[q].get("options")}
        for i, q in enumerate(cq):
            self.parsed[q] = 0 if i < n_zero else (None if i < n_zero + n_unparsed else 2)


def none_check(arm):
    return [c for c in G.t3(arm, man, E) if c["id"] == "count_none"][0]["verdict"]


check("A4.6 57 zeros of 385", none_check(Stub(57)), "PASS")
check("A4.6 58 zeros of 385", none_check(Stub(58)), "FAIL")
check("A4.6 50 zeros + 8 unparsed", none_check(Stub(50, 8)), "FAIL")
check("A4.6 2.5 is outside every stratum", G.t3(type("S", (), {"parsed": {**Stub(0).parsed, **{q: 2.5 for q in cq[:58]}},
                                                                "letter": Stub(0).letter, "oor": Stub(0).oor})(), man, E)[4]["verdict"], "FAIL")
print("UNIT_TESTS_PASS" if fails == 0 else f"UNIT_TESTS_FAIL ({fails})")
sys.exit(1 if fails else 0)
