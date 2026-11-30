"""Minimal numba stand-in for the Mesa software-EGL Habitat process.

Real numba loads llvmlite's libLLVM-14, whose STB_GNU_UNIQUE statics hijack Mesa llvmpipe's own LLVM and segfault
the first shader JIT. Habitat imports numba only to decorate sensor noise models (unused by the evaluator); quaternion
imports `vectorize`, which this stub omits on purpose so quaternion takes its own documented pure-numpy fallback.
"""
__version__ = "0.0.0+mesa_cpu_stub"


def jit(*args, **kwargs):
    if len(args) == 1 and callable(args[0]) and not kwargs:
        return args[0]
    return lambda fn: fn


njit = jit
prange = range
