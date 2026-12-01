# Stub of the Wand (ImageMagick) package; ImageMagick is not installed on Orchard nodes.
# LIBERO-plus env_wrapper.py imports wand only for its "Sensor Noise" motion-blur perturbation.
# The camera-viewpoint evaluation never calls it; any call raises instead of silently changing pixels.
# Reconstructed 2026-11-30: the original kit/shims/wand/ existed (listing in shim_sitecustomize.txt) but its contents were not recorded.
