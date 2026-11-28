"""Real-weight Qwen3.5-9B (m544_full_weights, 72/72 fp32 GatedDeltaNet) kernel & torch.compile benchmark.

Runs standalone (zero imports from `spatial_v2/`) on GPU 5 (`vnice.sh`), measuring exact BF16/FP32
accuracy parity AND latency (`100` warmups + `200` iters) at `T=132` (Nav N=1) and `T=232` (LIBERO N=2)
for both `24L` (tap-24) and `32L` (full) across:
  - Unmodified eager PyTorch (`torch_chunk_gated_delta_rule`)
  - Exact `triton_fwdsub` & `solve_triangular` GDN chunk solvers (eager)
  - `torch.compile(fullgraph=False, mode="default")` on UNMODIFIED layers
  - `torch.compile(fullgraph=False, mode="reduce-overhead")` on UNMODIFIED layers
  - `torch.compile(fullgraph=False, mode="default")` + `triton_fwdsub` / `solve_triangular`
  - `torch.compile(fullgraph=False, mode="reduce-overhead")` + `triton_fwdsub` / `solve_triangular`
  - `torch.compile(mode="default")` + single whole-LLM `CUDAGraph`
"""
from __future__ import annotations

import argparse
import gc
import json
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import torch
import torch.nn as nn
import transformers
from transformers.masking_utils import create_causal_mask
from transformers.models.qwen3_5.modeling_qwen3_5 import (
    Qwen3_5ForConditionalGeneration,
    torch_chunk_gated_delta_rule,
)

from work_fast_vla_kernels.fast_deltanet import HAS_TRITON, make_fast_chunk_gated_delta_rule

DEFAULT_QWEN_DIR = "/scratch/jjyeung/orch_home_distill/work_vla_where_cache/m544_full_weights"
DEFAULT_OUT_JSON = "/scratch/jjyeung/orch_home_distill/work_fast_vla_kernels/out/qwen_llm_kernels_receipt.json"


def is_gated_deltanet_fp32_param(name: str) -> bool:
    return ("linear_attn" in name) and (
        name.endswith(".A_log") or name.endswith(".dt_bias") or name.endswith(".norm.weight")
    )


def verify_fp32_gdn(lm: nn.Module) -> int:
    bad = []
    cnt = 0
    for name, p in lm.named_parameters():
        if is_gated_deltanet_fp32_param(name):
            cnt += 1
            if p.dtype != torch.float32:
                bad.append((name, str(p.dtype)))
    assert cnt == 72 and not bad, f"FP32 GDN check failed: cnt={cnt}, bad={bad[:5]}"
    return cnt


def _stats_ms(arr: List[float]) -> Dict[str, float]:
    a = np.asarray(arr, dtype=np.float64)
    return {
        "p50": round(float(np.percentile(a, 50)), 2),
        "p95": round(float(np.percentile(a, 95)), 2),
        "p99": round(float(np.percentile(a, 99)), 2),
        "mean": round(float(np.mean(a)), 2),
    }


def _set_gdn_fn(lm: nn.Module, fn: Callable) -> None:
    cnt = 0
    for layer in lm.model.language_model.layers:
        if hasattr(layer, "linear_attn"):
            layer.linear_attn.chunk_gated_delta_rule = fn
            cnt += 1
    assert cnt == 24


class LLMStack(nn.Module):
    def __init__(self, layers: Sequence[nn.Module], layer_types: Sequence[str], num_layers: int) -> None:
        super().__init__()
        self.layers = nn.ModuleList(layers[:num_layers])
        self.layer_types = list(layer_types[:num_layers])
        self.num_layers = num_layers

    def forward(
        self,
        hidden_states: torch.Tensor,
        cos: torch.Tensor,
        sin: torch.Tensor,
        causal_mask: Optional[torch.Tensor],
        pos_ids: torch.Tensor,
    ) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
        pos_emb = (cos, sin)
        h = hidden_states
        t12 = h
        t16 = h
        t24 = h
        for i in range(self.num_layers):
            mask = None if self.layer_types[i] == "linear_attention" else causal_mask
            h = self.layers[i](
                h,
                position_embeddings=pos_emb,
                attention_mask=mask,
                position_ids=pos_ids,
                past_key_values=None,
                use_cache=False,
            )
            lid = i + 1
            if lid == 12:
                t12 = h
            elif lid == 16:
                t16 = h
            elif lid == 24:
                t24 = h
        return t12, t16, t24, h


class CUDAGraphedStack:
    def __init__(self, stack: LLMStack, h0: torch.Tensor, cos: torch.Tensor, sin: torch.Tensor, mask: Optional[torch.Tensor], pos_ids: torch.Tensor, device: torch.device) -> None:
        self.stack = stack
        self.h_buf = h0.clone()
        self.cos = cos.clone()
        self.sin = sin.clone()
        self.mask = mask.clone() if mask is not None else None
        self.pos_ids = pos_ids.clone()
        s = torch.cuda.Stream(device=device)
        s.wait_stream(torch.cuda.current_stream(device))
        with torch.cuda.stream(s), torch.no_grad():
            for _ in range(5):
                _ = self.stack(self.h_buf, self.cos, self.sin, self.mask, self.pos_ids)
        torch.cuda.current_stream(device).wait_stream(s)
        torch.cuda.synchronize(device)
        self.graph = torch.cuda.CUDAGraph()
        with torch.no_grad(), torch.cuda.graph(self.graph):
            self.outs = self.stack(self.h_buf, self.cos, self.sin, self.mask, self.pos_ids)
        torch.cuda.synchronize(device)

    def __call__(self, h: torch.Tensor) -> Tuple[torch.Tensor, torch.Tensor, torch.Tensor, torch.Tensor]:
        self.h_buf.copy_(h)
        self.graph.replay()
        return self.outs


def _parity_metrics(cand_t: Tuple[torch.Tensor, ...], ref_t: Tuple[torch.Tensor, ...], norm_mod: nn.Module) -> Dict[str, Any]:
    names = ("tap12", "tap16", "tap24", "last_h")
    out: Dict[str, Any] = {}
    for name, c, r in zip(names, cand_t, ref_t):
        cf, rf = c.detach().float(), r.detach().float()
        d = (cf - rf).abs()
        out[f"{name}_max_abs"] = float(f"{d.max().item():.4e}")
        out[f"{name}_mean_abs"] = float(f"{d.mean().item():.4e}")
        out[f"{name}_rel_max"] = float(f"{(d.max().item() / max(rf.abs().max().item(), 1e-6)):.4e}")
        out[f"{name}_cos"] = round(float(torch.nn.functional.cosine_similarity(cf.reshape(1, -1), rf.reshape(1, -1)).item()), 6)
    # Also RMSNorm-normalized final hidden parity (scale-invariant, matches what heads/lm_head see!)
    with torch.no_grad():
        cn = norm_mod(cand_t[-1]).float()
        rn = norm_mod(ref_t[-1]).float()
        dn = (cn - rn).abs()
        out["norm_last_h_max_abs"] = float(f"{dn.max().item():.4e}")
        out["norm_last_h_mean_abs"] = float(f"{dn.mean().item():.4e}")
        out["norm_last_h_cos"] = round(float(torch.nn.functional.cosine_similarity(cn.reshape(1, -1), rn.reshape(1, -1)).item()), 6)
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--qwen-dir", type=str, default=DEFAULT_QWEN_DIR)
    ap.add_argument("--out-json", type=str, default=DEFAULT_OUT_JSON)
    ap.add_argument("--warmup", type=int, default=100)
    ap.add_argument("--iters", type=int, default=200)
    args = ap.parse_args()

    device = torch.device("cuda:0")
    print(f"[Env] GPU={torch.cuda.get_device_name(device)} | torch={torch.__version__} | triton={HAS_TRITON}", flush=True)

    # 1. Micro-test triton_fwdsub vs eager_ref
    print("\n=== Micro-Check: triton_fwdsub vs eager torch_chunk_gated_delta_rule ===", flush=True)
    micro: Dict[str, Any] = {}
    for seq_len in (132, 232):
        gen = torch.Generator(device="cpu").manual_seed(1234 + seq_len)
        q = torch.randn(1, seq_len, 32, 128, generator=gen, dtype=torch.bfloat16).to(device)
        k = torch.randn(1, seq_len, 32, 128, generator=gen, dtype=torch.bfloat16).to(device)
        v = torch.randn(1, seq_len, 32, 128, generator=gen, dtype=torch.bfloat16).to(device)
        g = -torch.rand(1, seq_len, 32, generator=gen, dtype=torch.float32).to(device) * 1.2 - 0.02
        beta = torch.rand(1, seq_len, 32, generator=gen, dtype=torch.bfloat16).to(device)

        with torch.no_grad():
            ref_bf16, _ = torch_chunk_gated_delta_rule(q, k, v, g=g, beta=beta, use_qk_l2norm_in_kernel=True)
            ref_fp32, _ = torch_chunk_gated_delta_rule(q.float(), k.float(), v.float(), g=g, beta=beta.float(), use_qk_l2norm_in_kernel=True)

        seq_m: Dict[str, Any] = {}
        for sname, fn in [
            ("eager_ref", torch_chunk_gated_delta_rule),
            ("triton_fwdsub", make_fast_chunk_gated_delta_rule("triton_fwdsub")),
            ("solve_triangular", make_fast_chunk_gated_delta_rule("solve_triangular")),
            ("neumann_log2", make_fast_chunk_gated_delta_rule("neumann_log2")),
        ]:
            with torch.no_grad():
                o_b, _ = fn(q, k, v, g=g, beta=beta, use_qk_l2norm_in_kernel=True)
                o_f, _ = fn(q.float(), k.float(), v.float(), g=g, beta=beta.float(), use_qk_l2norm_in_kernel=True)
                for _ in range(30):
                    fn(q, k, v, g=g, beta=beta, use_qk_l2norm_in_kernel=True)
                torch.cuda.synchronize(device)
                ts = []
                for _ in range(100):
                    e0, e1 = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
                    e0.record()
                    fn(q, k, v, g=g, beta=beta, use_qk_l2norm_in_kernel=True)
                    e1.record()
                    torch.cuda.synchronize(device)
                    ts.append(float(e0.elapsed_time(e1)))
            st = _stats_ms(ts)
            st["x24_p50_ms"] = round(st["p50"] * 24.0, 2)
            st["fp32_max_abs"] = float(f"{(o_f - ref_fp32).abs().max().item():.3e}")
            st["bf16_max_abs"] = float(f"{(o_b.float() - ref_bf16.float()).abs().max().item():.3e}")
            seq_m[sname] = st
            print(f"  [T={seq_len}] {sname:18s}: 1L={st['p50']:.3f} ms (24L={st['x24_p50_ms']:.2f} ms) | fp32={st['fp32_max_abs']:.2e} | bf16={st['bf16_max_abs']:.2e}", flush=True)
        micro[str(seq_len)] = seq_m

    # 2. Load real Qwen3.5-9B (m544_full_weights, 72/72 fp32 GDN)
    print("\n=== Loading real Qwen3.5-9B (m544_full_weights) ===", flush=True)
    lm = Qwen3_5ForConditionalGeneration.from_pretrained(
        args.qwen_dir, dtype=torch.bfloat16, local_files_only=True, low_cpu_mem_usage=True
    ).to(device).eval()
    lm.config.text_config.use_cache = False
    lm.model.language_model.config.use_cache = False
    with torch.no_grad():
        for n, p in lm.named_parameters():
            if is_gated_deltanet_fp32_param(n):
                p.data = p.data.float()
        for n, b in lm.named_buffers():
            if n.endswith("rotary_emb.inv_freq") or n.endswith("rotary_pos_emb.inv_freq"):
                b.data = b.data.float()
    verify_fp32_gdn(lm)

    lm_text = lm.model.language_model
    eager_layers = list(lm_text.layers)
    layer_types = list(lm_text.config.layer_types)

    # Prepare realistic inputs using real token embeddings (not random noise) for T=132 (N=1) and T=232 (N=2)
    inps: Dict[int, Dict[str, Any]] = {}
    for seq_len in (132, 232):
        gen = torch.Generator(device="cpu").manual_seed(909 + seq_len)
        toks = torch.randint(100, 10000, (1, seq_len), generator=gen, dtype=torch.long).to(device)
        with torch.no_grad():
            h0 = lm_text.embed_tokens(toks).contiguous()
        pos_1d = torch.arange(seq_len, device=device)
        p4 = pos_1d.view(1, 1, -1).expand(4, 1, -1)
        pos_ids = p4[0].contiguous()
        mask = create_causal_mask(config=lm_text.config, inputs_embeds=h0, attention_mask=None, past_key_values=None, position_ids=pos_ids)
        with torch.no_grad():
            cos, sin = lm_text.rotary_emb(h0, p4[1:])
        inps[seq_len] = {"h0": h0, "cos": cos.contiguous(), "sin": sin.contiguous(), "mask": mask, "pos_ids": pos_ids}

    # Also check single-layer L0 linear_attn exact parity on real embeddings
    l0_parity: Dict[str, Any] = {}
    with torch.no_grad():
        l0 = eager_layers[0].linear_attn
        h_norm = eager_layers[0].input_layernorm(inps[132]["h0"])
        l0.chunk_gated_delta_rule = torch_chunk_gated_delta_rule
        y_ref = l0(h_norm).float()
        for sname in ("triton_fwdsub", "solve_triangular", "neumann_log2"):
            l0.chunk_gated_delta_rule = make_fast_chunk_gated_delta_rule(sname)  # type: ignore[arg-type]
            y_c = l0(h_norm).float()
            l0_parity[sname] = {
                "max_abs": float(f"{(y_c - y_ref).abs().max().item():.4e}"),
                "mean_abs": float(f"{(y_c - y_ref).abs().mean().item():.4e}"),
                "ref_max": round(float(y_ref.abs().max().item()), 4),
            }
            print(f"  [L0 real embed linear_attn] {sname:18s}: max_abs={l0_parity[sname]['max_abs']:.3e} mean_abs={l0_parity[sname]['mean_abs']:.3e} (ref_max={l0_parity[sname]['ref_max']})", flush=True)

    receipt: Dict[str, Any] = {
        "created_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "gpu_name": torch.cuda.get_device_name(device),
        "torch_version": torch.__version__,
        "cuda_version": torch.version.cuda,
        "transformers_version": transformers.__version__,
        "fp32_deltanet_params": 72,
        "warmup": args.warmup,
        "iters": args.iters,
        "micro_deltanet": micro,
        "l0_real_embed_parity": l0_parity,
        "llm_variants": {},
    }
    out_p = Path(args.out_json)
    out_p.parent.mkdir(parents=True, exist_ok=True)
    def _save():
        out_p.write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")

    configs = [
        ("t132_24L", 132, 24),
        ("t132_32L", 132, 32),
        ("t232_24L", 232, 24),
        ("t232_32L", 232, 32),
    ]
    refs: Dict[str, Tuple[torch.Tensor, ...]] = {}

    def _bench(vname: str, cname: str, seq_len: int, nlay: int, call_fn: Callable[[torch.Tensor], Tuple[torch.Tensor, ...]], mark_cg: bool = False):
        verify_fp32_gdn(lm)
        h0 = inps[seq_len]["h0"]
        torch.cuda.reset_peak_memory_stats(device)
        t0 = time.perf_counter()
        with torch.no_grad():
            if mark_cg:
                torch.compiler.cudagraph_mark_step_begin()
            first_out = tuple(x.detach().clone() for x in call_fn(h0))
            for _ in range(args.warmup):
                if mark_cg:
                    torch.compiler.cudagraph_mark_step_begin()
                call_fn(h0)
            torch.cuda.synchronize(device)
            wu_s = round(time.perf_counter() - t0, 2)
            ts = []
            for _ in range(args.iters):
                if mark_cg:
                    torch.compiler.cudagraph_mark_step_begin()
                e0, e1 = torch.cuda.Event(enable_timing=True), torch.cuda.Event(enable_timing=True)
                e0.record()
                call_fn(h0)
                e1.record()
                torch.cuda.synchronize(device)
                ts.append(float(e0.elapsed_time(e1)))
        vram = round(float(torch.cuda.max_memory_allocated(device)) / (1024.0 ** 3), 2)
        st = _stats_ms(ts)
        if cname not in refs:
            refs[cname] = first_out
            par = {"norm_last_h_max_abs": 0.0, "norm_last_h_cos": 1.0, "last_h_max_abs": 0.0, "last_h_cos": 1.0}
        else:
            par = _parity_metrics(first_out, refs[cname], lm_text.norm)
        rec = {
            "variant": vname,
            "config": cname,
            "seq_len": seq_len,
            "num_layers": nlay,
            "llm_ms": st,
            "warmup_incl_compile_s": wu_s,
            "peak_vram_gib": vram,
            "fp32_deltanet_params": 72,
            "parity_vs_eager": par,
        }
        receipt["llm_variants"].setdefault(vname, {})[cname] = rec
        _save()
        print(
            f"  [{vname:30s} | {cname:8s}] llm p50={st['p50']:6.2f} p95={st['p95']:6.2f} p99={st['p99']:6.2f} ms | "
            f"wu={wu_s:5.1f}s | VRAM={vram:.2f}G | norm_max={par['norm_last_h_max_abs']:.2e} "
            f"norm_cos={par['norm_last_h_cos']:.6f} raw_max={par['last_h_max_abs']:.2e}",
            flush=True,
        )

    # 1. Eager unmodified
    print("\n=== 1. Eager Unmodified ===", flush=True)
    _set_gdn_fn(lm, torch_chunk_gated_delta_rule)
    for cname, sl, nl in configs:
        st_mod = LLMStack(eager_layers, layer_types, nl)
        inp = inps[sl]
        _bench("1_eager_unmod", cname, sl, nl, lambda h, _s=st_mod, _i=inp: _s(h, _i["cos"], _i["sin"], _i["mask"], _i["pos_ids"]))

    # 2. Eager triton_fwdsub
    print("\n=== 2. Eager + triton_fwdsub ===", flush=True)
    fn_triton_fs = make_fast_chunk_gated_delta_rule("triton_fwdsub")
    _set_gdn_fn(lm, fn_triton_fs)
    for cname, sl, nl in configs:
        st_mod = LLMStack(eager_layers, layer_types, nl)
        inp = inps[sl]
        _bench("2_eager_triton_fwdsub", cname, sl, nl, lambda h, _s=st_mod, _i=inp: _s(h, _i["cos"], _i["sin"], _i["mask"], _i["pos_ids"]))

    # 3. Eager solve_triangular
    print("\n=== 3. Eager + solve_triangular ===", flush=True)
    fn_tri = make_fast_chunk_gated_delta_rule("solve_triangular")
    _set_gdn_fn(lm, fn_tri)
    for cname, sl, nl in configs:
        st_mod = LLMStack(eager_layers, layer_types, nl)
        inp = inps[sl]
        _bench("3_eager_solve_triangular", cname, sl, nl, lambda h, _s=st_mod, _i=inp: _s(h, _i["cos"], _i["sin"], _i["mask"], _i["pos_ids"]))

    # 4. torch.compile(mode="default") on UNMODIFIED layers
    print('\n=== 4. torch.compile(fullgraph=False, mode="default") UNMODIFIED ===', flush=True)
    torch._dynamo.reset()
    _set_gdn_fn(lm, torch_chunk_gated_delta_rule)
    c_unmod_def = [torch.compile(l, fullgraph=False, mode="default") for l in eager_layers]
    for cname, sl, nl in configs:
        st_mod = LLMStack(c_unmod_def, layer_types, nl)
        inp = inps[sl]
        try:
            _bench("4_compile_default_unmod", cname, sl, nl, lambda h, _s=st_mod, _i=inp: _s(h, _i["cos"], _i["sin"], _i["mask"], _i["pos_ids"]))
        except Exception as exc:
            print(f"  [4_compile_default_unmod | {cname}] ERROR: {exc}", flush=True)
            receipt["llm_variants"].setdefault("4_compile_default_unmod", {})[cname] = {"error": str(exc)}
            _save()
    del c_unmod_def
    gc.collect()
    torch.cuda.empty_cache()

    # 5. torch.compile(mode="reduce-overhead") on UNMODIFIED layers
    print('\n=== 5. torch.compile(fullgraph=False, mode="reduce-overhead") UNMODIFIED ===', flush=True)
    torch._dynamo.reset()
    _set_gdn_fn(lm, torch_chunk_gated_delta_rule)
    c_unmod_ro = [torch.compile(l, fullgraph=False, mode="reduce-overhead") for l in eager_layers]
    for cname, sl, nl in configs:
        st_mod = LLMStack(c_unmod_ro, layer_types, nl)
        inp = inps[sl]
        try:
            _bench("5_compile_ro_unmod", cname, sl, nl, lambda h, _s=st_mod, _i=inp: _s(h, _i["cos"], _i["sin"], _i["mask"], _i["pos_ids"]), mark_cg=True)
        except Exception as exc:
            print(f"  [5_compile_ro_unmod | {cname}] ERROR: {exc}", flush=True)
            receipt["llm_variants"].setdefault("5_compile_ro_unmod", {})[cname] = {"error": str(exc)}
            _save()
    del c_unmod_ro
    gc.collect()
    torch.cuda.empty_cache()

    # 6. torch.compile(mode="default") + triton_fwdsub (AND Whole-LLM CUDA Graph!)
    print('\n=== 6 & 7. torch.compile(mode="default") + triton_fwdsub (Eager Dispatch & Single Whole-LLM CUDA Graph) ===', flush=True)
    torch._dynamo.reset()
    _set_gdn_fn(lm, fn_triton_fs)
    c_tfs_def = [torch.compile(l, fullgraph=False, mode="default") for l in eager_layers]
    for cname, sl, nl in configs:
        st_mod = LLMStack(c_tfs_def, layer_types, nl)
        inp = inps[sl]
        _bench("6_compile_def_triton_fwdsub", cname, sl, nl, lambda h, _s=st_mod, _i=inp: _s(h, _i["cos"], _i["sin"], _i["mask"], _i["pos_ids"]))
        cg = CUDAGraphedStack(st_mod, inp["h0"], inp["cos"], inp["sin"], inp["mask"], inp["pos_ids"], device)
        _bench("7_compile_cg_triton_fwdsub", cname, sl, nl, cg)
        del cg
        gc.collect()
        torch.cuda.empty_cache()
    del c_tfs_def
    gc.collect()
    torch.cuda.empty_cache()

    # 8. torch.compile(mode="reduce-overhead") + triton_fwdsub
    print('\n=== 8. torch.compile(fullgraph=False, mode="reduce-overhead") + triton_fwdsub ===', flush=True)
    torch._dynamo.reset()
    _set_gdn_fn(lm, fn_triton_fs)
    c_tfs_ro = [torch.compile(l, fullgraph=False, mode="reduce-overhead") for l in eager_layers]
    for cname, sl, nl in configs:
        st_mod = LLMStack(c_tfs_ro, layer_types, nl)
        inp = inps[sl]
        try:
            _bench("8_compile_ro_triton_fwdsub", cname, sl, nl, lambda h, _s=st_mod, _i=inp: _s(h, _i["cos"], _i["sin"], _i["mask"], _i["pos_ids"]), mark_cg=True)
        except Exception as exc:
            print(f"  [8_compile_ro_triton_fwdsub | {cname}] ERROR: {exc}", flush=True)
            receipt["llm_variants"].setdefault("8_compile_ro_triton_fwdsub", {})[cname] = {"error": str(exc)}
            _save()
    del c_tfs_ro
    gc.collect()
    torch.cuda.empty_cache()

    # 9. torch.compile(mode="default") + solve_triangular + Whole-LLM CUDA Graph
    print('\n=== 9. torch.compile(mode="default") + solve_triangular + Whole-LLM CUDA Graph ===', flush=True)
    torch._dynamo.reset()
    _set_gdn_fn(lm, fn_tri)
    c_tri_def = [torch.compile(l, fullgraph=False, mode="default") for l in eager_layers]
    for cname, sl, nl in configs:
        st_mod = LLMStack(c_tri_def, layer_types, nl)
        inp = inps[sl]
        _bench("9a_compile_def_solve_tri", cname, sl, nl, lambda h, _s=st_mod, _i=inp: _s(h, _i["cos"], _i["sin"], _i["mask"], _i["pos_ids"]))
        cg = CUDAGraphedStack(st_mod, inp["h0"], inp["cos"], inp["sin"], inp["mask"], inp["pos_ids"], device)
        _bench("9b_compile_cg_solve_tri", cname, sl, nl, cg)
        del cg
        gc.collect()
        torch.cuda.empty_cache()

    print(f"\n[DONE] Saved Qwen3.5-9B kernel receipt -> {out_p}", flush=True)


if __name__ == "__main__":
    main()
