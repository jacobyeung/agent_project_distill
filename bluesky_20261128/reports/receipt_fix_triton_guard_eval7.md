# receipt_fix_triton_guard_eval7 (2026-11-29)
1. spatial_v2/eval_7bench_qa.py: NoExternalCallsGuard._popen_block now allows Popen only if argv[0] basename is in {ptxas,cuobjdump,nvdisasm,gcc,g++,cc,clang,ld,ldconfig} or path contains triton/backends/, AND a stack frame filename contains /triton/ (or \triton\).
2. Allowed calls go to guard.toolchain_calls (guard.tool_calls stays empty); everything else still raises ZeroToolViolation and is logged in guard.violations. os/socket blocks unchanged (added `import traceback`).
3. Tests added in spatial_v2/tests/test_stage3_eval.py: test_guard_allows_triton_toolchain_subprocess (gcc from fake /triton/ frame allowed; bash from /triton/ frame still blocked), test_guard_blocks_non_triton_subprocess (ptxas, gcc, bash without triton frame blocked).
4. Synced to trinity-2-28.ib (md5 eval_7bench_qa.py 6e7134326bf05956ad2fa536693f0ca3, test_stage3_eval.py d9232508200415a749dd2f0d470baad6, both match).
5. CPU pytest test_stage3_eval.py (CUDA_VISIBLE_DEVICES=""): p1cpu (transformers 5.12.1) 63 passed; tf530 (5.3.0) 63 passed.
6. Repacked tar with the identical 54-member list (only the 2 files refreshed); previous tar and sha kept as *.prev_m4 in bluesky_20261128/logs/.
7. Uploaded via gcloud_orchard.sh to gs://cmu-gpucloud-jjyeung/spatial_v2/stage2_data_v1/spatial_v2_code_s3_v11.tar.zst (+ .sha256). Remote 404281 bytes; SHA-256 49294791f9ba27a12c43949ad60d49e10d99386bb640e830ee0cffd29f6fd336 (matches).
8. No Orchard/Slurm jobs, no GPU, no deletions, no Git. The 3-minute wait before the upload was satisfied (about 9 min after launch). I did not check whether the LIBERO smoke job was already pulling S3_TAR.
9. Scratch work dir: /scratch/jjyeung/fix_triton_repack. I also rsynced both files to /tmp on 2-28 by mistake (stray copies; not deleted).
