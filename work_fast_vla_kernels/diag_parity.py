import torch
from transformers.models.qwen3_5.modeling_qwen3_5 import (
    Qwen3_5ForConditionalGeneration,
    torch_chunk_gated_delta_rule,
)
def is_gated_deltanet_fp32_param(name: str) -> bool:
    return ("linear_attn" in name) and (
        name.endswith(".A_log") or name.endswith(".dt_bias") or name.endswith(".norm.weight")
    )
from work_fast_vla_kernels.fast_deltanet import make_fast_chunk_gated_delta_rule

print(
    "allow_tf32 matmul:",
    torch.backends.cuda.matmul.allow_tf32,
    "fp32_precision:",
    getattr(torch.backends.cuda.matmul, "fp32_precision", "N/A"),
)
device = torch.device("cuda:0")
lm = (
    Qwen3_5ForConditionalGeneration.from_pretrained(
        "/scratch/jjyeung/orch_home_distill/work_vla_where_cache/m544_full_weights",
        dtype=torch.bfloat16,
        local_files_only=True,
        low_cpu_mem_usage=True,
    )
    .to(device)
    .eval()
)
with torch.no_grad():
    for n, p in lm.named_parameters():
        if is_gated_deltanet_fp32_param(n):
            p.data = p.data.float()
    for n, b in lm.named_buffers():
        if n.endswith("rotary_emb.inv_freq") or n.endswith("rotary_pos_emb.inv_freq"):
            b.data = b.data.float()

lm_text = lm.model.language_model
gen = torch.Generator(device="cpu").manual_seed(42)
h0 = torch.randn(1, 132, 4096, generator=gen, dtype=torch.bfloat16).to(device) * 0.5
pos_1d = torch.arange(132, device=device)
p4 = pos_1d.view(1, 1, -1).expand(4, 1, -1)
pos_emb = lm_text.rotary_emb(h0, p4[1:])


def run_layers(fn, n=24):
    for l in lm_text.layers:
        if hasattr(l, "linear_attn"):
            l.linear_attn.chunk_gated_delta_rule = fn
    h = h0.clone()
    outs = []
    with torch.no_grad():
        for i in range(n):
            h = lm_text.layers[i](
                h,
                position_embeddings=pos_emb,
                attention_mask=None,
                position_ids=p4[0],
                past_key_values=None,
                use_cache=False,
            )
            outs.append(h.float().clone())
    return outs


ref = run_layers(torch_chunk_gated_delta_rule, 24)
ref2 = run_layers(torch_chunk_gated_delta_rule, 24)
print(
    "ref vs ref2 max_diff L0/L11/L23:",
    [(ref[i] - ref2[i]).abs().max().item() for i in (0, 11, 23)],
)

# Also check L0 single linear_attn call directly!
with torch.no_grad():
    l0 = lm_text.layers[0].linear_attn
    h_norm = lm_text.layers[0].input_layernorm(h0)
    l0.chunk_gated_delta_rule = torch_chunk_gated_delta_rule
    y_ref = l0(h_norm).float()
    for sname in ("solve_triangular", "neumann_log2", "triton_tril_inv"):
        l0.chunk_gated_delta_rule = make_fast_chunk_gated_delta_rule(sname)
        y_cand = l0(h_norm).float()
        print(
            f"L0 single linear_attn [{sname:16s}]: max_abs={(y_cand - y_ref).abs().max().item():.4e}, "
            f"mean_abs={(y_cand - y_ref).abs().mean().item():.4e}, ref_max={y_ref.abs().max().item():.3f}"
        )

for sname in ("solve_triangular", "neumann_log2", "triton_tril_inv"):
    cand = run_layers(make_fast_chunk_gated_delta_rule(sname), 24)
    print(f"=== {sname} ===")
    for i in (0, 1, 2, 5, 11, 15, 23):
        d = (cand[i] - ref[i]).abs()
        rel = d.max().item() / max(ref[i].abs().max().item(), 1e-6)
        cos = torch.nn.functional.cosine_similarity(
            cand[i].reshape(1, -1), ref[i].reshape(1, -1)
        ).item()
        print(
            f"  L{i:2d}: max_abs={d.max().item():.4e} mean_abs={d.mean().item():.4e} "
            f"ref_max={ref[i].abs().max().item():.2f} rel={rel:.4e} cos={cos:.6f}"
        )
