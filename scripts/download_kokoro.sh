#!/usr/bin/env sh
# Download the Kokoro-82M narrator (Apache-2.0) and verify it.
# Usage: scripts/download_kokoro.sh [DIR]   (default ./models/kokoro)
set -eu
DIR="${1:-./models/kokoro}"
BASE=https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0
mkdir -p "$DIR"
curl -fsSL -o "$DIR/kokoro-v1.0.onnx" "$BASE/kokoro-v1.0.onnx"
curl -fsSL -o "$DIR/voices-v1.0.bin" "$BASE/voices-v1.0.bin"
cd "$DIR"
printf '%s  %s\n%s  %s\n' \
  7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5 kokoro-v1.0.onnx \
  bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d voices-v1.0.bin | sha256sum -c -
