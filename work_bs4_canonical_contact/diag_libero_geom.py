import glob, json, math, time
import numpy as np
import torch
import torch.nn.functional as F

from spatial_v2.arm_c_loader import DEFAULT_DA3_DIR, ArmCPretrainedTrunk
from spatial_v2.config import NativeDepthConfig
from spatial_v2.fast_eval import _norm_rgb_imagenet
from spatial_v2.native_depth import NativeMetricDepthHead, NativePoseScaleGravityHead


def main():
    t0 = time.perf_counter()
    dev = torch.device("cuda")
    trunk = ArmCPretrainedTrunk(
        DEFAULT_DA3_DIR,
        delta_ckpt=None,
        trunk_mode="frozen",
        rope_max_coord=27,
        include_metric_teacher=False,
        compute_file_hashes=False,
    )
    cfg = NativeDepthConfig(d_in=trunk.d_cat, d_hidden=256)
    dh, ph = NativeMetricDepthHead(cfg), NativePoseScaleGravityHead(cfg)
    trunk.load_arm_c_delta(
        "/scratch/jjyeung/orch_home_distill/spatial_v2/runs/stage1b_geom_v1/v3/ckpt_best.pt",
        aux_modules={"depth_head": dh, "pose_head": ph},
        strict_trunk_keys=True,
        compute_file_hashes=False,
    )
    trunk, dh, ph = trunk.to(dev).eval(), dh.to(dev).eval(), ph.to(dev).eval()
    print(f"Loaded Stage-1B-Geom v3 in {time.perf_counter() - t0:.2f}s", flush=True)

    n_frames = 0
    t1 = time.perf_counter()
    for rp in sorted(glob.glob("/scratch/jjyeung/orch_home_distill/work_vla_where_cache/renders/*.npz")):
        with np.load(rp, allow_pickle=False) as d:
            agent = d["agent"]
            wrist = d["wrist"]
            adep = d["agent_depth"]
            wdep = d["wrist_depth"]
            Twa = d["T_world_agent"]
            Tww = d["T_world_wrist"]
            T = len(agent)
            for flip_x in (False, True):
                r_err_list, a_ar, w_ar, a_rat, w_rat, t_ang_list = [], [], [], [], [], []
                for idx in range(0, T, 4):
                    w_im = wrist[idx][:, ::-1].copy() if flip_x else wrist[idx]
                    a_im = agent[idx][:, ::-1].copy() if flip_x else agent[idx]
                    imgs = np.stack([w_im, a_im], axis=0)
                    rgb = _norm_rgb_imagenet(imgs, (280, 280)).to(dev)
                    with torch.no_grad(), torch.amp.autocast("cuda", dtype=torch.bfloat16):
                        tout = trunk(rgb)
                        geo = ph(tout, dh)
                    if n_frames == 0:
                        print("geo fields:", [f for f in dir(geo) if not f.startswith("_")])
                        print("pose_out fields:", [f for f in dir(geo.pose_out) if not f.startswith("_")])
                        print("tout fields:", [f for f in dir(tout) if not f.startswith("_")])
                    z = F.interpolate(geo.z_final.float(), size=(256, 256), mode="bilinear", align_corners=False)[0].cpu().numpy()
                    w_gt = wdep[idx][:, ::-1] if flip_x else wdep[idx]
                    a_gt = adep[idx][:, ::-1] if flip_x else adep[idx]
                    wm = (w_gt > 0.05) & (w_gt < 3.0)
                    am = (a_gt > 0.1) & (a_gt < 3.0)
                    w_r = float(np.median(z[0][wm] / w_gt[wm]))
                    a_r = float(np.median(z[1][am] / a_gt[am]))
                    w_rat.append(w_r)
                    a_rat.append(a_r)
                    w_ar.append(float(np.mean(np.abs(z[0][wm] / w_r - w_gt[wm]) / w_gt[wm])))
                    a_ar.append(float(np.mean(np.abs(z[1][am] / a_r - a_gt[am]) / a_gt[am])))

                    # Relative pose wrist -> agent from predicted rot, trans (check both w2c and c2w)
                    R_pred = geo.pose_out.rot[0].float().cpu().numpy()  # [2, 3, 3]
                    t_pred = geo.pose_out.trans[0].float().cpu().numpy()  # [2, 3]
                    # In spatial_v2, rot/trans is w2c: X_cam = R_w2c X_world + t_w2c => c2w = [R^T, -R^T t]
                    c2w = np.repeat(np.eye(4)[None], 2, axis=0)
                    for vi in range(2):
                        c2w[vi, :3, :3] = R_pred[vi].T
                        c2w[vi, :3, 3] = -R_pred[vi].T @ t_pred[vi]
                    T_rel_pred = np.linalg.inv(c2w[0]) @ c2w[1]
                    T_rel_gt = np.linalg.inv(Tww[idx]) @ Twa[idx]
                    R_err = T_rel_pred[:3, :3] @ T_rel_gt[:3, :3].T
                    ang = math.degrees(math.acos(np.clip((np.trace(R_err) - 1.0) / 2.0, -1.0, 1.0)))
                    r_err_list.append(ang)
                    tp = T_rel_pred[:3, 3]
                    tg = T_rel_gt[:3, 3]
                    cos_t = np.dot(tp, tg) / (np.linalg.norm(tp) * np.linalg.norm(tg) + 1e-8)
                    t_ang_list.append(math.degrees(math.acos(np.clip(cos_t, -1.0, 1.0))))
                    n_frames += 1
                print(
                    f"{rp.split('/')[-1]} flip_x={flip_x}: rel_rot_med={np.median(r_err_list):.2f}deg "
                    f"trans_ang={np.median(t_ang_list):.2f}deg "
                    f"agent_SI_AbsRel={np.mean(a_ar):.4f} (med_ratio={np.median(a_rat):.3f}) "
                    f"wrist_SI_AbsRel={np.mean(w_ar):.4f} (med_ratio={np.median(w_rat):.3f})",
                    flush=True,
                )
    print(f"Done {n_frames} pairs in {time.perf_counter() - t1:.2f}s ({(time.perf_counter()-t1)/max(n_frames,1)*1000:.1f} ms/pair)")


if __name__ == "__main__":
    main()
