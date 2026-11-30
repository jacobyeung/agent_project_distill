"""Tests for the portable, 4-GPU-shardable closed-loop Habitat evaluator and its Orchard launcher.

Everything runs on CPU with no Habitat, no GPU and no network:
  - a fake `navrun` tree (deterministic kinematic sim, fake `habitat_sim`/`quaternion` modules),
  - a fake policy worker speaking the real `IPC_JSON:` protocol over the real memmap buffer,
  - real `nav_policy_worker.py` cold loads of tiny exported N0-style and Spatial-V2 bundles,
  - the real `orchard_eval_nav_launch.sh` against a fake `gcloud`, fake `nav_habitat024` and fake `e_sv` pythons,
  - the real `spatial_v2/orchard_submit_gcs.sh` in `ORCH_SUBMIT_DRY_RUN=1` mode.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path
from typing import Dict, List, Optional

import numpy as np
import pytest

WORK_DIR = Path(__file__).resolve().parent
REPO_ROOT = WORK_DIR.parent
EVAL_PY = WORK_DIR / "eval_nav_closed_loop.py"
LAUNCHER = WORK_DIR / "orchard_eval_nav_launch.sh"
SUBMIT = REPO_ROOT / "spatial_v2" / "orchard_submit_gcs.sh"

sys.path.insert(0, str(WORK_DIR))
import eval_nav_closed_loop as evm  # noqa: E402

SCENES = ["sceneA", "sceneB", "sceneC"]
N_EPISODES = 7
SPLIT = "val_unseen_600_s0"

# ----------------------------------------------------------------------------- fake trees

FAKE_PATHS = """from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / 'out'
INPUTS = ROOT.parent / 'navrun_inputs'
R2R = INPUTS / 'refs/r2r_vlnce/R2R_VLNCE_v1-3'
SCENES = INPUTS / 'scenes/mp3d'
"""

FAKE_EPISODES = """import gzip, json
from dataclasses import dataclass, field
from pathlib import Path

@dataclass
class Episode:
    episode_id: str
    trajectory_id: str
    scene_id: str
    start_position: list
    start_rotation: list
    goals: list
    instruction: str
    reference_path: list

    @property
    def scene(self):
        return Path(self.scene_id).stem

    @property
    def goal(self):
        return self.goals[0]['position']

def load_episodes(path):
    with gzip.open(str(path), 'rt', encoding='utf-8') as f:
        data = json.load(f)
    return [Episode(str(d['episode_id']), str(d['trajectory_id']), d['scene_id'], d['start_position'],
                    d['start_rotation'], d['goals'], d['instruction']['instruction_text'], d['reference_path'])
            for d in data['episodes']]
"""

FAKE_CONFIG = """from dataclasses import dataclass

@dataclass(frozen=True)
class Config:
    step_cap: int = 500
    rgb_px: int = 512
    hfov_deg: float = 90.0
    render: bool = False
    seed: int = 0
"""

FAKE_METRICS = """import numpy as np

def metrics(path, reference, distances, shortest, stopped, radius=3.0, dtw='fast'):
    ne = float(distances[-1])
    tl = float(sum(np.linalg.norm(np.asarray(b) - np.asarray(a)) for a, b in zip(path[:-1], path[1:])))
    sr = 1.0 if (stopped and ne <= radius) else 0.0
    spl = sr * shortest / max(shortest, tl, 1e-6)
    osr = 1.0 if min(distances) <= radius else 0.0
    ndtw = float(np.exp(-ne / 10.0))
    return {'SR': sr, 'SPL': spl, 'OSR': osr, 'NE': ne, 'TL': tl, 'nDTW': ndtw, 'SDTW': sr * ndtw}

def aggregate(results):
    keys = ('NE', 'SR', 'SPL', 'OSR', 'TL', 'nDTW', 'SDTW')
    return dict(n=len(results), **{k: float(np.mean([r[k] for r in results if r.get(k) is not None]))
                                 if any(r.get(k) is not None for r in results) else None for k in keys})
"""

FAKE_SIM = """import math, os
import numpy as np
from .paths import SCENES

class Environment:
    def __init__(self, config=None, scenes=SCENES):
        import habitat_sim as hs
        self.hs, self.config, self.scenes, self.scene = hs, config, scenes, None
        self.gpu_device_id = None

    def _load(self, scene):
        if scene == self.scene:
            return
        if not (self.scenes / scene / (scene + '.navmesh')).is_file():
            raise FileNotFoundError(scene)
        sc = self.hs.SimulatorConfiguration()
        cvd = [x for x in os.environ.get('CUDA_VISIBLE_DEVICES', '').split(',') if x]
        if os.environ.get('FAKE_EGL_HONORS_CVD') == '1' and sc.gpu_device_id >= max(len(cvd), 1):
            raise RuntimeError('fake EGL: no device %d among %s' % (sc.gpu_device_id, cvd))
        self.gpu_device_id = sc.gpu_device_id
        self.scene = scene

    def reset(self, episode):
        self._load(episode.scene)
        self.episode, self.stopped, self.steps = episode, False, 0
        self._pos = np.asarray(episode.start_position, dtype=float)
        self._heading = 0.0
        self.positions = [self.position]
        return self.frame()

    @property
    def position(self):
        return self._pos.copy()

    @property
    def heading(self):
        return self._heading

    def frame(self):
        rng = np.random.default_rng(1000 * self.steps + int(self.episode.episode_id))
        px = int(self.config.rgb_px)
        return rng.integers(0, 255, size=(px, px, 3), dtype=np.uint8)

    def step(self, action):
        if self.stopped or self.steps >= self.config.step_cap:
            return self.frame()
        self.steps += 1
        if action == 'stop':
            self.stopped = True
        elif action == 'forward':
            if (self.steps + int(self.episode.episode_id)) % 4 != 0:  # every 4th forward hits a wall
                self._pos = self._pos + 0.25 * np.array([-math.sin(self._heading), 0.0, -math.cos(self._heading)])
        elif action == 'turn_left':
            self._heading += math.radians(15)
        else:
            self._heading -= math.radians(15)
        self.positions.append(self.position)
        return self.frame()

    def distance(self, point=None, goal=None):
        g = np.asarray(self.episode.goal if goal is None else goal, dtype=float)
        p = self.position if point is None else np.asarray(point, dtype=float)
        return float(np.linalg.norm(p - g))

    def close(self):
        self.scene = None
"""

FAKE_HABITAT_SIM = """__version__ = '0.2.4-fake'

class SimulatorConfiguration:
    def __init__(self):
        self.gpu_device_id = 0
"""

FAKE_WORKER = r'''"""Fake policy worker: real IPC_JSON protocol + real memmap reads, deterministic actions."""
import argparse, hashlib, json, math, os, sys, time
import numpy as np

def emit(p):
    sys.stdout.write("IPC_JSON:" + json.dumps(p) + "\n"); sys.stdout.flush()

ap = argparse.ArgumentParser()
ap.add_argument("--shm-path", required=True)
ap.add_argument("--image-size", type=int, default=256)
args, _ = ap.parse_known_args()
cvd = os.environ.get("CUDA_VISIBLE_DEVICES", "")
log = os.environ.get("FAKE_WORKER_LOG")
if log:
    with open(log, "a") as f:
        f.write(f"WORKER_START t={time.time():.4f} cvd={cvd} pid={os.getpid()} argv={' '.join(sys.argv[1:])}\n")
if os.environ.get("FAKE_WORKER_FAIL_GPU", "") == cvd and cvd:
    sys.stderr.write("fake worker: injected cold-load failure\n"); sys.exit(1)
time.sleep(float(os.environ.get("FAKE_WORKER_LOAD_SLEEP", "0")))
buf = np.memmap(args.shm_path, dtype=np.uint8, mode="r", shape=(args.image_size, args.image_size, 3))
emit({"ready": True, "arm": "FAKE", "backbone_type": "fake", "verified_fp32_count": 72, "image_size": args.image_size,
      "bundle_format": "fake", "da3_metric_exported": None, "cvd": cvd, "load_s": 0.0})
instr, step = "", 0
for raw in sys.stdin:
    req = json.loads(raw)
    if req["cmd"] == "quit":
        emit({"ok": True, "event": "quit"}); break
    if req["cmd"] == "reset":
        instr, step = req["instruction"], 0; emit({"ok": True}); continue
    time.sleep(float(os.environ.get("FAKE_WORKER_STEP_SLEEP", "0")))
    frame_sum = int(np.asarray(buf, dtype=np.int64).sum())
    assert frame_sum > 0, "memmap RGB buffer is empty"
    h = int(hashlib.sha256(f"{instr}|{step}".encode()).hexdigest(), 16)
    stop_at = 3 + int(hashlib.sha256(instr.encode()).hexdigest(), 16) % 6
    act = 0 if step >= stop_at else (1 if h % 3 else 2 + h % 2)
    logits = [0.0, 0.0, 0.0, 0.0]; logits[act] = 2.0
    if os.environ.get("FAKE_WORKER_NAN") == "1":
        logits[1] = float("nan")
    ex = [math.exp(x) for x in logits]; probs = [x / sum(ex) for x in ex]
    emit({"action_id": act, "action_logits": logits, "action_probs": probs, "aux_polar": [0.7, 0.0, 1.0],
          "policy_ms": round(1.0 + (h % 97) / 10.0, 3), "stop_prob": probs[0]})
    step += 1
'''


def _ids() -> List[str]:
    return [str(100 + i) for i in range(N_EPISODES)]


def build_fake_assets(root: Path) -> Dict[str, Path]:
    """Fake `nav_eval_assets/{navrun,navrun_inputs}` + split manifest + fake worker."""
    navrun = root / "navrun"
    pkg = navrun / "navrun"
    pkg.mkdir(parents=True, exist_ok=True)
    (pkg / "__init__.py").write_text("", encoding="utf-8")
    for name, src in (("paths", FAKE_PATHS), ("episodes", FAKE_EPISODES), ("config", FAKE_CONFIG),
                      ("metrics", FAKE_METRICS), ("sim", FAKE_SIM)):
        (pkg / f"{name}.py").write_text(src, encoding="utf-8")
    inputs = root / "navrun_inputs"
    eps = []
    for i, eid in enumerate(_ids()):
        sc = SCENES[i % len(SCENES)]
        eps.append(
            {
                "episode_id": eid,
                "trajectory_id": str(5000 + i),
                "scene_id": f"mp3d/{sc}/{sc}.glb",
                "start_position": [0.0, 0.0, 0.0],
                "start_rotation": [0.0, 0.0, 0.0, 1.0],
                "goals": [{"position": [0.0, 0.0, -1.0 - 0.25 * i]}],
                "instruction": {"instruction_text": f"walk to goal {eid}"},
                "reference_path": [[0.0, 0.0, 0.0], [0.0, 0.0, -1.0 - 0.25 * i]],
            }
        )
    raw = inputs / "refs/r2r_vlnce/R2R_VLNCE_v1-3/val_unseen/val_unseen.json.gz"
    raw.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(str(raw), "wt", encoding="utf-8") as f:
        json.dump({"episodes": eps}, f)
    for sc in SCENES:
        d = inputs / "scenes/mp3d" / sc
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{sc}.navmesh").write_bytes(b"navmesh")
        (d / f"{sc}.glb").write_bytes(b"glb")
    site = root / "fake_site"
    (site / "habitat_sim").mkdir(parents=True, exist_ok=True)
    (site / "habitat_sim" / "__init__.py").write_text(FAKE_HABITAT_SIM, encoding="utf-8")
    (site / "quaternion.py").write_text("", encoding="utf-8")
    try:
        import scipy  # noqa: F401
    except ImportError:
        (site / "scipy.py").write_text("", encoding="utf-8")
    manifest = root / "manifest.json"
    ids = _ids()
    manifest.write_text(
        json.dumps(
            {
                "splits": {
                    SPLIT: {
                        "role": "TEST_FAKE",
                        "episode_ids": ids,
                        "ordered_id_sha256": evm.ordered_id_sha256(ids),
                    }
                }
            }
        ),
        encoding="utf-8",
    )
    worker = root / "fake_worker.py"
    worker.write_text(FAKE_WORKER, encoding="utf-8")
    return {"navrun": navrun, "inputs": inputs, "site": site, "manifest": manifest, "worker": worker}


def write_worker_python(path: Path, fake_worker: Path, log: Path) -> Path:
    """Fake `e_sv/bin/python`: runs the fake worker for nav_policy_worker.py, the real python otherwise."""
    path.parent.mkdir(parents=True, exist_ok=True)
    orig_pp = os.environ.get("PYTHONPATH", "")
    path.write_text(
        "#!/usr/bin/env bash\n"
        f'echo "ARGV $(date +%s.%N) CVD=${{CUDA_VISIBLE_DEVICES:-}} $*" >> {log}\n'
        f'export PYTHONPATH="${{PYTHONPATH:+$PYTHONPATH:}}{orig_pp}"\n'
        'case "${1:-}" in */nav_policy_worker.py) shift; '
        f'exec {sys.executable} {fake_worker} "$@";; esac\n'
        f'exec {sys.executable} "$@"\n',
        encoding="utf-8",
    )
    path.chmod(0o755)
    return path


@pytest.fixture()
def fake(tmp_path: Path) -> Dict[str, Path]:
    d = build_fake_assets(tmp_path / "nav_eval_assets")
    d["log"] = tmp_path / "worker_argv.log"
    d["wpy"] = write_worker_python(tmp_path / "fake_esv" / "bin" / "python", d["worker"], d["log"])
    d["tmp"] = tmp_path
    return d


def _eval_env(fake: Dict[str, Path], **extra: str) -> Dict[str, str]:
    env = os.environ.copy()
    pp = [str(fake["site"]), str(WORK_DIR)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])
    env.update(
        {
            "PYTHONPATH": os.pathsep.join(pp),
            "NAVRUN_ROOT": str(fake["navrun"]),
            "PYTHONDONTWRITEBYTECODE": "1",
            "CUDA_VISIBLE_DEVICES": "",
            "FAKE_WORKER_LOG": str(fake["log"]),
        }
    )
    env.update(extra)
    return env


def _run_eval(fake: Dict[str, Path], out: Path, *args: str, check: bool = True, **extra: str):
    cmd = [
        sys.executable, "-B", str(EVAL_PY), "--tiny", "--split-key", SPLIT, "--split-manifest", str(fake["manifest"]),
        "--out-dir", str(out), "--image-size", "32", "--max-steps", "12", "--worker-python", str(fake["wpy"]),
        "--worker-pythonpath", str(WORK_DIR), "--shm-dir", str(fake["tmp"] / "shm"), *args,
    ]
    r = subprocess.run(cmd, env=_eval_env(fake, **extra), capture_output=True, text=True, timeout=300)
    if check:
        assert r.returncode == 0, f"rc={r.returncode}\nSTDOUT:\n{r.stdout[-3000:]}\nSTDERR:\n{r.stderr[-3000:]}"
    return r


def _rows(p: Path) -> List[dict]:
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines() if x.strip()]


# ----------------------------------------------------------------------------- evaluator tests

def test_resolve_navrun_root_precedence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("NAVRUN_ROOT", raising=False)
    assert evm.resolve_navrun_root("") == evm.DEFAULT_NAVRUN_ROOT
    monkeypatch.setenv("NAVRUN_ROOT", str(tmp_path / "env_root"))
    assert evm.resolve_navrun_root("") == tmp_path / "env_root"
    assert evm.resolve_navrun_root(str(tmp_path / "cli_root")) == tmp_path / "cli_root"
    assert evm.shard_episodes(list(range(10)), 1, 4) == [1, 5, 9]
    with pytest.raises(ValueError):
        evm.shard_episodes([1, 2], 4, 4)
    p = evm.default_shm_path(tmp_path, 3)
    assert p.parent == tmp_path and f"_w3_p{os.getpid()}" in p.name


def test_aggregate_matches_navrun_and_paths_resolve_sibling_inputs(fake: Dict[str, Path]) -> None:
    rows = [{"NE": 1.0, "SR": 1.0, "SPL": 0.5, "OSR": 1.0, "TL": 2.0, "nDTW": 0.3, "SDTW": None},
            {"NE": 3.0, "SR": 0.0, "SPL": 0.0, "OSR": 0.0, "TL": 4.0, "nDTW": 0.1, "SDTW": None}]
    exec_ns: Dict[str, object] = {}
    exec(FAKE_METRICS, exec_ns)  # same body as navrun.metrics.aggregate
    assert evm.aggregate_vln(rows) == exec_ns["aggregate"](rows)  # type: ignore[operator]
    real_metrics = evm.DEFAULT_NAVRUN_ROOT / "navrun" / "metrics.py"
    if real_metrics.is_file():
        src = real_metrics.read_text(encoding="utf-8")
        body = src[src.index("def aggregate"):]
        ns: Dict[str, object] = {"np": np}
        exec(body.split("\ndef ", 1)[0], ns)
        assert evm.aggregate_vln(rows) == ns["aggregate"](rows)  # type: ignore[operator]
    code = (
        "import sys; sys.path.insert(0, sys.argv[1]); import navrun.paths as p; "
        "print(p.INPUTS); assert p.SCENES.is_dir() and p.R2R.is_dir()"
    )
    r = subprocess.run([sys.executable, "-B", "-c", code, str(fake["navrun"])], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert Path(r.stdout.strip()) == fake["inputs"].resolve()


def test_sharded_eval_merge_matches_single_worker_and_pools_ci_and_latency(fake: Dict[str, Path]) -> None:
    single = fake["tmp"] / "single"
    _run_eval(fake, single)
    s1 = json.loads((single / "eval_summary.json").read_text())
    assert (single / "EVAL_COMPLETE").is_file() and s1["num_episodes"] == N_EPISODES
    assert not list(single.glob("w*_meta.json")), "single-worker mode must keep the legacy outputs"

    sharded = fake["tmp"] / "sharded"
    n = 3
    for w in range(n):
        _run_eval(fake, sharded, "--worker-idx", str(w), "--num-workers", str(n),
                  "--ready-marker-file", str(sharded / f"w{w}.ready"))
        meta = json.loads((sharded / f"w{w}_meta.json").read_text())
        assert meta["status"] == "WORKER_COMPLETE"
        assert meta["assigned_episode_ids"] == _ids()[w::n]
        assert len(meta["step_latency_ms"]["policy"]) == sum(r["steps"] for r in _rows(sharded / f"w{w}_episodes.jsonl"))
        ready = json.loads((sharded / f"w{w}.ready").read_text())
        assert ready["worker_idx"] == w and ready["ready_info"]["ready"] is True
    # Disjoint shards covering every episode exactly once
    shard_ids = [r["episode_id"] for w in range(n) for r in _rows(sharded / f"w{w}_episodes.jsonl")]
    assert sorted(shard_ids) == sorted(_ids()) and len(set(shard_ids)) == len(shard_ids)

    _run_eval(fake, sharded, "--merge-only", "--num-workers", str(n))
    summ = json.loads((sharded / "summary.json").read_text())
    merged = _rows(sharded / "episodes.jsonl")
    assert summ["status"] == "EVAL_COMPLETE" and summ["num_workers"] == n
    assert [r["episode_id"] for r in merged] == _ids(), "merged rows follow manifest order"
    assert summ["ordered_id_sha256"] == evm.ordered_id_sha256(_ids())
    eval_meta = json.loads((sharded / "eval_meta.json").read_text())
    assert eval_meta["num_episodes_merged"] == N_EPISODES and eval_meta["duplicates"] == 0

    # Deterministic policy + sim: sharding never changes per-episode outcomes or pooled metrics
    by_id = {r["episode_id"]: r for r in _rows(single / "episodes.jsonl")}
    for r in merged:
        for k in ("steps", "SR", "SPL", "NE", "nDTW", "collisions", "stopped"):
            assert r[k] == by_id[r["episode_id"]][k], (r["episode_id"], k)
    for k in ("SR", "SPL", "OSR", "NE", "nDTW", "SDTW", "collision_rate_micro_fwd", "total_forward_steps"):
        assert summ["metrics"][k] == pytest.approx(s1["metrics"][k], abs=1e-9), k
    # Pooled scene-clustered CIs over ALL episodes (not per shard)
    assert summ["scene_clustered_bootstrap_ci95"] == evm.scene_clustered_bootstrap_ci(merged)
    assert summ["scene_clustered_bootstrap_ci95"]["SR"]["n_scenes"] == len(SCENES)
    # Pooled batch-1 latency percentiles over every shard's raw steps
    pooled = [x for w in range(n) for x in json.loads((sharded / f"w{w}_meta.json").read_text())["step_latency_ms"]["policy"]]
    assert summ["latency_ms"]["total_steps_timed"] == len(pooled) == sum(r["steps"] for r in merged)
    assert summ["latency_ms"]["policy_p50_ms"] == round(float(np.percentile(pooled, 50)), 3)
    assert summ["latency_ms"]["policy_p95_ms"] == round(float(np.percentile(pooled, 95)), 3)


def _shard_all(fake: Dict[str, Path], out: Path, n: int, max_episodes: int = 0) -> None:
    for w in range(n):
        _run_eval(fake, out, "--worker-idx", str(w), "--num-workers", str(n), "--max-episodes", str(max_episodes))


def test_merge_fails_closed_on_duplicate_missing_and_incomplete(fake: Dict[str, Path]) -> None:
    out = fake["tmp"] / "m"
    _shard_all(fake, out, 2)
    w0, w1 = out / "w0_episodes.jsonl", out / "w1_episodes.jsonl"
    good0, good1 = w0.read_text(), w1.read_text()

    # duplicate episode_id across shards
    w1.write_text(good1 + good0.splitlines()[0] + "\n")
    r = _run_eval(fake, out, "--merge-only", "--num-workers", "2", check=False)
    assert r.returncode != 0 and "duplicate" in r.stderr and "MERGE_FAILED" in r.stderr
    assert not (out / "summary.json").exists()

    # missing episode (row dropped)
    w1.write_text("\n".join(good1.splitlines()[:-1]) + "\n")
    r = _run_eval(fake, out, "--merge-only", "--num-workers", "2", check=False)
    assert r.returncode != 0 and "MERGE_FAILED" in r.stderr
    w1.write_text(good1)

    # wrong worker count / missing shard meta
    r = _run_eval(fake, out, "--merge-only", "--num-workers", "3", check=False)
    assert r.returncode != 0 and "w2: missing" in r.stderr
    assert not (out / "summary.json").exists()

    # a smoke-sized merge must not be accepted as the full split
    small = fake["tmp"] / "small"
    _shard_all(fake, small, 2, max_episodes=4)
    r = _run_eval(fake, small, "--merge-only", "--num-workers", "2", check=False)
    assert r.returncode != 0 and "max_episodes" in r.stderr
    _run_eval(fake, small, "--merge-only", "--num-workers", "2", "--max-episodes", "4")
    assert json.loads((small / "summary.json").read_text())["num_episodes"] == 4

    # all good -> passes
    _run_eval(fake, out, "--merge-only", "--num-workers", "2")
    assert json.loads((out / "summary.json").read_text())["num_episodes"] == N_EPISODES


def test_sigterm_closes_policy_worker_subprocess(fake: Dict[str, Path]) -> None:
    out = fake["tmp"] / "sigterm"
    ready = out / "w0.ready"
    cmd = [
        sys.executable, "-B", str(EVAL_PY), "--tiny", "--split-key", SPLIT, "--split-manifest", str(fake["manifest"]),
        "--out-dir", str(out), "--image-size", "32", "--max-steps", "12", "--worker-python", str(fake["wpy"]),
        "--worker-pythonpath", str(WORK_DIR), "--shm-dir", str(fake["tmp"] / "shm"),
        "--worker-idx", "0", "--num-workers", "1", "--ready-marker-file", str(ready),
    ]
    proc = subprocess.Popen(cmd, env=_eval_env(fake, FAKE_WORKER_STEP_SLEEP="120"),
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        t0 = time.time()
        while not ready.is_file():
            assert proc.poll() is None, proc.stderr.read() if proc.stderr else ""
            assert time.time() - t0 < 60, "worker never became ready"
            time.sleep(0.1)
        worker_pid = int(json.loads(ready.read_text())["policy_worker_pid"])
        os.kill(worker_pid, 0)  # alive, blocked inside a step
        time.sleep(1.0)
        t_kill = time.time()
        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=30)
        assert rc == 143, f"rc={rc}"
        assert time.time() - t_kill < 20
        with pytest.raises(ProcessLookupError):
            os.kill(worker_pid, 0)
        assert not (out / "w0_meta.json").exists(), "an interrupted shard must not look complete"
    finally:
        if proc.poll() is None:
            proc.kill()


def test_nonfinite_policy_output_fails_closed(fake: Dict[str, Path]) -> None:
    out = fake["tmp"] / "nan"
    r = _run_eval(fake, out, "--worker-idx", "0", "--num-workers", "1", check=False, FAKE_WORKER_NAN="1")
    assert r.returncode != 0 and "Non-finite policy output" in r.stderr
    assert not (out / "w0_meta.json").exists()


# ----------------------------------------------------------------------------- real worker cold loads

def _spawn_real_worker(tmp: Path, bundle_flag: List[str], image_size: int) -> subprocess.Popen:
    shm = tmp / "rgb.bin"
    buf = np.memmap(str(shm), dtype=np.uint8, mode="w+", shape=(image_size, image_size, 3))
    buf[:] = np.random.default_rng(0).integers(0, 255, size=buf.shape, dtype=np.uint8)
    buf.flush()
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(WORK_DIR), str(REPO_ROOT)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    env["CUDA_VISIBLE_DEVICES"] = ""
    cmd = [sys.executable, "-B", str(WORK_DIR / "nav_policy_worker.py"), *bundle_flag, "--shm-path", str(shm),
           "--image-size", str(image_size), "--device", "cpu", "--warmup-steps", "1"]
    return subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)


def _ipc(proc: subprocess.Popen, payload: Optional[dict] = None) -> dict:
    assert proc.stdin is not None and proc.stdout is not None
    if payload is not None:
        proc.stdin.write(json.dumps(payload) + "\n")
        proc.stdin.flush()
    while True:
        line = proc.stdout.readline()
        if not line:
            raise RuntimeError(f"worker exited rc={proc.wait()} stderr={proc.stderr.read()[-3000:] if proc.stderr else ''}")
        if line.startswith("IPC_JSON:"):
            return json.loads(line[len("IPC_JSON:"):])


def _drive_one_step(proc: subprocess.Popen) -> dict:
    assert _ipc(proc, {"cmd": "reset", "episode_id": "1", "instruction": "go to the kitchen"})["ok"]
    out = _ipc(proc, {"cmd": "step", "proprio": [0.0] * 8, "temperature": 0.0})
    assert 0 <= int(out["action_id"]) < 4
    assert all(np.isfinite(out["action_logits"])) and np.isfinite(out["policy_ms"])
    assert _ipc(proc, {"cmd": "quit"})["event"] == "quit"
    assert proc.wait(timeout=60) == 0
    return out


def _tiny_n0_bundle(dst: Path) -> Path:
    import torch
    from nav_policy import NavPolicyConfig, Qwen35NavPolicy, save_nav_policy_bundle

    torch.manual_seed(7)
    cfg = NavPolicyConfig(arm_name="TINY_N0_WORKER", image_size=64, history_frames=4, head_dim=64,
                          head_num_heads=4, head_num_layers=1, tiny=True)
    policy = Qwen35NavPolicy.from_backbone(cfg=cfg, param_dtype=torch.bfloat16)
    save_nav_policy_bundle(policy, dst, extra_meta={"test": "worker_cold_load"})
    return dst


def test_real_worker_loads_n0_bundle_and_fails_closed_on_nan_weights(tmp_path: Path) -> None:
    bdir = _tiny_n0_bundle(tmp_path / "n0_bundle")
    assert (bdir / "policy_weights.safetensors").is_file() and (bdir / "nav_policy_config.json").is_file()
    proc = _spawn_real_worker(tmp_path, ["--bundle-dir", str(bdir)], 64)
    ready = _ipc(proc)
    assert ready["ready"] is True and ready["verified_fp32_count"] == 72
    assert ready["bundle_format"] == "legacy_nav" and ready["da3_metric_exported"] is None
    assert len(ready["warmup_ms"]) == 1 and all(np.isfinite(ready["warmup_ms"]))
    _drive_one_step(proc)

    # Corrupt the nav head to NaN -> the untimed warmup must fail closed before `ready`
    from safetensors.torch import load_file, save_file

    wpath = bdir / "policy_weights.safetensors"
    sd = load_file(str(wpath))
    hit = 0
    for k, v in sd.items():
        if k.startswith("nav_head.") and v.is_floating_point():
            sd[k] = v.clone().fill_(float("nan"))
            hit += 1
    assert hit > 0
    save_file(sd, str(wpath))
    proc = _spawn_real_worker(tmp_path, ["--bundle-dir", str(bdir)], 64)
    msg = _ipc(proc)
    assert msg.get("ready") is False and "non_finite" in msg["error"]
    assert proc.wait(timeout=60) == 3


def test_real_worker_loads_spatial_v2_bundle_records_da3_false_and_72_fp32(tmp_path: Path) -> None:
    import torch
    from nav_dataset import SyntheticCausalNavDataset, nav_collate_fn
    from spatial_v2.config import SpatialV2UnifiedConfig
    from spatial_v2.stage2_model import SpatialV2Stage2Model
    from spatial_v2.train_stage2 import export_consolidated_bundle
    from spatial_v2_nav_bridge import SpatialV2NavConfig, SpatialV2NavPolicy

    torch.manual_seed(517)
    qa_cfg = SpatialV2UnifiedConfig.spatial_v2_v1(vla_head_mode="none", tiny=True, attention_mode="timestamp_causal",
                                                  fast_deltanet_backend="reference", action_exit_layer=24,
                                                  enable_relational_slots=False)
    qa_model = SpatialV2Stage2Model.from_unified_config(qa_cfg, gradient_checkpointing=False)
    sealed = tmp_path / "sealed"
    export_consolidated_bundle(sealed, qa_model, is_dist=False, sharding="none", rank=0)
    cfg = SpatialV2NavConfig(arm_name="V2_WORKER", image_size=64, history_frames=8, history_mode="hybrid_4g4r",
                             stop_threshold=0.5, action_exit_layer=24, fast_deltanet_backend="reference", tiny=True)
    pol, _ = SpatialV2NavPolicy.from_sealed_bundle(sealed, cfg=cfg, device="cpu", param_dtype=torch.float32,
                                                   init_spatial_gate=0.1, offline=True)
    pol.set_trainable_scope("head_only")
    ds = SyntheticCausalNavDataset(num_samples=2, history_frames=8, image_size=64, seed=517)
    mb = nav_collate_fn([ds[0], ds[1]])
    opt = torch.optim.AdamW([p for p in pol.parameters() if p.requires_grad], lr=1e-3)
    pre = pol.s2.snapshot_subsystem_checksums()
    pol.train()
    pol(rgb_history=mb["rgb_history"], frame_mask=mb["frame_mask"], instructions=mb["instructions"],
        action_gt=mb["action_gt"], aux_polar_gt=mb["aux_polar_gt"], polar_valid=mb["polar_valid"])["loss"].backward()
    opt.step()
    pol.s2.optimizer_steps = 1
    pol.s2.record_trained_subsystems_delta(pre, is_dist=False, device=torch.device("cpu"))
    bdir = tmp_path / "v2_bundle"
    pol.export_consolidated_bundle(bdir, is_dist=False, sharding="none", rank=0, optimizer_steps=1)
    assert (bdir / "nav_bridge_config.json").is_file() and (bdir / "model_consolidated.safetensors").is_file()

    evm.validate_eval_bundle_for_closed_loop(bdir)  # trained nav head passes the pure-Python guard
    proc = _spawn_real_worker(tmp_path, ["--spatial-v2-bundle", str(bdir)], 64)
    ready = _ipc(proc)
    assert ready["ready"] is True
    assert ready["verified_fp32_count"] == 72
    assert ready["da3_metric_exported"] is False
    assert ready["bundle_format"] == "consolidated" and ready["nav_bridge_config_present"] is True
    assert all(np.isfinite(ready["warmup_ms"]))
    _drive_one_step(proc)


# ----------------------------------------------------------------------------- launcher tests

FAKE_GCLOUD = r'''#!/usr/bin/env bash
# Fake gcloud: maps gs://<path> onto $FAKE_GCS_ROOT/<path>; logs every call.
echo "GCLOUD $(date +%s.%N) $*" >> "${FAKE_GCLOUD_LOG}"
map() { echo "${FAKE_GCS_ROOT}/${1#gs://}"; }
[ "${1:-}" = storage ] || exit 2
shift; cmd="$1"; shift
args=(); long=0
for a in "$@"; do case "$a" in -r|-s) ;; -l) long=1 ;; -*) ;; *) args+=("$a") ;; esac; done
case "${cmd}" in
  cp)
    src="${args[0]}"; dst="${args[1]}"
    s="${src}"; [[ "${src}" == gs://* ]] && s="$(map "${src}")"
    d="${dst}"; [[ "${dst}" == gs://* ]] && d="$(map "${dst}")"
    if [[ "${s}" == */\* ]]; then
      base="${s%/\*}"; [ -d "${base}" ] || { echo "No URLs matched: ${src}" >&2; exit 1; }
      mkdir -p "${d}"; cp -r "${base}/." "${d}/"; exit 0
    fi
    [ -e "${s}" ] || { echo "No URLs matched: ${src}" >&2; exit 1; }
    if [ -d "${s}" ]; then mkdir -p "${d}"; cp -r "${s}" "${d}/"; exit 0; fi
    if [[ "${dst}" == */ ]]; then mkdir -p "${d}"; cp "${s}" "${d}"; else mkdir -p "$(dirname "${d}")"; cp "${s}" "${d}"; fi
    ;;
  ls)
    [ "${FAKE_GCLOUD_LS_FAIL:-0}" = 1 ] && { echo "ERROR: (gcloud.storage.ls) injected transient failure" >&2; exit 1; }
    p="$(map "${args[0]}")"; [ -e "${p}" ] || { echo "One or more URLs matched no objects." >&2; exit 1; }
    if [ -d "${p}" ]; then
      for e in "${p%/}"/*; do n="${e##*/}"; if [ -d "${e}" ]; then echo "${args[0]%/}/${n}/"; else echo "${args[0]%/}/${n}"; fi; done
      exit 0
    fi
    if [ "${long}" = 1 ]; then printf '%10d  2026-11-29T00:00:00Z  %s\n' "$(stat -c %s "${p}")" "${args[0]}"; else echo "${args[0]}"; fi
    ;;
  du)
    p="$(map "${args[0]}")"; [ -e "${p}" ] || exit 1
    printf '%d  %s\n' "$(find "${p}" -type f -printf '%s\n' | awk '{s+=$1} END {print s+0}')" "${args[0]}"
    ;;
  *) echo "fake gcloud: unsupported ${cmd}" >&2; exit 2 ;;
esac
'''


FAKE_NVIDIA_SMI = r'''#!/usr/bin/env bash
# Fake nvidia-smi: 4 GPUs, index i <-> GPU-fake000i.
case "$*" in
  *index,uuid*) for i in 0 1 2 3; do echo "${i}, GPU-fake000${i}"; done ;;
  *index,name,memory.total*) echo "index, name, memory.total [MiB]"; for i in 0 1 2 3; do echo "${i}, FAKE H100, 81559 MiB"; done ;;
  *index*) for i in 0 1 2 3; do echo "${i}"; done ;;
  *) echo "fake nvidia-smi" ;;
esac
'''


def _tar_zst(src_dir: Path, members: List[str], out: Path) -> None:
    raw = out.with_suffix("")  # .tar
    with tarfile.open(str(raw), "w") as tf:
        for m in members:
            tf.add(str(src_dir / m), arcname=m)
    subprocess.run(["zstd", "-q", "-f", "-o", str(out), str(raw)], check=True)
    (out.parent / (out.name + ".sha256")).write_text(
        f"{hashlib.sha256(out.read_bytes()).hexdigest()}  {out.name}\n", encoding="utf-8"
    )


def _launcher_sandbox(fake: Dict[str, Path]) -> Dict[str, object]:
    tmp = fake["tmp"]
    gcs = tmp / "gcs"
    assets_dir = gcs / "bkt" / "nav_e2e_vla" / "eval_assets"
    assets_dir.mkdir(parents=True, exist_ok=True)
    _tar_zst(fake["navrun"].parent, ["navrun", "navrun_inputs"], assets_dir / "r2rce_val_unseen_eval_assets.tar.zst")
    env_src = tmp / "envsrc"
    hab_bin = env_src / "nav_habitat024" / "bin"
    hab_bin.mkdir(parents=True, exist_ok=True)
    (env_src / "nav_habitat024" / "lib").mkdir(exist_ok=True)
    import shutil as _sh  # copytree only (no deletion)

    _sh.copytree(str(fake["site"]), str(env_src / "nav_habitat024" / "fake_site"), dirs_exist_ok=True)
    (hab_bin / "python").write_text(
        "#!/usr/bin/env bash\n"
        'D="$(cd "$(dirname "$0")/.." && pwd)"\n'
        f'echo "HABPY $(date +%s.%N) PID=$$ CVD=${{CUDA_VISIBLE_DEVICES:-}} $*" >> {tmp / "hab_argv.log"}\n'
        'export PYTHONPATH="$D/fake_site${PYTHONPATH:+:$PYTHONPATH}"\n'
        f'exec {sys.executable} "$@"\n',
        encoding="utf-8",
    )
    (hab_bin / "python").chmod(0o755)
    _tar_zst(env_src, ["nav_habitat024"], assets_dir / "nav_habitat024_env.tar.zst")
    bundle = gcs / "bkt" / "nav_e2e_vla" / "nav_e2e_N0_fake_k2500_j1" / "final_bundle"
    (bundle / "tokenizer").mkdir(parents=True, exist_ok=True)
    (bundle / "nav_policy_config.json").write_text("{}", encoding="utf-8")
    (bundle / "dtype_manifest.json").write_text('{"weights_file": "policy_weights.safetensors"}', encoding="utf-8")
    (bundle / "policy_weights.safetensors").write_bytes(b"\0" * 4096)
    (bundle / "tokenizer" / "surrogate_vocab.json").write_text('{"vocab_size": 64}', encoding="utf-8")
    fakebin = tmp / "fakebin"
    fakebin.mkdir(exist_ok=True)
    (fakebin / "gcloud").write_text(FAKE_GCLOUD, encoding="utf-8")
    (fakebin / "gcloud").chmod(0o755)
    (fakebin / "nvidia-smi").write_text(FAKE_NVIDIA_SMI, encoding="utf-8")
    (fakebin / "nvidia-smi").chmod(0o755)
    gcfg = tmp / "gcfg_src"
    gcfg.mkdir(exist_ok=True)
    (gcfg / "credentials.db").write_text("fake", encoding="utf-8")
    env = os.environ.copy()
    for k in ("CLOUDSDK_CONFIG", "GCS_LIVE_LOG_URI", "CODE_ROOT", "LOCAL_BUNDLE_DIR", "PYTHON_BIN", "ORCH_MIRROR_PID"):
        env.pop(k, None)
    env.update(
        {
            "PATH": f"{fakebin}{os.pathsep}{env.get('PATH', '')}",
            "FAKE_GCS_ROOT": str(gcs),
            "FAKE_GCLOUD_LOG": str(tmp / "gcloud.log"),
            "FAKE_WORKER_LOG": str(fake["log"]),
            "FAKE_EGL_HONORS_CVD": "1",
            "ORCH_BUCKET": "gs://bkt",
            "ORCH_GCLOUD_SRC": str(gcfg),
            "GCS_BUNDLE_URI": "gs://bkt/nav_e2e_vla/nav_e2e_N0_fake_k2500_j1/final_bundle",
            "ENV_BIN": str(fake["wpy"].parent),
            "WORK_ROOT": str(tmp / "work"),
            "SHM_DIR": str(tmp / "shm"),
            "SPLIT_MANIFEST": str(fake["manifest"]),
            "MIN_TMP_GIB": "0",
            "IMAGE_SIZE": "32",
            "MAX_STEPS": "12",
            "SLURM_JOB_ID": "4242",
            "CUDA_VISIBLE_DEVICES": "0,1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
    )
    return {"env": env, "gcs": gcs, "assets_dir": assets_dir, "tmp": tmp}


def _run_launcher(sb: Dict[str, object], **extra: str) -> subprocess.CompletedProcess:
    env = dict(sb["env"])  # type: ignore[arg-type]
    env.update(extra)
    return subprocess.run(["bash", str(LAUNCHER)], env=env, capture_output=True, text=True, timeout=600)


def test_launcher_bash_syntax_and_zero_home_writes_static() -> None:
    assert subprocess.run(["bash", "-n", str(LAUNCHER)], capture_output=True).returncode == 0
    src = LAUNCHER.read_text(encoding="utf-8")
    for bad in ("rm -", "rm \"", "rmdir", "unlink", "shred", "truncate ", "find -delete", " -delete"):
        assert bad not in src, bad
    for var in ("HOME", "TMPDIR", "XDG_CACHE_HOME", "XDG_CONFIG_HOME", "TRITON_CACHE_DIR", "MPLCONFIGDIR", "CLOUDSDK_CONFIG"):
        assert f'export {var}="${{' in src or f'export {var}="' in src, var
    assert "PYTHONDONTWRITEBYTECODE=1" in src and "/proc/${ORCH_MAIN_PID}/fd/${fd}" in src
    assert "2>&1 | zstd" not in src and "2>&1 | tar" not in src
    assert 'printf "%d"' not in src and "printf '%d'" not in src, "32-bit awk %d byte sums clamp on mawk"
    assert 'cd "${WORK_ROOT}" && ulimit -c 0' in src
    assert 'MIN_TMP_GIB="${MIN_TMP_GIB:-90}"' in src
    assert "/sbin:/usr/sbin" in src and "libEGL_nvidia.so.0" in src
    assert "( exec env CUDA_VISIBLE_DEVICES=" in src


def test_launcher_two_workers_stagger_merge_and_upload(fake: Dict[str, Path]) -> None:
    sb = _launcher_sandbox(fake)
    r = _run_launcher(sb, EVAL_WORKERS="2", FAKE_WORKER_LOAD_SLEEP="1.5")
    out = r.stdout
    assert r.returncode == 0, f"rc={r.returncode}\nSTDOUT:\n{out[-4000:]}\nSTDERR:\n{r.stderr[-4000:]}"
    assert "PREFLIGHT_OK habitat_sim 0.2.4-fake" in out and "PREFLIGHT_OK policy worker" in out
    assert "HABITAT_GPU_MODE=cvd" in out  # fake EGL honours CUDA_VISIBLE_DEVICES -> gpu_device_id 0
    assert "[launch] w0 CUDA_VISIBLE_DEVICES=0 habitat_gpu_device_id=0" in out
    assert "[launch] w1 CUDA_VISIBLE_DEVICES=1 habitat_gpu_device_id=0" in out
    # Serialized cold loads: w1 launches only after w0 is ready
    i_ready0, i_launch1 = out.index("[ready] w0"), out.index("[launch] w1")
    assert i_ready0 < i_launch1
    starts = [ln for ln in fake["log"].read_text().splitlines() if ln.startswith("WORKER_START")]
    assert [ln.split("cvd=")[1].split()[0] for ln in starts] == ["0", "1"]
    t0, t1 = (float(ln.split("t=")[1].split()[0]) for ln in starts)
    assert t1 - t0 >= 1.5, "second cold load overlapped the first"
    # Preflights and the type probe run before the bundle pull
    glog = (sb["tmp"] / "gcloud.log").read_text().splitlines()  # type: ignore[operator]
    i_bundle = next(i for i, ln in enumerate(glog) if "storage cp -r" in ln and "final_bundle/*" in ln)
    i_env = next(i for i, ln in enumerate(glog) if "nav_habitat024_env.tar.zst.sha256" in ln)
    assert i_env < i_bundle
    assert out.index("PREFLIGHT_OK policy worker") < out.index("[stage] bundle bytes OK")
    # Fail-closed upload landed and matches the local merge
    dst = sb["gcs"] / "bkt" / "nav_e2e_vla" / "eval"  # type: ignore[operator]
    runs = list(dst.iterdir())
    assert len(runs) == 1 and runs[0].name.startswith("evalhab_nav_e2e_N0_fake_k2500_j1_val_unseen_600_s0_me0_w2_j4242")
    summ = json.loads((runs[0] / "summary.json").read_text())
    assert summ["num_episodes"] == N_EPISODES and summ["num_workers"] == 2
    assert (runs[0] / "episodes.jsonl").is_file() and (runs[0] / "eval_meta.json").is_file()
    assert "GCS_UPLOAD_DONE" in out
    meta0 = json.loads((runs[0] / "w0_meta.json").read_text())
    assert meta0["cuda_visible_devices"] == "0" and meta0["habitat_gpu_device_id"] == 0
    # Habitat env LD_LIBRARY_PATH never reaches the policy worker; zero writes outside WORK_ROOT
    assert str(sb["tmp"] / "work") in meta0["navrun_root"]  # type: ignore[operator]


def test_launcher_fails_closed_on_worker_death_and_sha_mismatch(fake: Dict[str, Path]) -> None:
    sb = _launcher_sandbox(fake)
    r = _run_launcher(sb, EVAL_WORKERS="2", FAKE_WORKER_FAIL_GPU="1")
    assert r.returncode == 7, f"rc={r.returncode}\n{r.stdout[-3000:]}\n{r.stderr[-3000:]}"
    assert "FATAL: " in r.stderr and "w1" in r.stderr
    dst = sb["gcs"] / "bkt" / "nav_e2e_vla" / "eval"  # type: ignore[operator]
    assert not list(dst.glob("*/summary.json")), "no summary may be uploaded after a shard failure"
    assert list(dst.glob("*/failed_logs_j4242/logs/w1.err")), "failure logs are uploaded for forensics"

    # Corrupted env sidecar -> abort before any bundle download
    sb2 = _launcher_sandbox(fake)
    side = sb2["assets_dir"] / "nav_habitat024_env.tar.zst.sha256"  # type: ignore[operator]
    side.write_text("0" * 64 + "  nav_habitat024_env.tar.zst\n", encoding="utf-8")
    (sb2["tmp"] / "gcloud.log").write_text("", encoding="utf-8")  # type: ignore[operator]
    r2 = _run_launcher(sb2, EVAL_WORKERS="1", WORK_ROOT=str(sb2["tmp"] / "work2"))  # type: ignore[operator]
    assert r2.returncode == 4 and "sha256 mismatch" in r2.stderr
    assert "final_bundle" not in (sb2["tmp"] / "gcloud.log").read_text()  # type: ignore[operator]


def test_submit_helper_dry_run_eval_nav() -> None:
    env = os.environ.copy()
    env["ORCH_SUBMIT_DRY_RUN"] = "1"
    r = subprocess.run(["bash", str(SUBMIT), "eval_nav"], env=env, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert "--gpus-per-node=4" in r.stdout and "--cpus-per-task=32" in r.stdout and "--time=04:00:00" in r.stdout
    assert "--job-name=a15_nav_evalhab" in r.stdout and "--no-requeue" in r.stdout
    env2 = dict(env)
    env2["ORCH_SUBMIT_DRY_RUN"] = "1"
    code = (
        f'set -euo pipefail; source <(sed -n "/^BUCKET=/,/^export ORCH_REL/p" {SUBMIT}); '
        'echo "REL=$ORCH_REL TAR=$GCS_CODE_TAR EXTRA=$GCS_EXTRA_CODE_TAR"'
    )
    r2 = subprocess.run(["bash", "-c", f"set -- eval_nav; LAUNCHER_KEY=eval_nav; {code}"], env=env2,
                        capture_output=True, text=True)
    assert r2.returncode == 0, r2.stderr
    assert "REL=work_nav_e2e_vla/orchard_eval_nav_launch.sh" in r2.stdout
    assert "TAR=gs://cmu-gpucloud-jjyeung/nav_e2e_vla/code/nav_e2e_code_v3_fsdp2.tar.zst" in r2.stdout
    assert "EXTRA=gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_v11.tar.zst" in r2.stdout


# ----------------------------------------------------------------------------- audit #5 regressions

def _launcher_out(r: subprocess.CompletedProcess) -> str:
    return f"rc={r.returncode}\nSTDOUT:\n{r.stdout[-4000:]}\nSTDERR:\n{r.stderr[-4000:]}"


def test_launcher_bundle_byte_sum_is_exact_above_4gib(fake: Dict[str, Path]) -> None:
    """A >4 GiB directory bundle (sparse file) passes the byte check with the exact total (no 32-bit clamp)."""
    sb = _launcher_sandbox(fake)
    bundle = sb["gcs"] / "bkt" / "nav_e2e_vla" / "nav_e2e_N0_fake_k2500_j1" / "final_bundle"  # type: ignore[operator]
    big = bundle / "big_shard.bin"
    big_size = 5 * 1024**3 + 12345  # > 2**32 and > 2**31 - 1
    with big.open("wb") as f:  # sparse: zero disk blocks
        f.seek(big_size - 1)
        f.write(b"\0")
    want = sum(q.stat().st_size for q in bundle.rglob("*") if q.is_file())
    assert want > 2**32
    r = _run_launcher(sb, EVAL_WORKERS="1", CUDA_VISIBLE_DEVICES="0", MAX_EPISODES="2")
    assert r.returncode == 0, _launcher_out(r)
    assert f"[stage] bundle bytes OK {want}\n" in r.stdout
    assert "GCS_UPLOAD_DONE" in r.stdout


def _fake_s2_bundle(dst: Path, with_bridge: bool = True) -> Path:
    dst.mkdir(parents=True, exist_ok=True)
    (dst / "model_config.json").write_text(json.dumps(
        {"vla_head_mode": "nav_head", "trained_subsystems": {"vla": True}, "da3_metric_exported": False}), encoding="utf-8")
    (dst / "dtype_manifest.json").write_text("{}", encoding="utf-8")
    (dst / "model_consolidated.safetensors").write_bytes(b"\0" * 2048)
    if with_bridge:
        (dst / "nav_bridge_config.json").write_text(json.dumps({"nav_head_trained": True}), encoding="utf-8")
    return dst


def _fake_da3_tars(sb: Dict[str, object]) -> None:
    src = sb["tmp"] / "da3_build"  # type: ignore[operator]
    (src / "src" / "depth_anything_3").mkdir(parents=True, exist_ok=True)
    (src / "src" / "depth_anything_3" / "__init__.py").write_text("", encoding="utf-8")
    (src / "src" / "depth_anything_3" / "cfg.py").write_text("FAKE_DA3 = True\n", encoding="utf-8")
    (src / "deps" / "addict").mkdir(parents=True, exist_ok=True)
    (src / "deps" / "addict" / "__init__.py").write_text("FAKE_ADDICT = True\n", encoding="utf-8")
    base = sb["gcs"] / "bkt" / "spatial_v2" / "stage2_data_v1"  # type: ignore[operator]
    base.mkdir(parents=True, exist_ok=True)
    _tar_zst(src, ["src"], base / "da3_src.tar.zst")
    _tar_zst(src, ["deps"], base / "da3_deps.tar.zst")


def _hab_eval_lines(sb: Dict[str, object]) -> List[str]:
    log = (sb["tmp"] / "hab_argv.log").read_text().splitlines()  # type: ignore[operator]
    return [ln for ln in log if "eval_nav_closed_loop.py" in ln and "--worker-idx" in ln]


def test_launcher_tar_zst_spatial_v2_single_top_dir_stages_da3(fake: Dict[str, Path]) -> None:
    """`.tar.zst` Spatial-V2 bundle wrapped in `final_bundle/`: unwrapped, classified post-extraction, DA3 staged."""
    sb = _launcher_sandbox(fake)
    _fake_da3_tars(sb)
    build = sb["tmp"] / "s2_build"  # type: ignore[operator]
    _fake_s2_bundle(build / "final_bundle")
    tar_dir = sb["gcs"] / "bkt" / "nav_e2e_vla" / "nav_s2_fake_j9"  # type: ignore[operator]
    tar_dir.mkdir(parents=True, exist_ok=True)
    _tar_zst(build, ["final_bundle"], tar_dir / "final_bundle_s2.tar.zst")
    r = _run_launcher(sb, EVAL_WORKERS="2", GCS_BUNDLE_URI="gs://bkt/nav_e2e_vla/nav_s2_fake_j9/final_bundle_s2.tar.zst")
    out = r.stdout
    assert r.returncode == 0, _launcher_out(r)
    assert "[bundle] IS_SPATIAL_V2=0 (pre-pull)" in out
    assert "[stage] unwrapped single top-level archive dir" in out
    assert "[bundle] IS_SPATIAL_V2=1 (staged" in out and "[da3] staging" in out
    pre = [ln for ln in out.splitlines() if ln.startswith("PREFLIGHT_OK policy worker")]
    assert len(pre) == 2 and pre[0].endswith("spatial_v2 0") and pre[1].endswith("spatial_v2 1"), pre
    glog = (sb["tmp"] / "gcloud.log").read_text().splitlines()  # type: ignore[operator]
    i_bundle = next(i for i, ln in enumerate(glog) if "final_bundle_s2.tar.zst" in ln and "storage cp" in ln)
    i_da3 = next(i for i, ln in enumerate(glog) if "da3_src.tar.zst" in ln)
    assert i_bundle < i_da3
    evals = _hab_eval_lines(sb)
    assert len(evals) == 2
    for ln in evals:
        assert "--spatial-v2-bundle " in ln and "/stage/bundle/final_bundle " in ln
        pp = ln.split("--worker-pythonpath ")[1].split()[0].split(":")
        assert any(x.endswith("/stage/da3_src/src") for x in pp) and any(x.endswith("/stage/da3_deps/deps") for x in pp), pp
    runs = list((sb["gcs"] / "bkt" / "nav_e2e_vla" / "eval").iterdir())  # type: ignore[operator]
    assert len(runs) == 1 and json.loads((runs[0] / "summary.json").read_text())["num_episodes"] == N_EPISODES


def test_launcher_dir_spatial_v2_without_bridge_and_ls_failure(fake: Dict[str, Path]) -> None:
    """Directory URI: model_config.json alone marks Spatial-V2 pre-pull; a gcloud ls error fails closed pre-pull."""
    sb = _launcher_sandbox(fake)
    _fake_da3_tars(sb)
    _fake_s2_bundle(sb["gcs"] / "bkt" / "nav_e2e_vla" / "nav_s2_nobridge_j3" / "final_bundle", with_bridge=False)  # type: ignore[operator]
    uri = "gs://bkt/nav_e2e_vla/nav_s2_nobridge_j3/final_bundle"
    r = _run_launcher(sb, EVAL_WORKERS="1", CUDA_VISIBLE_DEVICES="0", MAX_EPISODES="2", GCS_BUNDLE_URI=uri)
    assert r.returncode == 0, _launcher_out(r)
    assert "[bundle] IS_SPATIAL_V2=1 (pre-pull)" in r.stdout
    assert r.stdout.index("[da3] staging") < r.stdout.index("[stage] bundle bytes OK")
    assert r.stdout.count("[da3] staging") == 1

    sb2 = _launcher_sandbox(fake)
    (sb2["tmp"] / "gcloud.log").write_text("", encoding="utf-8")  # type: ignore[operator]
    r2 = _run_launcher(sb2, EVAL_WORKERS="1", CUDA_VISIBLE_DEVICES="0", GCS_BUNDLE_URI=uri,
                       WORK_ROOT=str(sb2["tmp"] / "work_lsfail"), FAKE_GCLOUD_LS_FAIL="1")  # type: ignore[operator]
    assert r2.returncode == 4, _launcher_out(r2)
    assert "injected transient failure" in r2.stderr and "refusing to guess its type" in r2.stderr
    glog2 = (sb2["tmp"] / "gcloud.log").read_text()  # type: ignore[operator]
    assert "final_bundle/*" not in glog2 and "storage du" not in glog2


def _proc_gone(pid: int) -> bool:
    try:
        st = Path(f"/proc/{pid}/status").read_text()
    except (FileNotFoundError, ProcessLookupError):
        return True
    return "\nState:\tZ" in st


def test_launcher_eval_pid_is_python_and_sigterm_reaches_it(fake: Dict[str, Path]) -> None:
    """EVAL_PIDS[w] is the eval_nav_closed_loop.py PID; SIGTERM to the launcher stops it and the policy worker."""
    sb = _launcher_sandbox(fake)
    env = dict(sb["env"])  # type: ignore[arg-type]
    env.update({"EVAL_WORKERS": "1", "CUDA_VISIBLE_DEVICES": "0", "FAKE_WORKER_STEP_SLEEP": "120"})
    out_f = sb["tmp"] / "launcher_sigterm.out"  # type: ignore[operator]
    with out_f.open("w") as fo:
        proc = subprocess.Popen(["bash", str(LAUNCHER)], env=env, stdout=fo, stderr=subprocess.STDOUT, text=True)
    ready = None
    try:
        t0 = time.time()
        while ready is None:
            assert proc.poll() is None, out_f.read_text()[-4000:]
            assert time.time() - t0 < 120, "launcher never reported w0 ready\n" + out_f.read_text()[-4000:]
            if "[ready] w0" in out_f.read_text():
                ready = next((sb["tmp"] / "work").rglob("w0.ready"))  # type: ignore[operator]
            time.sleep(0.2)
        problems: List[str] = []
        marker = json.loads(ready.read_text())
        eval_pid, worker_pid = int(marker["pid"]), int(marker["policy_worker_pid"])
        ppid = int(next(ln for ln in Path(f"/proc/{eval_pid}/status").read_text().splitlines()
                        if ln.startswith("PPid:")).split()[1])
        if ppid != proc.pid:
            problems.append(f"eval_nav_closed_loop.py pid {eval_pid} has parent {ppid}, not the launcher {proc.pid}")
        txt = out_f.read_text()
        tracked = txt.split("[launch] w0 eval pid=")[1].split()[0] if "[launch] w0 eval pid=" in txt else "?"
        if tracked != str(eval_pid):
            problems.append(f"launcher tracks EVAL_PIDS[0]={tracked}, not the Python eval pid {eval_pid}")
        if not [ln for ln in _hab_eval_lines(sb) if f"PID={eval_pid} " in ln]:
            problems.append("eval pid is not the exec'd nav_habitat024 python")
        time.sleep(1.0)
        proc.send_signal(signal.SIGTERM)
        rc = proc.wait(timeout=90)
        if rc != 143:
            problems.append(f"launcher rc={rc} (want 143)")
        t_end = time.time() + 20
        while time.time() < t_end and not (_proc_gone(eval_pid) and _proc_gone(worker_pid)):
            time.sleep(0.2)
        if not _proc_gone(eval_pid):
            problems.append("eval_nav_closed_loop.py survived the launcher SIGTERM (orphan)")
            os.kill(eval_pid, signal.SIGKILL)
        if not _proc_gone(worker_pid):
            problems.append("nav_policy_worker.py survived the launcher SIGTERM (orphan)")
            os.kill(worker_pid, signal.SIGKILL)
        assert not problems, "\n".join(problems) + "\n" + out_f.read_text()[-3000:]
    finally:
        if proc.poll() is None:
            proc.kill()


def test_launcher_egl_probe_uses_nonzero_index_and_maps_uuids(fake: Dict[str, Path]) -> None:
    """EVAL_WORKERS=1 on GPU 2 and UUID CUDA_VISIBLE_DEVICES both probe a non-zero integer EGL index."""
    sb = _launcher_sandbox(fake)
    env_ign = {"FAKE_EGL_HONORS_CVD": "0", "MAX_EPISODES": "2"}  # EGL enumerates every GPU
    r = _run_launcher(sb, EVAL_WORKERS="1", CUDA_VISIBLE_DEVICES="2", **env_ign)
    assert r.returncode == 0, _launcher_out(r)
    assert "HABITAT_GPU_MODE=index" in r.stdout
    assert "[launch] w0 CUDA_VISIBLE_DEVICES=2 habitat_gpu_device_id=2" in r.stdout

    sb2 = _launcher_sandbox(fake)
    r2 = _run_launcher(sb2, EVAL_WORKERS="2", CUDA_VISIBLE_DEVICES="GPU-fake0002,GPU-fake0003",
                       WORK_ROOT=str(sb2["tmp"] / "work_uuid"), **env_ign)  # type: ignore[operator]
    assert r2.returncode == 0, _launcher_out(r2)
    assert "GPU_IDX=2 3" in r2.stdout and "HABITAT_GPU_MODE=index" in r2.stdout
    assert "[launch] w0 CUDA_VISIBLE_DEVICES=GPU-fake0002 habitat_gpu_device_id=2" in r2.stdout
    assert "[launch] w1 CUDA_VISIBLE_DEVICES=GPU-fake0003 habitat_gpu_device_id=3" in r2.stdout

    # Unmappable UUIDs with 2 workers fail closed before any bundle access
    sb3 = _launcher_sandbox(fake)
    (sb3["tmp"] / "gcloud.log").write_text("", encoding="utf-8")  # type: ignore[operator]
    r3 = _run_launcher(sb3, EVAL_WORKERS="2", CUDA_VISIBLE_DEVICES="GPU-unknown1,GPU-unknown2",
                       WORK_ROOT=str(sb3["tmp"] / "work_badid"), **env_ign)  # type: ignore[operator]
    assert r3.returncode == 4 and "cannot map CUDA_VISIBLE_DEVICES" in r3.stderr, _launcher_out(r3)
    assert "final_bundle" not in (sb3["tmp"] / "gcloud.log").read_text()  # type: ignore[operator]

    # The probe script itself rejects a non-integer gpu_device_id cleanly (rc 3, no int() traceback)
    probe = next((sb2["tmp"] / "work_uuid").glob("egl_probe.py"))  # type: ignore[operator]
    penv = _eval_env(fake)
    penv["PYTHONPATH"] = os.pathsep.join([str(fake["navrun"]), penv["PYTHONPATH"]])
    rp = subprocess.run([sys.executable, "-B", str(probe), str(fake["manifest"]), SPLIT, "32", "GPU-fake0002"],
                        env=penv, capture_output=True, text=True, timeout=120)
    assert rp.returncode == 3 and "EGL_PROBE_BAD_GPU_ID" in rp.stderr and "Traceback" not in rp.stderr, rp.stderr


NOISY_WORKER_WRAPPER = r'''
import os, runpy, sys
import nav_policy

_orig_from_backbone = nav_policy.Qwen35NavPolicy.from_backbone.__func__
_orig_step = nav_policy.Qwen35NavPolicy.act_step_cached

def _noisy_from_backbone(cls, *a, **k):
    print("NOISE_COLD_LOAD_NO_NEWLINE", end="")          # Python-level, no newline
    os.write(1, b"RAW_FD1_NOISE_COLD_LOAD")               # C-level write straight to fd 1
    return _orig_from_backbone(cls, *a, **k)

def _noisy_step(self, *a, **k):
    print("NOISE_STEP_NO_NEWLINE", end="", flush=True)
    sys.__stdout__.write("DUNDER_STDOUT_NOISE"); sys.__stdout__.flush()
    os.write(1, b"RAW_FD1_NOISE_STEP")
    return _orig_step(self, *a, **k)

nav_policy.Qwen35NavPolicy.from_backbone = classmethod(_noisy_from_backbone)
nav_policy.Qwen35NavPolicy.act_step_cached = _noisy_step
worker = sys.argv.pop(1)
sys.argv[0] = worker
runpy.run_path(worker, run_name="__main__")
'''


def test_nav_policy_worker_fd1_carries_only_ipc_json(tmp_path: Path) -> None:
    """Library prints on stdout / fd 1 (no newline) during cold load and steps never corrupt `IPC_JSON:` lines."""
    shm = tmp_path / "rgb.bin"
    buf = np.memmap(str(shm), dtype=np.uint8, mode="w+", shape=(64, 64, 3))
    buf[:] = 7
    buf.flush()
    wrapper = tmp_path / "noisy_wrapper.py"
    wrapper.write_text(NOISY_WORKER_WRAPPER, encoding="utf-8")
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(WORK_DIR), str(REPO_ROOT)] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else []))
    env["CUDA_VISIBLE_DEVICES"] = ""
    cmd = [sys.executable, "-B", str(wrapper), str(WORK_DIR / "nav_policy_worker.py"), "--tiny", "--shm-path", str(shm),
           "--image-size", "64", "--device", "cpu", "--warmup-steps", "1"]
    reqs = [{"cmd": "reset", "episode_id": "1", "instruction": "go to the sofa"},
            {"cmd": "step", "proprio": [0.0] * 8, "temperature": 0.0},
            {"cmd": "step", "proprio": [0.0] * 8, "temperature": 0.0},
            {"cmd": "quit"}]
    r = subprocess.run(cmd, input="".join(json.dumps(q) + "\n" for q in reqs), env=env, capture_output=True,
                       text=True, timeout=300)
    assert r.returncode == 0, r.stderr[-3000:]
    lines = r.stdout.splitlines()
    assert lines and all(ln.startswith("IPC_JSON:") for ln in lines), lines
    msgs = [json.loads(ln[len("IPC_JSON:"):]) for ln in lines]
    assert msgs[0]["ready"] is True and msgs[1]["ok"] is True
    assert [0 <= int(m["action_id"]) < 4 for m in msgs[2:4]] == [True, True]
    assert msgs[-1]["event"] == "quit" and len(msgs) == 5
    for noise in ("NOISE_COLD_LOAD_NO_NEWLINE", "RAW_FD1_NOISE_COLD_LOAD", "NOISE_STEP_NO_NEWLINE",
                  "DUNDER_STDOUT_NOISE", "RAW_FD1_NOISE_STEP"):
        assert noise not in r.stdout and noise in r.stderr, noise
    # Importing the module (launcher preflight) must leave stdout alone
    r2 = subprocess.run([sys.executable, "-B", "-c", "import nav_policy_worker; print('IMPORT_STDOUT_OK')"],
                        env=env, capture_output=True, text=True, timeout=300)
    assert r2.returncode == 0 and "IMPORT_STDOUT_OK" in r2.stdout, r2.stderr[-2000:]


def test_merge_fails_closed_on_cross_worker_config_mismatch(fake: Dict[str, Path]) -> None:
    out = fake["tmp"] / "cfgmix"
    _run_eval(fake, out, "--worker-idx", "0", "--num-workers", "2")
    _run_eval(fake, out, "--worker-idx", "1", "--num-workers", "2", "--max-steps", "11")
    r = _run_eval(fake, out, "--merge-only", "--num-workers", "2", check=False)
    assert r.returncode != 0 and "workers disagree on max_steps" in r.stderr, r.stderr[-2000:]
    assert not (out / "summary.json").exists()

    out2 = fake["tmp"] / "cfgok"
    _shard_all(fake, out2, 2)
    base = {w: json.loads((out2 / f"w{w}_meta.json").read_text()) for w in (0, 1)}
    for key, val in (("image_size", 64), ("hfov_deg", 79.0), ("temperature", 0.7), ("min_stop_steps", 3),
                     ("worker_ready.fast_deltanet_backend", "triton_fwdsub"), ("worker_ready.action_exit_layer", 24)):
        m1 = json.loads(json.dumps(base[1]))
        if key.startswith("worker_ready."):
            m1["worker_ready"] = dict(m1.get("worker_ready") or {}, **{key.split(".", 1)[1]: val})
        else:
            m1[key] = val
        (out2 / "w1_meta.json").write_text(json.dumps(m1) + "\n", encoding="utf-8")
        r = _run_eval(fake, out2, "--merge-only", "--num-workers", "2", check=False)
        assert r.returncode != 0 and f"workers disagree on {key}" in r.stderr, (key, r.stderr[-2000:])
    (out2 / "w1_meta.json").write_text(json.dumps(base[1]) + "\n", encoding="utf-8")
    _run_eval(fake, out2, "--merge-only", "--num-workers", "2")
    summ = json.loads((out2 / "summary.json").read_text())
    assert summ["num_episodes"] == N_EPISODES and summ["temperature"] == 0.0 and summ["min_stop_steps"] == 0
