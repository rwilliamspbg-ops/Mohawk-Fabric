#!/usr/bin/env bash
# Build a llama.cpp checkout with the LoRA-to-GGUF converter and llama-server.
# Pinned commit/flags so the FL real gate is reproducible on a clean host.
set -euo pipefail

LLAMA_SRC="${1:-${LLAMA_SRC:-$HOME/.local/llama/src}}"
LLAMA_COMMIT="${LLAMA_COMMIT:-7f6ead1}"  # llama.cpp commit used by the real FL gate

if [ ! -d "$LLAMA_SRC/.git" ]; then
  echo "fl-llama-build: cloning llama.cpp into $LLAMA_SRC" >&2
  git clone https://github.com/ggml-org/llama.cpp "$LLAMA_SRC"
fi

git -C "$LLAMA_SRC" fetch --tags --force
git -C "$LLAMA_SRC" checkout --detach "$LLAMA_COMMIT"

cmake -S "$LLAMA_SRC" -B "$LLAMA_SRC/build" \
  -DGGML_CUDA=OFF -DGGML_NATIVE=ON -DGGML_OPENMP=ON
cmake --build "$LLAMA_SRC/build" -j"$(nproc)" --config Release

test -x "$LLAMA_SRC/build/bin/llama-server"
test -f "$LLAMA_SRC/convert_lora_to_gguf.py"
echo "fl-llama-build: OK ($LLAMA_SRC @ $LLAMA_COMMIT, llama-server + converter present)"