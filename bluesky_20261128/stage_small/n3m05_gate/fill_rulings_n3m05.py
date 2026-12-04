"""Fill the two blanks of the proposed binding ruling from the user's decision line (lane spatial_v2_v11/n3m05_gate_prep).

usage: python3 -B stage/n3m05_gate/fill_rulings_n3m05.py
Reads logs/gate_v3/rulings.txt (read only). Refuses unless exactly one anchored USER_THIRD_LOOK_RULING line names n3m05's
weights sha256, no N3M05_NATIVE_BINDING_RULING or N3M05_NATIVE_CLAIM_RULING line exists yet, and the proposed binding ruling
names the current sha256 of stage/n3m05_gate/gate_v3t/FROZEN_MANIFEST_V3T.sha256. Then writes
stage/n3m05_gate/FINAL_RULINGS_N3M05.txt (line 1 binding with the user line's time and sha256 filled in, line 2 claim) and
prints the two append commands. It appends nothing itself.
"""
import hashlib
import re
import sys
from pathlib import Path

WS = Path("/scratch/jjyeung/orch_home_distill/bluesky_20261128")
SHA = "3c1d7039b7b026219d8d42d60a3caa86027a5ab5d8211f78186364cc3c0cb129"
D = WS / "stage/n3m05_gate"
rl = (WS / "logs/gate_v3/rulings.txt").read_text().splitlines()
ul = [l for l in rl if re.match(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} E[SD]T USER_THIRD_LOOK_RULING ", l)
      and l.endswith(f"authorises one third R1-dev reading, of n3m05 weights sha256 {SHA}, under GATE_V3.md unchanged")]
n_all = sum(1 for l in rl if re.match(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} E[SD]T USER_THIRD_LOOK_RULING ", l) and SHA in l)
if len(ul) != 1 or n_all != 1:
    sys.exit(f"REFUSED: {len(ul)} USER_THIRD_LOOK_RULING lines naming {SHA[:16]} in logs/gate_v3/rulings.txt (exactly one needed); "
             f"it must end with the affirmative phrase of stage/n3m05_gate/USER_THIRD_LOOK_RULING.template.txt")
if any(re.match(r"\S+ \S+ E[SD]T N3M05_NATIVE_(BINDING|CLAIM)_RULING ", l) for l in rl):
    sys.exit("REFUSED: an N3M05_NATIVE_BINDING_RULING or N3M05_NATIVE_CLAIM_RULING line already exists")
binding, claim = (D / "PROPOSED_RULINGS_N3M05.txt").read_text().splitlines()
ms = hashlib.sha256((D / "gate_v3t/FROZEN_MANIFEST_V3T.sha256").read_bytes()).hexdigest()
if binding.count("manifest sha256 ") != 1 or f"manifest sha256 {ms};" not in binding \
        or binding.count("@@USER_LINE_TIME@@") != 1 or binding.count("@@USER_LINE_SHA256@@") != 1 or "@@" in claim:
    sys.exit("REFUSED: the proposed binding ruling does not name the current v3t manifest exactly once or its two blanks are not "
             "each present once; re-run write_proposed_rulings_n3m05.py")
u = ul[0]
binding = binding.replace("@@USER_LINE_TIME@@", u[:23]).replace("@@USER_LINE_SHA256@@", hashlib.sha256(u.encode()).hexdigest())
assert "@@" not in binding
(D / "FINAL_RULINGS_N3M05.txt").write_text(binding + "\n" + claim + "\n")
print(f"user line: {u[:23]} sha256 {hashlib.sha256(u.encode()).hexdigest()}")
print(f"wrote {D / 'FINAL_RULINGS_N3M05.txt'} sha256 {hashlib.sha256((binding + chr(10) + claim + chr(10)).encode()).hexdigest()}")
print("append, in this order, each at a later second than the user line:")
for n in (1, 2):
    print(f"  printf '%s EST %s\\n' \"$(TZ=America/New_York date '+%F %T')\" \"$(sed -n {n}p {D / 'FINAL_RULINGS_N3M05.txt'})\" "
          f">> {WS / 'logs/gate_v3/rulings.txt'}")
