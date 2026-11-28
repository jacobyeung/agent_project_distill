#!/usr/bin/env python3
"""Rate-limited stdin/file streamer for Trinity outbound internet compliance (<= 4 MB/s)."""
import sys
import time
from pathlib import Path

path = Path(sys.argv[1])
mbps = float(sys.argv[2]) if len(sys.argv) > 2 else 4.0
chunk_size = 256 * 1024  # 256 KiB
sent = 0
t0 = time.monotonic()

with path.open("rb") as f:
    out = sys.stdout.buffer
    while True:
        buf = f.read(chunk_size)
        if not buf:
            break
        out.write(buf)
        out.flush()
        sent += len(buf)
        target = (sent / 1e6) / mbps
        dt = time.monotonic() - t0
        if target > dt:
            time.sleep(target - dt)
