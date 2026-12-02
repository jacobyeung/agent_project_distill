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

| family | n | v1.2b | B0 | v1.1 | B1_free256 | B1_prefill32 | B1p_primary | B1p_secondary | B0 - B1p_primary | B0 - B1p_secondary |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| obj_appearance_order | 246 | 54.07 | 50.00 | 52.44 | 59.35 | 57.72 | 61.38 | 48.78 | -11.38 | +1.22 |
| object_abs_distance | 290 | 39.31 | 34.59 | 35.86 | 38.03 | 38.10 | 38.79 | 38.38 | -4.21 | -3.79 |
| object_counting | 385 | 52.75 | 37.95 | 15.27 | 52.29 | 51.95 | 51.09 | 49.09 | -13.14 | -11.14 |
| object_rel_direction_easy | 192 | 65.62 | 55.73 | 61.46 | 58.33 | 58.85 | 69.79 | 68.23 | -14.06 | -12.50 |
| object_rel_direction_hard | 192 | 40.10 | 30.73 | 43.23 | 37.50 | 36.98 | 41.15 | 39.06 | -10.42 | -8.33 |
| object_rel_direction_medium | 194 | 52.06 | 40.72 | 58.25 | 45.88 | 41.75 | 55.15 | 55.15 | -14.43 | -14.43 |
| object_rel_distance | 279 | 57.71 | 53.05 | 58.78 | 53.41 | 53.41 | 61.29 | 57.35 | -8.24 | -4.30 |
| object_size_estimation | 293 | 50.68 | 50.65 | 46.93 | 53.96 | 54.74 | 52.22 | 45.63 | -1.57 | +5.02 |
| room_size_estimation | 98 | 33.47 | 46.12 | 30.20 | 55.51 | 55.31 | 42.55 | 33.16 | +3.57 | +12.96 |

## Paired statistic: B0 minus B1' (macro; bootstrap 10000 draws, seed 0, fresh generator per cell)

| cell | subset | n | diff | 95% CI | McNemar (ref-only / B1'-only, p) | dev label |
|---|---|---:|---:|---|---|---|
| B0 - B1p_primary | all | 2169 | -8.21 | [-10.52, -5.82] | 276 / 477, p=2.27e-13 | LOSS |
| B0 - B1p_primary | parsed in both | 2165 | -8.18 | [-10.51, -5.80] | 276 / 476, p=2.89e-13 | LOSS |
| B0 - B1p_secondary | all | 2169 | -3.92 | [-6.24, -1.53] | 325 / 437, p=5.63e-05 | LOSS |
| B0 - B1p_secondary | parsed in both | 2118 | -5.29 | [-7.71, -2.86] | 299 / 436, p=4.9e-07 | LOSS |
