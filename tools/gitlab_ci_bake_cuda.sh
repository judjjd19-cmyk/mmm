#!/usr/bin/env bash
set -euo pipefail
cd "$CI_PROJECT_DIR"
case "$MMM_CUDA_ARCH" in 75|80|89) ;; *) echo 'Unsupported CUDA architecture' >&2; exit 2;; esac
SOURCE_REF="$(python3 tools/gitlab_ci_bake.py native-source-ref)"
git init --quiet /tmp/mmm-llama-source
git -C /tmp/mmm-llama-source remote add origin https://github.com/ggml-org/llama.cpp.git
git -C /tmp/mmm-llama-source fetch --quiet --depth 1 origin "$SOURCE_REF"
git -C /tmp/mmm-llama-source checkout --quiet --detach FETCH_HEAD
test "$(git -C /tmp/mmm-llama-source rev-parse HEAD)" = "$SOURCE_REF"
# Build against CUDA driver stubs on CPU-only GitLab runners, never package stubs.
stub_dir=/usr/local/cuda/lib64/stubs
test -f "$stub_dir/libcuda.so"
ln -sf libcuda.so "$stub_dir/libcuda.so.1"
cmake -S /tmp/mmm-llama-source -B /tmp/mmm-llama-source/build -G Ninja \
  -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=ON -DGGML_CUDA=ON \
  -DGGML_CUDA_GRAPHS=ON -DGGML_CUDA_CCCL_VERSION=v3.2.0 \
  -DGGML_CUDA_FA=ON -DGGML_CUDA_FA_ALL_QUANTS=OFF \
  -DGGML_LTO=ON "-DCMAKE_CUDA_ARCHITECTURES=$MMM_CUDA_ARCH" \
  -DCMAKE_EXE_LINKER_FLAGS="-Wl,-rpath-link,/usr/local/cuda/lib64/stubs -L/usr/local/cuda/lib64/stubs" \
  -DCMAKE_SHARED_LINKER_FLAGS="-Wl,-rpath-link,/usr/local/cuda/lib64/stubs -L/usr/local/cuda/lib64/stubs" \
  -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF \
  -DLLAMA_BUILD_APP=OFF -DLLAMA_BUILD_UI=OFF \
  -DLLAMA_BUILD_TOOLS=ON -DLLAMA_BUILD_SERVER=ON -DLLAMA_CURL=OFF
cmake --build /tmp/mmm-llama-source/build --target llama-server -j 2
# Ensure no runtime dependency accidentally embeds the link-only stub path.
test -x /tmp/mmm-llama-source/build/bin/llama-server
cuda_so="$(find /tmp/mmm-llama-source/build/bin -maxdepth 1 -name 'libggml-cuda.so.*' -type f | sort | head -n 1)"
test -n "$cuda_so"
readelf -d "$cuda_so" | grep -F 'Shared library: [libcuda.so.1]'
if readelf -d /tmp/mmm-llama-source/build/bin/llama-server | grep -F '/usr/local/cuda/lib64/stubs'; then exit 1; fi
if readelf -d "$cuda_so" | grep -F '/usr/local/cuda/lib64/stubs'; then exit 1; fi
python3 tools/gitlab_ci_bake.py native /tmp/mmm-llama-source "$MMM_CUDA_ARCH"
