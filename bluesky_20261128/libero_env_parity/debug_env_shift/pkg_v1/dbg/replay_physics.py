"""Open-loop replay of the kit's 10 recorded demos, reproducing kit/vl_eval.py --replay_spec with kit/vl_replay_server.py
(chunk 8, past-the-end pad = zeros with the last gripper) without the websocket hop. Physics only: the actions never
depend on the images. Original-environment reference (11-11 OSMesa and EGL runs, 11-16 re-run): steps
w0 80 77 87 107 116, w1 71 78 113 149 123, all successful.
usage: replay_physics.py SPEC.json WORKER WORKERS OUT.jsonl"""
import hashlib, json, pathlib, sys, time
import numpy as np
from libero.libero import benchmark, get_libero_path
from libero.libero.envs import OffScreenRenderEnv

spec, w, W, out = json.load(open(sys.argv[1])), int(sys.argv[2]), int(sys.argv[3]), sys.argv[4]
DUMMY = [0.0] * 6 + [-1.0]
SEED, WAIT, CHUNK = 7, 10, 8          # vl_eval defaults: --seed 7, --replay_wait 10; vl_replay_server chunk 8
suite = benchmark.get_benchmark_dict()["libero_spatial"]()
pairs = [(r["task_id"], k) for k, r in enumerate(spec["episodes"])][w::W]
np.random.seed(SEED)
env, env_task = None, None
fh = open(out, "a")
for task_id, trial in pairs:
    task = suite.get_task(task_id)
    if env_task != task_id:
        if env is not None:
            env.close()
        bddl = pathlib.Path(get_libero_path("bddl_files")) / task.problem_folder / task.bddl_file
        env = OffScreenRenderEnv(bddl_file_name=str(bddl), camera_heights=256, camera_widths=256)
        env.seed(SEED)
        env_task = task_id
    rep = spec["episodes"][trial]
    env.reset()
    obs = env.set_init_state(np.asarray(rep["init_state"], dtype=np.float64))
    acts = np.asarray(rep["actions"], dtype=np.float32)
    max_steps = int(rep["length"]) + 20
    t0, t, step, success = time.time(), 0, 0, False
    chunk = None
    while t < max_steps + WAIT:
        if t < WAIT:
            obs, _, _, _ = env.step(DUMMY)
            t += 1
            continue
        if step % CHUNK == 0 or chunk is None:   # model2libero_interface refresh rule; server returns a[step:step+8] (+pad)
            c = acts[step: step + CHUNK]
            if len(c) < CHUNK:
                pad = np.zeros((CHUNK - len(c), acts.shape[1]), np.float32); pad[:, 6] = acts[-1, 6]
                c = np.concatenate([c, pad])
            chunk = c
        r = chunk[step % CHUNK][None]
        world, rot, grip_raw = np.array(r[0, :3]), np.array(r[0, 3:6]), np.array(r[0, 6:7])
        grip = 1.0 - 2.0 * (float(np.asarray(grip_raw).reshape(-1)[0]) > 0.5)
        action = np.concatenate([world.reshape(-1), rot.reshape(-1), [grip]])
        obs, _, done, _ = env.step(action.tolist())
        if done:
            success = True
            break
        t += 1
        step += 1
    st = hashlib.sha256(env.env.sim.get_state().flatten().tobytes()).hexdigest()[:16]
    rec = {"task_id": task_id, "trial": trial, "episode_index": rep["episode_index"], "success": success, "steps": step,
           "final_state": st, "body_pos": hashlib.sha256(np.asarray(env.env.sim.model.body_pos).tobytes()).hexdigest()[:16],
           "seconds": round(time.time() - t0, 1)}
    fh.write(json.dumps(rec) + "\n"); fh.flush()
    print("REPLAY", json.dumps(rec), flush=True)
if env is not None:
    env.close()
print("REPLAY_DONE", w, flush=True)
