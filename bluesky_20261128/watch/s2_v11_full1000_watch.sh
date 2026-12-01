#!/usr/bin/env bash
# Read-only watchdog for Orchard Stage-2 job s2_v11_full1000.
# Usage: s2_v11_full1000_watch.sh once   -> one poll, print the status line
#        s2_v11_full1000_watch.sh loop   -> poll every INTERVAL s, append to STATUS, exit on a stop condition
# Never cancels, resubmits or deletes anything. One short `ssh orchard` per poll; GCS reads only.
set -u
JOB="${JOB:-177941}"
INTERVAL="${INTERVAL:-300}"
STALL_S="${STALL_S:-900}"
MEM_LIMIT="${MEM_LIMIT:-350}"
LIVE="gs://cmu-gpucloud-jjyeung/orchard_live_logs/s2_v11_full1000/job_${JOB}"
G=/scratch/jjyeung/gcloud_local/gcloud_orchard.sh
D=/scratch/jjyeung/orch_home_distill/bluesky_20261128/watch/s2_v11_full1000_state
STATUS=/scratch/jjyeung/orch_home_distill/bluesky_20261128/logs/s2_v11_full1000_watch_status.txt
mkdir -p "$D"
P=/project/community/jjyeung
REMOTE="sacct -j ${JOB} -X -n -P -o State,Elapsed,NodeList,ExitCode | head -1; \
echo FILL=\$(df --output=pcent /project/community | tail -1 | tr -d ' %'); \
echo TOP=\$(ls ${P} | wc -l); \
echo SHARDS=\$(ls ${P}/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a/ 2>/dev/null | grep -c 'safetensors\$'); \
for f in ${P}/gcloud ${P}/45e92888780e/envs/e_sv/bin/python ${P}/45e92888780e/py ${P}/cache/hf/hub/models--Qwen--Qwen3.5-9B/snapshots/c202236235762e1c871ad0ccb60c8ee5ba337b9a/config.json; do [ -e \$f ] || echo MISSING=\$f; done"

poll() {
  local now_et now_s r out err ssh_rc
  now_et=$(TZ=America/New_York date '+%F %T %Z'); now_s=$(date +%s)
  r=$(timeout 60 ssh -o BatchMode=yes -o ConnectTimeout=20 orchard "$REMOTE" 2>/dev/null); ssh_rc=$?
  timeout 60 "$G" storage cat "${LIVE}.out" > "$D/out.txt" 2>/dev/null || true
  timeout 60 "$G" storage cat "${LIVE}.err" > "$D/err.txt" 2>/dev/null || true
  python3 -I - "$D" "$now_s" "$now_et" "$ssh_rc" "$STALL_S" "$MEM_LIMIT" "$r" <<'PY'
import sys, re, json, os
d, now_s, now_et, ssh_rc, stall_s, mem_limit, r = sys.argv[1], int(sys.argv[2]), sys.argv[3], int(sys.argv[4]), int(sys.argv[5]), float(sys.argv[6]), sys.argv[7]
st_path = os.path.join(d, "state.json")
try: st = json.load(open(st_path))
except Exception: st = {}
lines = [l for l in r.splitlines() if l.strip()]
state = elapsed = node = exitc = "?"
fill = top = shards = "?"; missing = []
for l in lines:
    if l.startswith("FILL="): fill = l[5:]
    elif l.startswith("TOP="): top = l[4:]
    elif l.startswith("SHARDS="): shards = l[7:]
    elif l.startswith("MISSING="): missing.append(l[8:])
    elif "|" in l and state == "?":
        p = l.split("|"); state, elapsed, node, exitc = (p + ["?"] * 4)[:4]
out = open(os.path.join(d, "out.txt"), errors="replace").read() if os.path.exists(os.path.join(d, "out.txt")) else ""
err = open(os.path.join(d, "err.txt"), errors="replace").read() if os.path.exists(os.path.join(d, "err.txt")) else ""
steps = re.findall(r"\[step (\d+)/(\d+)\][^\n]*", out)
step = int(steps[-1][0]) if steps else 0
mems = re.findall(r"\[step (\d+)/\d+\][^\n]*host_rss=([\d.]+) child_rss=([\d.]+) cgroup=([\d.]+) GiB epoch=(\d+)", out)
peak = re.findall(r"peak=([\d.]+) GiB", out)
if mems:
    ms, h, c, g, ep = mems[-1]; h, c, g = float(h), float(c), float(g)
    mem = f"mem@{int(ms)} host+child={h+c:.1f} cgroup={g:.1f}GiB ep={ep}"
else:
    h = c = g = 0.0; mem = "mem=n/a"
vram = f"peakVRAM={peak[-1]}GiB" if peak else ""
if step != st.get("step"):
    if st.get("step") is not None and st.get("t") and step > st["step"]:
        rate = (step - st["step"]) / max(1e-9, (now_s - st["t"]) / 60.0)
        st["rate"] = round(rate, 2)
    st["step"], st["t"] = step, now_s
st.setdefault("start", now_s)
if ssh_rc == 0 and state != "?" and state != st.get("state"):
    st["state"], st["t"] = state, now_s  # restart the stall clock when the job changes state (e.g. PENDING -> RUNNING)
if ssh_rc == 0 and top not in ("?", ""):
    st.setdefault("top_base", int(top)); st.setdefault("shards_base", int(shards) if shards.isdigit() else 0)
st["ssh_fail"] = 0 if ssh_rc == 0 else st.get("ssh_fail", 0) + 1
errtail = ""
m = re.findall(r"(?:Traceback|FATAL|OOM|Killed|out of memory|oom-kill|[A-Za-z]+Error)[^\n]{0,120}", err[-20000:] + out[-20000:])
if m: errtail = "errsig=" + m[-1]
rate = st.get("rate")
spm = f"{rate:.2f}step/min ({60.0/rate:.1f}s/step)" if rate else "rate=n/a"
line = (f"{now_et} job={state} el={elapsed} node={node} step={step}/1000 {spm} {mem} {vram} "
        f"fill=/project/community {fill}% top={top} shards={shards}" + (f" MISSING={','.join(missing)}" if missing else "") +
        (f" ssh_rc={ssh_rc}" if ssh_rc else "") + (f" {errtail[:160]}" if errtail else ""))
reason = ""
if ssh_rc == 0 and state not in ("?", "RUNNING", "PENDING", "REQUEUED", "CONFIGURING"):
    reason = f"job ended state={state} exit={exitc}"
elif now_s - st["t"] > stall_s and state in ("RUNNING", "?"):
    reason = f"no new step for {(now_s - st['t'])//60} min (last step {step})"
elif max(h + c, g) > mem_limit:
    reason = f"memory {max(h+c, g):.1f} GiB > {mem_limit} GiB"
elif missing or (ssh_rc == 0 and top.isdigit() and int(top) < st.get("top_base", 0)) or (ssh_rc == 0 and shards.isdigit() and int(shards) < st.get("shards_base", 0)):
    reason = "project directory lost files"
elif st["ssh_fail"] >= 2:
    reason = "ssh orchard failed twice in a row"
json.dump(st, open(st_path, "w"))
print(line)
if reason: print(f"WATCH_EXIT {now_et} {reason}")
PY
}

case "${1:-once}" in
  once) poll ;;
  loop)
    while true; do
      res=$(poll); printf '%s\n' "$res" >> "$STATUS"
      if printf '%s\n' "$res" | grep -q '^WATCH_EXIT'; then exit 0; fi
      sleep "$INTERVAL"
    done ;;
esac
