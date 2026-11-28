"""Full 32-layer Qwen3.5 SpatialV2Stage2Model G0 receipt:
  - Gate-0 exact parent logit parity (`<= 1e-5` fp32 max abs diff)
  - 48-tensor GatedDeltaNet (`linear_attn.{A_log, norm.weight}`) strict fp32 check across:
      init -> .bfloat16() -> forward -> AdamW optimizer step -> consolidated export -> cold reload (HF_HUB_OFFLINE=1)
  - Zero `da3_metric` keys in exported `model_consolidated.safetensors`
  - Exact cold-reload logit parity (`<= 1e-5` fp32 max abs diff) with zero teacher files
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import torch
from tokenizers import Tokenizer
from tokenizers.models import WordLevel
from tokenizers.pre_tokenizers import WhitespaceSplit
from transformers import PreTrainedTokenizerFast

from spatial_v2.stage2_data import build_synthetic_stage2_batch
from spatial_v2.stage2_model import (
    SpatialV2,
    collect_fp32_dtype_manifest,
    verify_gated_deltanet_fp32,
)
from spatial_v2.train_stage2 import cold_load_consolidated_bundle, export_consolidated_bundle

OUT_JSON = "/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/qwen35_export_coldload_receipt.json"


def _make_offline_tok(save_dir: Path) -> PreTrainedTokenizerFast:
    words = [
        "<pad>", "<unk>", "<|im_start|>", "<|im_end|>", "system", "user", "assistant",
        "Compute", "distance", "1.42", "<think>", "</think>", "<answer>", "</answer>",
    ]
    tok = Tokenizer(WordLevel(vocab={w: i for i, w in enumerate(words)}, unk_token="<unk>"))
    tok.pre_tokenizer = WhitespaceSplit()
    hf = PreTrainedTokenizerFast(tokenizer_object=tok, unk_token="<unk>", pad_token="<pad>")
    save_dir.mkdir(parents=True, exist_ok=True)
    hf.save_pretrained(str(save_dir))
    return hf


def main() -> None:
    torch.manual_seed(101)
    batch, _ = build_synthetic_stage2_batch(
        batch_size=1,
        num_views=2,
        grid_h=8,
        grid_w=8,
        seq_len=20,
        vocab_size=1024,
        teacher_dim=64,
        include_vla=True,
        seed=101,
    )
    model = SpatialV2(
        frontend="arm_c_native",
        teacher_dim=64,
        use_geo_slots=True,
        vla_head_mode="qwen_oft",
        detach_vla_backbone=False,
        gradient_checkpointing=True,
        tiny=True,
    )

    # 1. Gate-zero exact parent logit parity in fp32
    model.eval()
    model.set_all_gates_zero()
    with torch.no_grad():
        # Unmodified parent Qwen3.5 forward (raw visual + text embeds, zero geo/slot deltas)
        vis_base, hm, wm = model.encode_qwen_visual_base(batch["rgb_qwen"])
        l_vis = batch["rgb_qwen"].shape[1] * hm * wm
        parent_text = model.lm.model.language_model.embed_tokens(batch["input_ids"])
        parent_embeds = torch.cat([vis_base.reshape(1, l_vis, -1), parent_text], dim=1)
        vis_mask = batch["view_mask"].unsqueeze(-1).expand(1, batch["rgb_qwen"].shape[1], hm * wm).reshape(1, l_vis).to(batch["attention_mask"].dtype)
        full_mask = torch.cat([vis_mask, batch["attention_mask"]], dim=1)
        parent_out = model.lm.model.language_model(inputs_embeds=parent_embeds, attention_mask=full_mask, use_cache=False)
        parent_logits = model.lm.lm_head(parent_out.last_hidden_state)

        out_g0 = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            return_logits=True,
        )
        out_pert = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"] * -5.0 + 3.0,
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            return_logits=True,
        )

    gate0_max_diff = float((out_g0.logits.float() - parent_logits.float()).abs().max().item())
    gate0_pert_diff = float((out_g0.logits.float() - out_pert.logits.float()).abs().max().item())
    assert gate0_max_diff <= 1e-5, f"Gate-0 parity failed: {gate0_max_diff}"
    assert gate0_pert_diff == 0.0, f"Perturbed rgb_da3 leaked at gate=0: {gate0_pert_diff}"

    # 2. Verify 48-tensor fp32 invariant across init -> bfloat16 -> AdamW step -> export -> cold reload
    cnt_init, _ = verify_gated_deltanet_fp32(model, expected_count=48)
    model = model.bfloat16()
    cnt_bf16, _ = verify_gated_deltanet_fp32(model, expected_count=48)

    # Open gates + run 1 real AdamW optimizer step with gradient checkpointing enabled
    model = model.float().train()
    with torch.no_grad():
        model.frontend.fusion_gate.fill_(0.25)
        model.slot_cross_attns["16"].slot_gate.fill_(0.2)
    opt = torch.optim.AdamW(model.build_param_groups(lm_lr=1e-4, frontend_lr=1e-4, head_lr=1e-4))
    opt.zero_grad(set_to_none=True)
    _, step_loss, _ = model(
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
    step_loss.backward()
    opt.step()
    cnt_after_opt, _ = verify_gated_deltanet_fp32(model, expected_count=48)

    # 3. Export consolidated single-checkpoint bundle & cold-reload with HF_HUB_OFFLINE=1
    model = model.eval()
    with torch.no_grad():
        ref_out = model(
            rgb_qwen=batch["rgb_qwen"],
            rgb_da3=batch["rgb_da3"],
            input_ids=batch["input_ids"],
            attention_mask=batch["attention_mask"],
            timestamps=batch["timestamps"],
            view_mask=batch["view_mask"],
            return_logits=True,
        )
        ref_logits = ref_out.logits.float()

    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        tok = _make_offline_tok(td_p / "src_tok")
        bundle_dir = td_p / "consolidated_bundle"
        export_info = export_consolidated_bundle(
            bundle_dir=bundle_dir,
            model=model,
            tokenizer=tok,
            metrics={"stage": "g0_admission"},
        )
        old_offline = os.environ.get("HF_HUB_OFFLINE")
        os.environ["HF_HUB_OFFLINE"] = "1"
        try:
            reloaded, reload_meta = cold_load_consolidated_bundle(
                bundle_dir=bundle_dir,
                device="cpu",
                dtype=torch.float32,
                offline=True,
            )
            reloaded_bf16, reload_meta_bf16 = cold_load_consolidated_bundle(
                bundle_dir=bundle_dir,
                device="cpu",
                dtype=torch.bfloat16,
                offline=True,
            )
        finally:
            if old_offline is None:
                os.environ.pop("HF_HUB_OFFLINE", None)
            else:
                os.environ["HF_HUB_OFFLINE"] = old_offline

        cnt_reload, _ = verify_gated_deltanet_fp32(reloaded, expected_count=48)
        cnt_reload_bf16, _ = verify_gated_deltanet_fp32(reloaded_bf16, expected_count=48)
        reloaded.eval()
        with torch.no_grad():
            rel_out = reloaded(
                rgb_qwen=batch["rgb_qwen"],
                rgb_da3=batch["rgb_da3"],
                input_ids=batch["input_ids"],
                attention_mask=batch["attention_mask"],
                timestamps=batch["timestamps"],
                view_mask=batch["view_mask"],
                return_logits=True,
            )
            rel_logits = rel_out.logits.float()
        reload_max_diff = float((rel_logits - ref_logits).abs().max().item())
        assert reload_max_diff <= 1e-5, f"Cold reload parity failed: {reload_max_diff}"

        manifest_fp32 = collect_fp32_dtype_manifest(reloaded)
        da3_metric_keys = [k for k in reloaded.state_dict().keys() if "da3_metric" in k]
        assert len(da3_metric_keys) == 0

    receipt = {
        "gate0_parent_logit_max_abs_diff": gate0_max_diff,
        "gate0_perturbed_rgb_da3_diff": gate0_pert_diff,
        "gate0_passed": gate0_max_diff <= 1e-5 and gate0_pert_diff == 0.0,
        "gated_deltanet_fp32_counts": {
            "init": cnt_init,
            "after_bfloat16": cnt_bf16,
            "after_adamw_step": cnt_after_opt,
            "after_cold_reload_offline_fp32": cnt_reload,
            "after_cold_reload_offline_bf16": cnt_reload_bf16,
        },
        "fp32_manifest_keys": len(manifest_fp32),
        "export_info": export_info,
        "reload_meta_fp32": reload_meta,
        "reload_meta_bf16": reload_meta_bf16,
        "da3_metric_keys_in_export": len(da3_metric_keys),
        "cold_reload_offline_logit_max_abs_diff": reload_max_diff,
        "cold_reload_passed": reload_max_diff <= 1e-5,
    }
    Path(OUT_JSON).parent.mkdir(parents=True, exist_ok=True)
    Path(OUT_JSON).write_text(json.dumps(receipt, indent=2) + "\n")
    print(json.dumps(receipt, indent=2), flush=True)


if __name__ == "__main__":
    main()
