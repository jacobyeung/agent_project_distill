"""Clean GatedDeltaNet chunk solver dispatcher for Spatial-V2 v1.0.

Backends (`bs4_spatial_v2_v1_codex.md` Part 1 §2 & §7):
  - `"reference"`: leaves `transformers`'s default `torch_chunk_gated_delta_rule` untouched.
  - `"solve_triangular"`: exact batched `torch.linalg.solve_triangular(I - M, I, upper=False,
    unitriangular=True)` in FP32 with exact PyTorch autograd backward (safe for BOTH Stage-2
    training AND fast eager/compiled serving!).
  - `"triton_fwdsub"`: single-launch Triton forward-substitution solver for 64x64 chunks
    (inference-only!). Explicitly raises `RuntimeError` if called when `torch.is_grad_enabled()`
    and any input requires gradients (prevents silently missing backward in training!).

All backends preserve strict FP32 internal GatedDeltaNet state/decay arithmetic and 72/72 FP32
parameter protection (`linear_attn.{A_log, dt_bias, norm.weight}`).
"""

from __future__ import annotations

from typing import Literal, Optional, Tuple

import torch
import torch.nn as nn
import torch.nn.functional as F

DeltaNetBackend = Literal["reference", "solve_triangular", "triton_fwdsub"]

try:
    import triton
    import triton.language as tl

    HAS_TRITON = True
except Exception:
    HAS_TRITON = False


def _l2norm(x: torch.Tensor, dim: int = -1, eps: float = 1e-6) -> torch.Tensor:
    return x * torch.rsqrt((x * x).sum(dim=dim, keepdim=True) + eps)


if HAS_TRITON:

    @triton.jit
    def _tril_inv_64_fwdsub_kernel(
        M_ptr,
        OUT_ptr,
        stride_b,
        stride_r,
        stride_c,
        BLOCK: tl.constexpr,
    ):
        pid = tl.program_id(0)
        base_m = M_ptr + pid * stride_b
        base_o = OUT_ptr + pid * stride_b
        offs_c = tl.arange(0, BLOCK)

        for r in range(BLOCK):
            row_m = tl.load(base_m + r * stride_r + offs_c * stride_c).to(tl.float32)
            row_m = tl.where(offs_c < r, row_m, 0.0)
            tl.store(base_o + r * stride_r + offs_c * stride_c, row_m)

        for i in range(1, BLOCK):
            row_i = tl.load(base_o + i * stride_r + offs_c * stride_c).to(tl.float32)
            acc = row_i
            for j in range(0, i):
                m_ij = tl.load(base_m + i * stride_r + j * stride_c).to(tl.float32)
                row_j = tl.load(base_o + j * stride_r + offs_c * stride_c).to(tl.float32)
                acc = acc + m_ij * row_j
            acc = tl.where(offs_c < i, acc, 0.0)
            tl.store(base_o + i * stride_r + offs_c * stride_c, acc)

        for r in range(BLOCK):
            row_t = tl.load(base_o + r * stride_r + offs_c * stride_c).to(tl.float32)
            row_out = tl.where(offs_c == r, 1.0, row_t)
            tl.store(base_o + r * stride_r + offs_c * stride_c, row_out)

    @torch.library.custom_op("spatial_v2::tril_inv_64_fwdsub", mutates_args=())
    def _tril_inv_64_fwdsub_op(M: torch.Tensor) -> torch.Tensor:
        orig_shape = M.shape
        M_flat = M.contiguous().view(-1, 64, 64)
        out = torch.empty_like(M_flat)
        _tril_inv_64_fwdsub_kernel[(M_flat.shape[0],)](
            M_flat,
            out,
            M_flat.stride(0),
            M_flat.stride(1),
            M_flat.stride(2),
            BLOCK=64,
            num_warps=2,
        )
        return out.view(orig_shape)

    @_tril_inv_64_fwdsub_op.register_fake
    def _tril_inv_64_fwdsub_fake(M: torch.Tensor) -> torch.Tensor:
        return torch.empty_like(M)


def solve_tril_inv_triangular(M: torch.Tensor, eye: Optional[torch.Tensor] = None) -> torch.Tensor:
    """Differentiable exact unit-lower-triangular solve `(I - M) X = I` in FP32."""
    cs = M.shape[-1]
    eye_t = eye if eye is not None else torch.eye(cs, dtype=torch.float32, device=M.device)
    lhs = eye_t - M.float()
    rhs = eye_t.expand_as(lhs)
    return torch.linalg.solve_triangular(lhs, rhs, upper=False, unitriangular=True)


def solve_tril_inv_triton_fwdsub(M: torch.Tensor) -> torch.Tensor:
    """Inference-only single-launch Triton forward-substitution solver for 64x64 strictly lower `M`."""
    if torch.is_grad_enabled() and M.requires_grad:
        raise RuntimeError(
            "fast_deltanet backend='triton_fwdsub' is inference-only and has no registered backward! "
            "Use backend='solve_triangular' or 'reference' during training."
        )
    if not (HAS_TRITON and M.is_cuda and M.shape[-2:] == (64, 64)):
        return solve_tril_inv_triangular(M)
    return _tril_inv_64_fwdsub_op(M.float())


def make_chunk_gated_delta_rule(
    backend: DeltaNetBackend = "solve_triangular",
    chunk_size: int = 64,
):
    """Build a drop-in chunk GatedDeltaNet rule for `Qwen3_5GatedDeltaNet.chunk_gated_delta_rule`."""
    if backend not in ("reference", "solve_triangular", "triton_fwdsub"):
        raise ValueError(f"Unsupported fast_deltanet backend={backend!r}")
    mask_cache: dict[tuple[torch.device, int], Tuple[torch.Tensor, torch.Tensor]] = {}

    def _get_consts(device: torch.device, cs: int) -> Tuple[torch.Tensor, torch.Tensor]:
        key = (device, cs)
        if key not in mask_cache:
            triu0 = torch.triu(torch.ones(cs, cs, dtype=torch.bool, device=device), diagonal=0)
            eye = torch.eye(cs, dtype=torch.float32, device=device)
            mask_cache[key] = (triu0, eye)
        return mask_cache[key]

    def _fast_rule(
        query: torch.Tensor,
        key: torch.Tensor,
        value: torch.Tensor,
        g: torch.Tensor,
        beta: torch.Tensor,
        chunk_size: int = chunk_size,
        initial_state: Optional[torch.Tensor] = None,
        output_final_state: bool = False,
        use_qk_l2norm_in_kernel: bool = False,
        **kwargs,
    ):
        if backend == "triton_fwdsub" and torch.is_grad_enabled() and any(
            t.requires_grad for t in (query, key, value, g, beta) if torch.is_tensor(t)
        ):
            raise RuntimeError(
                "fast_deltanet backend='triton_fwdsub' is strictly inference-only (requires_grad=True detected)! "
                "Switch to backend='solve_triangular' for differentiable training."
            )

        initial_dtype = query.dtype
        if use_qk_l2norm_in_kernel:
            query = _l2norm(query, dim=-1, eps=1e-6)
            key = _l2norm(key, dim=-1, eps=1e-6)

        query = query.transpose(1, 2).contiguous().to(torch.float32)
        key = key.transpose(1, 2).contiguous().to(torch.float32)
        value = value.transpose(1, 2).contiguous().to(torch.float32)
        beta = beta.transpose(1, 2).contiguous().to(torch.float32)
        g = g.transpose(1, 2).contiguous().to(torch.float32)

        batch_size, num_heads, sequence_length, k_head_dim = key.shape
        v_head_dim = value.shape[-1]
        pad_size = (chunk_size - sequence_length % chunk_size) % chunk_size
        if pad_size > 0:
            query = F.pad(query, (0, 0, 0, pad_size))
            key = F.pad(key, (0, 0, 0, pad_size))
            value = F.pad(value, (0, 0, 0, pad_size))
            beta = F.pad(beta, (0, pad_size))
            g = F.pad(g, (0, pad_size))
        total_sequence_length = sequence_length + pad_size
        num_chunks = total_sequence_length // chunk_size

        query = query * (k_head_dim ** -0.5)
        v_beta = value * beta.unsqueeze(-1)
        k_beta = key * beta.unsqueeze(-1)

        query = query.reshape(batch_size, num_heads, num_chunks, chunk_size, k_head_dim)
        key = key.reshape(batch_size, num_heads, num_chunks, chunk_size, k_head_dim)
        value = value.reshape(batch_size, num_heads, num_chunks, chunk_size, v_head_dim)
        k_beta = k_beta.reshape(batch_size, num_heads, num_chunks, chunk_size, k_head_dim)
        v_beta = v_beta.reshape(batch_size, num_heads, num_chunks, chunk_size, v_head_dim)
        g = g.reshape(batch_size, num_heads, num_chunks, chunk_size)

        triu0, eye = _get_consts(query.device, chunk_size)
        g = g.cumsum(dim=-1)
        decay_mask = ((g.unsqueeze(-1) - g.unsqueeze(-2)).tril().exp().float()).tril()
        M = -((k_beta @ key.transpose(-1, -2)) * decay_mask).masked_fill(triu0, 0.0)

        if backend == "triton_fwdsub":
            attn_inv = solve_tril_inv_triton_fwdsub(M)
        else:
            attn_inv = solve_tril_inv_triangular(M, eye)

        value_u = attn_inv @ v_beta
        g_exp = g.exp()
        k_cumdecay = attn_inv @ (k_beta * g_exp.unsqueeze(-1))

        attn_qk_all = (query @ key.transpose(-1, -2)) * decay_mask
        q_g_exp_all = query * g_exp.unsqueeze(-1)
        g_last = g[:, :, :, -1]
        g_last_exp = g_last.exp()
        k_decay_all = (key * (g_last.unsqueeze(-1) - g).exp().unsqueeze(-1)).transpose(-1, -2)

        last_recurrent_state = (
            torch.zeros(batch_size, num_heads, k_head_dim, v_head_dim, dtype=torch.float32, device=query.device)
            if initial_state is None
            else initial_state.to(torch.float32)
        )

        chunk_outs = []
        for i in range(num_chunks):
            v_i = value_u[:, :, i]
            v_prime = k_cumdecay[:, :, i] @ last_recurrent_state
            v_new = v_i - v_prime
            attn_inter = q_g_exp_all[:, :, i] @ last_recurrent_state
            out_i = attn_inter + attn_qk_all[:, :, i] @ v_new
            chunk_outs.append(out_i)
            last_recurrent_state = (
                last_recurrent_state * g_last_exp[:, :, i, None, None]
                + k_decay_all[:, :, i] @ v_new
            )

        if not output_final_state:
            last_recurrent_state = None

        core_attn_out = torch.stack(chunk_outs, dim=2)
        core_attn_out = core_attn_out.reshape(batch_size, num_heads, total_sequence_length, v_head_dim)
        core_attn_out = core_attn_out[:, :, :sequence_length]
        core_attn_out = core_attn_out.transpose(1, 2).contiguous().to(initial_dtype)
        return core_attn_out, last_recurrent_state

    return _fast_rule


def install_fast_deltanet_backend(
    lm: nn.Module,
    backend: DeltaNetBackend = "reference",
    chunk_size: int = 64,
) -> int:
    """Install the requested GatedDeltaNet backend across all `linear_attn` layers of `lm`.

    Returns the number of `linear_attn` layers configured (0 when `backend == "reference"` and
    no prior override existed).
    """
    if backend not in ("reference", "solve_triangular", "triton_fwdsub"):
        raise ValueError(f"Unsupported fast_deltanet backend={backend!r}")

    lm_text = getattr(getattr(lm, "model", lm), "language_model", None)
    if lm_text is None or not hasattr(lm_text, "layers"):
        return 0

    rule_fn = None if backend == "reference" else make_chunk_gated_delta_rule(backend=backend, chunk_size=chunk_size)
    patched = 0
    for layer in lm_text.layers:
        lin = getattr(layer, "linear_attn", None)
        if lin is None:
            continue
        if backend == "reference":
            if hasattr(lin, "_spatial_v2_orig_chunk_rule"):
                lin.chunk_gated_delta_rule = lin._spatial_v2_orig_chunk_rule
                patched += 1
        else:
            if not hasattr(lin, "_spatial_v2_orig_chunk_rule"):
                lin._spatial_v2_orig_chunk_rule = lin.chunk_gated_delta_rule
            lin.chunk_gated_delta_rule = rule_fn
            patched += 1
    return patched
