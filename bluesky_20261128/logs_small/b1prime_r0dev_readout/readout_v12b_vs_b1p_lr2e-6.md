## Scores (n questions present in every file: 2169)

| reading | n | micro | macro | unparsed | truncated |
|---|---:|---:|---:|---:|---:|
| v1.2b | 2169 | 50.55 | 49.53 | 0 | 0 |
| B0 | 2169 | 44.08 | 44.39 | 4 | 0 |
| v1.1 | 2169 | 43.20 | 44.71 | 0 | 162 |
| B1p_primary | 2169 | 52.83 | 52.60 | 0 | 2169 |
| B1p_secondary | 2169 | 48.85 | 48.32 | 48 | 0 |

## Per-family score (x100)

| family | n | v1.2b | B0 | v1.1 | B1p_primary | B1p_secondary | v1.2b - B1p_primary | v1.2b - B1p_secondary |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| obj_appearance_order | 246 | 54.07 | 50.00 | 52.44 | 61.38 | 48.78 | -7.32 | +5.28 |
| object_abs_distance | 290 | 39.31 | 34.59 | 35.86 | 38.79 | 38.38 | +0.52 | +0.93 |
| object_counting | 385 | 52.75 | 37.95 | 15.27 | 51.09 | 49.09 | +1.66 | +3.66 |
| object_rel_direction_easy | 192 | 65.62 | 55.73 | 61.46 | 69.79 | 68.23 | -4.17 | -2.60 |
| object_rel_direction_hard | 192 | 40.10 | 30.73 | 43.23 | 41.15 | 39.06 | -1.04 | +1.04 |
| object_rel_direction_medium | 194 | 52.06 | 40.72 | 58.25 | 55.15 | 55.15 | -3.09 | -3.09 |
| object_rel_distance | 279 | 57.71 | 53.05 | 58.78 | 61.29 | 57.35 | -3.58 | +0.36 |
| object_size_estimation | 293 | 50.68 | 50.65 | 46.93 | 52.22 | 45.63 | -1.54 | +5.05 |
| room_size_estimation | 98 | 33.47 | 46.12 | 30.20 | 42.55 | 33.16 | -9.08 | +0.31 |

## Paired statistic: v1.2b minus B1' (macro; bootstrap 10000 draws, seed 0, fresh generator per cell)

| cell | subset | n | diff | 95% CI | McNemar (ref-only / B1'-only, p) | dev label |
|---|---|---:|---:|---|---|---|
| v1.2b - B1p_primary | all | 2169 | -3.07 | [-5.08, -1.04] | 243 / 295, p=0.0278 | LOSS |
| v1.2b - B1p_primary | parsed in both | 2169 | -3.07 | [-5.08, -1.04] | 243 / 295, p=0.0278 | LOSS |
| v1.2b - B1p_secondary | all | 2169 | +1.22 | [-0.88, +3.25] | 294 / 257, p=0.125 | TIE |
| v1.2b - B1p_secondary | parsed in both | 2121 | +0.03 | [-2.03, +2.11] | 270 / 257, p=0.601 | TIE |
