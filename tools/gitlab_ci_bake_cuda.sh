#!/usr/bin/env bash
set -euo pipefail
cd "$CI_PROJECT_DIR"
case "$MMM_CUDA_ARCH" in 75|80|89) ;; *) echo 'Unsupported CUDA architecture' >&2; exit 2;; esac
SOURCE_REF=d81235049384534c167caea52b85a694f6103d14
git init --quiet /tmp/mmm-llama-source
git -C /tmp/mmm-llama-source remote add origin https://github.com/ggml-org/llama.cpp.git
git -C /tmp/mmm-llama-source fetch --quiet --depth 1 origin "$SOURCE_REF"
git -C /tmp/mmm-llama-source checkout --quiet --detach FETCH_HEAD
test "$(git -C /tmp/mmm-llama-source rev-parse HEAD)" = "$SOURCE_REF"
cmake -S /tmp/mmm-llama-source -B /tmp/mmm-llama-source/build -G Ninja \
  -DCMAKE_BUILD_TYPE=Release -DGGML_CUDA=ON \
  -DGGML_CUDA_GRAPHS=ON -DGGML_CUDA_CUB_3DOT2=ON \
  -DGGML_CUDA_FA=ON -DGGML_CUDA_FA_ALL_QUANTS=OFF \
  -DGGML_LTO=ON "-DCMAKE_CUDA_ARCHITECTURES=$MMM_CUDA_ARCH" \
  -DLLAMA_BUILD_TESTS=OFF -DLLAMA_BUILD_EXAMPLES=OFF \
  -DLLAMA_BUILD_APP=OFF -DLLAMA_BUILD_UI=OFF \
  -DLLAMA_BUILD_TOOLS=ON -DLLAMA_BUILD_SERVER=ON
cmake --build /tmp/mmm-llama-source/build --target llama-server -j 2
python3 tools/gitlab_ci_bake.py native /tmp/mmm-llama-source "$MMM_CUDA_ARCH"
