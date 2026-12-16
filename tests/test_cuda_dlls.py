"""`core/cuda_dlls.register`: CUDA 12's NVRTC made findable for CuPy before
CuPy is first used -- torch's `lib` folder on Windows (plan W1b), the
nvidia-cuda-nvrtc-cu12 wheel on Linux; nothing elsewhere."""
import ctypes
import importlib.util
import os
import sys

import pytest

from block01.core import cuda_dlls

linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux only")


@pytest.mark.skipif(os.name == "nt" or sys.platform.startswith("linux"),
                    reason="the no-op off Windows and Linux")
def test_nothing_happens_elsewhere(monkeypatch):
    monkeypatch.setattr(cuda_dlls, "_done", False)
    path = os.environ.get("PATH", "")
    assert cuda_dlls.register() == ""
    assert os.environ.get("PATH", "") == path


def test_torch_lib_is_found_without_importing_torch():
    if importlib.util.find_spec("torch") is None:
        pytest.skip("no torch")
    was_imported = "torch" in sys.modules
    lib = cuda_dlls._torch_lib()
    assert lib and os.path.isdir(lib) and os.path.basename(lib) == "lib"
    assert ("torch" in sys.modules) == was_imported


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_windows_registers_torch_lib_once(monkeypatch):
    if importlib.util.find_spec("torch") is None:
        pytest.skip("no torch")
    monkeypatch.setattr(cuda_dlls, "_done", False)
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    lib = cuda_dlls.register()
    assert lib and lib.lower() in os.environ["PATH"].lower()
    assert cuda_dlls.register() == ""                       # the second call: nothing


@linux_only
def test_linux_leaves_a_system_nvrtc_alone(monkeypatch):
    monkeypatch.setattr(cuda_dlls, "_done", False)
    monkeypatch.setattr(cuda_dlls, "_system_nvrtc", lambda: True)
    monkeypatch.setattr(cuda_dlls, "_wheel_nvrtc", lambda: pytest.fail("the wheel was looked up"))
    assert cuda_dlls.register() == ""


@linux_only
def test_linux_without_the_wheel_does_nothing(monkeypatch):
    monkeypatch.setattr(cuda_dlls, "_done", False)
    monkeypatch.setattr(cuda_dlls, "_system_nvrtc", lambda: False)
    monkeypatch.setattr(cuda_dlls, "_wheel_nvrtc", lambda: "")
    assert cuda_dlls.register() == ""


@linux_only
def test_linux_loads_the_wheel_nvrtc_once(monkeypatch):
    lib = cuda_dlls._wheel_nvrtc()
    if not lib:
        pytest.skip("no nvidia-cuda-nvrtc-cu12 wheel")
    assert os.path.basename(lib) == cuda_dlls.NVRTC_SONAME
    assert os.path.dirname(lib).endswith(os.path.join("cuda_nvrtc", "lib"))
    monkeypatch.setattr(cuda_dlls, "_done", False)
    monkeypatch.setattr(cuda_dlls, "_system_nvrtc", lambda: False)
    assert cuda_dlls.register() == os.path.dirname(lib)
    ctypes.CDLL(cuda_dlls.NVRTC_SONAME)                     # now found by name, as CuPy asks
    assert cuda_dlls.register() == ""                       # the second call: nothing
