#!/usr/bin/env bash
# Train the Portuguese "Jarvis" wake word (see scripts/train_wakeword.md).
# Meant for Google Colab with a GPU. Needs LIVEKIT_URL, LIVEKIT_API_KEY and
# LIVEKIT_API_SECRET in the environment; they are never printed.
set -euo pipefail

for var in LIVEKIT_URL LIVEKIT_API_KEY LIVEKIT_API_SECRET; do
    if [[ -z "${!var:-}" ]]; then
        echo "Missing $var. Set it from Colab's secrets panel first (see scripts/train_wakeword.md)." >&2
        exit 2
    fi
done

if ! command -v livekit-wakeword >/dev/null; then
    pip install -q uv
    uv tool install --python 3.13 "livekit-wakeword[train]==2.2.0"
    export PATH="$HOME/.local/bin:$PATH"
fi

# The plan's commands, exactly.
livekit-wakeword setup --wakeword "jarvis" --language pt --say "djárvis" --eval \
  --hard-negative "já vi" --hard-negative "já viste" --hard-negative "jardim"
livekit-wakeword train --wakeword "jarvis" --type standard

livekit-wakeword eval --type standard --model jarvis.onnx --json
cp jarvis.onnx jarvis_pt.onnx
ls -l jarvis_pt.onnx
sha256sum jarvis_pt.onnx
echo "Copy jarvis_pt.onnx to ~/.local/share/jarvis/models/wakeword/ and pin its sha256 in audio/models.py."
