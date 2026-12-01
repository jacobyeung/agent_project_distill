"""nav_v5t checker: reads the trace_case.py and parity_bar_test.py outputs under <T> and asserts the expected outcomes.
Prints one OK line per check and NAV_V5T_TESTS_PASS at the end (exit 1 on the first failure).
Usage: python -B check_trace.py <T>
"""
import json
import sys
from pathlib import Path

T = Path(sys.argv[1])
VOLATILE = ("elapsed_s",)  # wall-clock only


def fail(msg):
    print("FAIL:", msg)
    sys.exit(1)


def ok(msg):
    print("OK", msg)


def case(name):
    return json.loads((T / "out" / name / "result.json").read_text())


def rows(name):
    p = T / "out" / name / "eval_out" / "episodes.jsonl"
    if not p.is_file():
        p = T / "out" / name / "eval_out" / "w0_episodes.jsonl"
    return {json.loads(l)["episode_id"]: json.loads(l) for l in p.read_text().splitlines() if l.strip()}


def stable(r, drop=()):
    return json.dumps({k: v for k, v in r.items() if k not in VOLATILE + tuple(drop)}, sort_keys=True)


def trace_log(res, ep):
    return [x for x in res["policy_log"] if x["ep"] == ep and x["phase"] == "trace"]


# ---- 1. parity bar ---------------------------------------------------------------------------------------------
def parity(v):
    lines = [json.loads(l) for l in (T / f"parity_{v}.log").read_text().splitlines() if l.startswith("{")]
    return lines[0]["thresholds"], {l["case"]: l for l in lines[1:]}


th_new, pn = parity("new")
th_orig, po = parity("orig")
if th_new["move"] != 0.92 or th_orig["move"] != 0.97:
    fail(f"move bars new {th_new['move']} orig {th_orig['move']}")
if {k: v for k, v in th_new.items() if k != "move"} != {k: v for k, v in th_orig.items() if k != "move"}:
    fail(f"other parity bars changed: {th_new} vs {th_orig}")
want_new = {"agree_0.9623_106f": True, "agree_0.90_100f": False, "agree_0.9195_87f": False, "agree_0.9200_100f": True,
            "psnr_37.9_agree_1.0": False, "psnr_38.0_agree_1.0": True, "defect_0.829_29.9dB": False}
for c, w in want_new.items():
    if pn[c]["pass"] is not w:
        fail(f"parity new {c}: pass={pn[c]['pass']} want {w} ({pn[c]})")
if po["agree_0.9623_106f"]["pass"] is not False or po["agree_0.9623_106f"]["failed"] != ["move_agreement"]:
    fail(f"parity orig 0.9623 should fail on move agreement only: {po['agree_0.9623_106f']}")
if pn["psnr_37.9_agree_1.0"]["failed"] != ["psnr_median_db"] or pn["agree_0.90_100f"]["failed"] != ["move_agreement"]:
    fail("parity new: wrong failed criteria")
ok(f"parity bar: new move bar 0.92 (other bars unchanged {th_new}); 0.9623 PASS, 0.92 PASS, 0.9195 FAIL, 0.90 FAIL, "
   f"PSNR 37.9 FAIL, PSNR 38.0 PASS, defect FAIL; v5b fails 0.9623 on move agreement")

# ---- 2. unaffected episodes byte-identical to v5b --------------------------------------------------------------
bn, bo = case("base_new"), case("base_orig")
if bn["status"] != "ok" or bo["status"] != "ok":
    fail(f"base runs: {bn['status']} {bn.get('error')} / {bo['status']} {bo.get('error')}")
order = bn["ordered_ids"]
Rn, Ro = rows("base_new"), rows("base_orig")
if sorted(Rn) != sorted(Ro) or len(Rn) != 7:
    fail("base episode sets differ")
for e in order:
    if json.dumps(Rn[e]["stop_trace"]) != json.dumps(Ro[e]["stop_trace"]):
        fail(f"stop_trace differs v5t vs v5b on {e}")
    if stable(Rn[e]) != stable(Ro[e]):
        fail(f"row differs v5t vs v5b on {e}")
    if "trace_blank_end_last_valid_step" in Rn[e]:
        fail(f"unaffected row flagged {e}")
lines_n = [stable(json.loads(l)) for l in (T / "out/base_new/eval_out/episodes.jsonl").read_text().splitlines()]
lines_o = [stable(json.loads(l)) for l in (T / "out/base_orig/eval_out/episodes.jsonl").read_text().splitlines()]
if lines_n != lines_o:
    fail("merged episodes.jsonl differ (beyond elapsed_s)")
if [x["md5"] for x in bn["policy_log"]] != [x["md5"] for x in bo["policy_log"]]:
    fail("policy saw different frames v5t vs v5b")
for res, v in ((bn, "new"), (bo, "orig")):
    pcs = res["summary"]["parity_checks"]
    if not (len(pcs) == 1 and pcs[0]["pass"] is True and pcs[0]["episodes"] == 4):
        fail(f"base {v} parity: {pcs}")
if bn["summary"]["parity_checks"][0]["thresholds"]["move_agreement"] != 0.92:
    fail("v5t parity record does not carry the 0.92 bar")
if bn["summary"]["trace_blank_end_count"] != 0 or bn["summary"]["trace_blank_end_episodes"] != []:
    fail(f"base new blank-end summary {bn['summary']}")
n_steps = sum(len(Rn[e]["stop_trace"]) for e in order)
ok(f"no blank frame: 7 episodes ({n_steps} traced steps), every stop_trace byte-identical and every row identical "
   f"except elapsed_s, v5t vs v5b; same frames shown; parity 4 episodes PASS in both; summary blank-end count 0")


def check_prefix(name, ep, last_valid, base_rows, res):
    R = rows(name)
    r, b = R[ep], base_rows[ep]
    n = last_valid + 1
    if r.get("trace_blank_end_last_valid_step") != last_valid:
        fail(f"{name} {ep}: flag {r.get('trace_blank_end_last_valid_step')} want {last_valid}")
    if len(r["stop_trace"]) != n or r["steps"] != n or len(r["v5_actions"]) != n or len(r["v5_blocked_forward"]) != n:
        fail(f"{name} {ep}: lengths trace {len(r['stop_trace'])} steps {r['steps']} want {n}")
    if json.dumps(r["stop_trace"]) != json.dumps(b["stop_trace"][:n]):
        fail(f"{name} {ep}: earlier traced steps changed")
    if r["v5_actions"] != b["v5_actions"][:n] or r["v5_blocked_forward"] != b["v5_blocked_forward"][:n]:
        fail(f"{name} {ep}: earlier actions changed")
    if abs(float(r["NE"]) - float(b["stop_trace"][last_valid][3])) > 1e-9 or abs(float(r["TL"]) - float(b["stop_trace"][last_valid][4])) > 1e-6 \
            or r["OSR"] != float(min(float(t[3]) for t in b["stop_trace"][:n]) < 3.0):
        fail(f"{name} {ep}: row NE/TL/OSR not at the last valid state: NE {r['NE']} TL {r['TL']} OSR {r['OSR']} vs trace "
             f"{b['stop_trace'][last_valid][3]} {b['stop_trace'][last_valid][4]}")
    tl = trace_log(res, ep)
    if len(tl) != n or [x["md5"] for x in tl] != [x["md5"] for x in trace_log(bn, ep)][:n]:
        fail(f"{name} {ep}: policy saw {len(tl)} frames / different frames")
    return R


# ---- 3. one blank-ended episode --------------------------------------------------------------------------------
for name in ("blank_new", "blank1_new"):
    res = case(name)
    if res["status"] != "ok":
        fail(f"{name} raised: {res.get('error')}")
    ep = order[1]
    R = check_prefix(name, ep, 11, Rn, res)
    for e in order:
        if e != ep and stable(R[e]) != stable(Rn[e]):
            fail(f"{name}: unaffected episode {e} changed")
    if any(x["blank"] for x in res["policy_log"]):
        fail(f"{name}: the policy was shown a blank frame")
    s = res["summary"]
    if s["trace_blank_end_count"] != 1 or s["trace_blank_end_episodes"] != [ep] or s["num_episodes"] != 7:
        fail(f"{name}: summary {s}")
    if res["worker_meta"]["trace_blank_end_episodes"] != [ep]:
        fail(f"{name}: worker meta {res['worker_meta']}")
    if s["no_model_rule"]["n_episodes"] != 7:
        fail(f"{name}: walk rule over {s['no_model_rule']['n_episodes']} episodes")
    ok(f"{name}: episode {ep} ends at step 11 (12 traced steps, flag 11; row NE/TL/OSR at that state), earlier steps and actions identical to the "
       f"unaffected run, blank frame never shown, other 6 episodes unchanged, kept and scored (7 episodes), summary count 1")
bo2 = case("blank_orig")
if bo2["status"] != "raised" or "3 consecutive steps" not in bo2["error"]:
    fail(f"blank_orig should abort the job: {bo2['status']} {bo2.get('error')}")
ok(f"blank_orig (v5b, persistent blank): job aborts as before: {bo2['error'][:110]}")
b1o = case("blank1_orig")
if b1o["status"] != "ok" or not any(x["blank"] for x in b1o["policy_log"]):
    fail("blank1_orig: v5b should continue and show the single blank frame to the policy")
ok("blank1_orig (v5b, one transient blank frame): v5b shows it to the policy and continues; v5t ends the trace at step 11")

# ---- 4. five blank episodes complete; six abort ----------------------------------------------------------------
res = case("five_new")
if res["status"] != "ok" or res["summary"]["trace_blank_end_count"] != 5:
    fail(f"five_new: {res['status']} {res.get('error')} {res.get('summary')}")
for k, first in enumerate((5, 6, 7, 8, 9)):
    check_prefix("five_new", order[k], first - 1, Rn, res)
ok("five_new: 5 blank-ended episodes in one job: job completes, each ends at its last valid step, count 5")
res = case("six_new")
if res["status"] != "raised" or "6 trace episodes ended on an all-black frame" not in res["error"] \
        or "renderer is broken" not in res["error"]:
    fail(f"six_new should abort: {res['status']} {res.get('error')}")
ok(f"six_new: the 6th blank-ended episode aborts the job: {res['error'][:90]}")

# ---- 5. blank first frame aborts -------------------------------------------------------------------------------
res = case("reset_new")
if res["status"] != "raised" or "at episode reset" not in res["error"]:
    fail(f"reset_new should abort: {res['status']} {res.get('error')}")
ok(f"reset_new: blank first frame aborts the job: {res['error'][:90]}")

# ---- 6. blank frame after the last action (never shown): trace identical, flagged -------------------------------
res = case("last_new")
if res["status"] != "ok":
    fail(f"last_new raised: {res.get('error')}")
R = rows("last_new")
e3 = order[3]
if json.dumps(R[e3]["stop_trace"]) != json.dumps(Rn[e3]["stop_trace"]) or R[e3].get("trace_blank_end_last_valid_step") != 39:
    fail(f"last_new {e3}: trace changed or flag wrong {R[e3].get('trace_blank_end_last_valid_step')}")
nav_keys = ("NE", "OSR", "TL", "SR", "SPL", "nDTW", "SDTW", "min_dist_to_goal_m")
if stable(R[e3], drop=("trace_blank_end_last_valid_step",) + nav_keys) != stable(Rn[e3], drop=nav_keys):
    fail(f"last_new {e3}: row changed beyond the flag and the navrun endpoint metrics")
if R[e3]["v5_actions"] != Rn[e3]["v5_actions"] or abs(float(R[e3]["NE"]) - float(Rn[e3]["stop_trace"][39][3])) > 1e-9:
    fail(f"last_new {e3}: actions changed or NE not at state 39")
last_act = ("stop", "forward", "turn_left", "turn_right")[Rn[e3]["v5_actions"][-1]]
ok(f"last_new: blank frame after the final action (never shown): trace, actions and walk-rule outcome identical, episode "
   f"flagged (39) and counted; row navrun metrics taken at state 39 (final action was {last_act}: NE "
   f"{R[e3]['NE']:.4f} vs v5b-style {Rn[e3]['NE']:.4f})")
# ---- 7. per-job cap applies over all shards at the merge (2 workers x 3 blank-ended episodes) -------------------
res = case("merge6_new")
if res["status"] != "raised" or "MERGE_FAILED" not in res["error"] or "6 trace episodes" not in res["error"]:
    fail(f"merge6_new should fail at the merge: {res['status']} {res.get('error')}")
ok(f"merge6_new: 3 + 3 blank-ended episodes on two shards: each worker completes, the merge refuses: {res['error'][:80]}")
res = case("merge4_new")
if res["status"] != "ok" or res["summary"]["trace_blank_end_count"] != 4:
    fail(f"merge4_new: {res['status']} {res.get('error')} {res.get('summary')}")
ok("merge4_new: 2 + 2 blank-ended episodes on two shards: merge completes, summary count 4")
print("NAV_V5T_TESTS_PASS")
