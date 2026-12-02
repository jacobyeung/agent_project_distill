## Scores (n questions present in every file: 2169)

| reading | n | micro | macro | unparsed | truncated |
|---|---:|---:|---:|---:|---:|
| v1.2b | 2169 | 50.55 | 49.53 | 0 | 0 |
| B0 | 2169 | 44.08 | 44.39 | 4 | 0 |
| v1.1 | 2169 | 43.20 | 44.71 | 0 | 162 |
| B1_free256 | 2169 | 50.35 | 50.47 | 0 | 0 |
| B1_prefill32 | 2169 | 49.84 | 49.87 | 0 | 0 |
| B1p_primary | 2169 | 52.83 | 52.60 | 0 | 2169 |
| B1p_secondary | 2169 | 48.85 | 48.32 | 48 | 0 |

## Per-family score (x100)

| family | n | v1.2b | B0 | v1.1 | B1_free256 | B1_prefill32 | B1p_primary | B1p_secondary | B1_prefill32 - B1p_primary | B1_prefill32 - B1p_secondary |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| obj_appearance_order | 246 | 54.07 | 50.00 | 52.44 | 59.35 | 57.72 | 61.38 | 48.78 | -3.66 | +8.94 |
| object_abs_distance | 290 | 39.31 | 34.59 | 35.86 | 38.03 | 38.10 | 38.79 | 38.38 | -0.69 | -0.28 |
| object_counting | 385 | 52.75 | 37.95 | 15.27 | 52.29 | 51.95 | 51.09 | 49.09 | +0.86 | +2.86 |
| object_rel_direction_easy | 192 | 65.62 | 55.73 | 61.46 | 58.33 | 58.85 | 69.79 | 68.23 | -10.94 | -9.38 |
| object_rel_direction_hard | 192 | 40.10 | 30.73 | 43.23 | 37.50 | 36.98 | 41.15 | 39.06 | -4.17 | -2.08 |
| object_rel_direction_medium | 194 | 52.06 | 40.72 | 58.25 | 45.88 | 41.75 | 55.15 | 55.15 | -13.40 | -13.40 |
| object_rel_distance | 279 | 57.71 | 53.05 | 58.78 | 53.41 | 53.41 | 61.29 | 57.35 | -7.89 | -3.94 |
| object_size_estimation | 293 | 50.68 | 50.65 | 46.93 | 53.96 | 54.74 | 52.22 | 45.63 | +2.53 | +9.11 |
| room_size_estimation | 98 | 33.47 | 46.12 | 30.20 | 55.51 | 55.31 | 42.55 | 33.16 | +12.76 | +22.14 |

## Paired statistic: B1_prefill32 minus B1' (macro; bootstrap 10000 draws, seed 0, fresh generator per cell)

| cell | subset | n | diff | 95% CI | McNemar (ref-only / B1'-only, p) | dev label |
|---|---|---:|---:|---|---|---|
| B1_prefill32 - B1p_primary | all | 2169 | -2.73 | [-5.11, -0.28] | 340 / 427, p=0.00188 | LOSS |
| B1_prefill32 - B1p_primary | parsed in both | 2169 | -2.73 | [-5.11, -0.28] | 340 / 427, p=0.00188 | LOSS |
| B1_prefill32 - B1p_secondary | all | 2169 | +1.55 | [-0.84, +3.94] | 387 / 385, p=0.971 | TIE |
| B1_prefill32 - B1p_secondary | parsed in both | 2121 | +0.18 | [-2.20, +2.56] | 358 / 385, p=0.34 | TIE |
