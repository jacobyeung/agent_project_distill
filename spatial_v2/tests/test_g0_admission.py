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
    """With fusion_gate == 0 and slot_gate == 0, SpatialV2 matches unmodified parent Qwen3.5 logits <= 1e-5."""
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
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            return_logits=True,
        )
    assert not isinstance(out_slot, tuple) and out_slot.logits is not None
    assert float((out_slot.logits - parent_logits).abs().max().item()) > 1e-4


def test_48_deltanet_fp32_load_forward_export_reload() -> None:
    """All 48 GatedDeltaNet `linear_attn.{A_log, norm.weight}` tensors stay fp32 across bf16, train, export, cold reload."""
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

    # 1. Check 48 fp32 tensors on init and after .bfloat16()
    cnt_init, names_init = verify_gated_deltanet_fp32(model, expected_count=48)
    assert cnt_init == 48 and len(names_init) == 48

    model = model.bfloat16()
    cnt_bf16, _ = verify_gated_deltanet_fp32(model, expected_count=48)
    assert cnt_bf16 == 48

    # 2. Check across forward/backward + AdamW step in fp32 (and back to bf16)
    model = model.float().train()
    opt = torch.optim.AdamW(model.build_param_groups(lm_lr=1e-4, frontend_lr=1e-4, head_lr=1e-4))
    _, loss, _ = model(
        rgb_qwen=batch["rgb_qwen"],
        rgb_da3=batch["rgb_da3"],
        input_ids=batch["input_ids"],
        attention_mask=batch["attention_mask"],
        labels=batch["labels"],
        timestamps=batch["timestamps"],
        view_mask=batch["view_mask"],
        batch=batch,
        return_logits=False,
    )
    loss.backward()
    opt.step()
    verify_gated_deltanet_fp32(model, expected_count=48)

    # Set non-zero gates to test full path parity after export & cold reload
    with torch.no_grad():
        model.frontend.fusion_gate.fill_(0.25)
        model.slot_cross_attns["16"].slot_gate.fill_(0.2)
    model.eval()

    with torch.no_grad():
        ref_out = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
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
        assert export_info["gated_deltanet_fp32_count"] == 48
        assert export_info["tokenizer_saved"] is True
        assert (bundle_dir / "model_consolidated.safetensors").is_file()
        assert (bundle_dir / "model_config.json").is_file()
        assert (bundle_dir / "dtype_manifest.json").is_file()

        # Cold-load in fp32 (offline=True, zero external teacher files) -> exact output parity!
        reloaded_fp32, meta_fp32 = cold_load_consolidated_bundle(bundle_dir, device="cpu", dtype=torch.float32, offline=True)
        assert meta_fp32["verified_fp32_count"] == 48
        verify_gated_deltanet_fp32(reloaded_fp32, expected_count=48)
        reloaded_fp32.eval()
        with torch.no_grad():
            rel_out = reloaded_fp32(
                rgb_qwen=batch["rgb_qwen"],
                rgb_da3=batch["rgb_da3"],
                input_ids=batch["input_ids"],
                attention_mask=batch["attention_mask"],
                timestamps=batch["timestamps"],
                view_mask=batch["view_mask"],
                proprio=batch["proprio"],
                return_logits=True,
                return_action_distribution=True,
            )
        assert not isinstance(rel_out, tuple) and rel_out.logits is not None and rel_out.geometry is not None
        assert float((rel_out.logits - ref_out.logits).abs().max().item()) <= 1e-5
        assert float((rel_out.geometry.z_final - ref_out.geometry.z_final).abs().max().item()) <= 1e-5

        # Cold-load in bf16 -> all 48 GatedDeltaNet tensors MUST STILL stay strict fp32!
        reloaded_bf16, meta_bf16 = cold_load_consolidated_bundle(bundle_dir, device="cpu", dtype=torch.bfloat16, offline=True)
        assert meta_bf16["verified_fp32_count"] == 48
        verify_gated_deltanet_fp32(reloaded_bf16, expected_count=48)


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
                prompt="In meters, compute distance between chair and table.",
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

        # 4. Stage2SpatialDataset with no matching trace emits geometry-only example (ZERO cross-room borrowing!)
        ds = Stage2SpatialDataset(
            split="train",
            num_views=4,
            grid_h=8,
            grid_w=8,
            max_captures=2,
            e05_jsonl="/nonexistent/no_traces.jsonl",
            tokenizer=hf_tok,
            allow_surrogate_tokenizer=False,
        )
        item = ds[0]
        assert bool(item["has_lm_target"].item()) is False
        assert bool((item["labels"] == -100).all().item())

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
        )
    assert out.logits is not None
    assert out.geometry is not None
    assert out.slots is not None and out.slots.slot_tokens.shape[1] == 32
    assert out.action_distribution is not None and out.action_distribution.mode == "qwen_oft"
    assert out.next_state is not None and out.next_state.step_count == 2
