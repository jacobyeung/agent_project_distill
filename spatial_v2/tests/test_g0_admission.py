"""G0 Admission Test Suite for Unified End-to-End Single-Checkpoint Spatial-V2 (Astra 6.2 Blueprint).

Mandatory G0 admission invariants verified here:
  1. `test_action_loss_only_full_gradient_flow` & `test_qa_loss_only_full_gradient_flow`:
     - Step 0 (`g=0`): non-zero finite grads on `fusion_gate` and `slot_gate` (normal-init W, single zero-init gate).
     - After 1 optimizer step from `action_loss` ALONE (and separately `qa_loss` ALONE): finite non-zero
       gradients flow end-to-end back into `Arm C` trunk, `NativeMetricDepthHead`, `NativePoseScaleGravityHead`,
       `s_cam`, `GeoControlSlots` (high-res RGB stem + box/mask sampler + 3D/4D lift), `GatedSlotCrossAttention`,
       Qwen visual/LM layers, and `QwenOFTHead` / `FlowExpert` / `NavActionHead`.
  2. `test_gate_zero_parent_logit_parity`:
     - Exact `<= 1e-5` fp32 (bitwise `0.0`) logit parity against unmodified parent Qwen3.5 when gates == 0.
  3. `test_48_deltanet_fp32_load_forward_export_reload`:
     - All 48 `GatedDeltaNet` `linear_attn.{A_log, norm.weight}` tensors remain strict `torch.float32`
       across init, `.bfloat16()`, forward/backward, AdamW step, consolidated export, and offline cold reload
       with ZERO external teacher files and ZERO `da3_metric` weights.
  4. `test_strict_join_and_no_privileged_tokens`:
     - Real HF tokenizer + chat template default (`allow_surrogate_tokenizer=False`), physical removal of
       privileged tool/GT/teacher tokens from student `input_ids`, exact join verification, truncated-answer
       rejection, and geometry-only fallback when no exact trace matches.
  5. `test_focal_scaling_and_anisotropic_unproj_parity`:
     - Single focal scaling (raises on double application), anisotropic `(fx != fy, cx, cy)` and signed
       negative `fx` (mirrored camera) unprojection/reprojection parity, plus all 4 `GaugeTwin` modes.
  6. `test_streaming_causality`:
     - Perturbing frames `t > now` produces `<= 1e-5` (`~0.0`) change in `geometry`, `slots`, `vis_fused`,
       and Qwen3.5 LM logits at `t <= now` when `streaming_causal=True`.
"""

from __future__ import annotations

import tempfile
from pathlib import Path

import pytest
import torch

from spatial_v2.config import MODEL_REGISTRY, SpatialV2UnifiedConfig, build_unified_config
from spatial_v2.geo_heads import compute_plucker_rays, project_points, unproject_depth
from spatial_v2.native_depth import apply_single_focal_scaling, build_signed_intrinsics_matrix
from spatial_v2.stage2_data import (
    ExactJoinKey,
    Stage2SpatialDataset,
    apply_gauge_twin,
    assert_no_privileged_tokens,
    build_synthetic_stage2_batch,
    compute_crop_k_hash,
    encode_e05_epistemic_trace,
    load_checkpoint_tokenizer,
    strip_privileged_text,
    verify_exact_trace_join,
)
from spatial_v2.stage2_model import (
    ArmCNativeFrontend,
    DA3NestedBridge,
    SpatialV2,
    SpatialV2Stage2Model,
    verify_gated_deltanet_fp32,
)
from spatial_v2.train_stage2 import cold_load_consolidated_bundle, export_consolidated_bundle


def _has_nonzero_finite_grad(module: torch.nn.Module) -> bool:
    found = False
    for p in module.parameters():
        if p.requires_grad and p.grad is not None:
            assert torch.isfinite(p.grad).all(), f"Non-finite gradient detected on shape {tuple(p.shape)}"
            if float(p.grad.abs().max().item()) > 0.0:
                found = True
    return found


def _build_offline_hf_tokenizer(save_dir: Path):
    """Build a real local HuggingFace PreTrainedTokenizerFast + Qwen-style chat template (zero network)."""
    from tokenizers import Tokenizer
    from tokenizers.models import WordLevel
    from tokenizers.pre_tokenizers import WhitespaceSplit
    from transformers import PreTrainedTokenizerFast

    vocab_words = [
        "<pad>", "<unk>", "<|im_start|>", "<|im_end|>", "system", "user", "assistant",
        "In", "meters,", "compute", "distance", "between", "chair", "and", "table.",
        "Locate", "objects", "in", "canonical", "coordinates.", "1.42", "The", "answer", "is",
        "<think>", "</think>", "<answer>", "</answer>", "<verify>", "</verify>",
        "<geo>", "</geo>", "<tool_response>", "</tool_response>", "<tool_obs>", "</tool_obs>",
        "<answer>1.42</answer><|im_end|>", "<answer>1.42</answer>",
        "visible_targets", "box_1000", "status", "OK", "frame", "23", "secret", "teacher_trace",
        "0", "1", "2", "3", "4", "5", "6", "7", "8", "9", ".", ":", ",", "{", "}", "[", "]", "\"",
    ]
    vocab = {w: i for i, w in enumerate(vocab_words)}
    tok_backend = Tokenizer(WordLevel(vocab=vocab, unk_token="<unk>"))
    tok_backend.pre_tokenizer = WhitespaceSplit()

    chat_template = (
        "{% for message in messages %}"
        "<|im_start|>{{ message['role'] }} {{ message['content'] }} <|im_end|> "
        "{% endfor %}"
        "{% if add_generation_prompt %}<|im_start|>assistant {% endif %}"
    )
    hf_tok = PreTrainedTokenizerFast(
        tokenizer_object=tok_backend,
        unk_token="<unk>",
        pad_token="<pad>",
        eos_token="<|im_end|>",
        chat_template=chat_template,
    )
    hf_tok.save_pretrained(str(save_dir))
    return load_checkpoint_tokenizer(save_dir)


def test_action_loss_only_full_gradient_flow() -> None:
    """`action_loss` ALONE flows finite non-zero gradients end-to-end into every upstream module."""
    torch.manual_seed(11)
    batch, _ = build_synthetic_stage2_batch(
        batch_size=1,
        num_views=3,
        grid_h=8,
        grid_w=8,
        seq_len=24,
        vocab_size=1024,
        teacher_dim=64,
        include_vla=True,
        seed=11,
    )

    for vla_mode in ("qwen_oft", "flow_expert", "nav_head"):
        torch.manual_seed(17)
        model = SpatialV2(
            frontend="arm_c_native",
            teacher_dim=64,
            use_geo_slots=True,
            vla_head_mode=vla_mode,  # type: ignore[arg-type]
            detach_vla_backbone=False,
            lm_loss_weight=0.0,
            geo_loss_weight=0.0,
            sf2_loss_weight=0.0,
            vla_loss_weight=1.0,
            gradient_checkpointing=True,
            tiny=True,
        ).train()

        # Action-only batch: NO labels, NO depth_gt, NO teacher_feats!
        action_batch = {"proprio": batch["proprio"]}
        if vla_mode == "nav_head":
            action_batch["nav_action_gt"] = torch.tensor([2], dtype=torch.long)
            action_batch["polar_subgoal_gt"] = torch.tensor([[0.5, 0.866, 2.5]], dtype=torch.float32)
        else:
            action_batch["actions_gt"] = batch["actions_gt"]

        opt = torch.optim.SGD(model.parameters(), lr=0.25)

        # Step 0 (exact zero gates): action_loss ALONE must give non-zero grad to fusion_gate & slot_gates!
        opt.zero_grad(set_to_none=True)
        _, loss0, metrics0 = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            labels=None,
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            batch=action_batch,
            teacher_feats=None,
            return_logits=False,
        )
        assert float(metrics0["l_lm"].item()) == 0.0
        assert float(metrics0["l_geo"].item()) == 0.0
        assert float(metrics0["l_sf2"].item()) == 0.0
        assert float(metrics0["l_vla_aux"].item()) > 0.0
        assert torch.isfinite(loss0)
        loss0.backward()

        assert model.frontend.fusion_gate.grad is not None
        assert float(model.frontend.fusion_gate.grad.abs().item()) > 0.0, (
            f"fusion_gate received 0 grad at step 0 under {vla_mode} action_loss"
        )
        for lid in ("16", "24"):
            sg = model.slot_cross_attns[lid].slot_gate.grad
            assert sg is not None and float(sg.abs().item()) > 0.0, (
                f"slot_gate[{lid}] received 0 grad at step 0 under {vla_mode} action_loss"
            )

        # Take 1 optimizer step driven PURELY by action_loss (no manual gate edits!)
        opt.step()
        assert float(model.frontend.fusion_gate.abs().item()) > 0.0

        # Step 1 (gates opened solely by action_loss): verify FULL end-to-end gradient flow into EVERY module!
        opt.zero_grad(set_to_none=True)
        _, loss1, _ = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            labels=None,
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            batch=action_batch,
            teacher_feats=None,
            return_logits=False,
        )
        assert torch.isfinite(loss1)
        loss1.backward()

        assert isinstance(model.frontend, ArmCNativeFrontend)
        assert _has_nonzero_finite_grad(model.frontend.trunk), f"{vla_mode}: missing grad on Arm C trunk"
        assert _has_nonzero_finite_grad(model.frontend.depth_head), f"{vla_mode}: missing grad on NativeMetricDepthHead"
        assert _has_nonzero_finite_grad(model.frontend.pose_head), f"{vla_mode}: missing grad on NativePoseScaleGravityHead"
        assert model.frontend.geo_slots is not None
        assert _has_nonzero_finite_grad(model.frontend.geo_slots.rgb_stem), f"{vla_mode}: missing grad on HighResRGBStem"
        assert _has_nonzero_finite_grad(model.frontend.geo_slots.box_head), f"{vla_mode}: missing grad on slot box_head"
        assert _has_nonzero_finite_grad(model.frontend.geo_slots.masklet_conv), f"{vla_mode}: missing grad on masklet_conv"
        assert _has_nonzero_finite_grad(model.frontend.geo_slots.entity_geo_enc), f"{vla_mode}: missing grad on 3D/4D slot encoder"
        assert _has_nonzero_finite_grad(model.frontend.bridge_patch_proj), f"{vla_mode}: missing grad on bridge_patch_proj"
        assert _has_nonzero_finite_grad(model.slot_cross_attns), f"{vla_mode}: missing grad on GatedSlotCrossAttention"
        assert _has_nonzero_finite_grad(model.lm.model.visual), f"{vla_mode}: missing grad on Qwen visual"
        assert _has_nonzero_finite_grad(model.lm.model.language_model), f"{vla_mode}: missing grad on Qwen LM"


def test_qa_loss_only_full_gradient_flow() -> None:
    """`qa_loss` (`L_lm`) ALONE flows finite non-zero gradients end-to-end into every upstream module."""
    torch.manual_seed(29)
    batch, _ = build_synthetic_stage2_batch(
        batch_size=1,
        num_views=3,
        grid_h=8,
        grid_w=8,
        seq_len=24,
        vocab_size=1024,
        teacher_dim=64,
        seed=29,
    )
    model = SpatialV2(
        frontend="arm_c_native",
        teacher_dim=64,
        use_geo_slots=True,
        vla_head_mode="none",
        lm_loss_weight=1.0,
        geo_loss_weight=0.0,
        sf2_loss_weight=0.0,
        vla_loss_weight=0.0,
        gradient_checkpointing=True,
        tiny=True,
    ).train()

    opt = torch.optim.SGD(model.parameters(), lr=0.25)

    # Step 0: QA loss alone opens fusion_gate and slot_gates
    opt.zero_grad(set_to_none=True)
    _, loss0, m0 = model(
        rgb_qwen=batch["rgb_qwen"],
        rgb_da3=batch["rgb_da3"],
        input_ids=batch["input_ids"],
        attention_mask=batch["attention_mask"],
        labels=batch["labels"],
        timestamps=batch["timestamps"],
        view_mask=batch["view_mask"],
        batch=None,
        teacher_feats=None,
        return_logits=False,
    )
    assert float(m0["l_lm"].item()) > 0.0
    assert float(m0["l_geo"].item()) == 0.0
    loss0.backward()
    assert model.frontend.fusion_gate.grad is not None and float(model.frontend.fusion_gate.grad.abs().item()) > 0.0
    opt.step()

    # Step 1: QA loss alone flows through Arm C trunk, native depth, pose/scale, slots, and LM
    opt.zero_grad(set_to_none=True)
    _, loss1, _ = model(
        rgb_qwen=batch["rgb_qwen"],
        rgb_da3=batch["rgb_da3"],
        input_ids=batch["input_ids"],
        attention_mask=batch["attention_mask"],
        labels=batch["labels"],
        timestamps=batch["timestamps"],
        view_mask=batch["view_mask"],
        batch=None,
        teacher_feats=None,
        return_logits=False,
    )
    loss1.backward()
    assert isinstance(model.frontend, ArmCNativeFrontend)
    assert _has_nonzero_finite_grad(model.frontend.trunk)
    assert _has_nonzero_finite_grad(model.frontend.depth_head)
    assert _has_nonzero_finite_grad(model.frontend.pose_head)
    assert model.frontend.geo_slots is not None
    assert _has_nonzero_finite_grad(model.frontend.geo_slots.rgb_stem)
    assert _has_nonzero_finite_grad(model.frontend.geo_slots.masklet_conv)
    assert _has_nonzero_finite_grad(model.slot_cross_attns)


def test_gate_zero_parent_logit_parity() -> None:
    """P1.6: Decoder-level parent parity (Qwen3_5TextModel.forward flat 1D position_ids, distinct from HF processor 2D/3D grid MRoPE)."""
    torch.manual_seed(42)
    batch, _ = build_synthetic_stage2_batch(
        batch_size=2,
        num_views=3,
        grid_h=8,
        grid_w=8,
        seq_len=24,
        vocab_size=1024,
        teacher_dim=64,
        seed=42,
    )
    model = SpatialV2(
        frontend="arm_c_native",
        teacher_dim=64,
        use_geo_slots=True,
        vla_head_mode="qwen_oft",
        gradient_checkpointing=False,
        tiny=True,
    ).eval()

    with torch.no_grad():
        # Reference unmodified parent Qwen3.5 forward (no frontend, no slot cross-attn)
        vis_base, hm, wm = model.encode_qwen_visual_base(batch["rgb_qwen"])
        l_vis = batch["rgb_qwen"].shape[1] * hm * wm
        text_embeds = model.lm.model.language_model.embed_tokens(batch["input_ids"])
        inputs_embeds = torch.cat([vis_base.reshape(2, l_vis, -1), text_embeds], dim=1)
        vis_attn = batch["view_mask"].unsqueeze(-1).expand(2, 3, hm * wm).reshape(2, l_vis).to(batch["attention_mask"].dtype)
        full_attn = torch.cat([vis_attn, batch["attention_mask"]], dim=1)
        parent_hidden = model.lm.model.language_model(
            inputs_embeds=inputs_embeds, attention_mask=full_attn, use_cache=False
        ).last_hidden_state
        parent_logits = model.lm.lm_head(parent_hidden)

        # SpatialV2 at Step 0 (all gates == 0)
        out_a = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            return_logits=True,
        )
        # SpatialV2 with drastically altered rgb_da3 (must still match parent identically at gate=0!)
        out_b = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"] * -5.0 + 3.0,
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            return_logits=True,
        )

    assert not isinstance(out_a, tuple) and not isinstance(out_b, tuple)
    assert out_a.logits is not None and out_b.logits is not None

    diff_parent = float((out_a.logits - parent_logits).abs().max().item())
    diff_pert = float((out_a.logits - out_b.logits).abs().max().item())
    assert diff_parent <= 1e-5, f"Parent logit drift at gate=0: {diff_parent}"
    assert diff_pert == 0.0, f"Perturbed rgb_da3 leaked into logits at gate=0: {diff_pert}"

    # Opening either fusion_gate or slot_gate actively modulates logits
    with torch.no_grad():
        model.slot_cross_attns["16"].slot_gate.fill_(0.4)
        out_slot = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            return_logits=True,
        )
    assert not isinstance(out_slot, tuple) and out_slot.logits is not None
    assert float((out_slot.logits - parent_logits).abs().max().item()) > 1e-4


def test_48_deltanet_fp32_load_forward_export_reload() -> None:
    """All 72 GatedDeltaNet `linear_attn.{A_log, dt_bias, norm.weight}` tensors + FP32 geometry stay fp32 across bf16, train, export, cold reload (P0.3/P0.4)."""
    torch.manual_seed(73)
    batch, _ = build_synthetic_stage2_batch(
        batch_size=1,
        num_views=2,
        grid_h=8,
        grid_w=8,
        seq_len=20,
        vocab_size=1024,
        teacher_dim=64,
        include_vla=True,
        seed=73,
    )
    model = SpatialV2(
        frontend="arm_c_native",
        teacher_dim=64,
        use_geo_slots=True,
        vla_head_mode="qwen_oft",
        gradient_checkpointing=False,
        tiny=True,
    )

    # 1. Check all 72 fp32 DeltaNet tensors + rotary inv_freq + FP32 geometry on init and after .bfloat16()
    cnt_init, names_init = verify_gated_deltanet_fp32(model, expected_count=72)
    assert cnt_init == 72 and len(names_init) == 72

    # Inject exact 1.0001 FP32 precision sentinel (which truncates to 1.0 in BF16!) into protected params
    sentinel_val = 1.0001
    with torch.no_grad():
        for name, p in model.named_parameters():
            if name.endswith(("linear_attn.A_log", "linear_attn.dt_bias", "linear_attn.norm.weight")):
                p.data.fill_(sentinel_val)
        assert isinstance(model.frontend, ArmCNativeFrontend)
        next(model.frontend.depth_head.parameters()).data.fill_(sentinel_val)
        next(model.frontend.pose_head.parameters()).data.fill_(sentinel_val)

    model = model.bfloat16()
    cnt_bf16, _ = verify_gated_deltanet_fp32(model, expected_count=72)
    assert cnt_bf16 == 72

    # Verify exact 1.0001 FP32 value survived .bfloat16() WITHOUT rounding to 1.0!
    for name, p in model.named_parameters():
        if name.endswith(("linear_attn.A_log", "linear_attn.dt_bias", "linear_attn.norm.weight")):
            assert p.dtype == torch.float32
            assert float((p.data - sentinel_val).abs().max().item()) < 1e-6, (
                f"BF16 truncation detected on {name}: got {float(p.data.flat[0].item())}"
            )
    assert float((next(model.frontend.depth_head.parameters()).data - sentinel_val).abs().max().item()) < 1e-6
    assert float((next(model.frontend.pose_head.parameters()).data - sentinel_val).abs().max().item()) < 1e-6

    # Verify .to(dtype=torch.bfloat16) ALSO preserves exact 1.0001 FP32 sentinel!
    model = model.to(dtype=torch.bfloat16)
    for name, p in model.named_parameters():
        if name.endswith(("linear_attn.A_log", "linear_attn.dt_bias", "linear_attn.norm.weight")):
            assert p.dtype == torch.float32
            assert float((p.data - sentinel_val).abs().max().item()) < 1e-6

    # 2. Check across real BF16 forward/backward + AdamW step (never switching back to FP32 before step!)
    model = model.bfloat16().train()
    opt = torch.optim.AdamW(model.build_param_groups(lm_lr=1e-4, frontend_lr=1e-4, head_lr=1e-4))
    _, loss_bf16, _ = model(
        rgb_qwen=batch["rgb_qwen"].bfloat16(),
        rgb_da3=batch["rgb_da3"].bfloat16(),
        input_ids=batch["input_ids"],
        attention_mask=batch["attention_mask"],
        labels=batch["labels"],
        prompt_attention_mask=batch["prompt_attention_mask"],
        timestamps=batch["timestamps"],
        view_mask=batch["view_mask"],
        batch={k: (v.bfloat16() if k in ("rgb_qwen", "rgb_da3", "proprio", "actions_gt") else v) for k, v in batch.items()},
        return_logits=False,
    )
    assert torch.isfinite(loss_bf16), f"Non-finite BF16 training loss: {loss_bf16}"
    loss_bf16.backward()
    opt.step()
    verify_gated_deltanet_fp32(model, expected_count=72)

    # Also verify fp32 export parity reference
    model = model.float().eval()

    # Re-stamp exact 1.0001 sentinel before export so we can verify zero truncation on BF16 cold reload!
    with torch.no_grad():
        for name, p in model.named_parameters():
            if name.endswith(("linear_attn.A_log", "linear_attn.dt_bias", "linear_attn.norm.weight")):
                p.data.fill_(sentinel_val)
        model.frontend.fusion_gate.fill_(0.25)
        model.slot_cross_attns["16"].slot_gate.fill_(0.2)
    model.eval()

    with torch.no_grad():
        ref_out = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            proprio=batch["proprio"],
            return_logits=True,
            return_action_distribution=True,
        )
    assert not isinstance(ref_out, tuple) and ref_out.logits is not None and ref_out.geometry is not None

    # 3. Export consolidated bundle & offline cold-load with ZERO teacher files (both fp32 and bf16!)
    with tempfile.TemporaryDirectory() as tmpdir:
        tok_dir = Path(tmpdir) / "tok_src"
        bundle_dir = Path(tmpdir) / "bundle"
        hf_tok = _build_offline_hf_tokenizer(tok_dir)

        export_info = export_consolidated_bundle(
            bundle_dir=bundle_dir,
            model=model,
            tokenizer=hf_tok,
            metrics={"step": 1},
        )
        assert export_info["gated_deltanet_fp32_count"] == 72
        assert export_info["tokenizer_saved"] is True
        assert (bundle_dir / "model_consolidated.safetensors").is_file()
        assert (bundle_dir / "model_config.json").is_file()
        assert (bundle_dir / "dtype_manifest.json").is_file()

        # Cold-load in fp32 (offline=True, zero external teacher files) -> exact output parity!
        reloaded_fp32, meta_fp32 = cold_load_consolidated_bundle(bundle_dir, device="cpu", dtype=torch.float32, offline=True)
        assert meta_fp32["verified_fp32_count"] == 72
        verify_gated_deltanet_fp32(reloaded_fp32, expected_count=72)
        reloaded_fp32.eval()
        with torch.no_grad():
            rel_out = reloaded_fp32(
                rgb_qwen=batch["rgb_qwen"],
                rgb_da3=batch["rgb_da3"],
                input_ids=batch["input_ids"],
                attention_mask=batch["attention_mask"],
                prompt_attention_mask=batch["prompt_attention_mask"],
                timestamps=batch["timestamps"],
                view_mask=batch["view_mask"],
                proprio=batch["proprio"],
                return_logits=True,
                return_action_distribution=True,
            )
        assert not isinstance(rel_out, tuple) and rel_out.logits is not None and rel_out.geometry is not None
        assert float((rel_out.logits - ref_out.logits).abs().max().item()) <= 1e-5
        assert float((rel_out.geometry.z_final - ref_out.geometry.z_final).abs().max().item()) <= 1e-5

        # Cold-load in bf16 -> all 72 GatedDeltaNet tensors MUST STILL stay strict fp32, preserve 1.0001, AND forward cleanly!
        reloaded_bf16, meta_bf16 = cold_load_consolidated_bundle(bundle_dir, device="cpu", dtype=torch.bfloat16, offline=True)
        assert meta_bf16["verified_fp32_count"] == 72
        verify_gated_deltanet_fp32(reloaded_bf16, expected_count=72)
        for name, p in reloaded_bf16.named_parameters():
            if name.endswith(("linear_attn.A_log", "linear_attn.dt_bias", "linear_attn.norm.weight")):
                assert p.dtype == torch.float32
                assert float((p.data - sentinel_val).abs().max().item()) < 1e-6, (
                    f"Cold BF16 reload truncated {name} from 1.0001 to {float(p.data.flat[0].item())}"
                )
        reloaded_bf16.eval()
        with torch.no_grad():
            rel_bf16_out = reloaded_bf16(
                rgb_qwen=batch["rgb_qwen"].bfloat16(),
                rgb_da3=batch["rgb_da3"].bfloat16(),
                input_ids=batch["input_ids"],
                attention_mask=batch["attention_mask"],
                prompt_attention_mask=batch["prompt_attention_mask"],
                timestamps=batch["timestamps"],
                view_mask=batch["view_mask"],
                proprio=batch["proprio"].bfloat16(),
                return_logits=True,
                return_action_distribution=True,
            )
        assert not isinstance(rel_bf16_out, tuple)
        assert rel_bf16_out.logits is not None and torch.isfinite(rel_bf16_out.logits).all()
        assert rel_bf16_out.geometry is not None and torch.isfinite(rel_bf16_out.geometry.z_final).all()
        assert rel_bf16_out.action_distribution is not None and rel_bf16_out.action_distribution.actions_mean is not None
        assert torch.isfinite(rel_bf16_out.action_distribution.actions_mean).all()


def test_strict_join_and_no_privileged_tokens() -> None:
    """Real tokenizer default, physical removal of privileged tokens, exact join checks, geometry-only fallback."""
    # 1. Refuses surrogate tokenizer by default
    with pytest.raises(ValueError, match="surrogate"):
        encode_e05_epistemic_trace(
            prompt="In meters, compute distance between chair and table.",
            trace_turns=[{"think": "Locate objects.", "answer": "1.42"}],
            tokenizer=None,
            allow_surrogate_tokenizer=False,
        )

    # 2. Real HF tokenizer + chat template physically strips ALL privileged tool/GT/teacher tokens!
    with tempfile.TemporaryDirectory() as tmpdir:
        hf_tok = _build_offline_hf_tokenizer(Path(tmpdir) / "tok")

        privileged_turns = [
            {
                "verify": "Locate objects in canonical coordinates.",
                "think": "Locate chair and table. visible_targets box_1000 secret",
                "call": '<geo>{"op":"locate","q":"chair"}</geo>',
                "tool_response": '{"status":"OK","frame":23}',
                "tool_obs": '{"visible_targets":{"s1":{"box_1000":[1,2,3,4]}}}',
                "teacher_trace": "secret teacher_trace",
            },
            {
                "think": "The answer is 1.42",
                "answer": "1.42",
            },
        ]
        enc = encode_e05_epistemic_trace(
            prompt="In meters, compute distance between chair and table.",
            trace_turns=privileged_turns,
            max_seq_len=128,
            tokenizer=hf_tok,
            strip_privileged=True,
            allow_surrogate_tokenizer=False,
            reject_truncated_answer=True,
        )
        assert enc.assistant_token_count > 0
        assert "<|im_start|>user" in enc.wire_text
        decoded = hf_tok.decode(enc.input_ids[enc.attention_mask == 1].tolist(), skip_special_tokens=False)
        assert_no_privileged_tokens(decoded)
        for forbidden in ("<geo>", "<tool_response>", "<tool_obs>", "visible_targets", "box_1000", "teacher_trace"):
            assert forbidden not in decoded, f"Privileged token leaked into student input_ids: {forbidden}"
        assert "1.42" in decoded

        # Verify truncated answer is loudly rejected!
        with pytest.raises(ValueError, match="(?i)truncated"):
            encode_e05_epistemic_trace(
                prompt="In meters, compute distance between chair and table. " * 6,
                trace_turns=[{"think": "Locate objects in canonical coordinates. " * 12, "answer": "1.42"}],
                max_seq_len=20,
                tokenizer=hf_tok,
                strip_privileged=True,
                allow_surrogate_tokenizer=False,
                reject_truncated_answer=True,
            )

        # 3. Verify exact join checking (capture, frame_ids, crop/K, instance, timestamp)
        K_sample = torch.tensor([[[10.0, 0.0, 4.0], [0.0, 10.0, 4.0], [0.0, 0.0, 1.0]]])
        crop_hash = compute_crop_k_hash(K_sample, (8, 8))
        expected_key = ExactJoinKey(
            canonical_capture="arkitscenes/41069025",
            frame_ids=(0, 5, 10),
            crop_k_hash=crop_hash,
            instance_id="chair_01",
            timestamps=(0.0, 0.5, 1.0),
        )
        matching_row = {
            "canonical_scene": "arkitscenes/41069025",
            "frame_ids": [0, 5, 10],
            "crop_k_hash": crop_hash,
            "instance_id": "chair_01",
            "timestamps": [0.0, 0.5, 1.0],
        }
        verify_exact_trace_join(matching_row, expected_key)  # Must pass!

        # Mismatched frame_ids must raise ValueError!
        bad_row = dict(matching_row, frame_ids=[0, 5, 11])
        with pytest.raises(ValueError, match="frame_ids"):
            verify_exact_trace_join(bad_row, expected_key)

        # Mismatched crop_k_hash must raise ValueError!
        bad_crop = dict(matching_row, crop_k_hash="deadbeef0000")
        with pytest.raises(ValueError, match="crop_k_hash"):
            verify_exact_trace_join(bad_crop, expected_key)

        # 4. Explicit missing e05_jsonl MUST raise FileNotFoundError (P0.6 fail-closed),
        #    while e05_jsonl=None explicitly enables geometry-only mode (ZERO cross-room borrowing!)
        with pytest.raises(FileNotFoundError):
            Stage2SpatialDataset(
                split="train",
                num_views=4,
                grid_h=8,
                grid_w=8,
                max_captures=2,
                e05_jsonl="/nonexistent/no_traces.jsonl",
                tokenizer=hf_tok,
                allow_surrogate_tokenizer=False,
            )

        ds = Stage2SpatialDataset(
            split="train",
            num_views=4,
            grid_h=8,
            grid_w=8,
            max_captures=2,
            e05_jsonl=None,
            tokenizer=hf_tok,
            allow_surrogate_tokenizer=False,
        )
        item = ds[0]
        assert bool(item["has_lm_target"].item()) is False
        assert bool((item["labels"] == -100).all().item())
        assert ds.join_stats["geometry_only"] >= 1

    # Verify strip_privileged_text catches privileged patterns
    with pytest.raises(ValueError):
        assert_no_privileged_tokens("Here is <tool_obs>{'box_1000':[1,2,3,4]}</tool_obs>")
    cleaned = strip_privileged_text("Think step <tool_obs>secret</tool_obs> <geo>call</geo> answer 1.42")
    assert_no_privileged_tokens(cleaned)


def test_focal_scaling_and_anisotropic_unproj_parity() -> None:
    """Single focal scaling (never double), anisotropic + signed negative fx unprojection parity, & GaugeTwin."""
    torch.manual_seed(91)
    bsz, n_views, h, w = 2, 3, 12, 16
    z0 = torch.rand(bsz, n_views, h, w) * 3.0 + 1.0
    log_fx_pred = torch.full((bsz, n_views), 0.1)
    log_fy_pred = torch.full((bsz, n_views), -0.05)
    cx_pred = torch.full((bsz, n_views), 0.5)
    cy_pred = torch.full((bsz, n_views), 0.5)

    # Anisotropic + mirrored signed focal length: fx = -12.8 (negative!), fy = +16.2, cx = 9.3, cy = 5.1
    K_sup = torch.zeros(bsz, n_views, 3, 3, dtype=torch.float32)
    K_sup[..., 0, 0] = -12.8
    K_sup[..., 1, 1] = 16.2
    K_sup[..., 0, 2] = 9.3
    K_sup[..., 1, 2] = 5.1
    K_sup[..., 2, 2] = 1.0

    zK, lfx, lfy, cx_n, cy_n, sx, sy, ratio, applied = apply_single_focal_scaling(
        z0=z0,
        log_fx_w_pred=log_fx_pred,
        log_fy_h_pred=log_fy_pred,
        cx_norm_pred=cx_pred,
        cy_norm_pred=cy_pred,
        K_supplied=K_sup,
        K_ref_hw=(h, w),
        depth_fov_norm=True,
        already_applied=False,
    )
    assert applied is True
    # Positive depth preserved despite negative fx; sign carried strictly in sx!
    assert (zK > 0.0).all()
    assert torch.allclose(sx, torch.full_like(sx, -1.0))
    assert torch.allclose(sy, torch.ones_like(sy))
    expected_ratio = (12.8 / w) / torch.exp(log_fx_pred)
    assert torch.allclose(ratio, expected_ratio, atol=1e-5)
    assert torch.allclose(zK, z0 * expected_ratio[:, :, None, None], atol=1e-5)

    # Attempting to apply focal scaling twice MUST raise!
    with pytest.raises(RuntimeError, match="at most once"):
        apply_single_focal_scaling(
            z0=zK,
            log_fx_w_pred=lfx,
            log_fy_h_pred=lfy,
            cx_norm_pred=cx_n,
            cy_norm_pred=cy_n,
            K_supplied=K_sup,
            K_ref_hw=(h, w),
            depth_fov_norm=True,
            already_applied=applied,
        )

    # Reconstruct signed anisotropic K and verify unproject -> project round-trip!
    K_eff = build_signed_intrinsics_matrix(lfx, lfy, cx_n, cy_n, width=float(w), height=float(h), sign_x=sx, sign_y=sy)
    assert torch.allclose(K_eff, K_sup, atol=1e-5)

    rot = torch.eye(3).view(1, 1, 3, 3).expand(bsz, n_views, 3, 3).clone()
    trans = torch.tensor([0.2, -0.3, 0.4]).view(1, 1, 3).expand(bsz, n_views, 3).clone()
    pmap = unproject_depth(zK, K_eff, rot, trans)
    u_reproj, v_reproj, z_reproj = project_points(pmap, K_eff, rot, trans)
    uv_reproj = torch.stack([u_reproj, v_reproj], dim=-1)

    ys = torch.arange(h, dtype=torch.float32) + 0.5
    xs = torch.arange(w, dtype=torch.float32) + 0.5
    gy, gx = torch.meshgrid(ys, xs, indexing="ij")
    uv_gt = torch.stack([gx, gy], dim=-1).view(1, 1, h, w, 2).expand(bsz, n_views, h, w, 2)

    assert float((uv_reproj - uv_gt).abs().max().item()) < 1e-4
    assert float((z_reproj - zK).abs().max().item()) < 1e-4

    # Verify all 4 GaugeTwin modes produce exact geometrically consistent pairs!
    batch, _ = build_synthetic_stage2_batch(
        batch_size=1, num_views=4, grid_h=8, grid_w=8, seq_len=16, vocab_size=1024, teacher_dim=64, seed=91
    )
    sample = {k: v[0] for k, v in batch.items() if torch.is_tensor(v)}
    for mode in ("intrinsics", "mirror", "reversal", "reference_change"):
        twin = apply_gauge_twin(sample, mode=mode)  # type: ignore[arg-type]
        dets = torch.det(twin["rot_gt"].float())
        assert torch.allclose(dets, torch.ones_like(dets), atol=1e-4), f"GaugeTwin {mode} broke SO(3) det=+1!"
        pmap_check = unproject_depth(twin["depth_gt"], twin["K_fine"], twin["rot_gt"], twin["trans_gt"])
        pmap_check = torch.where(twin["depth_valid"].unsqueeze(-1), pmap_check, torch.zeros_like(pmap_check))
        assert torch.allclose(twin["pmap_gt"], pmap_check, atol=1e-4), f"GaugeTwin {mode} pmap_gt inconsistent!"
        pl_check = compute_plucker_rays(twin["K_merged"], twin["rot_gt"], twin["trans_gt"], 4, 4)
        assert torch.allclose(twin["plucker_gt"], pl_check, atol=1e-4), f"GaugeTwin {mode} plucker_gt inconsistent!"

    # Also test signed-fx-only mirror mode (fx' = -fx, world poses fixed)
    from spatial_v2.geo_heads import build_intrinsics_matrix

    K_orig = build_intrinsics_matrix(sample["log_fx_w_gt"], sample["log_fy_h_gt"], width=8, height=8)
    twin_sfx = apply_gauge_twin(sample, mode="mirror", mirror_signed_fx_only=True)
    assert torch.allclose(twin_sfx["K_fine"][:, 0, 0], -K_orig[:, 0, 0], atol=1e-5)
    assert torch.allclose(twin_sfx["rot_gt"], sample["rot_gt"], atol=1e-5)


def test_streaming_causality() -> None:
    """Perturbing frames `t > now` produces <= 1e-5 change in outputs at `t <= now` under streaming_causal=True."""
    torch.manual_seed(123)
    batch, _ = build_synthetic_stage2_batch(
        batch_size=1,
        num_views=4,
        grid_h=8,
        grid_w=8,
        seq_len=16,
        vocab_size=1024,
        teacher_dim=64,
        seed=123,
    )
    model = SpatialV2(
        frontend="arm_c_native",
        teacher_dim=64,
        use_geo_slots=True,
        vla_head_mode="qwen_oft",
        gradient_checkpointing=False,
        tiny=True,
    ).eval()

    # Open ALL gates so Arm C + geometry bridge + GeoControlSlots at layers 16 & 24 are actively modulating LM!
    with torch.no_grad():
        model.frontend.fusion_gate.fill_(0.5)
        for sca in model.slot_cross_attns.values():
            sca.slot_gate.fill_(0.5)

    # Perturb strictly future frames t >= 2 (now = 1 -> prefix is views 0, 1)
    rgb_q_a = batch["rgb_qwen"].clone()
    rgb_d_a = batch["rgb_da3"].clone()
    rgb_q_b = rgb_q_a.clone()
    rgb_d_b = rgb_d_a.clone()
    rgb_q_b[:, 2:] = torch.randn_like(rgb_q_b[:, 2:]) * 4.0 + 2.0
    rgb_d_b[:, 2:] = torch.randn_like(rgb_d_b[:, 2:]) * 4.0 - 2.0

    with torch.no_grad():
        out_a = model(
            rgb_qwen=rgb_q_a,
            rgb_da3=rgb_d_a,
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            streaming_causal=True,
            return_logits=True,
        )
        out_b = model(
            rgb_qwen=rgb_q_b,
            rgb_da3=rgb_d_b,
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            streaming_causal=True,
            return_logits=True,
        )
        # Non-causal reference to verify future frames DO couple when streaming_causal=False
        out_nc_a = model(
            rgb_qwen=rgb_q_a,
            rgb_da3=rgb_d_a,
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            streaming_causal=False,
            return_logits=True,
        )
        out_nc_b = model(
            rgb_qwen=rgb_q_b,
            rgb_da3=rgb_d_b,
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            streaming_causal=False,
            return_logits=True,
        )

    assert not isinstance(out_a, tuple) and not isinstance(out_b, tuple)
    assert out_a.geometry is not None and out_b.geometry is not None
    assert out_a.slots is not None and out_b.slots is not None
    assert out_a.logits is not None and out_b.logits is not None

    # Every prefix output for views [0, 1] must be invariant to future frames [2, 3]!
    hm_wm = out_a.vis_fused.shape[2]
    assert float((out_a.geometry.z_final[:, :2] - out_b.geometry.z_final[:, :2]).abs().max().item()) <= 1e-5
    assert float((out_a.geometry.pmap_world[:, :2] - out_b.geometry.pmap_world[:, :2]).abs().max().item()) <= 1e-5
    assert float((out_a.geometry.pose_out.rot_canon[:, :2] - out_b.geometry.pose_out.rot_canon[:, :2]).abs().max().item()) <= 1e-5
    assert float((out_a.geometry.pose_out.trans_canon[:, :2] - out_b.geometry.pose_out.trans_canon[:, :2]).abs().max().item()) <= 1e-5
    assert float((out_a.geometry.s_cam[:, :2] - out_b.geometry.s_cam[:, :2]).abs().max().item()) <= 1e-5
    assert float((out_a.geometry.pose_out.gravity[:, :2] - out_b.geometry.pose_out.gravity[:, :2]).abs().max().item()) <= 1e-5
    assert float((out_a.slots.slot_tokens_per_view[:, :2] - out_b.slots.slot_tokens_per_view[:, :2]).abs().max().item()) <= 1e-5
    assert float((out_a.vis_fused[:, :2] - out_b.vis_fused[:, :2]).abs().max().item()) <= 1e-5
    assert float((out_a.logits[:, : 2 * hm_wm] - out_b.logits[:, : 2 * hm_wm]).abs().max().item()) <= 1e-5

    # And future frames [2, 3] MUST actually differ!
    assert float((out_a.geometry.z_final[:, 2:] - out_b.geometry.z_final[:, 2:]).abs().max().item()) > 1e-3
    # And non-causal mode DOES couple future frames into prefix views!
    assert not isinstance(out_nc_a, tuple) and not isinstance(out_nc_b, tuple)
    assert out_nc_a.geometry is not None and out_nc_b.geometry is not None
    assert float((out_nc_a.geometry.z_final[:, :2] - out_nc_b.geometry.z_final[:, :2]).abs().max().item()) > 1e-4


def test_no_silent_fallback_and_registry_unified_contract() -> None:
    """Forbids silent compact dummy fallback when tiny=False and verifies 1-flag registry + forward_unified."""
    from spatial_v2.config import EpiAdapterConfig

    with pytest.raises(FileNotFoundError, match="silent compact"):
        DA3NestedBridge(
            epi_cfg=EpiAdapterConfig(),
            lm_hidden_size=128,
            da3_ckpt="/nonexistent/da3/model.safetensors",
            tiny=False,
            allow_compact_fallback=False,
        )

    assert "g0_arm_c_qwen_oft" in MODEL_REGISTRY
    cfg = build_unified_config("g0_arm_c_qwen_oft", tiny=True, vla_head_mode="qwen_oft", use_geo_slots=True)
    cfg_rt = SpatialV2UnifiedConfig.from_dict(cfg.to_dict())
    assert cfg_rt.frontend == "arm_c_native" and cfg_rt.vla_head_mode == "qwen_oft"

    model = SpatialV2.from_unified_config(cfg).eval()
    rgb = torch.randn(1, 2, 3, 128, 128)
    input_ids = torch.randint(4, 100, (1, 12))
    proprio = torch.randn(1, model.vla_head_cfg.proprio_dim)

    with torch.no_grad():
        out = model.forward_unified(
            rgb=rgb,
            input_ids=input_ids,
            timestamps=torch.tensor([[0.0, 1.0]]),
            view_ids=torch.tensor([[0, 1]]),
            valid=torch.tensor([[True, True]]),
            proprio=proprio,
            streaming_causal=True,
            allow_full_prompt_slots=True,
        )
    assert out.logits is not None
    assert out.geometry is not None
    assert out.slots is not None and out.slots.slot_tokens.shape[1] == 32
    assert out.action_distribution is not None and out.action_distribution.mode == "qwen_oft"
    assert out.next_state is not None and out.next_state.step_count == 2


# ---------------------------------------------------------------------------
# Comprehensive P0.1–P0.8 & P1.1–P1.10 Non-Vacuous Regression Tests (G0-v2)
# ---------------------------------------------------------------------------


def test_p0_1_real_tokenizer_wired_and_surrogate_refused() -> None:
    """P0.1: Real tokenizer wired in train_stage2 CLI & Stage2SpatialDataset; surrogate tokenizer refused by default."""
    import sys
    from spatial_v2.stage2_data import DeterministicTraceTokenizer
    from spatial_v2.train_stage2 import parse_args

    # 1. Stage2SpatialDataset refuses missing tokenizer when allow_surrogate_tokenizer=False
    with pytest.raises(ValueError, match="real checkpoint tokenizer"):
        Stage2SpatialDataset(
            split="train",
            num_views=4,
            grid_h=8,
            grid_w=8,
            max_captures=1,
            e05_jsonl=None,
            tokenizer=None,
            tokenizer_path=None,
            allow_surrogate_tokenizer=False,
        )

    # 2. Passing DeterministicTraceTokenizer explicitly while allow_surrogate_tokenizer=False is refused at trace encode
    with tempfile.TemporaryDirectory() as tmpdir:
        hf_tok = _build_offline_hf_tokenizer(Path(tmpdir) / "tok")
        ds = Stage2SpatialDataset(
            split="train",
            num_views=4,
            grid_h=8,
            grid_w=8,
            max_captures=1,
            e05_jsonl=None,
            tokenizer=hf_tok,
            allow_surrogate_tokenizer=False,
        )
        # Swap tokenizer to surrogate and verify _build_trace_for_capture refuses it on an exact-matched row!
        import numpy as np

        ds.tokenizer = DeterministicTraceTokenizer(vocab_size=1024)
        ds.allow_surrogate_tokenizer = False
        K_dummy = torch.eye(3).unsqueeze(0).expand(4, 3, 3)
        matching_row = {
            "canonical_scene": ds.records[0].canonical,
            "frame_ids": [0, 1, 2, 3],
            "crop_k_hash": compute_crop_k_hash(K_dummy, (8, 8)),
            "timestamps": [0.0, 0.3, 0.6, 1.0],
            "prompt": "Compute distance.",
            "trace_turns": [{"think": "Check.", "answer": "1.0"}],
        }
        with pytest.raises(ValueError, match="surrogate"):
            ds._build_trace_for_capture(
                rec=ds.records[0],
                idx=0,
                sel_indices=np.array([0, 1, 2, 3], dtype=np.int64),
                K_fine=K_dummy,
                timestamps=torch.tensor([0.0, 0.3, 0.6, 1.0]),
                depth_gt=torch.ones(4, 8, 8),
                depth_valid=torch.ones(4, 8, 8, dtype=torch.bool),
                trans_gt=torch.zeros(4, 3),
                explicit_row=matching_row,
            )

    # 3. train_stage2 CLI parses --tokenizer-path cleanly
    old_argv = sys.argv
    try:
        sys.argv = ["train_stage2.py", "--out-dir", "/tmp/x", "--tokenizer-path", "/tmp/tok_dir", "--use-gauge-twins"]
        args = parse_args()
        assert args.tokenizer_path == "/tmp/tok_dir"
        assert args.use_gauge_twins is True
    finally:
        sys.argv = old_argv


def test_p0_2_fail_closed_checkpoints_and_mode_specific_delta_keys() -> None:
    """P0.2: Missing explicit ckpt paths raise FileNotFoundError; 0-key load raises; mode-specific Arm C delta keys."""
    from spatial_v2.arm_c_loader import TinyArmCTrunk

    # 1. Missing explicit arm_c_ckpt raises FileNotFoundError
    with pytest.raises(FileNotFoundError, match="arm_c_ckpt"):
        SpatialV2(
            frontend="arm_c_native",
            arm_c_ckpt="/nonexistent/does_not_exist_arm_c.pt",
            tiny=True,
        )

    # 2. Missing explicit stage1a_ckpt raises FileNotFoundError
    with pytest.raises(FileNotFoundError, match="stage1a_ckpt"):
        SpatialV2(
            frontend="arm_c_native",
            stage1a_ckpt="/nonexistent/does_not_exist_stage1a.pt",
            tiny=True,
        )

    # 3. Missing explicit init_ckpt raises FileNotFoundError
    with pytest.raises(FileNotFoundError, match="init_ckpt"):
        SpatialV2(
            frontend="arm_c_native",
            init_ckpt="/nonexistent/does_not_exist_qwen_dir",
            tiny=False,
        )

    # 4. load_stage1a_checkpoint fails closed on a 0-matching-key checkpoint
    model = SpatialV2(frontend="arm_c_native", tiny=True)
    with tempfile.TemporaryDirectory() as tmpdir:
        bogus = Path(tmpdir) / "bogus.pt"
        torch.save({"trainable_state_dict": {"unrelated.weight": torch.zeros(2, 2)}}, bogus)
        with pytest.raises(RuntimeError, match="0"):
            model.load_stage1a_checkpoint(bogus)

        # 4b. Partial Qwen safetensors shard MUST be rejected (not silently left random!)
        from safetensors.torch import save_file

        partial_qwen = Path(tmpdir) / "partial_qwen.safetensors"
        first_k, first_p = next(iter(model.lm.named_parameters()))
        save_file({first_k: first_p.detach().cpu().clone()}, str(partial_qwen))
        with pytest.raises(RuntimeError, match="(?i)partial|missing"):
            model._load_qwen_safetensors(partial_qwen)

        # 4c. ArmCPretrainedTrunk.load_arm_c_delta rejects a 1-tensor partial trunk delta!
        from spatial_v2.arm_c_loader import ArmCPretrainedTrunk

        class _StubTrunk(torch.nn.Module):
            def __init__(self) -> None:
                super().__init__()
                self.trunk_mode = "last4"
                self.split_block_idx = 36
                self.da3 = torch.nn.Module()
                self.da3.backbone = torch.nn.Module()
                self.da3.backbone.pretrained = torch.nn.Module()
                self.da3.backbone.pretrained.blocks = torch.nn.ModuleList(
                    [torch.nn.Linear(2, 2) for _ in range(40)]
                )
                self.da3.backbone.pretrained.norm = torch.nn.LayerNorm(2)
                self.da3.cam_dec = torch.nn.Linear(2, 2)
                self.load_manifest = type("M", (), {})()

            def enforce_fp32_geometry(self) -> None:
                pass

        stub = _StubTrunk()
        stub.expected_required_delta_trunk_keys = ArmCPretrainedTrunk.expected_required_delta_trunk_keys.__get__(stub)
        stub.load_arm_c_delta = ArmCPretrainedTrunk.load_arm_c_delta.__get__(stub)
        one_tensor_ckpt = Path(tmpdir) / "one_tensor_delta.pt"
        torch.save(
            {"trainable_state_dict": {"da3.cam_dec.weight": torch.zeros(2, 2)}},
            one_tensor_ckpt,
        )
        with pytest.raises(RuntimeError, match="incomplete"):
            stub.load_arm_c_delta(one_tensor_ckpt, strict_trunk_keys=True)

        # Complete required trunk keys + incompatible Stage-1A depth_head.token_proj.weight (384 vs 256)
        # MUST load ALL required trunk keys and explicitly defer incompatible legacy head keys!
        full_delta = {k: v.clone() for k, v in stub.state_dict().items() if k in stub.expected_required_delta_trunk_keys()}
        full_delta["depth_head.token_proj.weight"] = torch.zeros(384, 3072)
        full_delta_ckpt = Path(tmpdir) / "full_plus_legacy_head.pt"
        torch.save({"trainable_state_dict": full_delta}, full_delta_ckpt)
        man = stub.load_arm_c_delta(full_delta_ckpt, aux_modules=None, strict_trunk_keys=True)
        assert len(man.delta_loaded_keys) == len(stub.expected_required_delta_trunk_keys())
        assert "depth_head.token_proj.weight" in man.delta_deferred_head_keys

    # 5. TinyArmCTrunk supports last4, lora16, frozen modes cleanly
    for mode in ("last4", "lora16", "frozen"):
        t = TinyArmCTrunk(hidden_size=32, num_heads=4, trunk_mode=mode)  # type: ignore[arg-type]
        out = t(torch.randn(1, 2, 3, 28, 28))
        assert out.patch_tokens.shape[1] == 2


def test_p0_3_p0_4_fp32_sentinel_restore_and_forward_hook_verification() -> None:
    """P0.3/P0.4: Exact 1.0001 FP32 survival via _restore_fp32_from_pretrained_dir, forward hooks, & FSDP2 helper."""
    from safetensors.torch import save_file
    from spatial_v2.stage2_model import apply_fsdp2_mixed_precision

    model = SpatialV2(frontend="arm_c_native", use_geo_slots=True, vla_head_mode="qwen_oft", tiny=True).eval()
    sentinel = 1.0001

    # Simulate HF safetensors directory holding exact FP32 linear_attn.{A_log, dt_bias, norm.weight}
    with tempfile.TemporaryDirectory() as tmpdir:
        src_dir = Path(tmpdir) / "qwen_src"
        src_dir.mkdir(parents=True)
        sd_to_save = {}
        protected_lm_keys = []
        for k, p in model.lm.named_parameters():
            if k.endswith(("linear_attn.A_log", "linear_attn.dt_bias", "linear_attn.norm.weight")):
                sd_to_save[k] = torch.full_like(p.data, sentinel, dtype=torch.float32)
                protected_lm_keys.append(k)
        assert len(protected_lm_keys) == 72
        save_file(sd_to_save, str(src_dir / "model.safetensors"))

        # Deliberately corrupt model.lm to BF16 (simulating from_pretrained(..., torch_dtype=torch.bfloat16)!)
        with torch.no_grad():
            for k, p in model.lm.named_parameters():
                if k in sd_to_save:
                    p.data = torch.full_like(p.data, sentinel, dtype=torch.bfloat16)
                    assert float((p.data.float() - sentinel).abs().max().item()) > 5e-5  # BF16 truncated to 1.0!

        # Restore directly in FP32 from safetensors shards -> exact 1.0001 recovered!
        restored = model._restore_fp32_from_pretrained_dir(src_dir)
        assert restored == 72
        for k, p in model.lm.named_parameters():
            if k in sd_to_save:
                assert p.dtype == torch.float32
                assert float((p.data - sentinel).abs().max().item()) < 1e-6

        # Recompute rotary inv_freq in exact FP32 (both text rotary_emb AND vision rotary_pos_emb!)
        model._recompute_fp32_rotary_inv_freq()
        assert model.lm.model.language_model.rotary_emb.inv_freq.dtype == torch.float32
        assert model.lm.model.visual.rotary_pos_emb.inv_freq.dtype == torch.float32

    # Verify INSIDE a real forward pass via forward hooks that protected parameters execute as strict fp32!
    seen_dtypes = {}

    def _hook(name: str):
        def _fn(mod: torch.nn.Module, inp, out):
            for pn, p in mod.named_parameters(recurse=False):
                if pn in ("A_log", "dt_bias"):
                    seen_dtypes[f"{name}.{pn}"] = (p.dtype, float(p.data.flatten()[0].item()))
            if hasattr(mod, "norm") and hasattr(mod.norm, "weight"):
                seen_dtypes[f"{name}.norm.weight"] = (
                    mod.norm.weight.dtype,
                    float(mod.norm.weight.data.flatten()[0].item()),
                )
        return _fn

    handles = []
    for n, m in model.lm.named_modules():
        if n.endswith("linear_attn"):
            handles.append(m.register_forward_hook(_hook(n)))

    batch, _ = build_synthetic_stage2_batch(
        batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=16, vocab_size=1024, teacher_dim=64, seed=7
    )
    with torch.no_grad():
        _ = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            return_logits=True,
        )
    for h in handles:
        h.remove()

    assert len(seen_dtypes) == 72
    for k, (dt, val) in seen_dtypes.items():
        assert dt == torch.float32, f"Inside forward, {k} was {dt}!"
        assert abs(val - sentinel) < 1e-6, f"Inside forward, {k} truncated from {sentinel} to {val}!"
    assert callable(apply_fsdp2_mixed_precision)


def test_p0_5_zero_gold_answer_leakage_into_slots() -> None:
    """P0.5: Perturbing gold-answer suffix tokens produces EXACT 0.0 change in GeoControlSlots & prefix logits."""
    torch.manual_seed(55)
    batch, _ = build_synthetic_stage2_batch(
        batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=24, vocab_size=1024, teacher_dim=64, seed=55
    )
    model = SpatialV2(
        frontend="arm_c_native",
        teacher_dim=64,
        use_geo_slots=True,
        vla_head_mode="none",
        gradient_checkpointing=False,
        tiny=True,
    ).eval()

    with torch.no_grad():
        model.frontend.fusion_gate.fill_(0.5)
        for sca in model.slot_cross_attns.values():
            sca.slot_gate.fill_(0.5)

    p_len = 12  # prompt = [0..12), gold answer = [12..24)
    ids_a = batch["input_ids"].clone()
    ids_b = ids_a.clone()
    ids_b[:, p_len:] = (ids_a[:, p_len:] + 137) % 1020 + 4  # completely different gold answer tokens!

    labels_a = ids_a.clone()
    labels_a[:, :p_len] = -100
    labels_b = ids_b.clone()
    labels_b[:, :p_len] = -100

    prompt_mask = torch.zeros_like(batch["attention_mask"])
    prompt_mask[:, :p_len] = 1

    with torch.no_grad():
        # Case A: explicit prompt_attention_mask
        out_a = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=ids_a,
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=prompt_mask,
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            return_logits=True,
        )
        out_b = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=ids_b,
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=prompt_mask,
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            return_logits=True,
        )
        # Case B: prompt_attention_mask omitted, inferred strictly from labels == -100
        out_inf_a, _, _ = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=ids_a,
            attention_mask=batch["attention_mask"],
            labels=labels_a,
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            return_logits=True,
        )
        out_inf_b, _, _ = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=ids_b,
            attention_mask=batch["attention_mask"],
            labels=labels_b,
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            return_logits=True,
        )
        # Non-vacuity check: perturbing a PROMPT token MUST change slots!
        ids_prompt_pert = ids_a.clone()
        ids_prompt_pert[:, 3] = (ids_prompt_pert[:, 3] + 99) % 1020 + 4
        out_p = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=ids_prompt_pert,
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=prompt_mask,
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            return_logits=True,
        )

    assert not isinstance(out_a, tuple) and not isinstance(out_b, tuple)
    assert out_a.slots is not None and out_b.slots is not None
    assert out_a.logits is not None and out_b.logits is not None
    assert not isinstance(out_inf_a, tuple) and not isinstance(out_inf_b, tuple)
    assert out_inf_a.slots is not None and out_inf_b.slots is not None
    assert not isinstance(out_p, tuple) and out_p.slots is not None

    l_vis = out_a.vis_fused.shape[1] * out_a.vis_fused.shape[2]
    assert float((out_a.slots.slot_tokens - out_b.slots.slot_tokens).abs().max().item()) == 0.0
    assert float((out_a.slots.slot_tokens_per_view - out_b.slots.slot_tokens_per_view).abs().max().item()) == 0.0
    assert float((out_a.slots.masklet_logits - out_b.slots.masklet_logits).abs().max().item()) == 0.0
    assert float((out_a.slots.box_cxcywh - out_b.slots.box_cxcywh).abs().max().item()) == 0.0
    assert float((out_a.logits[:, : l_vis + p_len] - out_b.logits[:, : l_vis + p_len]).abs().max().item()) == 0.0

    # Label-inferred mask ALSO achieves exact 0.0 gold-answer leakage!
    assert float((out_inf_a.slots.slot_tokens - out_inf_b.slots.slot_tokens).abs().max().item()) == 0.0
    assert float((out_inf_a.slots.slot_tokens - out_a.slots.slot_tokens).abs().max().item()) == 0.0

    # Non-vacuity: prompt change actively shifts slots
    assert float((out_a.slots.slot_tokens - out_p.slots.slot_tokens).abs().max().item()) > 1e-4

    # Padding token invariance: mutating tokens where attention_mask == 0 produces EXACT 0.0 change in slots!
    attn_pad = batch["attention_mask"].clone()
    attn_pad[:, 16:] = 0
    ids_pad_a = ids_a.clone()
    ids_pad_b = ids_a.clone()
    ids_pad_b[:, 16:] = (ids_pad_a[:, 16:] + 211) % 1020 + 4
    with torch.no_grad():
        out_pa = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=ids_pad_a,
            attention_mask=attn_pad,
            prompt_attention_mask=None,
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            return_logits=True,
            allow_full_prompt_slots=True,
        )
        out_pb = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=ids_pad_b,
            attention_mask=attn_pad,
            prompt_attention_mask=None,
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            return_logits=True,
            allow_full_prompt_slots=True,
        )
    assert not isinstance(out_pa, tuple) and not isinstance(out_pb, tuple)
    assert out_pa.slots is not None and out_pb.slots is not None
    assert float((out_pa.slots.slot_tokens - out_pb.slots.slot_tokens).abs().max().item()) == 0.0


def test_p0_6_strict_exact_join_and_missing_e05_fail_closed() -> None:
    """P0.6: Fail-closed missing crop_k_hash, 1-idx contact_frames_1idx, finite timestamps, instance_id, missing JSONL."""
    from spatial_v2.stage2_data import load_clean_e05_traces

    with pytest.raises(FileNotFoundError):
        load_clean_e05_traces("/nonexistent/e05_missing.jsonl", missing_ok=False)

    K_sample = torch.tensor([[[10.0, 0.0, 4.0], [0.0, 10.0, 4.0], [0.0, 0.0, 1.0]]])
    crop_hash = compute_crop_k_hash(K_sample, (8, 8))
    expected_key = ExactJoinKey(
        canonical_capture="arkitscenes/41069025",
        frame_ids=(0, 5, 10),
        crop_k_hash=crop_hash,
        instance_id="chair_01",
        timestamps=(0.0, 0.5, 1.0),
    )

    # 1. Missing crop_k_hash must FAIL (no silent bypass!)
    row_no_hash = {
        "canonical_scene": "arkitscenes/41069025",
        "frame_ids": [0, 5, 10],
        "instance_id": "chair_01",
        "timestamps": [0.0, 0.5, 1.0],
    }
    with pytest.raises(ValueError, match="crop_k_hash"):
        verify_exact_trace_join(row_no_hash, expected_key)

    # 2. 1-indexed contact_frames_1idx converts to 0-indexed and verifies
    row_1idx_ok = {
        "canonical_scene": "arkitscenes/41069025",
        "contact_frames_1idx": [1, 6, 11],
        "crop_k_hash": crop_hash,
        "instance_id": "chair_01",
        "timestamps": [0.0, 0.5, 1.0],
    }
    verify_exact_trace_join(row_1idx_ok, expected_key)

    row_1idx_bad = dict(row_1idx_ok, contact_frames_1idx=[1, 6, 12])
    with pytest.raises(ValueError, match="frame_ids"):
        verify_exact_trace_join(row_1idx_bad, expected_key)

    # 3. Non-finite timestamps or mismatched instance_id fail closed
    row_nan_ts = dict(row_1idx_ok, timestamps=[0.0, float("nan"), 1.0])
    with pytest.raises(ValueError, match="timestamp"):
        verify_exact_trace_join(row_nan_ts, expected_key)

    row_bad_inst = dict(row_1idx_ok, instance_id="table_99")
    with pytest.raises(ValueError, match="instance_id"):
        verify_exact_trace_join(row_bad_inst, expected_key)


def test_p0_7_raw_json_sentinel_and_privileged_payload_stripping() -> None:
    """P0.7: Physically strips privileged keys AND nested JSON/payload sentinel values from prompt and assistant."""
    sentinel = "SECRET_GT_999111"
    with tempfile.TemporaryDirectory() as tmpdir:
        # Build tokenizer that explicitly contains the sentinel token so decoding would reveal ANY leak!
        from tokenizers import Tokenizer
        from tokenizers.models import WordLevel
        from tokenizers.pre_tokenizers import WhitespaceSplit
        from transformers import PreTrainedTokenizerFast

        words = [
            "<pad>", "<unk>", "<|im_start|>", "<|im_end|>", "system", "user", "assistant",
            "Estimate", "distance.", "Think", "clearly.", "1.42", "<think>", "</think>",
            "<answer>", "</answer>", sentinel, "visible_targets", "tool_obs", "tool_response",
            "box_1000", "gt_depth", "101", "202", "303", "404", "991", "992", "993",
        ]
        tok_backend = Tokenizer(WordLevel(vocab={w: i for i, w in enumerate(words)}, unk_token="<unk>"))
        tok_backend.pre_tokenizer = WhitespaceSplit()
        hf_tok = PreTrainedTokenizerFast(
            tokenizer_object=tok_backend,
            unk_token="<unk>",
            pad_token="<pad>",
            eos_token="<|im_end|>",
            chat_template=(
                "{% for m in messages %}<|im_start|>{{ m['role'] }} {{ m['content'] }} <|im_end|> {% endfor %}"
            ),
        )
        tok_dir = Path(tmpdir) / "tok_sent"
        hf_tok.save_pretrained(str(tok_dir))
        tok = load_checkpoint_tokenizer(tok_dir)

        turns = [
            {
                "think": f'Think clearly. {{"visible_targets": {{"s1": {{"note": "{sentinel}"}}}}}} gt_depth={sentinel} tool_response={{"nested": {{"deep": "{sentinel}"}}}}',
                "tool_obs": {"nested": {"leak": sentinel, "box_1000": [10, 20, 30, 40]}},
                "teacher_trace": f"secret {sentinel}",
                "answer": "1.42",
            },
            {
                # Exact P0.7 repro #1 from audit: dict-valued think with box_1000 coordinates!
                "think": {"box_1000": [101, 202, 303, 404]},
                "answer": "1.42",
            },
        ]
        # Exact P0.7 repro #2 from audit: prompt containing {"tool_response": {"xyz": [991, 992, 993]}}!
        prompt = f'Estimate distance. {{"tool_obs": "{sentinel}"}} {{"tool_response": {{"xyz": [991, 992, 993]}}}}'
        enc = encode_e05_epistemic_trace(
            prompt=prompt,
            trace_turns=turns,
            max_seq_len=128,
            tokenizer=tok,
            strip_privileged=True,
            allow_surrogate_tokenizer=False,
            reject_truncated_answer=True,
        )
        decoded = tok.decode(enc.input_ids[enc.attention_mask == 1].tolist(), skip_special_tokens=False)
        for bad_val in (sentinel, "101", "202", "303", "404", "991", "992", "993"):
            assert bad_val not in enc.wire_text, f"Sentinel {bad_val!r} leaked into wire_text: {enc.wire_text}"
            assert bad_val not in decoded, f"Sentinel {bad_val!r} leaked into student input_ids: {decoded}"
        assert_no_privileged_tokens(enc.wire_text)
        assert "1.42" in enc.wire_text

        # Strict structured-field rejection raises TypeError on dict-valued text field
        with pytest.raises(TypeError):
            encode_e05_epistemic_trace(
                prompt="Estimate distance.",
                trace_turns=[{"think": {"box_1000": [101, 202, 303, 404]}, "answer": "1.42"}],
                tokenizer=tok,
                strip_privileged=True,
                reject_structured_text_fields=True,
            )


def test_p0_8_nondefault_rope_theta_and_arch_offline_cold_reload() -> None:
    """P0.8: Full Qwen3_5Config (non-default rope_theta=777777) & DA3 arch config survive offline cold reload."""
    import json
    from transformers import Qwen3_5Config, Qwen3_5TextConfig, Qwen3_5VisionConfig

    torch.manual_seed(808)
    custom_rope_theta = 777777.0
    text_cfg = Qwen3_5TextConfig(
        vocab_size=1024,
        hidden_size=96,
        intermediate_size=192,
        num_hidden_layers=4,
        num_attention_heads=4,
        num_key_value_heads=2,
        head_dim=24,
        linear_conv_kernel_dim=4,
        linear_key_head_dim=24,
        linear_value_head_dim=24,
        linear_num_key_heads=2,
        linear_num_value_heads=4,
        full_attention_interval=4,
        rope_parameters={"rope_type": "default", "rope_theta": custom_rope_theta, "mrope_section": [4, 4, 4]},
    )
    vis_cfg = Qwen3_5VisionConfig(
        depth=2,
        hidden_size=96,
        out_hidden_size=96,
        intermediate_size=192,
        num_heads=4,
        patch_size=16,
        spatial_merge_size=2,
        temporal_patch_size=2,
        num_position_embeddings=64,
    )
    qwen_cfg = Qwen3_5Config(text_config=text_cfg, vision_config=vis_cfg)

    model = SpatialV2(
        frontend="arm_c_native",
        teacher_dim=64,
        use_geo_slots=True,
        vla_head_mode="none",
        tap_layers=(2, 4),
        slot_inject_layers=(2, 4),
        qwen_config=qwen_cfg,
        tiny=True,
        gradient_checkpointing=False,
    ).eval()
    with torch.no_grad():
        model.frontend.fusion_gate.fill_(0.2)

    batch, _ = build_synthetic_stage2_batch(
        batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=16, vocab_size=1024, teacher_dim=64, seed=808
    )
    with torch.no_grad():
        ref_out = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            return_logits=True,
        )
    assert not isinstance(ref_out, tuple) and ref_out.logits is not None
    ref_inv_freq = model.lm.model.language_model.rotary_emb.inv_freq.detach().clone()

    with tempfile.TemporaryDirectory() as tmpdir:
        bundle_dir = Path(tmpdir) / "bundle_custom"
        tok = _build_offline_hf_tokenizer(Path(tmpdir) / "tok")
        export_consolidated_bundle(bundle_dir=bundle_dir, model=model, tokenizer=tok, metrics={"step": 1})

        cfg_json = json.loads((bundle_dir / "model_config.json").read_text())
        assert "qwen_config" in cfg_json and cfg_json["qwen_config"] is not None
        assert "trinity" not in json.dumps(cfg_json).lower()

        reloaded, _ = cold_load_consolidated_bundle(bundle_dir, device="cpu", dtype=torch.float32, offline=True)
        reloaded.eval()
        rel_theta = reloaded.lm.config.text_config.rope_parameters["rope_theta"]
        assert float(rel_theta) == custom_rope_theta
        rel_inv_freq = reloaded.lm.model.language_model.rotary_emb.inv_freq
        assert float((rel_inv_freq - ref_inv_freq).abs().max().item()) == 0.0

        with torch.no_grad():
            rel_out = reloaded(
                rgb_qwen=batch["rgb_qwen"],
                rgb_da3=batch["rgb_da3"],
                input_ids=batch["input_ids"],
                attention_mask=batch["attention_mask"],
                prompt_attention_mask=batch["prompt_attention_mask"],
                timestamps=batch["timestamps"],
                view_mask=batch["view_mask"],
                return_logits=True,
            )
        assert not isinstance(rel_out, tuple) and rel_out.logits is not None
        assert float((rel_out.logits - ref_out.logits).abs().max().item()) <= 1e-5


def test_p1_1_streaming_causality_lora16_scale_anchor_and_state() -> None:
    """P1.1: Streaming causality holds under arm_c_trunk_mode='lora16' + ScaleAnchor + carried streaming state."""
    torch.manual_seed(111)
    batch, _ = build_synthetic_stage2_batch(
        batch_size=1, num_views=4, grid_h=8, grid_w=8, seq_len=16, vocab_size=1024, teacher_dim=64, seed=111
    )
    model = SpatialV2(
        frontend="arm_c_native",
        arm_c_trunk_mode="lora16",
        teacher_dim=64,
        use_geo_slots=True,
        vla_head_mode="none",
        gradient_checkpointing=False,
        tiny=True,
    ).eval()

    with torch.no_grad():
        model.frontend.fusion_gate.fill_(0.5)
        for sca in model.slot_cross_attns.values():
            sca.slot_gate.fill_(0.5)

    rgb_q_b = batch["rgb_qwen"].clone()
    rgb_d_b = batch["rgb_da3"].clone()
    rgb_q_b[:, 2:] = torch.randn_like(rgb_q_b[:, 2:]) * 5.0
    rgb_d_b[:, 2:] = torch.randn_like(rgb_d_b[:, 2:]) * 5.0

    # Exercise BOTH FK baseline AND camera height ScaleAnchor during streaming causality check!
    fk_a = torch.tensor([[0.0, 0.4, 0.9, 1.5]], dtype=torch.float32)
    fk_b = torch.tensor([[0.0, 0.4, 2.8, 5.0]], dtype=torch.float32)  # altered future FK baselines!
    ch_a = torch.tensor([[1.2, 1.2, 1.2, 1.2]], dtype=torch.float32)
    ch_b = torch.tensor([[1.2, 1.2, 2.5, 3.0]], dtype=torch.float32)  # altered future camera heights!

    with torch.no_grad():
        out_a = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            fk_baseline_m=fk_a,
            cam_height_m=ch_a,
            streaming_causal=True,
            return_logits=True,
        )
        out_b = model(
            rgb_qwen=rgb_q_b,
            rgb_da3=rgb_d_b,
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            fk_baseline_m=fk_b,
            cam_height_m=ch_b,
            streaming_causal=True,
            return_logits=True,
        )
    assert not isinstance(out_a, tuple) and not isinstance(out_b, tuple)
    assert out_a.geometry is not None and out_b.geometry is not None
    assert out_a.slots is not None and out_b.slots is not None
    assert out_a.logits is not None and out_b.logits is not None
    hm_wm = out_a.vis_fused.shape[2]
    assert float((out_a.geometry.z_final[:, :2] - out_b.geometry.z_final[:, :2]).abs().max().item()) <= 1e-5
    assert float((out_a.geometry.s_cam[:, :2] - out_b.geometry.s_cam[:, :2]).abs().max().item()) <= 1e-5
    assert float((out_a.geometry.s_anchor[:, :2] - out_b.geometry.s_anchor[:, :2]).abs().max().item()) <= 1e-5
    assert float((out_a.slots.slot_tokens_per_view[:, :2] - out_b.slots.slot_tokens_per_view[:, :2]).abs().max().item()) <= 1e-5
    assert float((out_a.logits[:, : 2 * hm_wm] - out_b.logits[:, : 2 * hm_wm]).abs().max().item()) <= 1e-5

    # Multi-chunk carried state: chunk0 -> chunk1 advances step_count AND chunk1 view 0 stays causal under future view 1 perturbation!
    with torch.no_grad():
        c0 = model(
            rgb_qwen=batch["rgb_qwen"][:, :2],
            rgb_da3=batch["rgb_da3"][:, :2],
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=torch.tensor([[0.0, 0.5]]),
            view_mask=torch.ones(1, 2, dtype=torch.bool),
            cam_height_m=torch.tensor([1.2]),
            streaming_causal=True,
            return_logits=False,
        )
        assert not isinstance(c0, tuple) and c0.next_state is not None
        assert c0.next_state.step_count == 2
        rgb_q_c1_b = batch["rgb_qwen"][:, 2:].clone()
        rgb_d_c1_b = batch["rgb_da3"][:, 2:].clone()
        rgb_q_c1_b[:, 1:] = torch.randn_like(rgb_q_c1_b[:, 1:]) * 5.0
        rgb_d_c1_b[:, 1:] = torch.randn_like(rgb_d_c1_b[:, 1:]) * 5.0
        c1_a = model(
            rgb_qwen=batch["rgb_qwen"][:, 2:],
            rgb_da3=batch["rgb_da3"][:, 2:],
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=torch.tensor([[1.0, 1.5]]),
            view_mask=torch.ones(1, 2, dtype=torch.bool),
            cam_height_m=torch.tensor([1.2]),
            prev_state=c0.next_state,
            streaming_causal=True,
            return_logits=True,
        )
        c1_b = model(
            rgb_qwen=rgb_q_c1_b,
            rgb_da3=rgb_d_c1_b,
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=torch.tensor([[1.0, 1.5]]),
            view_mask=torch.ones(1, 2, dtype=torch.bool),
            cam_height_m=torch.tensor([1.2]),
            prev_state=c0.next_state,
            streaming_causal=True,
            return_logits=True,
        )
        assert not isinstance(c1_a, tuple) and not isinstance(c1_b, tuple)
        assert c1_a.next_state is not None and c1_a.next_state.step_count == 4
        assert c1_a.slots is not None and c1_b.slots is not None
        assert c1_a.logits is not None and c1_b.logits is not None
        assert float((c1_a.slots.slot_tokens_per_view[:, :1] - c1_b.slots.slot_tokens_per_view[:, :1]).abs().max().item()) <= 1e-5
        assert float((c1_a.logits[:, :hm_wm] - c1_b.logits[:, :hm_wm]).abs().max().item()) <= 1e-5


def test_p1_2_p1_3_scale_anchor_masked_endpoints_and_unified_pose_frame() -> None:
    """P1.2/P1.3: Masked ScaleAnchor endpoints + smooth confidence + unified canonical pose/gravity/depth frame."""
    from spatial_v2.arm_c_loader import TinyArmCTrunk
    from spatial_v2.config import NativeDepthConfig
    from spatial_v2.native_depth import NativeMetricDepthHead, NativePoseScaleGravityHead

    torch.manual_seed(1234)
    trunk = TinyArmCTrunk(hidden_size=32, num_heads=4).eval()
    cfg = NativeDepthConfig(d_in=trunk.d_cat, d_hidden=32, use_scale_anchor=True)
    dhead = NativeMetricDepthHead(cfg).eval()
    phead = NativePoseScaleGravityHead(cfg).eval()

    rgb_a = torch.randn(1, 4, 3, 56, 56)
    rgb_b = rgb_a.clone()
    rgb_b[:, 2:] = torch.randn_like(rgb_b[:, 2:]) * 100.0 + 50.0
    vm = torch.tensor([[True, True, False, False]])

    with torch.no_grad():
        tout_a = trunk(rgb_a, view_mask=vm)
        tout_b = trunk(rgb_b, view_mask=vm)
        geo_a = phead(tout_a, dhead, view_mask=vm, streaming_causal=False)
        geo_b = phead(tout_b, dhead, view_mask=vm, streaming_causal=False)

    # P1.2: Padded trailing views [2, 3] cannot corrupt valid views [0, 1] scale anchor or depth!
    assert float((geo_a.s_cam - geo_b.s_cam).abs().max().item()) <= 1e-5
    assert float((geo_a.z_final[:, :2] - geo_b.z_final[:, :2]).abs().max().item()) <= 1e-5
    assert float((geo_a.pose_out.trans_canon[:, :2] - geo_b.pose_out.trans_canon[:, :2]).abs().max().item()) <= 1e-5

    # P1.2: Translated nonzero world origin + identity rotations + unequal prefix scales -> EXACT zero motion!
    from dataclasses import replace

    tout_stat = replace(
        tout_a,
        r_base=torch.eye(3).view(1, 1, 3, 3).expand(1, 4, 3, 3).clone(),
        t_base=torch.tensor([3.5, -2.2, 4.1]).view(1, 1, 3).expand(1, 4, 3).clone(),
        z_rel=torch.stack(
            [
                torch.full((1, 4, 4), 1.0),
                torch.full((1, 4, 4), 4.0),
                torch.full((1, 4, 4), 2.0),
                torch.full((1, 4, 4), 3.0),
            ],
            dim=1,
        ),
    )
    with torch.no_grad():
        geo_stat = phead(tout_stat, dhead, view_mask=vm, streaming_causal=True)
    assert float(geo_stat.pose_out.trans_canon[:, :2].abs().max().item()) <= 1e-5, (
        f"Stationary camera with translated world origin moved under unequal prefix scales: {geo_stat.pose_out.trans_canon[:, :2]}"
    )

    # P1.2: Non-unit focal_ratio (K_supplied) + non-unit s_anchor (fk_baseline_m + cam_height_m) ->
    # ALL published output identities hold simultaneously in BOTH batch and streaming modes!
    K_nonunit = torch.tensor([[[6.4, 0.0, 2.0], [0.0, 6.4, 2.0], [0.0, 0.0, 1.0]]]).expand(1, 4, 3, 3).clone()
    fk_nonunit = torch.tensor([2.5], dtype=torch.float32)
    ch_nonunit = torch.tensor([1.8], dtype=torch.float32)
    z_axis = torch.tensor([0.0, 0.0, 1.0], dtype=torch.float32).view(1, 1, 3, 1)
    with torch.no_grad():
        geo_id_b = phead(
            tout_a, dhead, K_supplied=K_nonunit, K_ref_hw=(4, 4),
            fk_baseline_m=fk_nonunit, cam_height_m=ch_nonunit, view_mask=vm, streaming_causal=False,
        )
        geo_id_s = phead(
            tout_a, dhead, K_supplied=K_nonunit, K_ref_hw=(4, 4),
            fk_baseline_m=torch.tensor([[0.0, 2.5, 2.5, 2.5]]), cam_height_m=ch_nonunit, view_mask=vm, streaming_causal=True,
        )
    for g_obj in (geo_id_b, geo_id_s):
        assert float((g_obj.focal_ratio[:, :2] - 1.0).abs().max().item()) > 0.05  # non-unit focal ratio!
        assert float((g_obj.s_anchor - 1.0).abs().max().item()) > 1e-3  # non-unit scale anchor!
        # Unified reported frame: rot == rot_canon, trans == trans_canon, rot @ [0,0,1] == gravity!
        assert torch.allclose(g_obj.pose_out.rot, g_obj.pose_out.rot_canon, atol=1e-6)
        assert torch.allclose(g_obj.pose_out.trans, g_obj.pose_out.trans_canon, atol=1e-6)
        grav_from_rot = (g_obj.pose_out.rot @ z_axis).squeeze(-1)
        assert float((grav_from_rot[:, :2] - g_obj.pose_out.gravity[:, :2]).abs().max().item()) <= 1e-5
        # Exact final log-depth decomposition including BOTH focal_ratio AND s_anchor!
        d_out = g_obj.depth_out
        lg_exp = d_out.log_gamma_scene[:, :2, None, None] if d_out.log_gamma_scene.ndim == 2 else d_out.log_gamma_scene[:, None, None, None]
        recon_log_z = d_out.d_shape[:, :2] + d_out.mu_view[:, :2, None, None] + lg_exp
        assert float((d_out.log_depth[:, :2] - recon_log_z).abs().max().item()) <= 1e-4
        sa_exp = g_obj.s_anchor[:, :2, None, None] if g_obj.s_anchor.ndim == 2 else g_obj.s_anchor[:, None, None, None]
        assert float((g_obj.z_final[:, :2] - g_obj.zK[:, :2] * sa_exp).abs().max().item()) <= 1e-4

    # P1.3: Zero predicted baseline + positive FK baseline -> exact identity s_anchor == 1.0!
    with torch.no_grad():
        s_zero_bl, unc_zero_bl = phead._anchor_from_observable_stats(
            raw_pred_baseline=torch.tensor([0.0]),
            has_two_valid=torch.tensor([True]),
            floor_support=torch.tensor([0.0]),
            pred_cam_height_raw=torch.tensor([1.0]),
            fk_b=torch.tensor([2.5]),
            ch_b=None,
        )
        assert abs(float(s_zero_bl.item()) - 1.0) < 1e-6
        assert abs(float(unc_zero_bl.item()) - 1.0) < 1e-6

        # P1.3: Height-only anchor tends smoothly to identity as floor_support -> 0!
        s_hi, _ = phead._anchor_from_observable_stats(
            raw_pred_baseline=torch.tensor([0.0]),
            has_two_valid=torch.tensor([False]),
            floor_support=torch.tensor([0.8]),
            pred_cam_height_raw=torch.tensor([0.5]),
            fk_b=None,
            ch_b=torch.tensor([2.0]),
        )
        s_lo, _ = phead._anchor_from_observable_stats(
            raw_pred_baseline=torch.tensor([0.0]),
            has_two_valid=torch.tensor([False]),
            floor_support=torch.tensor([1e-5]),
            pred_cam_height_raw=torch.tensor([0.5]),
            fk_b=None,
            ch_b=torch.tensor([2.0]),
        )
        assert abs(float(s_hi.item()) - 1.0) > 10.0 * abs(float(s_lo.item()) - 1.0)
        assert abs(float(s_lo.item()) - 1.0) < 1e-4

        # P1.3: Masked trailing views with huge FK baseline never corrupt valid-endpoint ScaleAnchor!
        geo_fk_a = phead(tout_a, dhead, fk_baseline_m=fk_nonunit, view_mask=vm, streaming_causal=False)
        geo_fk_b = phead(tout_b, dhead, fk_baseline_m=fk_nonunit, view_mask=vm, streaming_causal=False)
        assert float((geo_fk_a.s_anchor - geo_fk_b.s_anchor).abs().max().item()) <= 1e-5


def test_p1_4_gauge_twin_unified_crop_mirror_chiral_mask_and_flow_invalidation() -> None:
    """P1.4: Mirror masks chiral labels + sets vla_valid=False; reference_change invalidates wrapped 4D flow."""
    torch.manual_seed(140)
    batch, _ = build_synthetic_stage2_batch(
        batch_size=1, num_views=4, grid_h=8, grid_w=8, seq_len=16, vocab_size=1024, teacher_dim=64, include_vla=True, seed=140
    )
    sample = {k: v[0] for k, v in batch.items() if torch.is_tensor(v)}
    sample["has_lm_target"] = torch.tensor(True)
    sample["vla_valid"] = torch.tensor(True)

    # 1. Mirror masks chiral labels to -100, sets has_lm_target=False, vla_valid=False
    twin_m = apply_gauge_twin(sample, mode="mirror")
    assert bool((twin_m["labels"] == -100).all().item())
    assert bool(twin_m["has_lm_target"].item()) is False
    assert bool(twin_m["vla_valid"].item()) is False

    # 2. Reference change (roll by shift=2) invalidates flow_valid across wrapped horizons!
    sample["flow_valid"] = torch.ones_like(sample["flow_valid"], dtype=torch.bool)
    twin_r = apply_gauge_twin(sample, mode="reference_change", ref_shift=2)
    assert not bool(twin_r["flow_valid"].all().item()), "Wrapped 4D flow horizon was not invalidated!"

    # 3. Intrinsics unified crop: verify EXACT ray/pixel registration across RGB, depth, y_stat, delta_p, flow_valid!
    # Encode normalized x-coordinate ramp into rgb_qwen, rgb_da3, depth_gt, y_stat_gt, delta_p_gt, and flow_valid
    sample_reg = {k: v.clone() if torch.is_tensor(v) else v for k, v in sample.items()}
    n_v, h2, w2 = sample_reg["depth_gt"].shape  # 4, 8, 8 (hm=4, wm=4)
    hm, wm = h2 // 2, w2 // 2
    x_fine = (torch.arange(w2, dtype=torch.float32) + 0.5) / float(w2)
    x_qwen = (torch.arange(w2 * 16, dtype=torch.float32) + 0.5) / float(w2 * 16)
    x_da3 = (torch.arange(w2 * 14, dtype=torch.float32) + 0.5) / float(w2 * 14)
    sample_reg["rgb_qwen"] = x_qwen.view(1, 1, 1, -1).expand(n_v, 3, h2 * 16, w2 * 16).clone()
    sample_reg["rgb_da3"] = x_da3.view(1, 1, 1, -1).expand(n_v, 3, h2 * 14, w2 * 14).clone()
    sample_reg["depth_gt"] = (1.0 + x_fine).view(1, 1, -1).expand(n_v, h2, w2).clone()
    sample_reg["y_stat_gt"] = x_fine.view(1, 1, -1).expand(n_v, h2, w2).clone()
    sample_reg["delta_p_gt"] = x_fine.view(1, 1, -1, 1, 1).expand(n_v, h2, w2, 4, 3).clone()
    # Mark strictly left column (x < 0.25) False in flow_valid so unified crop [0.25..0.75] must drop it!
    sample_reg["flow_valid"] = (x_fine >= 0.25).view(1, 1, -1, 1).expand(n_v, h2, w2, 4).clone()

    twin_i = apply_gauge_twin(sample_reg, mode="intrinsics", crop_scale=0.50)  # exact 2/4 merged box -> [0.25, 0.75]
    # Check rgb_qwen, rgb_da3, depth_gt-1, y_stat_gt, and delta_p_gt ALL cover the exact same [0.25, 0.75] x-span!
    q_mean_x = float(twin_i["rgb_qwen"].mean().item())
    d_mean_x = float(twin_i["rgb_da3"].mean().item())
    z_mean_x = float((twin_i["depth_gt"] - 1.0).mean().item())
    y_mean_x = float(twin_i["y_stat_gt"].mean().item())
    dp_mean_x = float(twin_i["delta_p_gt"].mean().item())
    assert abs(q_mean_x - 0.5) < 1e-3 and abs(d_mean_x - 0.5) < 1e-3
    assert abs(q_mean_x - z_mean_x) < 1e-3 and abs(y_mean_x - z_mean_x) < 1e-5 and abs(dp_mean_x - z_mean_x) < 1e-5
    # Verify border x < 0.25 was cropped out of ALL tensors (including rgb, y_stat_gt, delta_p_gt, flow_valid!)
    assert float(twin_i["rgb_qwen"].min().item()) >= 0.25
    assert float(twin_i["rgb_da3"].min().item()) >= 0.25
    assert float(twin_i["y_stat_gt"].min().item()) >= 0.25
    assert float(twin_i["delta_p_gt"].min().item()) >= 0.25
    assert bool(twin_i["flow_valid"].all().item()) is True

    # 4. Stage2SpatialDataset(use_gauge_twins=True) actually invokes apply_gauge_twin in __getitem__!
    with tempfile.TemporaryDirectory() as tmpdir:
        tok = _build_offline_hf_tokenizer(Path(tmpdir) / "tok_gt")
        ds_twin = Stage2SpatialDataset(
            split="train",
            num_views=4,
            grid_h=8,
            grid_w=8,
            max_captures=1,
            e05_jsonl=None,
            tokenizer=tok,
            use_gauge_twins=True,
            gauge_twin_modes=("mirror",),
        )
        ds_orig = Stage2SpatialDataset(
            split="train",
            num_views=4,
            grid_h=8,
            grid_w=8,
            max_captures=1,
            e05_jsonl=None,
            tokenizer=tok,
            use_gauge_twins=False,
        )
        it_orig = ds_orig[0]
        it_twin = ds_twin[0]
        assert it_twin.get("gauge_twin_mode") == "mirror"
        assert torch.allclose(it_twin["rgb_qwen"], torch.flip(it_orig["rgb_qwen"], dims=[-1]))
        assert torch.allclose(it_twin["depth_gt"], torch.flip(it_orig["depth_gt"], dims=[-1]))


def test_p1_5_padded_view_mask_invariance_end_to_end() -> None:
    """P1.5: Garbage in padded views (view_mask=False) produces <= 1e-5 drift in valid outputs even with attention_mask=None."""
    torch.manual_seed(150)
    batch, _ = build_synthetic_stage2_batch(
        batch_size=1, num_views=4, grid_h=8, grid_w=8, seq_len=16, vocab_size=1024, teacher_dim=64, include_vla=True, seed=150
    )
    model = SpatialV2(
        frontend="arm_c_native",
        teacher_dim=64,
        use_geo_slots=True,
        vla_head_mode="qwen_oft",
        gradient_checkpointing=False,
        tiny=True,
    ).eval()
    with torch.no_grad():
        model.frontend.fusion_gate.fill_(0.5)
        for sca in model.slot_cross_attns.values():
            sca.slot_gate.fill_(0.5)

    vm = torch.tensor([[True, True, False, False]])
    rgb_q_b = batch["rgb_qwen"].clone()
    rgb_d_b = batch["rgb_da3"].clone()
    ts_b = batch["timestamps"].clone()
    rgb_q_b[:, 2:] = torch.randn_like(rgb_q_b[:, 2:]) * 20.0 - 10.0
    rgb_d_b[:, 2:] = torch.randn_like(rgb_d_b[:, 2:]) * 20.0 + 10.0
    ts_b[:, 2:] = 999.0

    with torch.no_grad():
        out_a = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=batch["input_ids"],
            attention_mask=None,  # Deliberately None to verify full_attention_mask still masks padded views!
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=vm,
            proprio=batch["proprio"],
            return_logits=True,
            return_action_distribution=True,
        )
        out_b = model(
            rgb_qwen=rgb_q_b,
            rgb_da3=rgb_d_b,
            input_ids=batch["input_ids"],
            attention_mask=None,
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=ts_b,
            view_mask=vm,
            proprio=batch["proprio"],
            return_logits=True,
            return_action_distribution=True,
        )
    assert not isinstance(out_a, tuple) and not isinstance(out_b, tuple)
    assert out_a.geometry is not None and out_b.geometry is not None
    assert out_a.slots is not None and out_b.slots is not None
    assert out_a.logits is not None and out_b.logits is not None
    assert out_a.action_distribution is not None and out_b.action_distribution is not None
    assert out_a.action_distribution.actions_mean is not None and out_b.action_distribution.actions_mean is not None

    l_vis = out_a.vis_fused.shape[1] * out_a.vis_fused.shape[2]
    assert float((out_a.geometry.z_final[:, :2] - out_b.geometry.z_final[:, :2]).abs().max().item()) <= 1e-5
    assert float((out_a.slots.slot_tokens - out_b.slots.slot_tokens).abs().max().item()) <= 1e-5
    assert float((out_a.vis_fused[:, :2] - out_b.vis_fused[:, :2]).abs().max().item()) <= 1e-5
    assert float((out_a.logits[:, l_vis:] - out_b.logits[:, l_vis:]).abs().max().item()) <= 1e-5
    assert float((out_a.action_distribution.actions_mean - out_b.action_distribution.actions_mean).abs().max().item()) <= 1e-5


def test_p1_6_forward_unified_rgb_space_stream_ids_and_K_rescaling() -> None:
    """P1.6: forward_unified normalizes rgb_space ('unit_01' == 'uint8_255'), wires view_ids, & rescales K."""
    torch.manual_seed(160)
    model = SpatialV2(frontend="arm_c_native", use_geo_slots=True, vla_head_mode="none", tiny=True).eval()
    rgb_01 = torch.rand(1, 2, 3, 112, 112)
    rgb_255 = rgb_01 * 255.0
    ids = torch.randint(4, 100, (1, 10))
    K_px = torch.tensor([[[80.0, 0.0, 56.0], [0.0, 80.0, 56.0], [0.0, 0.0, 1.0]]]).expand(1, 2, 3, 3)

    with torch.no_grad():
        out_01 = model.forward_unified(
            rgb=rgb_01,
            input_ids=ids,
            K=K_px,
            view_ids=torch.tensor([[0, 1]]),
            rgb_space="unit_01",
            return_logits=True,
            allow_full_prompt_slots=True,
        )
        out_255 = model.forward_unified(
            rgb=rgb_255,
            input_ids=ids,
            K=K_px,
            view_ids=torch.tensor([[0, 1]]),
            rgb_space="uint8_255",
            return_logits=True,
            allow_full_prompt_slots=True,
        )
    assert out_01.logits is not None and out_255.logits is not None
    assert out_01.geometry is not None and out_255.geometry is not None
    assert float((out_01.logits - out_255.logits).abs().max().item()) <= 1e-5
    assert float((out_01.geometry.z_final - out_255.geometry.z_final).abs().max().item()) <= 1e-5

    # P1.5: Raw-RGB parity of forward_unified(rgb_unit) DIRECTLY against the two-input training path forward(rgb_qwen, rgb_da3)!
    rgb_raw = torch.rand(1, 2, 3, 128, 128)  # grid_h=8, grid_w=8 -> Qwen 128x128, DA3 112x112
    q_mean = torch.tensor((0.5, 0.5, 0.5)).view(1, 1, 3, 1, 1)
    q_std = torch.tensor((0.5, 0.5, 0.5)).view(1, 1, 3, 1, 1)
    i_mean = torch.tensor((0.485, 0.456, 0.406)).view(1, 1, 3, 1, 1)
    i_std = torch.tensor((0.229, 0.224, 0.225)).view(1, 1, 3, 1, 1)
    rgb_q_train = (rgb_raw - q_mean) / q_std
    rgb_d_train = torch.nn.functional.interpolate(
        ((rgb_raw - i_mean) / i_std).reshape(2, 3, 128, 128),
        size=(112, 112),
        mode="bilinear",
        align_corners=False,
        antialias=True,
    ).reshape(1, 2, 3, 112, 112)
    with torch.no_grad():
        out_uni = model.forward_unified(
            rgb=rgb_raw,
            input_ids=ids,
            view_ids=torch.tensor([[0, 1]]),
            rgb_space="unit",
            return_logits=True,
            allow_full_prompt_slots=True,
        )
        out_two = model(
            rgb_qwen=rgb_q_train,
            rgb_da3=rgb_d_train,
            input_ids=ids,
            stream_ids=torch.tensor([[0, 1]]),
            return_logits=True,
            allow_full_prompt_slots=True,
        )
    assert not isinstance(out_two, tuple) and out_uni.logits is not None and out_two.logits is not None
    assert out_uni.geometry is not None and out_two.geometry is not None
    assert float((out_uni.logits - out_two.logits).abs().max().item()) <= 1e-5
    assert float((out_uni.geometry.z_final - out_two.geometry.z_final).abs().max().item()) <= 1e-5


def test_p1_7_vla_log_std_nll_vla_valid_mask_and_custom_dims() -> None:
    """P1.7: QwenOFT action_log_std_head gets non-zero NLL grad; vla_valid masks invalid rows; custom dims & BF16 FlowExpert."""
    torch.manual_seed(170)
    batch, _ = build_synthetic_stage2_batch(
        batch_size=2,
        num_views=2,
        grid_h=8,
        grid_w=8,
        seq_len=16,
        vocab_size=1024,
        teacher_dim=64,
        include_vla=True,
        vla_chunk_size=12,
        vla_action_dim=10,
        vla_proprio_dim=14,
        seed=170,
    )
    model = SpatialV2(
        frontend="arm_c_native",
        teacher_dim=64,
        use_geo_slots=True,
        vla_head_mode="qwen_oft",
        vla_chunk_size=12,
        vla_action_dim=10,
        vla_proprio_dim=14,
        lm_loss_weight=0.0,
        geo_loss_weight=0.0,
        sf2_loss_weight=0.0,
        vla_loss_weight=1.0,
        tiny=True,
        gradient_checkpointing=False,
    ).train()

    # 1. Verify vla_valid=[True, False] completely masks out row 1's actions_gt!
    act_a = batch["actions_gt"].clone()
    act_b = act_a.clone()
    act_b[1] = act_b[1] * -10.0 + 50.0
    vla_valid = torch.tensor([True, False], dtype=torch.bool)

    _, loss_a, m_a = model(
        rgb_qwen=batch["rgb_qwen"],
        rgb_da3=batch["rgb_da3"],
        input_ids=batch["input_ids"],
        attention_mask=batch["attention_mask"],
        prompt_attention_mask=batch["prompt_attention_mask"],
        timestamps=batch["timestamps"],
        view_mask=batch["view_mask"],
        batch={"proprio": batch["proprio"], "actions_gt": act_a, "vla_valid": vla_valid},
        return_logits=False,
    )
    loss_a.backward()
    # Non-zero finite gradient on action_log_std_head via heteroscedastic NLL!
    assert model.qwen_oft_head is not None
    assert _has_nonzero_finite_grad(model.qwen_oft_head.action_log_std_head)

    model.zero_grad(set_to_none=True)
    _, loss_b, m_b = model(
        rgb_qwen=batch["rgb_qwen"],
        rgb_da3=batch["rgb_da3"],
        input_ids=batch["input_ids"],
        attention_mask=batch["attention_mask"],
        prompt_attention_mask=batch["prompt_attention_mask"],
        timestamps=batch["timestamps"],
        view_mask=batch["view_mask"],
        batch={"proprio": batch["proprio"], "actions_gt": act_b, "vla_valid": vla_valid},
        return_logits=False,
    )
    assert abs(float(m_a["l_vla_aux"].item()) - float(m_b["l_vla_aux"].item())) <= 1e-6

    # 2. Verify FlowExpert with custom dims runs in BF16 without dtype mismatch!
    fe_model = SpatialV2(
        frontend="arm_c_native",
        teacher_dim=64,
        use_geo_slots=True,
        vla_head_mode="flow_expert",
        vla_chunk_size=12,
        vla_action_dim=10,
        vla_proprio_dim=14,
        tiny=True,
        gradient_checkpointing=False,
    ).bfloat16().eval()
    with torch.no_grad():
        fe_out = fe_model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            proprio=batch["proprio"],
            return_logits=False,
            return_action_distribution=True,
        )
    assert not isinstance(fe_out, tuple) and fe_out.action_distribution is not None
    assert fe_out.action_distribution.actions_mean is not None
    assert fe_out.action_distribution.actions_mean.shape == (2, 12, 10)

    # 3. P1.7: Verify FlowExpert inference receives BOTH geo_tokens AND t_goal (identical contract to training)!
    fe_fp32 = SpatialV2(
        frontend="arm_c_native",
        teacher_dim=64,
        use_geo_slots=True,
        vla_head_mode="flow_expert",
        vla_chunk_size=12,
        vla_action_dim=10,
        vla_proprio_dim=14,
        tiny=True,
        gradient_checkpointing=False,
    ).eval()
    captured_infer_kwargs = {}
    orig_sample = fe_fp32.flow_expert.sample_actions  # type: ignore[union-attr]

    def _spy_sample(*args, **kwargs):
        captured_infer_kwargs.update(kwargs)
        return orig_sample(*args, **kwargs)

    fe_fp32.flow_expert.sample_actions = _spy_sample  # type: ignore[union-attr]
    t_goal_custom = torch.eye(4).unsqueeze(0).repeat(2, 1, 1)
    t_goal_custom[:, :3, 3] = torch.tensor([[1.0, -0.5, 0.25], [-0.3, 0.8, 1.1]])
    with torch.no_grad():
        _ = fe_fp32(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            proprio=batch["proprio"],
            t_goal=t_goal_custom,
            return_logits=False,
            return_action_distribution=True,
        )
    assert captured_infer_kwargs.get("geo_tokens") is not None, "FlowExpert inference omitted geo_tokens!"
    assert captured_infer_kwargs.get("t_goal") is not None, "FlowExpert inference omitted t_goal!"
    assert torch.allclose(captured_infer_kwargs["t_goal"], t_goal_custom)

    # 4. P1.7: Fail closed when VLA head is active with vla_loss_weight > 0 on a batch lacking VLA targets or wrong shape!
    with pytest.raises(ValueError, match="actions_gt"):
        model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            batch={"depth_gt": batch["depth_gt"], "depth_valid": batch["depth_valid"], "rot_gt": batch["rot_gt"],
                   "trans_gt": batch["trans_gt"], "gravity_gt": batch["gravity_gt"], "log_fx_w_gt": batch["log_fx_w_gt"],
                   "log_fy_h_gt": batch["log_fy_h_gt"], "plucker_gt": batch["plucker_gt"], "pmap_gt": batch["pmap_gt"],
                   "metric_scale_locked": batch["metric_scale_locked"]},
            return_logits=False,
        )
    with pytest.raises(ValueError, match="actions_gt shape"):
        model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            batch={"proprio": batch["proprio"], "actions_gt": torch.zeros(2, 4, 3)},
            return_logits=False,
        )


def test_p1_8_rotated_robot_frame_covariance_and_overlap_guard() -> None:
    """P1.8: GeoControlSlots computes rotated robot-frame covariance R_wb Sigma R_wb^T (clip & causal) + overlap guard."""
    from spatial_v2.arm_c_loader import TinyArmCTrunk
    from spatial_v2.config import GeoControlSlotsConfig, NativeDepthConfig
    from spatial_v2.native_depth import NativeMetricDepthHead, NativePoseScaleGravityHead
    from spatial_v2.native_slots import GeoControlSlots

    torch.manual_seed(180)
    cfg = GeoControlSlotsConfig(num_slots=4, slot_dim=32, stem_dim=16, mask_size=8, num_heads=4, multiscale_grid_sizes=(2,))
    slots_mod = GeoControlSlots(cfg, d_patch_in=32, d_text_in=32).eval()

    # 1. Exact covariance rotation test: world spread along X (var=4.0), tiny along Y/Z (var=0.01)
    #    Rotate world->base by 90 deg around Z -> base Y variance MUST become ~4.0 and base X ~0.01!
    center_w = torch.tensor([[[1.0, 0.0, 0.5]]])  # [B=1, K=1, 3]
    extent_w = torch.tensor([[[2.0, 0.1, 0.1]]])
    cov_w = torch.zeros(1, 1, 3, 3)
    cov_w[0, 0, 0, 0] = 4.0
    cov_w[0, 0, 1, 1] = 0.01
    cov_w[0, 0, 2, 2] = 0.01
    disp_w = torch.zeros(1, 1, 4, 3)

    T_wb = torch.eye(4).unsqueeze(0)
    T_wb[0, :3, :3] = torch.tensor([[0.0, -1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, 1.0]])  # +90 deg Z
    c_b, e_b, cov_diag_b, _, valid_b = slots_mod._transform_to_robot_base(
        center_3d=center_w,
        extent_3d=extent_w,
        cov_3x3=cov_w,
        world_disp_4d=disp_w,
        world_to_base_T=T_wb,
        base_transform_valid=torch.tensor([True]),
    )
    assert bool(valid_b.all().item())
    assert abs(float(cov_diag_b[0, 0, 0].item()) - 0.01) < 1e-4
    assert abs(float(cov_diag_b[0, 0, 1].item()) - 4.0) < 1e-4
    assert float(e_b[0, 0, 1].item()) > 10.0 * float(e_b[0, 0, 0].item())

    # 2. End-to-end GeoControlSlots rotated base covariance (both clip & causal) + overlap timestamp guard!
    trunk = TinyArmCTrunk(hidden_size=32, num_heads=4).eval()
    nd_cfg = NativeDepthConfig(d_in=trunk.d_cat, d_hidden=32)
    dhead = NativeMetricDepthHead(nd_cfg).eval()
    phead = NativePoseScaleGravityHead(nd_cfg).eval()
    slots_full = GeoControlSlots(cfg, d_patch_in=trunk.d_cat, d_text_in=32).eval()

    rgb = torch.randn(1, 2, 3, 56, 56)
    with torch.no_grad():
        tout = trunk(rgb)
        geo = phead(tout, dhead, streaming_causal=True)
        # Override pmap_world with clean anisotropic X-spread cloud to verify full pipeline rotation!
        bsz, n_v, gh, gw, _ = geo.pmap_world.shape
        xs = torch.linspace(-2.0, 2.0, gw).view(1, 1, 1, gw).expand(bsz, n_v, gh, gw)
        ys = torch.linspace(-0.05, 0.05, gh).view(1, 1, gh, 1).expand(bsz, n_v, gh, gw)
        zs = torch.ones(bsz, n_v, gh, gw) * 1.5
        geo.pmap_world = torch.stack([xs, ys, zs], dim=-1)

        res0 = slots_full(
            rgb=rgb,
            patch_tokens=tout.patch_tokens,
            geo_out=geo,
            world_to_base_T=T_wb,
            base_transform_valid=torch.tensor([True]),
            timestamps=torch.tensor([[0.0, 1.0]]),
            streaming_causal=True,
        )
        # Under 90 deg rotation, base Y extent must exceed base X extent!
        assert float(res0.extent_3d[..., 1].mean().item()) > 2.0 * float(res0.extent_3d[..., 0].mean().item())

        # Overlap guard: passing state with last_timestamp=1.0 and chunk starting at 0.5 MUST raise ValueError!
        with pytest.raises(ValueError, match="(?i)overlap|timestamp"):
            slots_full(
                rgb=rgb,
                patch_tokens=tout.patch_tokens,
                geo_out=geo,
                world_to_base_T=T_wb,
                base_transform_valid=torch.tensor([True]),
                timestamps=torch.tensor([[0.5, 1.5]]),
                streaming_causal=True,
                prev_state=res0.next_state,
            )


def test_p1_9_no_dead_scale_donor_and_use_4d_flow_toggle() -> None:
    """P1.9: use_4d_flow=False cleanly disables 4D flow heads; no dead '* 0.0' scale_donor hack."""
    import inspect
    from spatial_v2.stage2_model import SpatialV2Stage2Model

    src = inspect.getsource(SpatialV2Stage2Model.forward)
    assert "log_gamma_donor * 0.0" not in src

    model_no_flow = SpatialV2(frontend="arm_c_native", use_4d_flow=False, vla_head_mode="none", tiny=True).eval()
    assert isinstance(model_no_flow.frontend, ArmCNativeFrontend)
    assert model_no_flow.frontend.depth_head.cfg.use_4d_flow is False
    batch, _ = build_synthetic_stage2_batch(
        batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=12, vocab_size=1024, teacher_dim=64, seed=190
    )
    with torch.no_grad():
        out = model_no_flow(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            return_logits=False,
        )
    assert not isinstance(out, tuple) and out.geometry is not None
    assert float(out.geometry.depth_out.delta_p_obj.abs().max().item()) == 0.0
    assert float((out.geometry.depth_out.rigidity_logits - 6.0).abs().max().item()) == 0.0

    # P1.9: CorrespStemFrontend refuses silent tiny fallback when tiny=False and da3_ckpt missing!
    from spatial_v2.config import EpiAdapterConfig
    from spatial_v2.stage2_model import CorrespStemFrontend

    with pytest.raises(FileNotFoundError, match="silent tiny fallback"):
        CorrespStemFrontend(
            epi_cfg=EpiAdapterConfig(),
            lm_hidden_size=128,
            da3_ckpt="/nonexistent/da3/model.safetensors",
            tiny=False,
            allow_compact_fallback=False,
        )

    # P1.9: train_stage2 DDP configures find_unused_parameters=True for conditional branches
    from spatial_v2 import train_stage2 as ts2

    ts2_src = inspect.getsource(ts2.main)
    assert "find_unused_parameters=True" in ts2_src


def test_p1_10_fast_eval_trained_bundle_vs_untrained_flag_and_separate_latency() -> None:
    """P1.10/P2: fast_eval distinguishes heads_trained=True (bundle) vs False (random init) + separate raw/fovfix latency."""
    import numpy as np
    from spatial_v2.fast_eval import eval_habitat_e0_fov

    with tempfile.TemporaryDirectory() as tmpdir:
        npz_path = Path(tmpdir) / "hab_synth.npz"
        np.savez(
            npz_path,
            rgb=np.random.randint(0, 255, size=(6, 64, 64, 3), dtype=np.uint8),
            gt_depth=np.full((6, 64, 64), 2.5, dtype=np.float32),
            episode_ids=np.array([0, 0, 0, 1, 1, 1], dtype=np.int64),
            hfov_deg=np.array(90.0, dtype=np.float32),
        )

        # 1. Without bundle_dir -> explicitly tagged heads_trained=False + separate raw/fovfix latencies
        res_untrained = eval_habitat_e0_fov(
            device=torch.device("cpu"),
            npz_path=npz_path,
            grid_size=4,
            max_episodes=2,
            tiny=True,
        )
        assert res_untrained["heads_trained"] is False
        assert res_untrained["da3_metric_exported"] is False
        assert "raw_latency_batch1_ms" in res_untrained and "fovfix_latency_batch1_ms" in res_untrained

        # 2. Freshly initialized exported bundle (optimizer_steps=0) MUST report heads_trained=False (P1.10)!
        model = SpatialV2(frontend="arm_c_native", use_geo_slots=False, vla_head_mode="none", tiny=True).eval()
        bundle_untrained = Path(tmpdir) / "bundle_untrained"
        tok = _build_offline_hf_tokenizer(Path(tmpdir) / "tok_eval")
        export_consolidated_bundle(bundle_dir=bundle_untrained, model=model, tokenizer=tok)

        res_bundle_untrained = eval_habitat_e0_fov(
            device=torch.device("cpu"),
            npz_path=npz_path,
            bundle_dir=bundle_untrained,
            grid_size=4,
            max_episodes=2,
            offline=True,
        )
        assert res_bundle_untrained["heads_trained"] is False
        assert res_bundle_untrained["optimizer_steps"] == 0

        # 3a. Exported bundle after LM-only optimizer step (geometry NOT trained) MUST report heads_trained=False!
        model.optimizer_steps = 1
        model.trained_subsystems = {"lm": True, "geometry": False, "slots": False, "vla": False}
        bundle_lm_only = Path(tmpdir) / "bundle_lm_only"
        export_consolidated_bundle(bundle_dir=bundle_lm_only, model=model, tokenizer=tok, optimizer_steps=1)
        res_lm_only = eval_habitat_e0_fov(
            device=torch.device("cpu"),
            npz_path=npz_path,
            bundle_dir=bundle_lm_only,
            grid_size=4,
            max_episodes=2,
            offline=True,
        )
        assert res_lm_only["heads_trained"] is False
        assert res_lm_only["optimizer_steps"] == 1
        assert res_lm_only["trained_subsystems"]["lm"] is True
        assert res_lm_only["trained_subsystems"]["geometry"] is False

        # 3b. Exported bundle after actual geometry update reports heads_trained=True!
        model.trained_subsystems["geometry"] = True
        bundle_trained = Path(tmpdir) / "bundle_trained"
        export_consolidated_bundle(bundle_dir=bundle_trained, model=model, tokenizer=tok, optimizer_steps=1)

        res_trained = eval_habitat_e0_fov(
            device=torch.device("cpu"),
            npz_path=npz_path,
            bundle_dir=bundle_trained,
            grid_size=4,
            max_episodes=2,
            offline=True,
        )
        assert res_trained["heads_trained"] is True
        assert res_trained["optimizer_steps"] == 1
        assert res_trained["trained_subsystems"]["geometry"] is True
        assert res_trained["da3_metric_exported"] is False
        assert str(bundle_trained) in str(res_trained["weights_source"])


# ---------------------------------------------------------------------------
# G0-v3 Remediation Tests (Closing ALL audit_g0_v2_astra.md Findings)
# ---------------------------------------------------------------------------


def _build_byte_level_hf_tokenizer(save_dir: Path) -> object:
    """Build a fast offline byte-level BPE HF tokenizer that encodes/decodes arbitrary ASCII losslessly."""
    from tokenizers import Tokenizer, decoders, pre_tokenizers
    from tokenizers.models import BPE
    from tokenizers.trainers import BpeTrainer
    from transformers import PreTrainedTokenizerFast

    tok = Tokenizer(BPE(unk_token="<unk>"))
    tok.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
    tok.decoder = decoders.ByteLevel()
    trainer = BpeTrainer(
        vocab_size=512,
        special_tokens=["<pad>", "<unk>", "<|im_start|>", "<|im_end|>", "<answer>", "</answer>"],
        initial_alphabet=pre_tokenizers.ByteLevel.alphabet(),
    )
    tok.train_from_iterator(
        [
            "In meters, compute the distance between the chair and table. 1.42 0.85 true false left right.",
            "How many objects are visible in this room? Estimate size and direction.",
        ],
        trainer=trainer,
    )
    hf_tok = PreTrainedTokenizerFast(
        tokenizer_object=tok,
        unk_token="<unk>",
        pad_token="<pad>",
        eos_token="<|im_end|>",
        chat_template=(
            "{% for m in messages %}<|im_start|>{{ m['role'] }}\n{{ m['content'] }}<|im_end|>\n{% endfor %}"
            "{% if add_generation_prompt %}<|im_start|>assistant\n{% endif %}"
        ),
    )
    save_dir.mkdir(parents=True, exist_ok=True)
    hf_tok.save_pretrained(str(save_dir))
    return load_checkpoint_tokenizer(save_dir)


def _fsdp2_two_rank_worker(rank: int, world_size: int, port: int, out_dir_str: str, result_path_str: str) -> None:
    """Real 2-rank gloo FSDP2 worker verifying collective-order safety, unsharded conv1d, FP32-master AdamW, & export."""
    import json
    import math
    import os
    import torch.distributed as dist
    from torch.distributed.checkpoint.state_dict import StateDictOptions, get_model_state_dict
    from torch.distributed.tensor import DTensor
    from spatial_v2.stage2_model import SpatialV2Stage2Model, apply_fsdp2_mixed_precision
    from spatial_v2.train_stage2 import export_consolidated_bundle, seed_everything

    os.environ["MASTER_ADDR"] = "127.0.0.1"
    os.environ["MASTER_PORT"] = str(port)
    dist.init_process_group(backend="gloo", rank=rank, world_size=world_size)
    try:
        # Identical single-seed init BEFORE model creation & sharding!
        seed_everything(20261128)
        model = SpatialV2Stage2Model(
            frontend="arm_c_native",
            teacher_dim=64,
            use_geo_slots=True,
            vla_head_mode="none",
            gradient_checkpointing=False,
            tiny=True,
            param_dtype=torch.float32,
        )
        # Attach a simulated fused causal_conv1d_fn on layer 0's linear_attn to prove conv1d.weight is NEVER a DTensor!
        lin0 = model.lm.model.language_model.layers[0].linear_attn
        conv_probe = {"called": False, "is_dtensor": None, "x_dtype": None, "w_dtype": None, "alog_dtype": None}

        def _sim_causal_conv1d_fn(x, weight, bias=None, activation="silu", seq_idx=None):
            conv_probe["called"] = True
            conv_probe["is_dtensor"] = isinstance(weight, DTensor)
            conv_probe["x_dtype"] = str(x.dtype)
            conv_probe["w_dtype"] = str(weight.dtype)
            conv_probe["alog_dtype"] = str(lin0.A_log.dtype)
            assert not isinstance(weight, DTensor), "causal_conv1d_fn received sharded DTensor weight!"
            assert x.dtype == weight.dtype, f"causal_conv1d_fn dtype mismatch: x={x.dtype}, w={weight.dtype}"
            w_3d = weight.unsqueeze(1)
            k = w_3d.shape[-1]
            y = torch.nn.functional.conv1d(x, w_3d, bias=bias, padding=k - 1, groups=w_3d.shape[0])[..., : x.shape[-1]]
            return torch.nn.functional.silu(y)

        lin0.causal_conv1d_fn = _sim_causal_conv1d_fn

        apply_fsdp2_mixed_precision(model)
        model.train()

        # Verify FP32 master weight storage BEFORE optimizer step
        sd_before = get_model_state_dict(model, options=StateDictOptions(full_state_dict=True, cpu_offload=True))
        w_mlp_before = sd_before["lm.model.language_model.layers.0.mlp.down_proj.weight"].clone() if rank == 0 else None
        w_conv_before = sd_before["lm.model.language_model.layers.0.linear_attn.conv1d.weight"].clone() if rank == 0 else None
        w_alog_before = sd_before["lm.model.language_model.layers.0.linear_attn.A_log"].clone() if rank == 0 else None

        # Rank 0 gets ALL-VALID batch (B=2); Rank 1 gets MIXED MASKED (1 partial + 1 ALL-INVALID) batch (B=2)!
        seed_everything(20261128 + rank)
        batch, teacher_feats = build_synthetic_stage2_batch(
            batch_size=2,
            num_views=2,
            grid_h=8,
            grid_w=8,
            seq_len=24,
            vocab_size=1024,
            teacher_dim=64,
            has_4d_teacher=False,
            seed=900 + rank,
            dtype=torch.bfloat16,
        )
        if rank == 1:
            batch["view_mask"] = torch.tensor([[True, False], [False, False]], dtype=torch.bool)
        else:
            batch["view_mask"] = torch.tensor([[True, True], [True, True]], dtype=torch.bool)

        param_groups = model.build_param_groups(lm_lr=1e-5, frontend_lr=1e-5, head_lr=1e-5, weight_decay=0.0)
        optimizer = torch.optim.AdamW(param_groups, betas=(0.9, 0.95), eps=1e-8)
        optimizer.zero_grad(set_to_none=True)

        _, loss, loss_dict = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            prompt_attention_mask=batch["prompt_attention_mask"],
            labels=batch["labels"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            batch=batch,
            teacher_feats=teacher_feats,
            return_logits=False,
        )
        assert torch.isfinite(loss), f"Rank {rank} non-finite loss: {loss}"
        loss.backward()
        grad_norm = float(torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0).item())
        assert math.isfinite(grad_norm) and grad_norm > 0.0, f"Rank {rank} invalid grad_norm={grad_norm}"
        optimizer.step()
        model.optimizer_steps = 1

        # All-rank consolidated export (must NOT hang!)
        export_info = export_consolidated_bundle(
            bundle_dir=Path(out_dir_str) / "fsdp2_bundle",
            model=model,
            is_dist=True,
            sharding="fsdp2",
            rank=rank,
            optimizer_steps=1,
        )

        sd_after = get_model_state_dict(model, options=StateDictOptions(full_state_dict=True, cpu_offload=True))
        if rank == 0:
            assert w_mlp_before is not None and w_conv_before is not None and w_alog_before is not None
            mlp_delta = float((sd_after["lm.model.language_model.layers.0.mlp.down_proj.weight"] - w_mlp_before).abs().max().item())
            conv_delta = float((sd_after["lm.model.language_model.layers.0.linear_attn.conv1d.weight"] - w_conv_before).abs().max().item())
            alog_delta = float((sd_after["lm.model.language_model.layers.0.linear_attn.A_log"] - w_alog_before).abs().max().item())
            payload = {
                "status": "PASS",
                "conv_probe": conv_probe,
                "w_mlp_storage_dtype": str(w_mlp_before.dtype),
                "mlp_delta_lr1e5": mlp_delta,
                "conv_delta_lr1e5": conv_delta,
                "alog_delta_lr1e5": alog_delta,
                "grad_norm": grad_norm,
                "loss": float(loss.item()),
                "export_info": export_info,
            }
            Path(result_path_str).write_text(json.dumps(payload, indent=2), encoding="utf-8")
        dist.barrier()
    finally:
        dist.destroy_process_group()


def test_g0_v3_two_rank_fsdp2_collective_order_conv1d_and_fp32_master_adamw() -> None:
    """G0-v3 P0: Real 2-rank gloo FSDP2 test — asymmetric view_mask collective safety, unsharded conv1d, FP32-master lr=1e-5 update & export."""
    import json
    import socket
    import torch.multiprocessing as mp

    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()

    with tempfile.TemporaryDirectory() as tmpdir:
        res_path = Path(tmpdir) / "fsdp2_2rank_result.json"
        mp.spawn(_fsdp2_two_rank_worker, args=(2, port, tmpdir, str(res_path)), nprocs=2, join=True)
        assert res_path.is_file()
        res = json.loads(res_path.read_text(encoding="utf-8"))
        assert res["status"] == "PASS"
        assert res["conv_probe"]["called"] is True
        assert res["conv_probe"]["is_dtensor"] is False
        assert res["conv_probe"]["alog_dtype"] == "torch.float32"
        assert res["w_mlp_storage_dtype"] == "torch.float32"
        # At lr=1e-5, BF16 storage (~3.9e-3 ULP near 0.5) would round updates to 0.0; FP32 master weights MUST move!
        assert res["mlp_delta_lr1e5"] > 1e-7, f"FP32 master LM weight failed to update at lr=1e-5: {res}"
        assert res["conv_delta_lr1e5"] > 1e-7, f"conv1d weight failed to update at lr=1e-5: {res}"
        assert res["alog_delta_lr1e5"] > 1e-7, f"A_log failed to update at lr=1e-5: {res}"

        # Cold-load the 2-rank FSDP2 exported bundle offline and verify optimizer_steps & 72 FP32 params!
        reloaded, meta = cold_load_consolidated_bundle(Path(tmpdir) / "fsdp2_bundle", device="cpu", offline=True)
        assert meta["verified_fp32_count"] == 72
        assert meta["model_config"]["optimizer_steps"] == 1
        assert reloaded.verify_fp32_deltanet(expected_count=72)[0] == 72


def test_g0_v3_real_e05_v2_exact_join_and_zero_tool_telemetry() -> None:
    """G0-v3 P0.6 & P0.7: Real E05 v2_s3_traces.jsonl produces 2,500 legal supervised QA rows with ZERO tool telemetry."""
    import json
    from spatial_v2.stage2_data import (
        assert_no_tool_telemetry,
        encode_e05_student_qa,
        verify_e05_v2_capture_join,
    )

    # 1. Fail-closed telemetry scanner rejects tool prose from real v2_s3 lines 1, 2, 22
    for bad_text in (
        "Target s104 has parallax 16.76 deg and reprojection error 0.013.",
        "Measured bearing 83.61 from s102 in <geo>call</geo>.",
        "<think>Check f12 obb_lwh</think><answer>1.2</answer>",
    ):
        with pytest.raises(ValueError, match="(?i)telemetry|privileged"):
            assert_no_tool_telemetry(bad_text)

    real_v2_s3 = Path("/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/v2_s3/v2_s3_traces.jsonl")
    if not real_v2_s3.is_file():
        pytest.skip("Real v2_s3_traces.jsonl not present on this host")

    with tempfile.TemporaryDirectory() as tmpdir:
        tok = _build_byte_level_hf_tokenizer(Path(tmpdir) / "bpe_tok")

        ds = Stage2SpatialDataset(
            split="train",
            num_views=8,
            grid_h=8,
            grid_w=8,
            max_seq_len=256,
            e05_jsonl=real_v2_s3,
            tokenizer=tok,
            allow_surrogate_tokenizer=False,
        )
        # Main-process deterministic join_stats populated at __init__ BEFORE DataLoader workers spawn!
        assert ds.join_stats["total_e05_rows"] == 2500
        assert ds.join_stats["matched"] == 2500, f"Expected all 2500 real v2_s3 rows to match cleanly, got {ds.join_stats}"
        assert ds.join_stats["rejected"] == 0
        assert ds.join_stats["matched_captures"] > 0

        # Verify ALL 2,500 matched rows encode cleanly with ZERO tool telemetry in wire_text, input_ids, & labels!
        checked_rows = 0
        for scene, row_pairs in ds.verified_e05_v2_by_scene.items():
            for row, _ in row_pairs:
                gt_solver = row["gt_solver"]
                assert isinstance(gt_solver, dict)
                enc = encode_e05_student_qa(
                    prompt=str(row["prompt"]),
                    canonical_answer=str(gt_solver["canonical_answer"]),
                    tokenizer=tok,
                    max_seq_len=256,
                    allow_surrogate_tokenizer=False,
                    reject_truncated_answer=True,
                )
                assert enc.assistant_token_count > 0
                assert "s104" not in enc.wire_text
                assert "parallax" not in enc.wire_text.lower()
                assert "reproj" not in enc.wire_text.lower()
                assert "<think>" not in enc.wire_text
                assert "<geo>" not in enc.wire_text
                checked_rows += 1
        assert checked_rows == 2500

        # Verify real dataset __getitem__ emits supervised QA batch with ALL contact_frames_1idx anchored!
        matched_scene_indices = [
            i for i, r in enumerate(ds.records) if r.canonical in ds.verified_e05_v2_by_scene
        ]
        assert len(matched_scene_indices) >= 3
        for rec_idx in matched_scene_indices[:3]:
            sample = ds[rec_idx]
            assert bool(sample["has_lm_target"].item()) is True
            assert int((sample["labels"] != -100).sum().item()) > 0
            assert len(sample["contact_frames_0idx"]) > 0
            assert set(sample["contact_frames_0idx"]).issubset(set(sample["frame_ids"].tolist()))
            assert len(str(sample["crop_k_hash"])) == 16
            assert bool(torch.isfinite(sample["timestamps"]).all().item())
            # Decode full input_ids and supervised labels -> ZERO tool telemetry!
            valid_ids = sample["input_ids"][sample["attention_mask"] == 1].tolist()
            sup_ids = sample["input_ids"][sample["labels"] != -100].tolist()
            assert_no_tool_telemetry(tok.decode(valid_ids, skip_special_tokens=False))
            assert_no_tool_telemetry(tok.decode(sup_ids, skip_special_tokens=False))

        # Fail-closed checks on bad E05 v2 rows: instance_id, out-of-bounds contact frame, malformed exclusion_sha256
        sample_rec = ds.records[matched_scene_indices[0]]
        good_row = dict(ds.verified_e05_v2_by_scene[sample_rec.canonical][0][0])
        with pytest.raises(ValueError, match="Instance-grounded"):
            verify_e05_v2_capture_join(dict(good_row, instance_id="chair_01"), sample_rec, ds.guard, num_views=8)
        with pytest.raises(ValueError, match="Out-of-bounds"):
            verify_e05_v2_capture_join(dict(good_row, contact_frames_1idx=[1, 99]), sample_rec, ds.guard, num_views=8)
        with pytest.raises(ValueError, match="exclusion_sha256"):
            verify_e05_v2_capture_join(dict(good_row, exclusion_sha256="bad_hash"), sample_rec, ds.guard, num_views=8)

        # Unjoinable E05 file produces matched == 0 so train_stage2 refuses silent geometry-only training!
        bad_jsonl = Path(tmpdir) / "unjoinable.jsonl"
        bad_jsonl.write_text(
            json.dumps(
                {
                    "canonical_scene": sample_rec.canonical,
                    "canonical_room": sample_rec.room,
                    "prompt": "Compute distance.",
                    "wire_xml": "<answer>1.0</answer>",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        ds_bad = Stage2SpatialDataset(
            split="train",
            num_views=8,
            grid_h=8,
            grid_w=8,
            max_captures=2,
            e05_jsonl=bad_jsonl,
            tokenizer=tok,
            allow_surrogate_tokenizer=False,
        )
        assert ds_bad.join_stats["matched"] == 0
        assert ds_bad.join_stats["rejected"] == 1


def test_g0_v3_remaining_p0_p1_edge_cases_and_isolated_reload() -> None:
    """G0-v3: Closes EVERY remaining PARTIAL item (P0.2, P0.4, P0.5, P0.8, P1.1, P1.2, P1.3, P1.4, P1.5, P1.7, P1.9, launcher)."""
    import json
    import math
    import os
    import subprocess
    import sys
    from dataclasses import replace
    from safetensors.torch import save_file
    from spatial_v2.arm_c_loader import TinyArmCTrunk
    from spatial_v2.config import GeoControlSlotsConfig, NativeDepthConfig
    from spatial_v2.native_depth import NativeMetricDepthHead, NativePoseScaleGravityHead
    from spatial_v2.native_slots import GeoControlSlots, GeoSlotStreamState

    torch.manual_seed(3030)

    # 1. P0.2: Single-file Qwen safetensors constructor works cleanly BEFORE self.frontend exists (no AttributeError!)
    ref_m = SpatialV2(frontend="arm_c_native", use_geo_slots=True, tiny=True).eval()
    sentinel = 1.0001
    with tempfile.TemporaryDirectory() as tmpdir:
        single_st = Path(tmpdir) / "qwen_single.safetensors"
        lm_sd = {k: v.detach().cpu().clone() for k, v in ref_m.lm.state_dict().items()}
        for k in list(lm_sd.keys()):
            if k.endswith(("linear_attn.A_log", "linear_attn.dt_bias", "linear_attn.norm.weight")):
                lm_sd[k] = torch.full_like(lm_sd[k], sentinel, dtype=torch.float32)
        save_file(lm_sd, str(single_st))

        m_single = SpatialV2(
            frontend="arm_c_native",
            init_ckpt=single_st,
            qwen_config=ref_m.lm.config,
            use_geo_slots=True,
            tiny=True,
            param_dtype=torch.bfloat16,
        )
        assert m_single.verify_fp32_deltanet(expected_count=72)[0] == 72
        for k, p in m_single.lm.named_parameters():
            if k.endswith(("linear_attn.A_log", "linear_attn.dt_bias", "linear_attn.norm.weight")):
                assert p.dtype == torch.float32
                assert abs(float(p.data.flatten()[0].item()) - sentinel) < 1e-6

        # 2. P0.4: original_inv_freq stays strict float32 across .bfloat16() and .to(dtype=torch.bfloat16)!
        rot = m_single.lm.model.language_model.rotary_emb
        assert hasattr(rot, "original_inv_freq")
        orig_ref = rot.original_inv_freq.detach().clone()
        m_single.bfloat16()
        assert rot.inv_freq.dtype == torch.float32
        assert rot.original_inv_freq.dtype == torch.float32
        assert torch.equal(rot.original_inv_freq, orig_ref)
        m_single.to(dtype=torch.bfloat16)
        assert rot.original_inv_freq.dtype == torch.float32

        # 3. P0.5: Explicit all-ones prompt_attention_mask CANNOT override labels; training with neither fails closed!
        batch, _ = build_synthetic_stage2_batch(
            batch_size=1, num_views=4, grid_h=8, grid_w=8, seq_len=24, vocab_size=1024, teacher_dim=64, seed=305
        )
        m_slots = SpatialV2(frontend="arm_c_native", use_geo_slots=True, tiny=True, gradient_checkpointing=False).train()
        with torch.no_grad():
            m_slots.frontend.fusion_gate.fill_(0.5)
            for sca in m_slots.slot_cross_attns.values():
                sca.slot_gate.fill_(0.5)

        ids_a = batch["input_ids"].clone()
        ids_b = ids_a.clone()
        ids_b[:, 12:] = (ids_a[:, 12:] + 137) % 1020 + 4
        lbl_a = ids_a.clone()
        lbl_a[:, :12] = -100
        lbl_b = ids_b.clone()
        lbl_b[:, :12] = -100
        all_ones_pmask = torch.ones_like(batch["attention_mask"])

        with torch.no_grad():
            out_a, _, _ = m_slots(
                rgb_qwen=batch["rgb_qwen"],
                rgb_da3=batch["rgb_da3"],
                input_ids=ids_a,
                attention_mask=batch["attention_mask"],
                prompt_attention_mask=all_ones_pmask,  # Contradictory all-ones mask!
                labels=lbl_a,
                timestamps=batch["timestamps"],
                view_mask=batch["view_mask"],
                return_logits=True,
            )
            out_b, _, _ = m_slots(
                rgb_qwen=batch["rgb_qwen"],
                rgb_da3=batch["rgb_da3"],
                input_ids=ids_b,
                attention_mask=batch["attention_mask"],
                prompt_attention_mask=all_ones_pmask,
                labels=lbl_b,
                timestamps=batch["timestamps"],
                view_mask=batch["view_mask"],
                return_logits=True,
            )
        assert out_a.slots is not None and out_b.slots is not None
        assert float((out_a.slots.slot_tokens - out_b.slots.slot_tokens).abs().max().item()) == 0.0

        # Training with BOTH labels=None and prompt_attention_mask=None MUST fail closed!
        with pytest.raises(ValueError, match="GeoControlSlots"):
            m_slots(
                rgb_qwen=batch["rgb_qwen"],
                rgb_da3=batch["rgb_da3"],
                input_ids=ids_a,
                attention_mask=batch["attention_mask"],
                prompt_attention_mask=None,
                labels=None,
                timestamps=batch["timestamps"],
                view_mask=batch["view_mask"],
                return_logits=False,
            )

        # 4. P0.8: Isolated fresh offline subprocess cold reload + da3_nested cold reload!
        tok = _build_offline_hf_tokenizer(Path(tmpdir) / "tok_iso")
        iso_bundle = Path(tmpdir) / "iso_bundle"
        ref_m.optimizer_steps = 2
        export_consolidated_bundle(bundle_dir=iso_bundle, model=ref_m, tokenizer=tok, optimizer_steps=2)
        env_iso = dict(os.environ)
        env_iso["HF_HUB_OFFLINE"] = "1"
        env_iso["TRANSFORMERS_OFFLINE"] = "1"
        env_iso["PYTHONPATH"] = "/scratch/jjyeung/orch_home_distill"
        proc = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import torch; from spatial_v2.train_stage2 import cold_load_consolidated_bundle; "
                    f"m, meta = cold_load_consolidated_bundle({str(iso_bundle)!r}, device='cpu', offline=True); "
                    "assert meta['verified_fp32_count'] == 72; "
                    "assert meta['model_config']['optimizer_steps'] == 2; "
                    "print('ISOLATED_COLD_RELOAD_OK')"
                ),
            ],
            env=env_iso,
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0 and "ISOLATED_COLD_RELOAD_OK" in proc.stdout, (
            f"Isolated subprocess reload failed: rc={proc.returncode}, out={proc.stdout}, err={proc.stderr}"
        )

        # da3_nested bundle cold reload works cleanly
        m_da3n = SpatialV2(frontend="da3_nested", teacher_dim=64, tiny=True, gradient_checkpointing=False).eval()
        m_da3n.optimizer_steps = 1
        da3n_bundle = Path(tmpdir) / "da3n_bundle"
        export_consolidated_bundle(bundle_dir=da3n_bundle, model=m_da3n, tokenizer=tok, optimizer_steps=1)
        m_da3n_rel, _ = cold_load_consolidated_bundle(da3n_bundle, device="cpu", offline=True)
        m_da3n_rel.eval()
        with torch.no_grad():
            o1 = m_da3n(
                batch["rgb_qwen"],
                batch["rgb_da3"],
                batch["input_ids"],
                prompt_attention_mask=batch["prompt_attention_mask"],
                return_logits=True,
            )
            o2 = m_da3n_rel(
                batch["rgb_qwen"],
                batch["rgb_da3"],
                batch["input_ids"],
                prompt_attention_mask=batch["prompt_attention_mask"],
                return_logits=True,
            )
        assert not isinstance(o1, tuple) and not isinstance(o2, tuple)
        assert o1.logits is not None and o2.logits is not None
        assert float((o1.logits - o2.logits).abs().max().item()) <= 1e-5

        # 5. P1.1: Tap-16/24 depth & pose strict prefix causality + overlap guard rejects None/NaN last_timestamp!
        m_slots.eval()
        rgb_q_fut = batch["rgb_qwen"].clone()
        rgb_d_fut = batch["rgb_da3"].clone()
        rgb_q_fut[:, 2:] = torch.randn_like(rgb_q_fut[:, 2:]) * 5.0
        rgb_d_fut[:, 2:] = torch.randn_like(rgb_d_fut[:, 2:]) * 5.0
        with torch.no_grad():
            tc_a = m_slots(
                rgb_qwen=batch["rgb_qwen"],
                rgb_da3=batch["rgb_da3"],
                input_ids=batch["input_ids"],
                attention_mask=batch["attention_mask"],
                prompt_attention_mask=batch["prompt_attention_mask"],
                timestamps=batch["timestamps"],
                view_mask=batch["view_mask"],
                streaming_causal=True,
                return_logits=False,
            )
            tc_b = m_slots(
                rgb_qwen=rgb_q_fut,
                rgb_da3=rgb_d_fut,
                input_ids=batch["input_ids"],
                attention_mask=batch["attention_mask"],
                prompt_attention_mask=batch["prompt_attention_mask"],
                timestamps=batch["timestamps"],
                view_mask=batch["view_mask"],
                streaming_causal=True,
                return_logits=False,
            )
        assert not isinstance(tc_a, tuple) and not isinstance(tc_b, tuple)
        for tap_k in ("16", "24"):
            d_diff = float((tc_a.tap_outputs[tap_k].depth_out.depth[:, :2] - tc_b.tap_outputs[tap_k].depth_out.depth[:, :2]).abs().max().item())
            p_diff = float((tc_a.tap_outputs[tap_k].pose_out.trans_canon[:, :2] - tc_b.tap_outputs[tap_k].pose_out.trans_canon[:, :2]).abs().max().item())
            assert d_diff <= 1e-5, f"Tap {tap_k} depth leaked future frames: diff={d_diff}"
            assert p_diff <= 1e-5, f"Tap {tap_k} pose leaked future frames: diff={p_diff}"

        # Overlap guard rejects None or NaN prev_state.last_timestamp and NaN valid current timestamp!
        s_cfg = GeoControlSlotsConfig(num_slots=4, slot_dim=32, stem_dim=16, mask_size=8, num_heads=4, multiscale_grid_sizes=(2,))
        trunk = TinyArmCTrunk(hidden_size=32, num_heads=4).eval()
        nd_cfg = NativeDepthConfig(d_in=trunk.d_cat, d_hidden=32, max_depth=100.0)
        dhead = NativeMetricDepthHead(nd_cfg).eval()
        phead = NativePoseScaleGravityHead(nd_cfg).eval()
        slots_mod = GeoControlSlots(s_cfg, d_patch_in=trunk.d_cat, d_text_in=32).eval()
        rgb2 = torch.randn(1, 2, 3, 56, 56)
        with torch.no_grad():
            t2 = trunk(rgb2)
            g2 = phead(t2, dhead, streaming_causal=True)
            base_state = GeoSlotStreamState(
                slot_tokens=torch.zeros(1, 4, 32),
                slot_conf=torch.ones(1, 4, 1),
                step_count=1,
                last_timestamp=None,
            )
            with pytest.raises(ValueError, match="last_timestamp"):
                slots_mod(rgb=rgb2, patch_tokens=t2.patch_tokens, geo_out=g2, timestamps=torch.tensor([[1.0, 2.0]]), prev_state=base_state, streaming_causal=True)
            nan_state = replace(base_state, last_timestamp=torch.tensor([float("nan")]))
            with pytest.raises(ValueError, match="Non-finite"):
                slots_mod(rgb=rgb2, patch_tokens=t2.patch_tokens, geo_out=g2, timestamps=torch.tensor([[1.0, 2.0]]), prev_state=nan_state, streaming_causal=True)
            ok_state = replace(base_state, last_timestamp=torch.tensor([0.5]))
            with pytest.raises(ValueError, match="Non-finite"):
                slots_mod(rgb=rgb2, patch_tokens=t2.patch_tokens, geo_out=g2, timestamps=torch.tensor([[float("nan"), 2.0]]), prev_state=ok_state, streaming_causal=True)

        # 6. P1.2: Saturated z_final == max_depth=100 still satisfies exact d_shape + mu_view + log_gamma_scene == log_depth!
        with torch.no_grad():
            # Force large z0 (~80m) and focal_ratio=2.0 -> zK=160 clamped to max_depth=100!
            orig_dhead_fwd = dhead.forward

            def _high_z0_fwd(*args, **kwargs):
                dout, fp = orig_dhead_fwd(*args, **kwargs)
                z80 = torch.full_like(dout.depth, 80.0)
                return replace(dout, depth=z80, log_depth=torch.log(z80), d_shape=torch.zeros_like(dout.d_shape), mu_view=torch.zeros_like(dout.mu_view), log_gamma_scene=torch.full_like(dout.log_gamma_scene, math.log(80.0))), fp

            dhead.forward = _high_z0_fwd  # type: ignore[method-assign]
            try:
                K_2x = torch.tensor([[[16.0, 0.0, 2.0], [0.0, 16.0, 2.0], [0.0, 0.0, 1.0]]]).expand(1, 2, 3, 3)
                g_sat = phead(t2, dhead, K_supplied=K_2x, K_ref_hw=(4, 4), streaming_causal=False)
            finally:
                dhead.forward = orig_dhead_fwd  # type: ignore[method-assign]
        assert float(g_sat.z_final.max().item()) == 100.0
        recon_sat = g_sat.depth_out.d_shape + g_sat.depth_out.mu_view[:, :, None, None] + g_sat.depth_out.log_gamma_scene[:, None, None, None]
        assert float((g_sat.depth_out.log_depth - recon_sat).abs().max().item()) <= 1e-5
        assert float(g_sat.depth_out.d_shape.mean(dim=(-2, -1)).abs().max().item()) <= 1e-5

        # 7. P1.3: Masked NaN camera height does NOT poison valid views!
        rgb4 = torch.randn(1, 4, 3, 56, 56)
        vm4 = torch.tensor([[True, True, False, False]])
        with torch.no_grad():
            t4 = trunk(rgb4, view_mask=vm4)
            g_ch_fin = phead(t4, dhead, cam_height_m=torch.tensor([[1.6, 1.6, 9.9, 9.9]]), view_mask=vm4, streaming_causal=False)
            g_ch_nan = phead(t4, dhead, cam_height_m=torch.tensor([[1.6, 1.6, float("nan"), float("nan")]]), view_mask=vm4, streaming_causal=False)
        assert bool(torch.isfinite(g_ch_nan.s_anchor).all().item())
        assert float((g_ch_fin.s_anchor - g_ch_nan.s_anchor).abs().max().item()) <= 1e-6

        # 8. P1.4: Reversal & reference_change mask labels & VLA targets + exact interior-seam flow_valid check!
        b_gt, _ = build_synthetic_stage2_batch(
            batch_size=1, num_views=4, grid_h=8, grid_w=8, seq_len=16, vocab_size=1024, teacher_dim=64, include_vla=True, seed=141
        )
        s_gt = {k: v[0] for k, v in b_gt.items() if torch.is_tensor(v)}
        s_gt["has_lm_target"] = torch.tensor(True)
        s_gt["vla_valid"] = torch.tensor(True)
        s_gt["flow_valid"] = torch.ones_like(s_gt["flow_valid"], dtype=torch.bool)

        tw_rev = apply_gauge_twin(s_gt, mode="reversal")
        assert bool((tw_rev["labels"] == -100).all().item())
        assert bool(tw_rev["has_lm_target"].item()) is False
        assert bool(tw_rev["vla_valid"].item()) is False

        tw_ref = apply_gauge_twin(s_gt, mode="reference_change", ref_shift=2, flow_horizons=(-1, 1, 4, 16))
        assert bool((tw_ref["labels"] == -100).all().item())
        assert bool(tw_ref["has_lm_target"].item()) is False
        assert bool(tw_ref["vla_valid"].item()) is False
        # Exact interior-seam check: order = [2, 3, 0, 1] -> seam sits between i=1 (orig 3) and i=2 (orig 0)!
        assert not bool(tw_ref["flow_valid"][1, :, :, 1].any().item()), "Interior seam i=1, h=+1 (3->0) must be False!"
        assert bool(tw_ref["flow_valid"][0, :, :, 1].all().item()), "Non-seam interior i=0, h=+1 (2->3) must be True!"
        assert not bool(tw_ref["flow_valid"][2, :, :, 0].any().item()), "Interior seam i=2, h=-1 (0->3) must be False!"
        assert bool(tw_ref["flow_valid"][3, :, :, 0].all().item()), "Non-seam interior i=3, h=-1 (1->0) must be True!"

        # 9. P1.5: forward_unified(rgb_space='auto') ignores invalid pixel=200.0 on valid [0,1] frames!
        rgb_u_a = torch.rand(1, 2, 3, 128, 128)
        rgb_u_b = rgb_u_a.clone()
        rgb_u_a[:, 1] = 0.0
        rgb_u_b[:, 1] = 200.0  # Invalid frame has >1.5 value; MUST NOT trigger /255 on valid frame 0!
        vm_u = torch.tensor([[True, False]])
        ids_u = torch.randint(4, 100, (1, 10))
        with torch.no_grad():
            ou_a = ref_m.forward_unified(
                rgb=rgb_u_a, input_ids=ids_u, valid=vm_u, rgb_space="auto", return_logits=True, allow_full_prompt_slots=True
            )
            ou_b = ref_m.forward_unified(
                rgb=rgb_u_b, input_ids=ids_u, valid=vm_u, rgb_space="auto", return_logits=True, allow_full_prompt_slots=True
            )
        assert ou_a.geometry is not None and ou_b.geometry is not None
        assert ou_a.logits is not None and ou_b.logits is not None
        assert float((ou_a.geometry.z_final[:, :1] - ou_b.geometry.z_final[:, :1]).abs().max().item()) == 0.0
        assert float((ou_a.logits - ou_b.logits).abs().max().item()) <= 1e-5

        # 10. P1.7: Explicit t_goal kwarg reaches FlowExpert.compute_loss during training (not overwritten by batch.get)!
        fe_m = SpatialV2(
            frontend="arm_c_native",
            teacher_dim=64,
            use_geo_slots=True,
            vla_head_mode="flow_expert",
            vla_chunk_size=8,
            vla_action_dim=7,
            vla_proprio_dim=8,
            tiny=True,
            gradient_checkpointing=False,
        ).train()
        seen_train_t_goal = {}
        orig_cl = fe_m.flow_expert.compute_loss  # type: ignore[union-attr]

        def _spy_cl(*args, **kwargs):
            seen_train_t_goal["t_goal"] = kwargs.get("t_goal")
            return orig_cl(*args, **kwargs)

        fe_m.flow_expert.compute_loss = _spy_cl  # type: ignore[union-attr]
        t_goal_kw = torch.eye(4).unsqueeze(0)
        t_goal_kw[0, :3, 3] = torch.tensor([2.25, -1.5, 0.75])
        b_fe, _ = build_synthetic_stage2_batch(
            batch_size=1, num_views=2, grid_h=8, grid_w=8, seq_len=16, vocab_size=1024, teacher_dim=64, include_vla=True, seed=171
        )
        # Deliberately omit t_goal from batch dict; pass ONLY via forward(..., t_goal=t_goal_kw)!
        _, _, _ = fe_m(
            rgb_qwen=b_fe["rgb_qwen"],
            rgb_da3=b_fe["rgb_da3"],
            input_ids=b_fe["input_ids"],
            attention_mask=b_fe["attention_mask"],
            prompt_attention_mask=b_fe["prompt_attention_mask"],
            labels=b_fe["labels"],
            timestamps=b_fe["timestamps"],
            view_mask=b_fe["view_mask"],
            batch={"proprio": b_fe["proprio"], "actions_gt": b_fe["actions_gt"]},
            t_goal=t_goal_kw,
            return_logits=False,
        )
        assert "t_goal" in seen_train_t_goal and seen_train_t_goal["t_goal"] is not None
        assert torch.allclose(seen_train_t_goal["t_goal"], t_goal_kw)

        # 11. P1.9: No dead zero-init scale_donor stub; explicit scale_donor_ckpt fails closed or loads real shift!
        assert ref_m.scale_donor.loaded is False
        assert sum(p.numel() for p in ref_m.scale_donor.parameters()) == 0
        with pytest.raises(FileNotFoundError, match="scale_donor_ckpt"):
            SpatialV2(frontend="arm_c_native", scale_donor_ckpt="/nonexistent/donor.pt", tiny=True)
        donor_p = Path(tmpdir) / "real_donor.pt"
        torch.save({"log_gamma_donor": torch.tensor([0.35], dtype=torch.float32)}, donor_p)
        m_donor = SpatialV2(frontend="arm_c_native", scale_donor_ckpt=donor_p, tiny=True)
        assert m_donor.scale_donor.loaded is True
        assert abs(float(m_donor.scale_donor.log_gamma_donor.item()) - 0.35) < 1e-6  # type: ignore[union-attr]

        # 12. Orchard launcher syntax & fail-closed checks
        launcher = Path("/scratch/jjyeung/orch_home_distill/spatial_v2/orchard_stage2_launch.sh")
        txt = launcher.read_text(encoding="utf-8")
        assert 'FRONTEND="${POS_FRONTEND:-${FRONTEND:-arm_c_native}}"' in txt
        assert "--arm-c-ckpt" in txt
        assert "--gt-root" in txt
        assert "--manifest" in txt and "--e05-jsonl" in txt and "--export-bundle-dir" in txt
        assert "-m torch.distributed.run" in txt
        assert "STEP544_TAR" not in txt
        assert not any("gcloud" in ln and "|| true" in ln for ln in txt.splitlines())
        assert "HF_HUB_OFFLINE=1" in txt and "EXPECTED_V5_SHA256" in txt and "EXPECTED_QMG_SHA256" in txt
        chk = subprocess.run(["bash", "-n", str(launcher)], capture_output=True, text=True, check=False)
        assert chk.returncode == 0, f"orchard_stage2_launch.sh syntax error: {chk.stderr}"


def test_g0_v4_codex_7_residual_items_closure() -> None:
    """Closes ALL 7 residual items from audit_g0_v3_codex.md with Codex's exact adversarial repros."""
    import json
    import shutil
    import numpy as np
    from PIL import Image
    from spatial_v2.data_k1_local import DEFAULT_EXCL_DIR, build_clean_k1_splits, _load_rgb_tensor
    from spatial_v2.fast_eval import _compare_to_reference
    from spatial_v2.stage2_data import (
        Stage2SpatialDataset,
        collate_stage2_batch,
        verify_e05_v2_capture_join,
    )
    from spatial_v2.train_stage2 import cold_load_consolidated_bundle, export_consolidated_bundle

    # --- Item 1: Fail-closed E05 v2 join (Codex's exact 4 adversarial repros!) ---
    real_v2_s3 = Path("/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/v2_s3/v2_s3_traces.jsonl")
    if real_v2_s3.is_file():
        with tempfile.TemporaryDirectory() as tmpdir:
            tok = _build_byte_level_hf_tokenizer(Path(tmpdir) / "bpe_tok_v4")
            ds = Stage2SpatialDataset(
                split="train",
                num_views=8,
                grid_h=8,
                grid_w=8,
                max_seq_len=256,
                e05_jsonl=real_v2_s3,
                tokenizer=tok,
                allow_surrogate_tokenizer=False,
            )
            matched_idx = next(i for i, r in enumerate(ds.records) if r.canonical in ds.verified_e05_v2_by_scene)
            sample_rec = ds.records[matched_idx]
            good_row = dict(ds.verified_e05_v2_by_scene[sample_rec.canonical][0][0])

            # Repro 1a: crop_k_hash="WRONG" & timestamps=[NaN] MUST fail closed!
            with pytest.raises(ValueError, match="crop_k_hash"):
                verify_e05_v2_capture_join(
                    dict(good_row, crop_k_hash="WRONG"), sample_rec, ds.guard, num_views=8
                )
            with pytest.raises(ValueError, match="crop_k_hash"):
                verify_e05_v2_capture_join(
                    dict(good_row, crop_k_hash="0123456789abcdef"), sample_rec, ds.guard, num_views=8
                )
            with pytest.raises(ValueError, match="(?i)Non-finite|timestamps"):
                verify_e05_v2_capture_join(
                    dict(good_row, timestamps=[float("nan")]), sample_rec, ds.guard, num_views=8
                )

            # Repro 1b: canonical_room="scannet/scene9999" MUST fail closed!
            with pytest.raises(ValueError, match="canonical_room"):
                verify_e05_v2_capture_join(
                    dict(good_row, canonical_room="scannet/scene9999"), sample_rec, ds.guard, num_views=8
                )

            # Repro 1c: exclusion_sha256="0"*64 MUST fail closed!
            with pytest.raises(ValueError, match="exclusion_sha256"):
                verify_e05_v2_capture_join(
                    dict(good_row, exclusion_sha256="0" * 64), sample_rec, ds.guard, num_views=8
                )

            # Repro 1d: frame_ids=[0] + contact_frames_1idx=[99] MUST fail closed!
            with pytest.raises(ValueError, match="(?i)Out-of-bounds|Contradictory"):
                verify_e05_v2_capture_join(
                    dict(good_row, frame_ids=[0], contact_frames_1idx=[99]), sample_rec, ds.guard, num_views=8
                )

            # --- Item 2: Original frame numbers reach prompt text AND model forward (mutating frame_ids changes logits!) ---
            sample_item = ds[matched_idx]
            valid_ids = sample_item["input_ids"][sample_item["attention_mask"] == 1].tolist()
            decoded_prompt = tok.decode(valid_ids, skip_special_tokens=False)
            assert "Frame indices (1-indexed):" in decoded_prompt
            for f0 in sample_item["frame_ids"].tolist():
                assert str(int(f0) + 1) in decoded_prompt

    # Model-level Item 2 check: mutating ONLY batch["frame_ids"] changes model computation!
    torch.manual_seed(401)
    m_fids = SpatialV2(frontend="arm_c_native", use_geo_slots=True, vla_head_mode="none", tiny=True).eval()
    b_f, _ = build_synthetic_stage2_batch(
        batch_size=1, num_views=4, grid_h=8, grid_w=8, seq_len=16, vocab_size=1024, teacher_dim=64, seed=401
    )
    with torch.no_grad():
        out_f1 = m_fids(
            rgb_qwen=b_f["rgb_qwen"],
            rgb_da3=b_f["rgb_da3"],
            input_ids=b_f["input_ids"],
            attention_mask=b_f["attention_mask"],
            prompt_attention_mask=b_f["prompt_attention_mask"],
            timestamps=b_f["timestamps"],
            view_mask=b_f["view_mask"],
            frame_ids=torch.tensor([[0, 1, 2, 3]], dtype=torch.long),
            return_logits=True,
        )
        out_f2 = m_fids(
            rgb_qwen=b_f["rgb_qwen"],
            rgb_da3=b_f["rgb_da3"],
            input_ids=b_f["input_ids"],
            attention_mask=b_f["attention_mask"],
            prompt_attention_mask=b_f["prompt_attention_mask"],
            timestamps=b_f["timestamps"],
            view_mask=b_f["view_mask"],
            frame_ids=torch.tensor([[0, 5, 16, 31]], dtype=torch.long),
            return_logits=True,
        )
    assert out_f1.logits is not None and out_f2.logits is not None
    assert float((out_f1.logits - out_f2.logits).abs().max().item()) > 1e-4

    # --- Item 3: Relocated Orchard manifest GT path rebasing (--gt-root & auto-rebase) ---
    with tempfile.TemporaryDirectory() as tmpdir:
        root = Path(tmpdir)
        frames_dir = root / "frames"
        gt_dir = root / "gt" / "arkit_gt" / "gt"
        gt_dir.mkdir(parents=True, exist_ok=True)
        sha = "ab" + "cd" * 31
        (frames_dir / sha[:2]).mkdir(parents=True, exist_ok=True)
        Image.fromarray(np.full((32, 32, 3), 128, dtype=np.uint8)).save(frames_dir / sha[:2] / f"{sha}.png")
        relocated_npz = gt_dir / "99990001.npz"
        np.savez(
            relocated_npz,
            depth=np.ones((32, 16, 16), dtype=np.float32),
            K=np.eye(3, dtype=np.float32),
            c2w=np.broadcast_to(np.eye(4, dtype=np.float32), (32, 4, 4)).copy(),
            valid=np.ones((32,), dtype=bool),
        )
        manifest_p = root / "manifest.json"
        manifest_p.write_text(
            json.dumps(
                {
                    "captures": [
                        {
                            "canonical": "arkitscenes/99990001",
                            "room": "arkitscenes/99990001",
                            "k1_split": "train",
                            "gt": {"path": "/nonexistent_trinity/orch_cd/dose_pool/out/arkit_gt/gt/99990001.npz"},
                            "dense_frames": [{"sha256": sha} for _ in range(32)],
                            "anchor_slots": list(range(32)),
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        tr_rel, _, _, _ = build_clean_k1_splits(
            manifest_path=manifest_p,
            frames_root=frames_dir,
            excl_dir=DEFAULT_EXCL_DIR,
            da3_pred_root=None,
            gt_root=root / "gt",
        )
        assert len(tr_rel) == 1
        assert Path(tr_rel[0].gt_path) == relocated_npz
        # Auto-rebase without explicit gt_root (using frames_root.parent / gt) also succeeds!
        tr_auto, _, _, _ = build_clean_k1_splits(
            manifest_path=manifest_p,
            frames_root=frames_dir,
            excl_dir=DEFAULT_EXCL_DIR,
            da3_pred_root=None,
        )
        assert len(tr_auto) == 1 and Path(tr_auto[0].gt_path) == relocated_npz

    # --- Item 4: Donor-enabled bundle export/cold-reload roundtrip with donor=0.35 ---
    with tempfile.TemporaryDirectory() as tmpdir:
        donor_p = Path(tmpdir) / "donor_035.pt"
        torch.save({"log_gamma_donor": torch.tensor([0.35], dtype=torch.float32)}, donor_p)
        m_d = SpatialV2(frontend="arm_c_native", scale_donor_ckpt=donor_p, use_geo_slots=False, tiny=True).eval()
        assert m_d.scale_donor.loaded is True
        tok = _build_offline_hf_tokenizer(Path(tmpdir) / "tok_donor")

        # Consolidated bundle roundtrip
        bdir = Path(tmpdir) / "donor_bundle"
        export_consolidated_bundle(bundle_dir=bdir, model=m_d, tokenizer=tok)
        m_d_rel, _ = cold_load_consolidated_bundle(bdir, device="cpu", offline=True)
        assert m_d_rel.scale_donor.loaded is True
        assert m_d_rel.scale_donor.log_gamma_donor is not None
        assert abs(float(m_d_rel.scale_donor.log_gamma_donor.item()) - 0.35) < 1e-6

        # Unified bundle roundtrip
        udir = Path(tmpdir) / "donor_unified"
        m_d.save_unified_bundle(udir, tokenizer=tok)
        m_u_rel = SpatialV2.load_unified_bundle(udir, device="cpu", strict=True)
        assert m_u_rel.scale_donor.loaded is True
        assert m_u_rel.scale_donor.log_gamma_donor is not None
        assert abs(float(m_u_rel.scale_donor.log_gamma_donor.item()) - 0.35) < 1e-6

    # --- Item 5: P0.5 boundary-free eval() guard fails closed unless allow_full_prompt_slots=True ---
    ids_packed = torch.randint(4, 100, (1, 16))
    with pytest.raises(ValueError, match="P0.5"):
        SpatialV2._resolve_prompt_only_mask(
            ids_packed, attention_mask=None, labels=None, prompt_attention_mask=None, is_training=False
        )
    with pytest.raises(ValueError, match="P0.5"):
        m_fids(
            rgb_qwen=b_f["rgb_qwen"],
            rgb_da3=b_f["rgb_da3"],
            input_ids=ids_packed,
            return_logits=True,
        )
    # Explicit allow_full_prompt_slots=True succeeds cleanly for prompt-only inference
    mask_ok = SpatialV2._resolve_prompt_only_mask(
        ids_packed,
        attention_mask=None,
        labels=None,
        prompt_attention_mask=None,
        is_training=False,
        allow_full_prompt_slots=True,
    )
    assert bool(mask_ok.all().item()) is True

    # --- Item 6: Train (PIL bilinear) vs deploy (antialias=True bilinear) checkerboard resize parity < 0.01 ---
    yy, xx = np.meshgrid(np.arange(128), np.arange(128), indexing="ij")
    checker_u8 = (((yy + xx) % 2) * 255).astype(np.uint8)
    checker_rgb = np.stack([checker_u8, checker_u8, checker_u8], axis=-1)
    with tempfile.TemporaryDirectory() as tmpdir:
        img_p = Path(tmpdir) / "checker.png"
        Image.fromarray(checker_rgb).save(img_p)
        pil_t = _load_rgb_tensor([str(img_p)], 112, 112, (0.0, 0.0, 0.0), (1.0, 1.0, 1.0))  # [1, 3, 112, 112]
    dep_in = torch.from_numpy(checker_rgb).permute(2, 0, 1).unsqueeze(0).float() / 255.0
    dep_t = torch.nn.functional.interpolate(dep_in, size=(112, 112), mode="bilinear", align_corners=False, antialias=True)
    max_diff = float((pil_t - dep_t).abs().max().item())
    assert max_diff < 0.01, f"Expected PIL vs antialias=True bilinear checkerboard max diff < 0.01, got {max_diff:.6f}"

    # --- Item 7: Per-subsystem trained provenance + per-capture parity assertions + paired GaugeTwin ---
    with tempfile.TemporaryDirectory() as tmpdir:
        ref_p = Path(tmpdir) / "ref_parity.json"
        ref_p.write_text(
            json.dumps(
                {
                    "overall": {"rot_med_deg": 5.0, "delta1": 0.85},
                    "per_clip": [
                        {"capture_id": "cap_a", "rot_med_deg": 4.0, "delta1": 0.90},
                        {"capture_id": "cap_b", "rot_med_deg": 6.0, "delta1": 0.80},
                    ],
                }
            ),
            encoding="utf-8",
        )
        # Aggregate cancels (+2 deg on cap_a, -2 deg on cap_b -> overall 5.0 == 5.0), but per-capture catches it!
        cmp_fail = _compare_to_reference(
            overall={"rot_med_deg": 5.0, "delta1": 0.85},
            ref_json_path=ref_p,
            per_clip=[
                {"capture_id": "cap_a", "rot_med_deg": 6.0, "delta1": 0.90},
                {"capture_id": "cap_b", "rot_med_deg": 4.0, "delta1": 0.80},
            ],
        )
        assert cmp_fail is not None
        assert cmp_fail["aggregate_passed"] is True
        assert cmp_fail["per_clip_check"]["per_clip_passed"] is False
        assert cmp_fail["parity_passed"] is False

        cmp_ok = _compare_to_reference(
            overall={"rot_med_deg": 5.0, "delta1": 0.85},
            ref_json_path=ref_p,
            per_clip=[
                {"capture_id": "cap_a", "rot_med_deg": 4.05, "delta1": 0.901},
                {"capture_id": "cap_b", "rot_med_deg": 6.05, "delta1": 0.799},
            ],
        )
        assert cmp_ok is not None and cmp_ok["parity_passed"] is True

        # GaugeTwin paired return emits BOTH original and twin in collated batch (2x batch)!
        tok_p = _build_offline_hf_tokenizer(Path(tmpdir) / "tok_pair")
        ds_pair = Stage2SpatialDataset(
            split="train",
            num_views=4,
            grid_h=8,
            grid_w=8,
            max_captures=1,
            e05_jsonl=None,
            tokenizer=tok_p,
            use_gauge_twins=True,
            gauge_twin_modes=("mirror",),
            return_gauge_twin_pair=True,
        )
        collated = collate_stage2_batch([ds_pair[0]])
        assert collated["rgb_qwen"].shape[0] == 2
        assert collated["gauge_twin_mode"] == ["original", "mirror"]
        assert torch.allclose(collated["rgb_qwen"][1], torch.flip(collated["rgb_qwen"][0], dims=[-1]))



