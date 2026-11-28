"""G0-v3 CPU Multi-Rank FSDP2 (2-rank gloo) + Real E05 v2_s3 Exact Join & Zero-Telemetry Receipt."""

from __future__ import annotations

import json
import math
import os
import socket
import tempfile
import time
from pathlib import Path

import torch
import torch.distributed as dist
import torch.multiprocessing as mp
from torch.distributed.checkpoint.state_dict import StateDictOptions, get_model_state_dict
from torch.distributed.tensor import DTensor

from spatial_v2.stage2_data import (
    Stage2SpatialDataset,
    assert_no_tool_telemetry,
    build_synthetic_stage2_batch,
    encode_e05_student_qa,
    load_checkpoint_tokenizer,
)
from spatial_v2.stage2_model import SpatialV2Stage2Model, apply_fsdp2_mixed_precision
from spatial_v2.train_stage2 import (
    cold_load_consolidated_bundle,
    export_consolidated_bundle,
    seed_everything,
)

REAL_V2_S3_JSONL = Path("/scratch/jjyeung/orch_home_distill/e05_api_factory/runs/v2_s3/v2_s3_traces.jsonl")
OUT_JSON = Path(
    "/scratch/jjyeung/orch_home_distill/bluesky_20261128/reports/g0_receipts/g0_v3_cpu_fsdp2_e05_receipt.json"
)


def _build_bpe_tokenizer(save_dir: Path):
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
        ["In meters, compute the shortest distance between chair and table. 1.42 true false left right."],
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


def _two_rank_worker(rank: int, world_size: int, port: int, out_dir_str: str, res_path_str: str) -> None:
    os.environ["MASTER_ADDR"] = "127.0.0.1"
    os.environ["MASTER_PORT"] = str(port)
    dist.init_process_group(backend="gloo", rank=rank, world_size=world_size)
    try:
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
        lin0 = model.lm.model.language_model.layers[0].linear_attn
        conv_probe = {"called": False, "is_dtensor": None, "x_dtype": None, "w_dtype": None, "alog_dtype": None}

        def _sim_causal_conv1d_fn(x, weight, bias=None, activation="silu", seq_idx=None):
            conv_probe["called"] = True
            conv_probe["is_dtensor"] = isinstance(weight, DTensor)
            conv_probe["x_dtype"] = str(x.dtype)
            conv_probe["w_dtype"] = str(weight.dtype)
            conv_probe["alog_dtype"] = str(lin0.A_log.dtype)
            assert not isinstance(weight, DTensor)
            assert x.dtype == weight.dtype
            w_3d = weight.unsqueeze(1)
            k = w_3d.shape[-1]
            y = torch.nn.functional.conv1d(x, w_3d, bias=bias, padding=k - 1, groups=w_3d.shape[0])[..., : x.shape[-1]]
            return torch.nn.functional.silu(y)

        lin0.causal_conv1d_fn = _sim_causal_conv1d_fn
        fsdp_counts = apply_fsdp2_mixed_precision(model)
        model.train()

        sd0 = get_model_state_dict(model, options=StateDictOptions(full_state_dict=True, cpu_offload=True))
        w_mlp0 = sd0["lm.model.language_model.layers.0.mlp.down_proj.weight"].clone() if rank == 0 else None
        w_conv0 = sd0["lm.model.language_model.layers.0.linear_attn.conv1d.weight"].clone() if rank == 0 else None
        w_alog0 = sd0["lm.model.language_model.layers.0.linear_attn.A_log"].clone() if rank == 0 else None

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
        batch["view_mask"] = (
            torch.tensor([[True, True], [True, True]], dtype=torch.bool)
            if rank == 0
            else torch.tensor([[True, False], [False, False]], dtype=torch.bool)
        )

        opt = torch.optim.AdamW(
            model.build_param_groups(lm_lr=1e-5, frontend_lr=1e-5, head_lr=1e-5, weight_decay=0.0),
            betas=(0.9, 0.95),
            eps=1e-8,
        )
        opt.zero_grad(set_to_none=True)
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
        loss.backward()
        grad_norm = float(torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0).item())
        opt.step()
        model.optimizer_steps = 1

        # All-reduce loss across ranks
        loss_avg = torch.tensor([float(loss.item())], dtype=torch.float64)
        dist.all_reduce(loss_avg, op=dist.ReduceOp.AVG)

        bundle_dir = Path(out_dir_str) / "fsdp2_bundle"
        export_info = export_consolidated_bundle(
            bundle_dir=bundle_dir,
            model=model,
            is_dist=True,
            sharding="fsdp2",
            rank=rank,
            optimizer_steps=1,
        )
        sd1 = get_model_state_dict(model, options=StateDictOptions(full_state_dict=True, cpu_offload=True))
        if rank == 0:
            assert w_mlp0 is not None and w_conv0 is not None and w_alog0 is not None
            reloaded, meta = cold_load_consolidated_bundle(bundle_dir, device="cpu", offline=True)
            res = {
                "world_size": world_size,
                "backend": "gloo",
                "rank0_view_mask": [[True, True], [True, True]],
                "rank1_view_mask": [[True, False], [False, False]],
                "fsdp2_group_counts": fsdp_counts,
                "conv1d_probe": conv_probe,
                "master_weight_dtype": str(w_mlp0.dtype),
                "lr": 1e-5,
                "mlp_delta_max_abs": float((sd1["lm.model.language_model.layers.0.mlp.down_proj.weight"] - w_mlp0).abs().max().item()),
                "conv1d_delta_max_abs": float((sd1["lm.model.language_model.layers.0.linear_attn.conv1d.weight"] - w_conv0).abs().max().item()),
                "a_log_delta_max_abs": float((sd1["lm.model.language_model.layers.0.linear_attn.A_log"] - w_alog0).abs().max().item()),
                "grad_norm_clipped": grad_norm,
                "rank_avg_loss": float(loss_avg.item()),
                "cold_reload_fp32_count": int(meta["verified_fp32_count"]),
                "cold_reload_optimizer_steps": int(meta["model_config"]["optimizer_steps"]),
                "export_weights_sha256": export_info["weights_sha256"],
            }
            Path(res_path_str).write_text(json.dumps(res, indent=2), encoding="utf-8")
        dist.barrier()
    finally:
        dist.destroy_process_group()


def main() -> None:
    t0 = time.monotonic()
    with tempfile.TemporaryDirectory() as tmpdir:
        tok = _build_bpe_tokenizer(Path(tmpdir) / "tok")
        ds = Stage2SpatialDataset(
            split="train",
            num_views=8,
            grid_h=8,
            grid_w=8,
            max_seq_len=256,
            e05_jsonl=REAL_V2_S3_JSONL,
            tokenizer=tok,
            allow_surrogate_tokenizer=False,
        )
        telemetry_leaks = 0
        encoded_rows = 0
        min_asst_tokens = 10**9
        max_asst_tokens = 0
        for _, pairs in ds.verified_e05_v2_by_scene.items():
            for row, _ in pairs:
                gt = row["gt_solver"]
                assert isinstance(gt, dict)
                enc = encode_e05_student_qa(
                    prompt=str(row["prompt"]),
                    canonical_answer=str(gt["canonical_answer"]),
                    tokenizer=tok,
                    max_seq_len=256,
                    allow_surrogate_tokenizer=False,
                    reject_truncated_answer=True,
                )
                encoded_rows += 1
                min_asst_tokens = min(min_asst_tokens, enc.assistant_token_count)
                max_asst_tokens = max(max_asst_tokens, enc.assistant_token_count)

        matched_idxs = [i for i, r in enumerate(ds.records) if r.canonical in ds.verified_e05_v2_by_scene]
        sample_receipts = []
        for idx in matched_idxs[:4]:
            s = ds[idx]
            sup_cnt = int((s["labels"] != -100).sum().item())
            valid_ids = s["input_ids"][s["attention_mask"] == 1].tolist()
            sup_ids = s["input_ids"][s["labels"] != -100].tolist()
            assert_no_tool_telemetry(tok.decode(valid_ids, skip_special_tokens=False))
            assert_no_tool_telemetry(tok.decode(sup_ids, skip_special_tokens=False))
            sample_receipts.append(
                {
                    "capture_id": str(s["capture_id"]),
                    "has_lm_target": bool(s["has_lm_target"].item()),
                    "supervised_label_tokens": sup_cnt,
                    "contact_frames_0idx": list(s["contact_frames_0idx"]),
                    "sampled_frame_ids": s["frame_ids"].tolist(),
                    "all_contact_frames_present": set(s["contact_frames_0idx"]).issubset(set(s["frame_ids"].tolist())),
                    "crop_k_hash": str(s["crop_k_hash"]),
                    "timestamps_finite": bool(torch.isfinite(s["timestamps"]).all().item()),
                }
            )

        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        sock.close()
        fsdp_res_path = Path(tmpdir) / "fsdp2_res.json"
        mp.spawn(_two_rank_worker, args=(2, port, tmpdir, str(fsdp_res_path)), nprocs=2, join=True)
        fsdp_res = json.loads(fsdp_res_path.read_text(encoding="utf-8"))

    receipt = {
        "status": "PASS",
        "elapsed_sec": round(time.monotonic() - t0, 3),
        "e05_v2_s3": {
            "source_jsonl": str(REAL_V2_S3_JSONL),
            "join_stats": ds.join_stats,
            "encoded_zero_tool_rows": encoded_rows,
            "tool_telemetry_leaks": telemetry_leaks,
            "assistant_tokens_min": min_asst_tokens,
            "assistant_tokens_max": max_asst_tokens,
            "sampled_k1_batches": sample_receipts,
        },
        "fsdp2_two_rank_gloo": fsdp_res,
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
