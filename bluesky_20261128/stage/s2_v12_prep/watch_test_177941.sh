#!/usr/bin/env bash
# Read-only watchdog for Orchard Stage-2 job s2_v12_lm (job 178405, submitted HELD).
# Adapted from s2_v11_full1000_watch.sh.
# Usage: s2_v12_lm_watch.sh once   -> one poll, print the status line
#        s2_v12_lm_watch.sh loop   -> poll on the cadence below, append to STATUS, end with WATCH_EXIT when the job ends
# Cadence: every 5 min while held/pending; every 1 min for the first 30 min of RUNNING; then every 5 min;
#          every 1 min while any ALARM is active.
# Alarms never stop the watch and never act on the job. Memory alarms use PROCESS memory (rank-0 host+child RSS) only:
# the cgroup figure rises ~41 GiB at each 250-step save from file cache (harmless, seen in s2_v11) and is reported only.
# Never cancels, holds, releases, resubmits or deletes anything. One short `ssh orchard` per poll; GCS reads only.
set -u
JOB="${JOB:-178405}"
EXPECT_QA_ROWS="${EXPECT_QA_ROWS:-7289}"
EXPECT_E05_URI="gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/e05_v2_all_verified.jsonl"
STALL_S="${STALL_S:-900}"
FIRST_STEP_S="${FIRST_STEP_S:-2400}"
PROC_MEM_LIMIT="${PROC_MEM_LIMIT:-64}"
LIVE="gs://cmu-gpucloud-jjyeung/orchard_live_logs/s2_v11_full1000/job_${JOB}"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
D=/scratch/jjyeung/orch_home_distill/bluesky_20261128/watch/s2_v12_lm_state_test177941
STATUS=/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/s2_v12_lm_watch_status.txt
mkdir -p "$D"
P=/project/community/jjyeung
REMOTE="sacct -j ${JOB} -X -n -P -o State,Elapsed,NodeList,ExitCode | head -1; \
squeue -j ${JOB} -h -o 'SQ=%T|%r' 2>/dev/null; \
echo FILL=\$(df --output=pcent /project/community | tail -1 | tr -d ' %'); \
echo SHARDS=\$(ls ${P}/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a/ 2>/dev/null | grep -c 'safetensors\$'); \
for f in ${P}/gcloud ${P}/45e92888780e/envs/e_sv/bin/python ${P}/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a/config.json; do [ -e \$f ] || echo MISSING=\$f; done"

poll() {
  local now_et now_s r ssh_rc
  now_et=$(TZ=America/New_York date '+%F %T %Z'); now_s=$(date +%s)
  r=$(timeout 60 ssh -o BatchMode=yes -o ConnectTimeout=20 orchard "$REMOTE" 2>/dev/null); ssh_rc=$?
  timeout 60 "$G" storage cat "${LIVE}.out" > "$D/out.txt" 2>/dev/null || true
  timeout 60 "$G" storage cat "${LIVE}.err" > "$D/err.txt" 2>/dev/null || true
  python3 -I - "$D" "$now_s" "$now_et" "$ssh_rc" "$STALL_S" "$FIRST_STEP_S" "$PROC_MEM_LIMIT" "$EXPECT_QA_ROWS" "$EXPECT_E05_URI" "$r" <<'PY'
import sys, re, json, os
d, now_s, now_et, ssh_rc = sys.argv[1], int(sys.argv[2]), sys.argv[3], int(sys.argv[4])
stall_s, first_step_s, proc_lim, exp_rows, exp_uri, r = int(sys.argv[5]), int(sys.argv[6]), float(sys.argv[7]), int(sys.argv[8]), sys.argv[9], sys.argv[10]
st_path = os.path.join(d, "state.json")
try: st = json.load(open(st_path))
except Exception: st = {}
state = elapsed = node = exitc = "?"; sq = ""
fill = shards = "?"; missing = []
for l in [l for l in r.splitlines() if l.strip()]:
    if l.startswith("FILL="): fill = l[5:]
    elif l.startswith("SHARDS="): shards = l[7:]
    elif l.startswith("MISSING="): missing.append(l[8:])
    elif l.startswith("SQ="): sq = l[3:]
    elif "|" in l and state == "?":
        p = l.split("|"); state, elapsed, node, exitc = (p + ["?"] * 4)[:4]
rd = lambda n: open(os.path.join(d, n), errors="replace").read() if os.path.exists(os.path.join(d, n)) else ""
out, err = rd("out.txt"), rd("err.txt")
steps = re.findall(r"\[step (\d+)/(\d+)\]([^\n]*)", out)
step = int(steps[-1][0]) if steps else 0
lm = re.findall(r"lm=([-\d.]+)", steps[-1][2]) if steps else []
lm_s = f"lm={lm[0]}" if lm else "lm=n/a"
mems = re.findall(r"\[step (\d+)/\d+\][^\n]*host_rss=([\d.]+) child_rss=([\d.]+) cgroup=([\d.]+) GiB epoch=(\d+)", out)
peak = re.findall(r"peak=([\d.]+) GiB", out)
if mems:
    ms, h, c, g, ep = mems[-1]; h, c, g = float(h), float(c), float(g)
    mem = f"procmem@{int(ms)}={h+c:.1f}GiB cgroup={g:.1f}GiB(file-cache incl.) ep={ep}"
else:
    h = c = g = 0.0; mem = "procmem=n/a"
vram = f"peakVRAM={max(float(x) for x in peak):.2f}GiB" if peak else "peakVRAM=n/a"
jr = re.findall(r"\[Stage-2 Join Receipt\] (\{[^\n]*\})", out)
alarms = []
if jr:
    try:
        j = json.loads(jr[-1]); qa = int(j.get("e05_matched_rows", -1))
        data = f"startup qa_rows={qa} (expect {exp_rows}) qa_caps={j.get('e05_matched_captures')} k1={j.get('k1_captures')} hab={j.get('hab_clips')} dyn4d={j.get('dyn4d_clips')}"
        if qa != exp_rows: alarms.append(f"QA rows {qa} != {exp_rows}")
    except Exception:
        data = "startup=unparsed"
else:
    data = "startup=n/a"
staged = re.findall(r"Staging E05 traces (\S+) ->", out)
if staged and staged[-1] != exp_uri: alarms.append(f"staged E05 URI {staged[-1]} != expected")
# step-rate bookkeeping
if step != st.get("step"):
    if st.get("step") is not None and st.get("t") and step > st["step"]:
        st["rate"] = round((step - st["step"]) / max(1e-9, (now_s - st["t"]) / 60.0), 3)
    st["step"], st["t"] = step, now_s
st.setdefault("t", now_s)
if ssh_rc == 0 and state != "?" and state != st.get("state"):
    st["state"], st["t"] = state, now_s
    if state == "RUNNING": st["run_t0"] = now_s
st["ssh_fail"] = 0 if ssh_rc == 0 else st.get("ssh_fail", 0) + 1
if ssh_rc == 0 and shards.isdigit(): st.setdefault("shards_base", int(shards))
m = re.findall(r"(?:Traceback|FATAL|OOM|Killed|out of memory|oom-kill|[A-Za-z]+Error)[^\n]{0,120}", err[-20000:] + out[-20000:])
if m: alarms.append("errsig=" + m[-1][:160])
if state == "RUNNING":
    quiet = now_s - st["t"]
    if step == 0 and quiet > first_step_s: alarms.append(f"no first step {quiet//60} min after RUNNING")
    elif step > 0 and quiet > stall_s: alarms.append(f"no new step for {quiet//60} min (last {step})")
if h + c > proc_lim: alarms.append(f"process memory {h+c:.1f} GiB > {proc_lim} GiB")
if missing: alarms.append("project files missing: " + ",".join(missing))
if ssh_rc == 0 and shards.isdigit() and int(shards) < st.get("shards_base", 0): alarms.append("B0 shards lost")
if st["ssh_fail"] >= 2: alarms.append("ssh orchard failed twice in a row")
rate = st.get("rate")
spm = f"{rate:.2f}step/min ({60.0/rate:.1f}s/step)" if rate else "rate=n/a"
line = (f"{now_et} job={state}{('/' + sq) if sq else ''} el={elapsed} node={node} step={step}/1000 {spm} {lm_s} {mem} {vram} "
        f"{data} fill=/project/community {fill}%" + (f" ssh_rc={ssh_rc}" if ssh_rc else ""))
running_first30 = state == "RUNNING" and st.get("run_t0") and now_s - st["run_t0"] < 1800
st["next"] = 60 if (alarms or running_first30) else 300
json.dump(st, open(st_path, "w"))
print(line)
for a in alarms: print(f"ALARM {now_et} {a}")
if ssh_rc == 0 and state not in ("?", "RUNNING", "PENDING", "REQUEUED", "CONFIGURING", "SUSPENDED", "COMPLETING"):
    print(f"WATCH_EXIT {now_et} sacct_state={state} exit={exitc} elapsed={elapsed} last_step={step}")
PY
}

case "${1:-once}" in
  once) poll ;;
  loop)
    while true; do
      res=$(poll); printf '%s\n' "$res" >> "$STATUS"
      if printf '%s\n' "$res" | grep -q '^WATCH_EXIT'; then exit 0; fi
      nxt=$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get("next",300))' "$D/state.json" 2>/dev/null || echo 300)
      sleep "${nxt:-300}"
    done ;;
esac
