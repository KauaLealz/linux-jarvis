# Training the Portuguese "Jarvis" wake word

The pretrained detector (`hey_jarvis.onnx`) only knows the English "Hey Jarvis". The
Portuguese "Jarvis" (said "Djárvis") is trained once, on Google Colab, with a LiveKit
account that generates the training voices (plan, "Treinar o nome"). The result is a
file of about 7 MB that goes into the repository and is installed as
`~/.local/share/jarvis/models/wakeword/jarvis_pt.onnx`.

Until that file exists, Jarvis finds the Portuguese name from the transcription of short
phrases (research: 11 of 18 calls, no false alarm in 30 phrases), and `jarvis doctor`
says so.

## What you need

- A Google account for Colab, with a GPU runtime (Runtime > Change runtime type > T4 GPU).
- A LiveKit Cloud project: `LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`.
  The default setup generates 1,650 clips, about US$1.60 of LiveKit Inference, which the
  free US$2.50 credit covers.
- About 4 GB of downloads on the first run (done by `setup`).

Keep the three LiveKit values in Colab's secrets panel (the key icon), never in the
notebook text.

## Steps (one Colab cell each)

```sh
# 1. Python 3.13 tool install with the training extra (torch, torchaudio, ...)
pip install -q uv
uv tool install --python 3.13 "livekit-wakeword[train]==2.2.0"
```

```python
# 2. Credentials from Colab secrets into the environment (not printed)
import os
from google.colab import userdata

for k in ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET"):
    os.environ[k] = userdata.get(k)
```

```sh
# 3. The plan's commands, exactly
livekit-wakeword setup --wakeword "jarvis" --language pt --say "djárvis" --eval \
  --hard-negative "já vi" --hard-negative "já viste" --hard-negative "jardim"
livekit-wakeword train --wakeword "jarvis" --type standard
```

```sh
# 4. Check it, then download it
livekit-wakeword eval --type standard --model jarvis.onnx --json
ls -l jarvis.onnx && sha256sum jarvis.onnx
```

`scripts/train_wakeword.sh` runs steps 1, 3 and 4 in one go when the three variables are
already set.

## Installing the result

1. Rename `jarvis.onnx` to `jarvis_pt.onnx` and put it in
   `~/.local/share/jarvis/models/wakeword/`.
2. Put its sha256 in `PT_WAKE_SHA256` in `src/linux_jarvis/audio/models.py` in the same commit.
   Without a matching hash Jarvis ignores the file and finds the name by transcription.
3. `jarvis quit && jarvis`, then `jarvis doctor`: the line "“Jarvis” said the Portuguese
   way" turns into a check mark.

## Plan B: 10 recordings of your own voice

If the trained model misses your voice, record yourself saying "Jarvis" 10 times (16 kHz
mono WAV, about one second each) into `~/.local/share/jarvis/models/wakeword/templates/`.
The voice calibration already saves its five name calls there. Jarvis then compares every
phrase start with those recordings and confirms with the transcription (research: 16 of
18 calls, 1 false alarm in 90 checks, for a speaker who says "Djárvis").
