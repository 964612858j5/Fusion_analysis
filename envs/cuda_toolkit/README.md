# cuda_toolkit — the CUDA 12.1 parts CuPy needs, made by the installer

CuPy (`cupy-cuda12x`, GPU background correction) compiles its kernels with
NVRTC and the CUDA headers. torch brings its own CUDA libraries, CuPy does
not: on a machine without a CUDA toolkit it may find no NVRTC and Step0
falls back to the CPU. `core/cuda_dlls.py` loads NVRTC from the
`nvidia-cuda-nvrtc-cu12` wheel first; when CUDA still does not work,
`scripts/install_block01.sh` asks the user and, on yes, installs this small
toolkit (about 130 MB, no administrator rights) into
`<root>/cuda/cuda12.1-<lock8>` and records it in `.block01/install.env`:

* `CUDA_PATH=<prefix>/targets/x86_64-linux` (the headers CuPy compiles with);
* only when that alone is not enough, `LD_LIBRARY_PATH` gets
  `<prefix>/targets/x86_64-linux/lib` in front: CUDA's own libraries only
  (cudart, NVRTC), never `<prefix>/lib` (it also holds libstdc++) and never
  `stubs`.

A later run of the installer finds and reuses it without asking. To take
it away: remove that one prefix and its `.owner` file, then run the
installer again (it writes the record without it).

* `conda-linux-64.lock` — explicit conda part, conda-forge only:
  `cuda-version=12.1 cuda-nvrtc cuda-nvrtc-dev cuda-cudart cuda-cudart-dev
  cuda-cccl` (12.1, the CUDA of the environment's torch `+cu121` and
  `nvidia-*-cu12` wheels). Rebuilt with
  `micromamba create -p TMP -c conda-forge --override-channels <those specs>`
  and `micromamba env export -p TMP --explicit --md5`.

A broken or too old NVIDIA driver (CUDA 12.1 needs 525.60.13 or newer) is not
repaired: it needs an administrator and a reboot. The installer says why,
what runs on the CPU meanwhile, and what to do.
