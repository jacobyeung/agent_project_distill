class _StubFn:
    argtypes = None
    restype = None
    def __call__(self, *a, **k):
        raise RuntimeError("wand stub: ImageMagick is unavailable (LIBERO-plus motion-blur perturbation is not supported)")
class _StubLibrary:
    def __getattr__(self, name):
        fn = _StubFn()
        setattr(self, name, fn)
        return fn
library = _StubLibrary()
