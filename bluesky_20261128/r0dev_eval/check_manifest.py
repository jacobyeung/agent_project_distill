"""Load r0_dev.jsonl with the staged eval code; check gold never reaches model_input; check media set == tar members."""
import json, re, sys
sys.path.insert(0, sys.argv[1])
from spatial_v2 import eval_7bench_qa as E
man, members = sys.argv[2], sys.argv[3]
items = E.load_items(man, benchmark="r0_dev")   # raises on gold keys in model_input, tool text, duplicate qids
assert len(items) == E.BENCHMARKS["r0_dev"]["expected_count"] == 2169
def walk(x, path="model_input"):
    if isinstance(x, dict):
        for k, v in x.items():
            yield from walk(v, f"{path}.{k}")
    elif isinstance(x, list):
        for i, v in enumerate(x):
            yield from walk(v, f"{path}[{i}]")
    else:
        yield path, x
key_hits = val_eq = num_tok = 0
none_gold = 0
for it in items:
    assert it.benchmark == "r0_dev" and it.qid.startswith("r0_dev:")
    if it.gold is None: none_gold += 1
    E.assert_no_gold_in_model_input(it.model_input)
    for p, v in walk(it.model_input):
        if any(seg.split("[")[0].lower() in E.GOLD_KEYS for seg in p.split(".")): key_hits += 1
        if str(v) == str(it.gold) and not p.endswith(".benchmark"): val_eq += 1
    if it.answer_type == "numeric" and re.search(r"(?<![\w.])" + re.escape(str(it.gold)) + r"(?![\w.])", str(it.model_input["question"])):
        num_tok += 1
    # gold letter must be scorable against options; numeric gold must parse
    if it.answer_type == "mcq": assert E.gold_letter(it.gold, it.options) is not None
    else: assert E.parse_number(it.gold) is not None
paths = {p for it in items for p in it.model_input["media"]["frame_paths"]}
mem = {l.strip() for l in open(members) if l.strip()}
print(json.dumps({"n_items": len(items), "item_set_sha256": E.item_set_sha256(items), "gold_key_paths_in_model_input": key_hits,
                  "model_input_values_equal_to_gold": val_eq, "numeric_gold_as_token_in_question": num_tok, "gold_none": none_gold,
                  "media_paths": len(paths), "tar_members": len(mem), "paths_missing_from_tar": len(paths - mem),
                  "tar_members_unreferenced": len(mem - paths)}))
