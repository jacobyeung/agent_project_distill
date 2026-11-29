# Receipt: verify all 4 GCS code tarballs (2026-11-29)
| tarball | bytes | download | zstd -dc \| tar -tf - | sha256sum -c |
|---|---|---|---|---|
| spatial_v2_code_v11 | 342211 | 0 | 0/0 | OK |
| spatial_v2_code_s3_v11 | 404281 | 0 | 0/0 | OK |
| nav_e2e_code_v3_fsdp2 | 94710 | 0 | 0/0 | OK |
| vla_libero_s2_code_v1 (rebuilt) | 53405 | 0 | 0/0 | OK |
Rebuilt vla tar sha256 f6e5fa1023a16babad91a216594e007dfba68833269237490e3096362a4e59c0; lists test_vla_libero_s2.py, geo_to_base.py, eval/train/dataset .py, orchard_vla_libero_s2_launch.sh. Corrupt copy kept at logs/vla_libero_s2_code_v1.tar.zst.prev_corrupt. Verify dir: /tmp/verify_4tars_38549. No rebuild needed for the other 3.
