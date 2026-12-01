# G1 read-out: Stage-2 parent vs sealed Stage-3 on the fixed slice

Slice: vsi5130 1,330 items (fixed K per category, answer-blind sha256 order) + dsi 1,000 (full). Slice macro = mean over the slice's categories of the official per-question score (not the official full-set number).

| vsi5130 category | n | S2 | NEW | B0b | B0r | B1b |
|---|---:|---:|---:|---:|---:|---:|
| obj_appearance_order | 120 | 69.2 | 75.8 | 63.3 | 63.3 | 69.2 |
| object_abs_distance | 150 | 38.4 | 45.4 | 39.1 | 39.3 | 48.1 |
| object_counting | 200 | 16.5 | 16.3 | 55.1 | 55.6 | 63.6 |
| object_rel_direction_easy | 80 | 72.5 | 71.2 | 57.5 | 53.8 | 90.0 |
| object_rel_direction_hard | 100 | 57.0 | 62.0 | 46.0 | 45.0 | 60.0 |
| object_rel_direction_medium | 100 | 64.0 | 64.0 | 53.0 | 56.0 | 78.0 |
| object_rel_distance | 150 | 55.3 | 58.7 | 54.0 | 53.3 | 65.3 |
| object_size_estimation | 200 | 56.8 | 55.4 | 67.2 | 66.8 | 68.2 |
| room_size_estimation | 150 | 29.1 | 22.4 | 55.7 | 56.3 | 51.8 |
| route_planning | 80 | 25.0 | 31.2 | 35.0 | 35.0 | 41.2 |
| **slice macro** | 1330 | 48.38 | 50.24 | 52.59 | 52.45 | 63.55 |
| **dsi official macro** | 1000 | 42.08 | 39.36 | 44.10 | 43.88 | 41.80 |

| answer statistic (vsi5130 slice) | S2 | NEW | B0b | B0r | B1b |
|---|---:|---:|---:|---:|---:|
| counting answers >= 5 (%) | 96.5 | 96.0 | 7.5 | 7.0 | 7.5 |
| counting modal answer (value, n) | (5.0, 159) | (5.0, 143) | (2.0, 102) | (2.0, 103) | (2.0, 141) |
| room size median (m2) | 10.37 | 6.25 | 14.00 | 14.00 | 17.60 |
| object size answers < 30 (%) | 26.0 | 28.0 | 6.5 | 6.5 | 6.5 |
| vsi5130 MC: share of letter A (%) | 39.4 | 36.0 | 26.5 | 26.2 | 23.2 |
| dsi: share of letter A (%) | 36.4 | 35.9 | 16.4 | 16.9 | 13.5 |

| identical parsed answers (%) | vsi5130 slice | dsi |
|---|---:|---:|
| S2 = NEW | 55.6 | 89.1 |
| S2 = B0b | 31.1 | 62.5 |
| S2 = B0r | 30.7 | 61.9 |
| NEW = B0b | 28.1 | 59.5 |
| NEW = B0r | 28.2 | 59.2 |
| B0b = B0r | 92.0 | 97.4 |
| NEW = B1b | 28.8 | 44.2 |

Paired bootstrap 95% CI of macro differences (10,000 draws, seed 0):
- vsi5130 slice: S2 - B0b = -4.21 [-7.24, -1.24]
- vsi5130 slice: S2 - B0r = -4.07 [-7.13, -1.08]
- vsi5130 slice: NEW - S2 = +1.87 [+0.08, +3.66]
- dsi: S2 - B0b = -2.02 [-5.98, +1.95]
- dsi: S2 - B0r = -1.80 [-5.84, +2.19]
- dsi: NEW - S2 = -2.73 [-5.05, -0.53]
