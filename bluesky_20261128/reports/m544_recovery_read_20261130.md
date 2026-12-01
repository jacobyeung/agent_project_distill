# m544 recovery read (2026-11-30, read-only)

Tags: [V] verified by direct read this session, [I] inferred.

## Headline
[V] Raw m544 survives on GCS. `gs://cmu-gpucloud-jjyeung/q8/8865619b/469ddece_mstop.tar.part00..03-of-04` (4 x 5,395,758,080 B = 21.58 GB, created 2026-11-14T14:04Z). The first tar member of part00 is `m544/` (read 2 KB by range request). Size matches the lost Orchard `m.tar` (21.58 GB, /scratch/.../reports/orchard_b1_m544_path_20261129.md item 2).
[I] These parts are the step-544 stop export itself. m.tar was a repack (member prefix `ap/8865619b/runs/469ddece/m544/full_weights/`, plus `ap/93ccadab/m544/artifact.json`). Exact byte equality with m.tar is not provable (m.tar is gone); equality of the tensors is checkable via artifact sha 1d6eeb28... and m.tar header-check sha 3ed73aea (VLA_KITS_RECOVERY_20261116.md:9).
GCS MD5 (base64): part00 `Xi20/vGu9vdj15wMHN+O6g==`, part01 `SC1jCb+r3+hOIxmdQf/RJw==`, part02 `pee0rwP+yLJnYro5Y5c1OA==`, part03 `2zzgIpB5yO/jWVnCfIHnDw==`.
Project record already treats mstop as step 544: RECOVERY_MAP_2_18_OUTAGE_20261115.md:33 ("step-544 export ... GCS q8/8865619b/469ddece_mstop.tar.part00..03-of-04 ... verified 16:55Z") and :38 ("pull mstop from GCS ... 21.6 GB"). Orchard job 170008 official VSI read of step 544 used this export (OFFICIAL_VSI_DIRECT_STEP544_20261115.md).
The Orchard recovery inventory (reports/orchard_recovery_inventory.md:14,57,85) says "Not on GCS" and "lost". That statement is wrong for the `q8/8865619b/` prefix; nobody listed it.
Unknown: whether the mstop export contains `config.json`/tokenizer (m.tar lacked them; borrow from base Qwen3.5-9B snapshot c2022362 as the existing B1 eval did); whether `heads.pt` is inside (not needed).

## Q1 Recipe
- m544 = LEG-S1 step 544 (`1d6eeb28`), run 469ddece, kit 07ca49df, Orchard job 169097 on 4 x H100 `advanced`; stopped by the wall/budget guard at step 544 of a planned 1,000 (ORCHARD_CONTINUATION_PACKET_469DDECE_20261114.md:16-17; LEGS1_CONTINUATION_PRELAUNCH_20261115.md:5). Continuation 545-1000 never ran.
- Warm start from CP1 m200 (LEG_S1_TREE_20261111.md:13); trained Qwen3.5-9B full fine-tune LM LR 6e-6 (reports/w1_student_state.md:8), 32 frames, world 4, seed 17, 288 rows/step (NEXT_LEG_DECISION_20261117.md:257), routing rows 57,136 + inherited VQA rows (LEG_S1_TREE:15). Original submissions 168826 (first production submit, LEG_S1_TREE:69); tree = trinity-1-18 `tree_s1_admissionfix_168872` (NEXT_LEG_TREE_REBUILD_20261115.md:4).
- Wall time: 131.1 s/step (LEGS1_CONTINUATION_PRELAUNCH:5) x 544 = 71,318 s = 19.8 h; [I] about 79 H100-hours (4 GPUs). Matches 0.153 H100-h/step x 544 = 83 (handoff/w1_student_state).
- Note: the name "naive spatial-QA SFT" in the brief understates it; the LEG-S1 mix is routing programs + VQA rows (tool-call traces).

## Q2 Training code and data off Orchard
- Code: [V] `/data3/jjyeung/distill_src_archive/t_b01ce449beffe35b.tar` exists (9.9 MB, Nov 13), the sealed source of kit 07ca49df/run 469ddece (NEXT_LEG_TREE_REBUILD_20261115.md:4). The Orchard kit itself (venv, runtime, staged data) was in the wiped dirs. `/scratch/jjyeung/orch_cd/leg_s1_tree` does not exist on this node.
- Data: [I] not verified. `q7/7822a58d/` (142 GiB, "CP1-Rv kit inputs") and `q9/8865619b/` (about 36 x 2 GiB shards) on GCS are candidates; I did not open them. Parent CP1 m200 weights: [I] unlocated on GCS (`ae/` holds c346 shards, b7 evac tar 11 GB; Mind aws_evac); not checked further.

## Q3 Other copies
- GCS exports of the same run, [V] listed: `q8/8865619b/469ddece_m{1,50,100,200,400}.tar.part*` and `469ddece_mstop`, each 4 x 5.396 GB. m1..m400 are earlier steps, not 544.
- `q8/8865619b/state-copy/169097/` exists (not opened); the full-state (113 GB) copy was declared CLOSED/not run (LEGS1_STATE_COPY_TO_GCS_20261113.md:7).
- B1 LIBERO bundle `vla_libero/B1_spd5_s0_s17_k10_j176717/pytorch_model.pt` 19.16 GB: [V] a post-VLA fine-tuned descendant (10k steps), not raw m544; not exactly invertible.
- N1 v3 bundle `nav_e2e_vla/nav_e2e_N1_10pct_s17_k2500/final_bundle/policy_weights.safetensors` 18.84 GB: [V] fine-tuned descendant (2,500 nav steps), not invertible.
- B1 QA eval `spatial_v2/eval7/b1_m544_eval6_v1/` 8 MB: receipts only.
- Trinity mirrors of step 544 (trinity-1-18, 3-30, 2-28, reports/w1_student_state.md:74): [I] claimed in a note, paths not known, not checked (no ssh).

## Q4 Retrain
- Not the same baseline. [I] Seed 17 but 4-rank CUDA/FLA kernels, data-loader order and warm start are not bit-reproducible; the project's own packet says CPU equality does not establish the uninterrupted numerical trajectory (ORCHARD_CONTINUATION_PACKET:59). A retrain would be a new checkpoint, so sealed B1 results (QA, LIBERO, N1 v3) would not describe it. Also needs CP1 m200 parent and the data stores, whose locations are unconfirmed.
- Cost: about 20 h wall, about 79 H100-h.

## Ranking
1. Pull the GCS mstop parts into the N1_v4 job's /tmp on Orchard (GCS to Orchard, no Trinity transfer), cat the 4 parts, untar, check against artifact sha 1d6eeb28 and tensor header (760 tensors, 48 F32->BF16 dtype differences). Same weights as the sealed B1/N1 baselines, no admin ask. Needs: the m544 staging code in orchard_train_nav_vla.sh to accept the `m544/` layout (tar prefix differs from m.tar) and base config/tokenizer files from Qwen3.5-9B c2022362.
2. Ask the Orchard admins for recovery of m.tar: unnecessary now; only a fallback.
3. Retrain: about 79 H100-h, breaks comparability, parent and data unconfirmed.
4. Drop N1_v4: only if option 1 fails verification.
