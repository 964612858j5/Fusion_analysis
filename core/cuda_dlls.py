"""Where CuPy finds CUDA 12's NVRTC (Windows: docs/v17_windows_native_plan.md,
W1b; the laptop acceptance of 2026-11-14. Linux: the RTX 4090 install of
2026-12-14).

`cupy-cuda12x` compiles its kernels with NVRTC. Without the CUDA 12 toolkit
the library is only in a wheel, and CuPy 13 does not look there, so Step0's
smoke test failed and the whole session fell back to CPU filters.

Windows: `nvrtc64_120_0.dll` is in torch's `lib` folder, and Python (3.8+)
does not search PATH for a DLL an extension needs. torch registers its folder
itself on import; this registers it before CuPy is first used, without
importing torch.

Linux: `libnvrtc.so.12` is in the `nvidia-cuda-nvrtc-cu12` wheel
(`nvidia/cuda_nvrtc/lib`), which is not on the loader's path. This loads it
by its full path before CuPy is first used; CuPy's later
`dlopen("libnvrtc.so.12")` then gets the library already in the process
(the loader matches it by soname). An NVRTC 12 the loader finds by itself (a
CUDA toolkit, LD_LIBRARY_PATH) is left to win.

A no-op elsewhere (macOS), when there is nothing to register, and on a
second call.
"""
import ctypes
import os
import sys

_done = False
_handle = None          # kept: closing it would remove the folder / unload NVRTC

NVRTC_SONAME = "libnvrtc.so.12"


def _torch_lib():
    try:
        import importlib.util
        spec = importlib.util.find_spec("torch")        # torch is not imported
    except (ImportError, ValueError):
        return ""
    for root in (spec.submodule_search_locations or []) if spec else []:
        lib = os.path.join(root, "lib")
        if os.path.isdir(lib):
            return lib
    return ""


def _system_nvrtc():
    """True when the loader finds NVRTC 12 by name (a toolkit, LD_LIBRARY_PATH)."""
    try:
        ctypes.CDLL(NVRTC_SONAME)
    except OSError:
        return False
    return True


def _wheel_nvrtc():
    """Full path of libnvrtc.so.12 in the nvidia-cuda-nvrtc-cu12 wheel, or ""."""
    try:
        import importlib.util
        spec = importlib.util.find_spec("nvidia.cuda_nvrtc")
    except (ImportError, ValueError):
        return ""
    for root in (spec.submodule_search_locations or []) if spec else []:
        lib = os.path.join(root, "lib", NVRTC_SONAME)
        if os.path.isfile(lib):
            return lib
    return ""


def _register_windows():
    global _handle
    lib = _torch_lib()
    if not lib:
        return ""
    try:
        _handle = os.add_dll_directory(lib)             # an extension's dependencies
    except OSError:
        return ""
    path = os.environ.get("PATH", "")                   # a plain LoadLibrary by name
    if lib.lower() not in path.lower().split(os.pathsep):
        os.environ["PATH"] = path + os.pathsep + lib if path else lib
    return lib


def _register_linux():
    global _handle
    if _system_nvrtc():
        return ""
    lib = _wheel_nvrtc()
    if not lib:
        return ""
    try:
        _handle = ctypes.CDLL(lib, mode=ctypes.RTLD_GLOBAL)
    except OSError:
        return ""
    return os.path.dirname(lib)


def register():
    """Make CUDA 12's NVRTC findable by CuPy (Windows: torch's folder; Linux:
    the nvidia-cuda-nvrtc-cu12 wheel); returns the folder registered, or ""."""
    global _done
    if _done:
        return ""
    if os.name == "nt":
        _done = True
        return _register_windows()
    if sys.platform.startswith("linux"):
        _done = True
        return _register_linux()
    return ""
