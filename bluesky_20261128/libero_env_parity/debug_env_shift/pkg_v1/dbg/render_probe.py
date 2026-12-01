"""Render the first policy observation of LIBERO / LIBERO-Plus episodes exactly as kit/vl_eval.py produces it, and record
fingerprints of the scene, the physics state and the loaded GL libraries.

Per episode (fresh env per episode, as vl_eval does for +Cam where every episode is its own task):
  env = OffScreenRenderEnv(bddl, 256, 256); env.seed(SEED); env.reset(); obs = env.set_init_state(init_states[trial]);
  WAIT x env.step(DUMMY); image = obs[...][::-1, ::-1]   (vl_eval.py lines 135-174)
usage: render_probe.py OUT.npz SEED WAIT task:trial[,task:trial...]
Writes OUT.npz with agent0 (frame right after set_init_state), agent, wrist (first policy frame), keys and a JSON 'info'."""
import hashlib, json, os, pathlib, sys, time
import numpy as np

out, seed, wait = sys.argv[1], int(sys.argv[2]), int(sys.argv[3])
pairs = [tuple(int(v) for v in p.split(":")) for p in sys.argv[4].split(",") if p]
from libero.libero import benchmark, get_libero_path
from libero.libero.envs import OffScreenRenderEnv
DUMMY = [0.0] * 6 + [-1.0]


def h(a):
    return hashlib.sha256(np.ascontiguousarray(a).tobytes()).hexdigest()[:16]


def loaded_libs():
    keep = ("OSMesa", "libGL", "LLVM", "gallium", "Qt5Gui", "libGLX", "GLdispatch", "glapi", "libEGL", "mujoco", "cv2", "opencv")
    s = set()
    try:
        for line in open("/proc/self/maps"):
            p = line.split()[-1] if line.strip() else ""
            if p.startswith("/") and any(k in p for k in keep):
                s.add(p)
    except OSError:
        pass
    return sorted(s)


suite = benchmark.get_benchmark_dict()["libero_spatial"]()
np.random.seed(seed)
A0, A, Wr, keys, fps = [], [], [], [], []
gl_info = {}
t_start = time.time()
for task_id, trial in pairs:
    t0 = time.time()
    task = suite.get_task(task_id)
    bddl = pathlib.Path(get_libero_path("bddl_files")) / task.problem_folder / task.bddl_file
    env = OffScreenRenderEnv(bddl_file_name=str(bddl), camera_heights=256, camera_widths=256)
    env.seed(seed)
    init_states = suite.get_task_init_states(task_id)
    env.reset()
    m = env.env.sim.model
    fp = {"body_pos": h(np.asarray(m.body_pos)), "body_quat": h(np.asarray(m.body_quat)),
          "cam_pos": h(np.asarray(m.cam_pos)), "cam_quat": h(np.asarray(m.cam_quat)), "cam_fovy": h(np.asarray(m.cam_fovy)),
          "rng_after_reset": h(np.random.get_state()[1])}
    obs = env.set_init_state(init_states[trial])
    a0 = np.ascontiguousarray(obs["agentview_image"][::-1, ::-1])
    for _ in range(wait):
        obs, _, _, _ = env.step(DUMMY)
    if not gl_info:
        try:
            from OpenGL import GL
            gl_info = {k: (GL.glGetString(getattr(GL, k)) or b"").decode() for k in ("GL_RENDERER", "GL_VERSION", "GL_VENDOR")}
        except Exception as ex:  # noqa: BLE001
            gl_info = {"error": f"{type(ex).__name__}: {str(ex)[:200]}"}
    fp["sim_state_after_wait"] = h(env.env.sim.get_state().flatten())
    A0.append(a0)
    A.append(np.ascontiguousarray(obs["agentview_image"][::-1, ::-1]))
    Wr.append(np.ascontiguousarray(obs["robot0_eye_in_hand_image"][::-1, ::-1]))
    keys.append([task_id, trial])
    fp.update(key=[task_id, trial], task=task.name, seconds=round(time.time() - t0, 2))
    fps.append(fp)
    env.close()
    print("EP", task_id, trial, json.dumps(fp), flush=True)

import importlib
vers = {}
for mod in ("numpy", "mujoco", "robosuite", "cv2", "skimage", "PIL", "OpenGL", "future"):
    try:
        mm = importlib.import_module(mod)
        vers[mod] = [getattr(mm, "__version__", "?"), getattr(mm, "__file__", "?")]
    except Exception as ex:  # noqa: BLE001
        vers[mod] = ["FAIL", str(ex)[:120]]
info = {"gl": gl_info, "libs": loaded_libs(), "versions": vers, "env": {k: os.environ.get(k, "") for k in
        ("MUJOCO_GL", "PYOPENGL_PLATFORM", "LD_LIBRARY_PATH", "PYTHONPATH", "LIBERO_CONFIG_PATH", "LP_NUM_THREADS", "GALLIUM_DRIVER")},
        "fingerprints": fps, "seconds": round(time.time() - t_start, 1)}
np.savez_compressed(out, agent0=np.stack(A0), agent=np.stack(A), wrist=np.stack(Wr), keys=np.asarray(keys), info=np.array(json.dumps(info)))
print("GL", json.dumps(gl_info)); print("LIBS", json.dumps(info["libs"])); print("VERS", json.dumps(vers))
print("RENDER_PROBE_DONE", len(keys), "episodes", info["seconds"], "s", flush=True)
