#!/usr/bin/env bash
# Read-only time-limit projection for Orchard Stage-3 job s3_v12b_cov (178629, 1,000 steps, Slurm end 2026-12-01 19:59:50 EST).
# Reads ONLY the existing watchdog status file (logs/s3_v12b_cov_watch_status.txt); no ssh, no GCS, no Slurm call.
# Every 5 min appends one line to logs/s3_v12b_cov_projection.txt:
#   <MARGIN_OK|MARGIN_TIGHT|MARGIN_GONE> <now ET> step elapsed rate(last 100 steps) rate(whole run) projected last step (both rates)
#   projected job end (last step + EXPORT_MIN) and the margin to the limit under the SLOWER rate.
#   MARGIN_TIGHT = margin < 20 min; MARGIN_GONE = margin < 5 min or negative.
# Rates are wall-clock between watchdog polls (the step there comes from the 60 s GCS log mirror, so it lags by <= ~1-2 min;
# the projection is therefore slightly late, i.e. conservative). Whole-run rate starts at the first poll that showed step >= 1
# (excludes the ~12 min start-up). EXPORT_MIN default 8.0 = measured last-step -> job-end of 6.0-7.1 min (Stage-3 178221) and
# 6.5-7.5 min (Stage-2 178405), rounded up; see reports/receipt_s3_v12b_timelimit_guard.md.
# Stops (after one final line) when the status file shows WATCH_EXIT. Never acts on any job.
set -u
WS=/scratch/jjyeung/orch_home_distill/bluesky_20261128
STATUS="${STATUS:-${WS}/logs/s3_v12b_cov_watch_status.txt}"
OUT="${OUT:-${WS}/logs/s3_v12b_cov_projection.txt}"
LIMIT_ET="${LIMIT_ET:-2026-12-01 19:59:50 EST}"
EXPORT_MIN="${EXPORT_MIN:-8.0}"
TOTAL="${TOTAL_STEPS:-1000}"
INTERVAL="${INTERVAL:-300}"

project() {
  python3 -I - "$STATUS" "$LIMIT_ET" "$EXPORT_MIN" "$TOTAL" <<'PY'
import sys, re, time
from datetime import datetime, timezone, timedelta
status, limit_s, export_min, total = sys.argv[1], sys.argv[2], float(sys.argv[3]), int(sys.argv[4])
OFF = {"EST": -5, "EDT": -4}
def parse(ts):
    d, t, z = ts.split()
    return datetime.strptime(d + " " + t, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone(timedelta(hours=OFF.get(z, -5)))).timestamp()
ET = timezone(timedelta(hours=-5))
fmt = lambda e: datetime.fromtimestamp(e, ET).strftime("%H:%M")
limit = parse(limit_s)
now = time.time()
now_s = datetime.fromtimestamp(now, ET).strftime("%Y-%m-%d %H:%M:%S EST")
pts, el, exit_line = [], "?", ""
rx = re.compile(r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d E[SD]T) job=\S+ el=(\S+) .*?step=(\d+)/(\d+)")
try:
    lines = open(status, errors="replace").read().splitlines()
except Exception as e:
    print(f"MARGIN_GONE {now_s} status file unreadable ({e}); projection unavailable"); sys.exit(0)
for l in lines:
    m = rx.match(l)
    if m:
        pts.append((parse(m.group(1)), int(m.group(3)))); el = m.group(2)
    elif l.startswith("WATCH_EXIT"):
        exit_line = l
if not pts:
    print(f"MARGIN_GONE {now_s} no step lines in status file yet"); sys.exit(0)
t_now, s_now = pts[-1]
age = (now - t_now) / 60.0
first = next(((t, s) for t, s in pts if s >= 1), None)
tail = f"watch_age={age:.1f}min" + (" WATCHDOG_STALE(>12min)" if age > 12 else "")
if exit_line:
    tail += " | " + exit_line
if s_now >= total:
    t_done = next(t for t, s in pts if s >= total)          # first poll that showed the last step (upper bound)
    end = t_done + export_min * 60
    margin = (limit - end) / 60.0
    tag = "MARGIN_GONE" if margin < 5 else ("MARGIN_TIGHT" if margin < 20 else "MARGIN_OK")
    print(f"{tag} {now_s} step={s_now}/{total} el={el} TRAINING_DONE last_step_seen={fmt(t_done)} "
          f"end_proj={fmt(end)} (export {export_min:.1f} min) margin={margin:.1f}min to {fmt(limit)}:50 {tail}")
    sys.exit(0)
if first is None or s_now <= first[1] or t_now <= first[0]:
    print(f"MARGIN_TIGHT {now_s} step={s_now}/{total} el={el} rate not yet measurable {tail}"); sys.exit(0)
spm_all = (t_now - first[0]) / (s_now - first[1])
old = [p for p in pts if p[1] <= s_now - 100]
o = old[-1] if old else first
spm_100 = (t_now - o[0]) / max(1, s_now - o[1])
rem = total - s_now
last_100, last_all = t_now + rem * spm_100, t_now + rem * spm_all
end_100, end_all = last_100 + export_min * 60, last_all + export_min * 60
slow = max(spm_100, spm_all)
end_slow = max(end_100, end_all)
margin = (limit - end_slow) / 60.0
tag = "MARGIN_GONE" if margin < 5 else ("MARGIN_TIGHT" if margin < 20 else "MARGIN_OK")
need = (limit - export_min * 60 - t_now) / max(1, rem)      # s/step that would exactly use the limit
print(f"{tag} {now_s} step={s_now}/{total} el={el} rate100={spm_100:.1f}s/step(steps {o[1]}-{s_now}) "
      f"rate_all={spm_all:.1f}s/step(steps {first[1]}-{s_now}) last_step@100={fmt(last_100)} last_step@all={fmt(last_all)} "
      f"end@100={fmt(end_100)} end@all={fmt(end_all)} (export {export_min:.1f} min) "
      f"margin_slower={margin:.1f}min to {fmt(limit)}:50 break_even={need:.1f}s/step {tail}")
PY
}

if [ "${1:-loop}" = "once" ]; then project; exit 0; fi
while true; do
  line=$(project)
  printf '%s\n' "$line" >> "$OUT"
  if grep -q '^WATCH_EXIT' "$STATUS" 2>/dev/null; then
    printf '%s PROJECTION_EXIT watchdog reported WATCH_EXIT\n' "$(TZ=America/New_York date '+%F %T %Z')" >> "$OUT"
    exit 0
  fi
  sleep "$INTERVAL"
done
