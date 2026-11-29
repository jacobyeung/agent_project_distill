# B1 (m544) pre-VLA HF checkpoint on Orchard (read-only lookup, 2026-11-29)
1. No unpacked HF dir exists under /project/community/jjyeung/45e92888780e/bind/ (only train_*.sh wrappers, incl. train_b1_544*.sh).
2. m544 lives only inside the tar: /project/community/jjyeung/okh7/i_bb09a77d/m.tar (21.58 GB, Nov 15).
3. Member prefix: ap/8865619b/runs/469ddece/m544/full_weights/ (artifact: ap/93ccadab/m544/artifact.json, sha256 1d6eeb28f516...).
4. full_weights has model-0000{1..5}-of-00005.safetensors (~19 GB), model.safetensors.index.json, full_weights.json. Nothing else.
5. NOT present: config.json, preprocessor_config.json, chat_template.jinja, tokenizer files. heads.pt is a sibling member (not needed).
6. Job 176717 (log .../45e92888780e/logs/j_176717.out) trained B1 from this tar (B1_BIND line) and exported to gs://cmu-gpucloud-jjyeung/vla_libero/B1_spd5_s0_s17_k10_j176717/ (post-VLA pytorch_model.pt, not pre-VLA HF).
7. Base files to borrow (same Qwen3.5-9B arch; header-checked equal names/shapes per train_b1_544.sh): /project/community/jjyeung/orch_qwen_stage/qwen35_9b_model/ has config.json, preprocessor_config.json, chat_template.jinja, tokenizer.json, tokenizer_config.json, vocab.json, merges.txt, video_preprocessor_config.json.
8. To set HF_BASELINE_DIR: extract only full_weights/* from the tar into a new dir on Orchard /scratch (a write; this lane did none), then add the base JSON/jinja/tokenizer files (symlink or copy). Use ABSOLUTE tar member names: ap/8865619b/runs/469ddece/m544/full_weights.
9. Safetensors shards are named model-0000N-of-00005; the base dir uses model.safetensors-0000N-of-00004. Keep m544 index.json with its own shards.
10. Zero writes, edits, deletes, git, or Slurm done; one-line gcloud-free SSH (alias orchard) only.
