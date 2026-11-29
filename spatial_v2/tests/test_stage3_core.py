"""Stage-3 core verification: AuxSlotReadout, G3 slot interventions, KV-cached zero-tool generation,
2-rank CPU FSDP2 Stage-3 training/export/cold-reload, and the zero `<tool_obs>` data contract."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List

import numpy as np
import pytest
import torch
import torch.distributed as dist
import torch.multiprocessing as mp

from spatial_v2.config import GeoControlSlotsConfig, SpatialV2UnifiedConfig
from spatial_v2.native_slots import (
    AUX_SLOT_TARGET_KEYS,
    AuxSlotReadout,
    apply_slot_intervention,
    compute_aux_slot_readout_loss,
    slot_shuffle_permutations,
)
from spatial_v2.stage2_data import DeterministicTraceTokenizer
from spatial_v2.stage2_model import SpatialV2Stage2Model
from spatial_v2.stage3_data import (
    Stage3MixedDataset,
    ZeroToolViolation,
    adapt_aux_targets_to_twin,
    assert_zero_tool_ids,
    assert_zero_tool_row,
    assert_zero_tool_sample,
    build_synthetic_stage3_batch,
    build_zero_tool_eval_inputs,
    derive_aux_slot_targets,
    empty_aux_slot_targets,
)
from spatial_v2.train_stage2 import cold_load_consolidated_bundle, export_consolidated_bundle
from spatial_v2.train_stage3 import (
    cold_load_stage_bundle,
    parse_args,
    run_stage3,
    state_dict_digest,
)

PKG_PARENT = Path(__file__).resolve().parents[2]


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _tiny(seed: int = 7, **overrides) -> SpatialV2Stage2Model:
    torch.manual_seed(seed)
    cfg = SpatialV2UnifiedConfig.spatial_v2_v1(vla_head_mode="none", tiny=True, **overrides)
    m = SpatialV2Stage2Model.from_unified_config(cfg, gradient_checkpointing=False)
    if hasattr(m.frontend, "fusion_gate"):
        with torch.no_grad():
            m.frontend.fusion_gate.fill_(0.15)
    return m


def _prompt_batch(seed: int = 3):
    b, _ = build_synthetic_stage3_batch(batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=64, seed=seed)
    plen = int(b["prompt_attention_mask"][0].sum())
    return b, b["input_ids"][:, :plen]


def _fwd(m, b, ids, **kw):
    ones = torch.ones_like(ids)
    return m(
        rgb_qwen=b["rgb_qwen"],
        rgb_da3=b["rgb_da3"],
        input_ids=ids,
        attention_mask=ones,
        prompt_attention_mask=ones.bool(),
        timestamps=b["timestamps"],
        return_logits=True,
        **kw,
    )


def _export_parent(model: SpatialV2Stage2Model, bdir: Path) -> str:
    info = export_consolidated_bundle(bundle_dir=bdir, model=model)
    return str(info["weights_sha256"])


# ---------------------------------------------------------------------------
# (a) AuxSlotReadout
# ---------------------------------------------------------------------------


def test_aux_slot_readout_default_off_zero_params_exact_parity() -> None:
    assert GeoControlSlotsConfig().use_aux_slot_readout is False
    assert SpatialV2UnifiedConfig.spatial_v2_v1(tiny=True).geo_slots.use_aux_slot_readout is False
    m_default = _tiny().eval()
    m_off = _tiny(use_aux_slot_readout=False).eval()
    assert m_default.aux_slot_readout is None
    assert not any(k.startswith("aux_slot_readout.") for k in m_default.state_dict())
    assert list(m_default.state_dict().keys()) == list(m_off.state_dict().keys())
    assert sum(p.numel() for n, p in m_default.named_parameters() if "aux_slot" in n) == 0
    b, ids = _prompt_batch()
    with torch.no_grad():
        o0 = _fwd(m_default, b, ids)
        o_off = _fwd(m_off, b, ids)
        m_default.enable_aux_slot_readout()
        o1 = _fwd(m_default, b, ids)
    assert (o0.logits - o_off.logits).abs().max().item() == 0.0
    assert (o0.logits - o1.logits).abs().max().item() == 0.0  # head never feeds the LM
    assert o0.aux_slot_readout is None and o1.aux_slot_readout is not None
    assert set(o1.aux_slot_readout.keys()) == set(AUX_SLOT_TARGET_KEYS.keys())

    # Loss dict / total loss untouched when the head is absent
    m_a, m_b = _tiny(seed=11).train(), _tiny(seed=11).train()
    m_a.whole_vis_mask_prob = m_b.whole_vis_mask_prob = 0.0
    bt, _ = build_synthetic_stage3_batch(batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=64, seed=5)
    kw = dict(
        rgb_qwen=bt["rgb_qwen"], rgb_da3=bt["rgb_da3"], input_ids=bt["input_ids"],
        attention_mask=bt["attention_mask"], prompt_attention_mask=bt["prompt_attention_mask"],
        labels=bt["labels"], timestamps=bt["timestamps"], view_mask=bt["view_mask"], batch=bt, return_logits=False,
    )
    torch.manual_seed(0)
    _, la, da = m_a(**kw)
    torch.manual_seed(0)
    _, lb, db = m_b(**kw)
    assert "l_aux_slot" not in da and float((la - lb).detach().abs()) == 0.0


def test_aux_slot_readout_grad_flow_into_slots() -> None:
    m = _tiny(seed=21, use_aux_slot_readout=True).train()
    m.whole_vis_mask_prob = 0.0
    assert isinstance(m.aux_slot_readout, AuxSlotReadout) and m.aux_slot_readout.num_rel_tokens == 4
    bt, _ = build_synthetic_stage3_batch(batch_size=2, num_views=2, grid_h=8, grid_w=8, seq_len=64, seed=9)
    out, loss, ld = m(
        rgb_qwen=bt["rgb_qwen"], rgb_da3=bt["rgb_da3"], input_ids=bt["input_ids"],
        attention_mask=bt["attention_mask"], prompt_attention_mask=bt["prompt_attention_mask"],
        labels=bt["labels"], timestamps=bt["timestamps"], view_mask=bt["view_mask"], batch=bt, return_logits=False,
    )
    assert float(ld["l_aux_slot"]) > 0.0 and torch.isfinite(loss)
    for task in AUX_SLOT_TARGET_KEYS:
        assert float(ld[f"aux_{task}_n"]) == 2.0
    l_aux, _ = compute_aux_slot_readout_loss(out.aux_slot_readout, bt)
    l_aux.backward()
    aux_params = list(m.aux_slot_readout.named_parameters())
    assert aux_params and all(p.grad is not None and p.grad.abs().sum() > 0 for _, p in aux_params)
    slot_grads = [p.grad for p in m.frontend.geo_slots.parameters() if p.grad is not None]
    assert slot_grads and any(g.abs().sum() > 0 for g in slot_grads)
    # Absent target keys -> zero loss but connected anchor (FSDP2 collective safety)
    l0, met = compute_aux_slot_readout_loss(out.aux_slot_readout, {})
    assert float(l0) == 0.0 and l0.requires_grad and met == {}


def test_aux_slot_readout_warm_load_from_stage2_bundle_and_legacy_reload() -> None:
    src = _tiny(seed=31)
    with tempfile.TemporaryDirectory() as td:
        s2 = Path(td) / "s2"
        _export_parent(src, s2)
        warm, info = cold_load_stage_bundle(s2, dtype=torch.float32, use_aux_slot_readout=True, aux_slot_readout_weight=0.3)
        assert info["warm_load_mode"] == "strict_minus_new_aux_head"
        assert info["gated_deltanet_fp32_count"] == 72 and info["da3_metric_exported"] is False
        assert warm.aux_slot_readout is not None and warm.aux_slot_readout_weight == 0.3
        src_sd, warm_sd = src.state_dict(), warm.state_dict()
        new_keys = set(warm_sd) - set(src_sd)
        assert new_keys and all(k.startswith("aux_slot_readout.") for k in new_keys)
        assert set(src_sd) <= set(warm_sd)
        assert all(torch.equal(src_sd[k].float(), warm_sd[k].float()) for k in src_sd)
        # Stage-3 style bundle (with aux head) reloads strictly through the legacy Stage-2 cold loader
        s3 = Path(td) / "s3"
        export_consolidated_bundle(bundle_dir=s3, model=warm)
        assert json.loads((s3 / "model_config.json").read_text())["use_aux_slot_readout"] is True
        legacy, _ = cold_load_consolidated_bundle(s3, device="cpu", dtype=torch.float32, offline=True)
        assert legacy.aux_slot_readout is not None
        leg_sd = legacy.state_dict()
        assert set(leg_sd) == set(warm_sd)
        assert all(torch.equal(leg_sd[k], warm_sd[k]) for k in new_keys)


# ---------------------------------------------------------------------------
# (b) G3 slot interventions
# ---------------------------------------------------------------------------


def test_slot_intervention_modes_batch1() -> None:
    m = _tiny(seed=41).eval()
    b, ids = _prompt_batch(seed=4)
    with torch.no_grad():
        ref = _fwd(m, b, ids)
        none = _fwd(m, b, ids, slot_intervention_mode="none")
        shuf = _fwd(m, b, ids, slot_intervention_mode="shuffle", slot_intervention_seed=0)
        shuf_again = _fwd(m, b, ids, slot_intervention_mode="shuffle", slot_intervention_seed=0)
        shuf_s1 = _fwd(m, b, ids, slot_intervention_mode="shuffle", slot_intervention_seed=1)
        zero = _fwd(m, b, ids, slot_intervention_mode="zero")
    assert ids.shape[0] == 1
    assert (none.logits - ref.logits).abs().max().item() == 0.0
    d_shuf = (shuf.logits - ref.logits).abs().max().item()
    d_zero = (zero.logits - ref.logits).abs().max().item()
    assert d_shuf > 1e-3 and d_zero > 1e-3
    assert (shuf.logits - shuf_again.logits).abs().max().item() == 0.0  # deterministic
    assert (shuf.logits - shuf_s1.logits).abs().max().item() > 0.0  # seed-dependent
    assert torch.count_nonzero(zero.injected_slot_tokens) == 0
    assert torch.equal(none.injected_slot_tokens, ref.slots.slot_tokens)
    # Slot geometry itself is untouched (interventions act only on LM injection)
    assert torch.equal(shuf.slots.center_3d, ref.slots.center_3d)
    with pytest.raises(ValueError):
        _fwd(m, b, ids, slot_intervention_mode="drop")


def test_slot_shuffle_is_derangement_and_whole_token_permutation_is_noop() -> None:
    perms = slot_shuffle_permutations(36, 64, seed=0)
    assert perms.shape == (8, 36)
    ar = torch.arange(36)
    for g in range(8):
        assert sorted(perms[g].tolist()) == list(range(36)) and bool((perms[g] != ar).all())
    assert len({tuple(p.tolist()) for p in perms}) > 1
    x = torch.randn(1, 36, 64)
    y, _ = apply_slot_intervention(x, "shuffle", seed=0)
    # per-channel marginals preserved, slot identities rebound
    assert torch.allclose(torch.sort(x, dim=1).values, torch.sort(y, dim=1).values)
    assert not torch.equal(x, y)
    # Why whole-token shuffling cannot serve G3: slot cross-attention has no slot positional code.
    m = _tiny(seed=43).eval()
    sca = m.slot_cross_attns["16"]
    h = torch.randn(1, 5, 128)
    s = torch.randn(1, 36, 64)
    with torch.no_grad():
        a = sca(h, slot_tokens=s)
        bperm = sca(h, slot_tokens=s[:, torch.randperm(36)])
    assert (a - bperm).abs().max().item() < 1e-5


# ---------------------------------------------------------------------------
# (c) KV-cached zero-tool generation
# ---------------------------------------------------------------------------


def test_generate_zero_tool_kv_cache_parity_and_cache_position() -> None:
    import transformers
    import transformers.models.qwen3_5.modeling_qwen3_5 as qm

    m = _tiny(seed=51).eval()
    b, ids = _prompt_batch(seed=6)
    cache = m.new_lm_cache()
    if hasattr(qm, "Qwen3_5DynamicCache"):
        assert type(cache).__name__ == "Qwen3_5DynamicCache"  # transformers 5.3.x
    else:
        assert type(cache).__name__ == "DynamicCache"
    seen = []
    layer0 = m.lm.model.language_model.layers[0]
    hook = layer0.register_forward_pre_hook(lambda mod, a, kw: seen.append(kw.get("cache_position")), with_kwargs=True)
    try:
        g = m.generate_zero_tool(
            b["rgb_da3"], b["rgb_qwen"], ids, torch.ones_like(ids), timestamps=b["timestamps"],
            max_new_tokens=4, return_step_logits=True,
        )
    finally:
        hook.remove()
    assert g["generated_ids"].shape == (1, 4) and len(g["step_logits"]) == 4
    assert g["prefill_ms"] > 0.0 and g["decode_ms"] > 0.0 and g["z_final"] is not None
    l_vis = g["prefill_seq_len"] - ids.shape[1]
    takes_cp = "cache_position" in __import__("inspect").signature(type(layer0).forward).parameters
    if takes_cp:  # transformers 5.3: explicit cache_position on prefill + every decode step
        assert [int(c[0]) for c in seen[1:]] == [g["prefill_seq_len"] + t for t in range(3)]
        assert int(seen[0][-1]) == g["prefill_seq_len"] - 1
    # Full uncached recomputation parity (fp32) for every decode step + greedy token agreement
    gen_ids = g["generated_ids"]
    for t in range(1, 4):
        full_ids = torch.cat([ids, gen_ids[:, :t]], dim=1)
        pm = torch.zeros_like(full_ids, dtype=torch.bool)
        pm[:, : ids.shape[1]] = True
        with torch.no_grad():
            full = m(
                rgb_qwen=b["rgb_qwen"], rgb_da3=b["rgb_da3"], input_ids=full_ids,
                attention_mask=torch.ones_like(full_ids), prompt_attention_mask=pm,
                timestamps=b["timestamps"], return_logits=True,
            )
        diff = (full.logits[:, -1].float() - g["step_logits"][t]).abs().max().item()
        assert diff < 1e-4, (t, diff, transformers.__version__)
        assert int(full.logits[:, -1].argmax(-1)) == int(gen_ids[0, t])
    assert l_vis == 2 * 4 * 4


def test_generate_zero_tool_whole_vis_mask_off_and_mode_restore() -> None:
    m = _tiny(seed=61).eval()
    b, ids = _prompt_batch(seed=8)
    ref = m.generate_zero_tool(b["rgb_da3"], b["rgb_qwen"], ids, torch.ones_like(ids), timestamps=b["timestamps"],
                               max_new_tokens=3, return_step_logits=True)
    m.whole_vis_mask_prob = 1.0  # would zero the whole visual prefix if train-mode masking leaked
    m.train()
    got = m.generate_zero_tool(b["rgb_da3"], b["rgb_qwen"], ids, torch.ones_like(ids), timestamps=b["timestamps"],
                               max_new_tokens=3, return_step_logits=True)
    assert m.training is True  # caller mode restored
    assert torch.equal(ref["generated_ids"], got["generated_ids"])
    assert max((a - c).abs().max().item() for a, c in zip(ref["step_logits"], got["step_logits"])) == 0.0
    shuf = m.generate_zero_tool(b["rgb_da3"], b["rgb_qwen"], ids, torch.ones_like(ids), timestamps=b["timestamps"],
                                max_new_tokens=1, return_step_logits=True, slot_intervention_mode="shuffle", slot_shuffle_seed=2)
    assert (shuf["step_logits"][0] - ref["step_logits"][0]).abs().max().item() > 1e-3


def test_build_zero_tool_eval_inputs_contract(tmp_path: Path) -> None:
    from PIL import Image

    rng = np.random.default_rng(0)
    paths = []
    for i in range(5):
        p = tmp_path / f"f{i}.png"
        Image.fromarray(rng.integers(0, 255, (60, 80, 3), dtype=np.uint8)).save(p)
        paths.append(p.name)
    m = _tiny(seed=71).eval()
    tok = DeterministicTraceTokenizer(vocab_size=1024)
    mi = {"question": "Which object is closer to the door?", "options": ["A. chair", "B. table"],
          "media": {"frame_paths": paths}, "scene_id": "x", "qid": "b:1"}
    kw = build_zero_tool_eval_inputs(mi, tokenizer=tok, model=m, device="cpu", media_root=str(tmp_path), num_views=3)
    assert kw["rgb_qwen"].shape == (1, 3, 3, 128, 128) and kw["rgb_da3"].shape == (1, 3, 3, 112, 112)
    assert kw["frame_indices"].tolist() == [[0, 2, 4]]
    assert "max_new_tokens" not in kw and "slot_intervention_mode" not in kw
    out = m.generate_zero_tool(**kw, max_new_tokens=2, temperature=0.0, slot_intervention_mode="zero", slot_shuffle_seed=0)
    assert out["generated_ids"].shape[0] == 1 and out["tool_calls"] == 0


# ---------------------------------------------------------------------------
# (d) 2-rank CPU FSDP2 Stage-3 run -> export -> isolated offline cold reload
# ---------------------------------------------------------------------------


def _stage3_fsdp2_worker(rank: int, world: int, port: int, parent: str, out_dir: str, bundle_dir: str) -> None:
    os.environ.update({"MASTER_ADDR": "127.0.0.1", "MASTER_PORT": str(port), "RANK": str(rank),
                       "WORLD_SIZE": str(world), "LOCAL_RANK": str(rank)})
    try:
        args = parse_args([
            "--init-bundle", parent, "--out-dir", out_dir, "--export-bundle-dir", bundle_dir,
            "--sharding", "fsdp2", "--steps", "2", "--num-views", "2", "--grid-h", "8", "--grid-w", "8",
            "--seq-len", "64", "--synthetic-data", "--tiny", "--use-aux-slot-readout",
            "--head-lr", "5e-3", "--frontend-lr", "1e-3", "--lm-lr", "1e-4", "--warmup-steps", "0",
            "--inline-reload-check",
        ])
        run_stage3(args)
    finally:
        if dist.is_initialized():
            dist.destroy_process_group()


def test_stage3_loader_forkserver_rollover_and_cuda_peak_keys() -> None:
    from torch.utils.data import TensorDataset, default_collate

    from spatial_v2.train_stage2 import EpochRolloverIterator, build_stage2_train_loader
    from spatial_v2.train_stage3 import cuda_peak_mem_gib

    ds = TensorDataset(torch.arange(6, dtype=torch.float32).reshape(6, 1))
    loader = build_stage2_train_loader(ds, batch_size=2, sampler=None, num_workers=1, pin_memory=False,
                                       collate_fn=default_collate, generator=torch.Generator().manual_seed(0))
    assert loader.multiprocessing_context is not None
    assert loader.multiprocessing_context.get_start_method() in ("forkserver", "spawn")
    if "forkserver" in __import__("multiprocessing").get_all_start_methods():
        assert loader.multiprocessing_context.get_start_method() == "forkserver"
    assert loader.persistent_workers is False
    it = EpochRolloverIterator(loader)
    seen = [float(v) for _ in range(7) for v in it.next()[0].flatten()]  # 3 batches/epoch -> rolls over twice
    assert it.rollovers == 2 and it.epoch == 2 and sorted(seen[:6]) == [0.0, 1.0, 2.0, 3.0, 4.0, 5.0]
    it.close()
    assert it._it is None
    zero_loader = build_stage2_train_loader(ds, batch_size=2, sampler=None, num_workers=0, pin_memory=False,
                                            collate_fn=default_collate, generator=None)
    assert zero_loader.multiprocessing_context is None
    assert cuda_peak_mem_gib(torch.device("cpu")) == {"peak_alloc_gib": 0.0, "peak_reserved_gib": 0.0}


def test_stage3_fsdp2_2rank_train_export_isolated_cold_reload() -> None:
    parent_model = _tiny(seed=81)
    with tempfile.TemporaryDirectory() as td:
        tdp = Path(td)
        parent = tdp / "s2_bundle"
        parent_sha = _export_parent(parent_model, parent)
        out_dir, bundle = tdp / "out", tdp / "s3_bundle"
        mp.spawn(_stage3_fsdp2_worker, args=(2, _free_port(), str(parent), str(out_dir), str(bundle)), nprocs=2, join=True)

        man = json.loads((bundle / "manifest.json").read_text())
        assert man["stage"] == "stage3_qa_sft" and man["parent_bundle_sha256"] == parent_sha
        assert man["da3_metric_exported"] is False and man["gated_deltanet_fp32_count"] == 72
        assert man["base_vision_sha256_match"] is True and man["base_vision_trainable_params_step0"] == 0
        assert man["base_vision_sha256"] == man["base_vision_sha256_step0"]
        assert man["use_aux_slot_readout"] is True and man["warm_load_mode"] == "strict_minus_new_aux_head"
        assert man["trained_subsystems"]["slots"] and man["trained_subsystems"]["lm"]
        assert man["optimizer_steps"] == 2 and man["whole_vis_mask_prob_eval"] == 0.0
        summ = json.loads((out_dir / "run_summary.json").read_text())
        assert summ["inline_reload_state_digest_match"] is True
        assert summ["inline_reload_kv_diff"] < 1e-4
        assert summ["peak_alloc_gib"] == 0.0 and summ["peak_reserved_gib"] == 0.0  # CPU run
        assert summ["dataloader_mp_context"] is None  # synthetic data: no DataLoader
        log_rows = [json.loads(l) for l in (out_dir / "train_log.jsonl").read_text().splitlines() if l.strip()]
        assert log_rows and all("peak_alloc_gib" in r and "peak_reserved_gib" in r for r in log_rows)

        rec_json, rec_pt = out_dir / "verify.json", out_dir / "verify.pt"
        env = dict(os.environ, HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", CUDA_VISIBLE_DEVICES="",
                   PYTHONDONTWRITEBYTECODE="1", PYTHONPATH=str(PKG_PARENT) + os.pathsep + os.environ.get("PYTHONPATH", ""))
        proc = subprocess.run(
            [sys.executable, "-B", "-m", "spatial_v2.train_stage3", "--verify-bundle", str(bundle),
             "--expected-parent-sha256", parent_sha, "--live-digest", str(out_dir / "live_state_digest.json"),
             "--verify-out-json", str(rec_json), "--verify-out-pt", str(rec_pt)],
            cwd=str(tdp), env=env, capture_output=True, text=True, timeout=900,
        )
        assert proc.returncode == 0, proc.stderr[-4000:]
        rec = json.loads(rec_json.read_text())
        assert rec["ok"] and rec["state_digest_match_live"] is True
        assert rec["gated_deltanet_fp32_count"] == 72 and rec["kv_cache_vs_full_max_abs_diff"] < 1e-4
        iso = torch.load(str(rec_pt), weights_only=False)
        inl = torch.load(str(out_dir / "inline_reload_ref.pt"), weights_only=False)
        for k in ("logits_tail", "z_final", "slots_center_3d"):
            d = (iso[k] - inl[k]).abs().max().item()
            assert d < 1e-5, (k, d)
        assert torch.equal(iso["generated_ids"], inl["generated_ids"])
        # Trained bundle differs from parent (training moved weights) yet parent tensors stayed loadable
        reloaded, _ = cold_load_stage_bundle(bundle, dtype=torch.float32)
        assert state_dict_digest(reloaded.state_dict()) == rec["state_digest"]


# ---------------------------------------------------------------------------
# (e) zero `<tool_obs>` contract
# ---------------------------------------------------------------------------


def test_zero_tool_obs_assertions_and_aux_targets() -> None:
    tok = DeterministicTraceTokenizer(vocab_size=1024)
    clean = torch.tensor(tok.encode("<|im_start|>user what is left of the chair<answer>left</answer>"))
    assert_zero_tool_ids(clean, torch.ones_like(clean), tok)
    for marker in ("<tool_obs>", "</tool_obs>", "<tool_response>"):
        dirty = torch.tensor(tok.encode(f"user prompt {marker} xyz"))
        with pytest.raises(ZeroToolViolation):
            assert_zero_tool_ids(dirty, torch.ones_like(dirty), tok)
    # markers hidden behind padding are ignored; markers in supervised labels are caught
    padded = torch.cat([clean, torch.tensor(tok.encode("<tool_obs>"))])
    am = torch.cat([torch.ones_like(clean), torch.zeros(1, dtype=torch.long)])
    assert_zero_tool_ids(padded, am, tok)
    with pytest.raises(ZeroToolViolation):
        assert_zero_tool_ids(padded, am, tok, labels=padded)
    batch, _ = build_synthetic_stage3_batch(batch_size=2, seq_len=64)
    assert_zero_tool_sample(batch, tok)
    with pytest.raises(ZeroToolViolation):
        assert_zero_tool_row({"row_id": "r", "prompt": "see <tool_obs>{}</tool_obs>", "gt_solver": {"canonical_answer": "1"}})

    t = derive_aux_slot_targets({"gt_solver": {"op": "ego_polar_quadrant", "bearing_deg": 90.0, "canonical_answer": "left"}})
    assert bool(t["aux_chiral_valid"]) and torch.allclose(t["aux_chiral_cossin"], torch.tensor([0.0, 1.0]), atol=1e-6)
    assert not bool(t["aux_yaw_valid"]) and not bool(t["aux_dist_valid"])
    t = derive_aux_slot_targets({"gt_solver": {"op": "camera_motion", "raw_m": 0.77, "yaw_deg": 97.6}})
    assert bool(t["aux_yaw_valid"]) and bool(t["aux_dist_valid"]) and not bool(t["aux_size_valid"])
    t = derive_aux_slot_targets({"gt_solver": {"op": "count_3d_instances", "exact_val": 19}})
    assert bool(t["aux_count_valid"]) and abs(float(t["aux_log1p_count"]) - np.log1p(19)) < 1e-6
    t = derive_aux_slot_targets({"gt_solver": {"op": "relative_size", "raw_m": 0.98, "exact_val": "counter"}})
    assert bool(t["aux_size_valid"]) and not bool(t["aux_dist_valid"])
    tm = adapt_aux_targets_to_twin(derive_aux_slot_targets({"gt_solver": {"op": "ego_polar_quadrant", "bearing_deg": 30.0}}), "mirror")
    assert float(tm["aux_chiral_cossin"][1]) < 0.0
    tr = adapt_aux_targets_to_twin(derive_aux_slot_targets({"gt_solver": {"op": "camera_motion", "raw_m": 1.0, "yaw_deg": 30.0}}), "reversal")
    assert not bool(tr["aux_yaw_valid"]) and bool(tr["aux_dist_valid"])


class _ToyDS(torch.utils.data.Dataset):
    def __init__(self, n: int, text: str, tok) -> None:
        self.n, self.ids = n, torch.tensor(tok.encode(text))
        self.tokenizer = tok
        self.emit_qmg_schema = False

    def __len__(self) -> int:
        return self.n

    def __getitem__(self, i: int):
        return {"input_ids": self.ids, "attention_mask": torch.ones_like(self.ids), "labels": torch.full_like(self.ids, -100),
                "capture_id": f"c{i}", **empty_aux_slot_targets()}


def test_stage3_mixed_dataset_replay_fraction_and_replay_zero_tool_guard() -> None:
    tok = DeterministicTraceTokenizer(vocab_size=1024)
    mixed = Stage3MixedDataset(_ToyDS(30, "q a", tok), _ToyDS(7, "geometry only", tok), replay_frac=0.25, seed=1)
    s = mixed.stream_summary()
    assert s["qa"] == 30 and s["replay"] == 10 and abs(s["replay_frac_effective"] - 0.25) < 1e-9
    items = [mixed[i] for i in range(len(mixed))]
    assert sum(it.get("stage3_stream") == "replay" for it in items) == 10
    assert all(not bool(it["aux_chiral_valid"]) for it in items if it.get("stage3_stream") == "replay")
    bad = Stage3MixedDataset(_ToyDS(3, "q", tok), _ToyDS(2, "leak <tool_obs> here", tok), replay_frac=0.5, seed=0)
    with pytest.raises(ZeroToolViolation):
        for i in range(len(bad)):
            bad[i]


_E05_V2 = Path("/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/e05_v2_all_verified.jsonl")


@pytest.mark.skipif(not _E05_V2.is_file(), reason="real E05 v2 trace file not on this node")
def test_real_e05_v2_zero_tool_join_5476_rows() -> None:
    from spatial_v2.data_k1_local import DEFAULT_MANIFEST_PATH

    if not Path(DEFAULT_MANIFEST_PATH).is_file():
        pytest.skip("K1 manifest not on this node")
    from spatial_v2.stage3_data import Stage3ZeroToolQADataset

    ds = Stage3ZeroToolQADataset(
        num_views=16, grid_h=4, grid_w=4, max_seq_len=512, vocab_size=1024,
        e05_jsonl=str(_E05_V2), allow_surrogate_tokenizer=True, expected_matched_rows=5476,
    )
    assert len(ds) == 5476
    n_aux = 0
    for i in np.linspace(0, len(ds) - 1, 6).astype(int).tolist():
        it = ds[i]
        assert it["stage3_stream"] == "qa" and bool(it["has_lm_target"])
        assert int((it["labels"] != -100).sum()) > 0
        assert_zero_tool_sample(it, ds.tokenizer)
        n_aux += sum(int(bool(it[v])) for _, v in AUX_SLOT_TARGET_KEYS.values())
    assert n_aux > 0


# ---------------------------------------------------------------------------
# Audit fixes: GaugeTwin labels (P1-2), dev_twins exclusion (P0-1), 32-anchor grid + PTS (P1-1)
# ---------------------------------------------------------------------------


def _fake_qa_ds(monkeypatch, twin_mode: str, twin_has_lm: bool):
    from spatial_v2 import stage3_data as S3
    from spatial_v2.stage2_data import Stage2SpatialDataset

    tok = DeterministicTraceTokenizer(vocab_size=1024)
    ids = torch.tensor(tok.encode("<|im_start|>user which is bigger<|im_end|><|im_start|>assistant\nmug"))
    lbl = ids.clone()
    lbl[:-1] = -100

    def member(mode: str, has_lm: bool):
        return {"input_ids": ids.clone(), "attention_mask": torch.ones_like(ids),
                "labels": lbl.clone() if has_lm else torch.full_like(ids, -100),
                "has_lm_target": torch.tensor(has_lm), "gauge_twin_mode": mode, "capture_id": "scannet/x"}

    def fake_getitem(self, idx):
        return {"__gauge_twin_pair__": True, "original": member("original", True), "twin": member(twin_mode, twin_has_lm)}

    monkeypatch.setattr(Stage2SpatialDataset, "__getitem__", fake_getitem)
    ds = S3.Stage3ZeroToolQADataset.__new__(S3.Stage3ZeroToolQADataset)
    rec = type("R", (), {"canonical": "scannet/x", "room": "scannet/x"})()
    row = {"row_id": "e05_v2_1", "prompt": "which is bigger", "gt_solver": {"op": "ego_polar_quadrant", "bearing_deg": 30.0,
                                                                            "canonical_answer": "mug"}}
    ds.records, ds.qa_index, ds.tokenizer = [rec], [(0, 0)], tok
    ds.verified_e05_v2_by_scene = {"scannet/x": [(row, (0,))]}
    return ds


@pytest.mark.parametrize("mode", ["mirror", "reversal", "reference_change"])
def test_use_gauge_twins_label_changing_twins_do_not_crash(monkeypatch, mode) -> None:
    item = _fake_qa_ds(monkeypatch, mode, twin_has_lm=False)[0]
    assert item["__gauge_twin_pair__"] is True
    assert bool(item["original"]["has_lm_target"]) and not bool(item["twin"]["has_lm_target"])
    assert item["twin"]["stage3_stream"] == "qa" and int((item["twin"]["labels"] != -100).sum()) == 0
    if mode == "mirror":
        assert float(item["twin"]["aux_chiral_cossin"][1]) < 0.0 and bool(item["twin"]["aux_chiral_valid"])
    else:
        assert not bool(item["twin"]["aux_chiral_valid"])


def test_use_gauge_twins_label_preserving_twin_still_fails_closed(monkeypatch) -> None:
    with pytest.raises(RuntimeError, match="geometry-only"):
        _fake_qa_ds(monkeypatch, "intrinsics", twin_has_lm=False)[0]


def test_scene_and_row_exclusion_loaders(tmp_path: Path) -> None:
    from spatial_v2.stage3_data import load_row_id_exclusions, load_scene_exclusions

    txt = tmp_path / "s.txt"
    txt.write_text("# header\nscannet/scene0001_00\n\narkitscenes/123  # c\n")
    assert load_scene_exclusions(str(txt)) == ["arkitscenes/123", "scannet/scene0001_00"]
    jl = tmp_path / "dev_twins.jsonl"
    jl.write_text(json.dumps({"qid": "dev_twins:e05_v2_00019_scannetpp_x", "scene_id": "scannetpp/x",
                              "media": {"canonical_scene": "scannetpp/x"}}) + "\n")
    assert load_scene_exclusions(str(jl)) == ["scannetpp/x"]
    assert load_row_id_exclusions(str(jl)) == ["e05_v2_00019_scannetpp_x"]
    shipped = Path(__file__).resolve().parents[1] / "manifests" / "dev_twins_30_scenes.txt"
    assert len(load_scene_exclusions(str(shipped))) == 30


def _write_frames(d: Path, n: int, h: int = 24, w: int = 32) -> List[str]:
    from PIL import Image

    d.mkdir(parents=True, exist_ok=True)
    out = []
    for i in range(n):
        a = np.zeros((h, w, 3), dtype=np.uint8)
        a[..., 0] = (i * 5) % 256
        a[:, : w // 4, 1] = 255  # left-edge marker so hflip is visible
        p = d / f"frame_{i:04d}.png"
        Image.fromarray(a).save(p)
        out.append(str(p))
    return out


def test_eval_dense_dir_maps_onto_32_anchor_grid_and_frame_refs(tmp_path: Path) -> None:
    from spatial_v2.stage3_data import build_zero_tool_eval_inputs

    paths = _write_frames(tmp_path / "dense", 80)
    tok = DeterministicTraceTokenizer(vocab_size=1024)
    mi = {"qid": "vsti450:1", "benchmark": "vsti450", "question": "Which object is closest to the camera in frame 8 of 32?",
          "media": {"frame_paths": paths, "fps": 10.0}, "scene_id": "x"}
    kw = build_zero_tool_eval_inputs(mi, tokenizer=tok, num_views=16, grid_hw=(4, 4), return_meta=True)
    fi = kw["frame_indices"][0].tolist()
    assert len(fi) == 16 and max(fi) <= 31 and 7 in fi and fi == sorted(fi)
    meta = kw["eval_media_meta"]
    assert meta["n_dense_frames"] == 80 and meta["n_anchor"] == 32
    anchors = np.linspace(0, 79, 32).round().astype(int)
    assert meta["timestamps_sec"] == [round(float(anchors[i]) / 10.0, 6) for i in fi]
    ts = kw["timestamps"][0]
    assert bool((ts[1:] > ts[:-1]).all()) and float(ts.min()) >= 0.0 and float(ts.max()) <= 1.0
    sec = build_zero_tool_eval_inputs(mi, tokenizer=tok, num_views=16, grid_hw=(4, 4), timestamp_mode="seconds", return_meta=True)
    assert torch.allclose(sec["timestamps"][0], torch.tensor(meta["timestamps_sec"]), atol=1e-5)


def test_eval_video_pts_timestamps_and_transforms(tmp_path: Path) -> None:
    av = pytest.importorskip("av")
    from spatial_v2.stage3_data import build_zero_tool_eval_inputs

    vp = tmp_path / "clip.mp4"
    with av.open(str(vp), "w") as c:
        st = c.add_stream("mpeg4", rate=10)
        st.width, st.height, st.pix_fmt = 64, 48, "yuv420p"
        for i in range(64):
            a = np.zeros((48, 64, 3), dtype=np.uint8)
            a[..., 0] = (i * 4) % 256
            a[:, :16, 1] = 255
            for pkt in st.encode(av.VideoFrame.from_ndarray(a, format="rgb24")):
                c.mux(pkt)
        for pkt in st.encode():
            c.mux(pkt)
    tok = DeterministicTraceTokenizer(vocab_size=1024)
    base = {"qid": "x:1", "benchmark": "x", "question": "How many chairs?", "media": {"video_path": str(vp)}, "scene_id": "s"}
    kw = build_zero_tool_eval_inputs(base, tokenizer=tok, num_views=32, grid_hw=(4, 4), return_meta=True)
    meta = kw["eval_media_meta"]
    assert kw["frame_indices"][0].tolist() == list(range(32)) and meta["n_dense_frames"] == 64
    anchors = np.linspace(0, 63, 32).round().astype(int)
    assert np.allclose(meta["timestamps_sec"], (anchors - anchors[0]) / 10.0, atol=1e-3)
    rev = build_zero_tool_eval_inputs({**base, "eval_transforms": ["reverse"]}, tokenizer=tok, num_views=32, grid_hw=(4, 4), return_meta=True)
    hf = build_zero_tool_eval_inputs({**base, "eval_transforms": ["hflip"]}, tokenizer=tok, num_views=32, grid_hw=(4, 4), return_meta=True)
    rh = build_zero_tool_eval_inputs({**base, "eval_transforms": "reverse_hflip"}, tokenizer=tok, num_views=32, grid_hw=(4, 4), return_meta=True)
    q, qr, qh, qrh = kw["rgb_qwen"][0], rev["rgb_qwen"][0], hf["rgb_qwen"][0], rh["rgb_qwen"][0]
    assert torch.equal(qr, torch.flip(q, dims=[0])) and not torch.equal(qr, q)
    assert torch.equal(qh, torch.flip(q, dims=[-1])) and not torch.equal(qh, q)
    assert torch.equal(qrh, torch.flip(q, dims=[0, -1]))
    assert rev["eval_media_meta"]["applied_transforms"] == ["reverse"]
    tr = rev["timestamps"][0]
    assert bool((tr[1:] > tr[:-1]).all())
    # hflip mirrors the horizontal principal point on supplied intrinsics
    K = [[50.0, 0.0, 20.0], [0.0, 50.0, 24.0], [0.0, 0.0, 1.0]]
    kk = build_zero_tool_eval_inputs({**base, "eval_transforms": ["hflip"], "media": {"video_path": str(vp), "K": K,
                                      "K_ref_hw": [48, 64]}}, tokenizer=tok, num_views=4, grid_hw=(4, 4), return_meta=True)
    assert float(kk["K_supplied"][0, 0, 0, 2]) == pytest.approx(64.0 - 20.0)


_DEV_TWINS_JSONL = Path("/scratch/jjyeung/stage3_eval_assets/dev_twins.jsonl")


@pytest.mark.skipif(not (_E05_V2.is_file() and _DEV_TWINS_JSONL.is_file()), reason="real E05 v2 / dev_twins not on this node")
def test_real_dev_twins_exclusion_4641_rows_and_gauge_twins() -> None:
    from spatial_v2.data_k1_local import DEFAULT_MANIFEST_PATH
    from spatial_v2.stage2_data import Stage2SpatialDataset
    from spatial_v2.stage3_data import Stage3ZeroToolQADataset, load_scene_exclusions

    if not Path(DEFAULT_MANIFEST_PATH).is_file():
        pytest.skip("K1 manifest not on this node")
    shipped = Path(__file__).resolve().parents[1] / "manifests" / "dev_twins_30_scenes.txt"
    scenes = load_scene_exclusions(str(shipped))
    tw_rows = [json.loads(l) for l in _DEV_TWINS_JSONL.read_text().splitlines() if l.strip()]
    assert sorted({r["media"]["canonical_scene"] for r in tw_rows}) == scenes
    tw_qids = {r["qid"].split(":", 1)[1] for r in tw_rows}
    ds = Stage3ZeroToolQADataset(
        num_views=16, grid_h=4, grid_w=4, max_seq_len=192, vocab_size=1024, e05_jsonl=str(_E05_V2),
        allow_surrogate_tokenizer=True, expected_matched_rows=4641, exclude_scenes=scenes,
        use_gauge_twins=True, return_gauge_twin_pair=True,
    )
    assert len(ds) == 4641
    st = ds.exclusion_stats
    assert st["dropped_qa_rows"] == 835 and st["qa_rows_before"] == 5476 and not st["exclude_scenes_not_in_split"]
    assert set(scenes) <= set(st["dropped_captures"])
    kept_rows = {str(row["row_id"]) for lst in ds.verified_e05_v2_by_scene.values() for row, _ in lst}
    assert len(kept_rows) == 4641 and not (kept_rows & tw_qids)
    bad_rooms = {r.room for r in ds.records} & ds._excluded_rooms
    assert not ({r.canonical for r in ds.records} & set(scenes)) and not bad_rooms
    # K1 geometry replay is built from the same filtered records
    k1_geo = Stage2SpatialDataset(split="train", num_views=16, grid_h=4, grid_w=4, max_seq_len=192, vocab_size=1024,
                                  e05_jsonl=None, records_override=ds.records, tokenizer=ds.tokenizer,
                                  allow_surrogate_tokenizer=True)
    assert not ({r.canonical for r in k1_geo.records} & set(scenes))
    modes = set()
    for i in np.linspace(0, len(ds) - 1, 12).astype(int).tolist():
        it = ds[i]
        assert it["__gauge_twin_pair__"] is True and bool(it["original"]["has_lm_target"])
        assert it["original"]["stage3_row_id"] not in tw_qids
        modes.add(it["twin"]["gauge_twin_mode"])
        assert_zero_tool_sample(it, ds.tokenizer)
    assert modes - {"intrinsics"}, f"no label-changing twin mode sampled: {modes}"
