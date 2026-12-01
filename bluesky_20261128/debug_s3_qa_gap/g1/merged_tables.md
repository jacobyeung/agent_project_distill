# Zero-tool spatial QA (bundle `5529a5a3cf663e95`)

| Benchmark | n | Official % | Micro % | Macro % |
|---|---:|---:|---:|---:|
| dsi | 1000 | 42.08 | 39.70 | 42.08 |
| vsi5130 | 1330 | 48.38 | 46.08 | 48.38 |

Unparsed answers: 0; generations that hit max_new_tokens: 86 (of 2330).

## dsi

| Category | n | Score % |
|---|---:|---:|
| Cam:dynamic scene | 304 | 36.18 |
| Cam:static scene | 142 | 33.80 |
| Obj-Cam distance | 72 | 65.28 |
| Obj-Cam orientation | 44 | 38.64 |
| Obj:moving cam | 349 | 40.40 |
| Obj:static cam | 89 | 38.20 |

## vsi5130

| Category | n | Score % |
|---|---:|---:|
| obj_appearance_order | 120 | 69.17 |
| object_abs_distance | 150 | 38.40 |
| object_counting | 200 | 16.50 |
| object_rel_direction_easy | 80 | 72.50 |
| object_rel_direction_hard | 100 | 57.00 |
| object_rel_direction_medium | 100 | 64.00 |
| object_rel_distance | 150 | 55.33 |
| object_size_estimation | 200 | 56.75 |
| room_size_estimation | 150 | 29.13 |
| route_planning | 80 | 25.00 |
