"""Voice model files: where they live, where they come from, and their sha256.

Layout under ``paths.models_dir`` (``~/.local/share/jarvis/models``)::

    silero_vad.onnx
    parakeet-tdt-0.6b-v3-int8/{encoder.int8.onnx, encoder.int8.weights, decoder.int8.onnx,
                               joiner.int8.onnx, tokens.txt, ort.config}
    wakeword/hey_jarvis.onnx        pretrained, English "hey jarvis"
    wakeword/jarvis_pt.onnx         Portuguese "Jarvis", trained once (scripts/train_wakeword.md)
    wakeword/templates/*.wav        plan B: 10 recordings of the user's own "Jarvis"
    tts/vits-piper-pt_BR-faber-medium-int8/   local fallback voice (V9)

The installer downloads them (K28). Hashes come from docs/dev/libraries-desktop-audio.md
(verified downloads). Plan 1158-1220 (quality), 2085-2219 (voice).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

PARAKEET_DIR = "parakeet-tdt-0.6b-v3-int8"
PIPER_DIR = "tts/vits-piper-pt_BR-faber-medium-int8"
WAKE_DIR = "wakeword"
RELEASE = "https://github.com/k2-fsa/sherpa-onnx/releases/download"


@dataclass(frozen=True)
class ModelFile:
    path: str  # relative to models_dir
    sha256: str
    source: str  # URL of the file or of the archive that holds it
    required: bool = True  # False: the voice works without it (PT wake model, local voice)


FILES: tuple[ModelFile, ...] = (
    ModelFile(
        "silero_vad.onnx",
        "9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6",
        f"{RELEASE}/asr-models/silero_vad.onnx",
    ),
    *(
        ModelFile(f"{PARAKEET_DIR}/{name}", digest, f"{RELEASE}/asr-models/sherpa-onnx-nemo-{PARAKEET_DIR}.tar.bz2")
        for name, digest in (
            ("encoder.int8.onnx", "d3b34b1c10a55f1346d8d7d9ab20e162ecda65dc128c3eb46cc80580d5e126ec"),
            ("encoder.int8.weights", "20ae5418d9d0a91e0ebe711d1c308dc01b63995aa7e46da42ab2b4e53106e98f"),
            ("decoder.int8.onnx", "0222a86147299d4dee90edf95b6d13827edb42ad8b7c9cf0b2582f030937c0b5"),
            ("joiner.int8.onnx", "cbd02f3696e9944970111fb439d9c3fd365a80374565f13f2b9c7007d253fc98"),
            ("tokens.txt", "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d"),  # gitleaks:allow
            ("ort.config", "50e7833bd35c72db4196a611dfa432ad0446a7c2fa06dbaa93b6d4ae2c864b14"),
        )
    ),
    ModelFile(
        f"{WAKE_DIR}/hey_jarvis.onnx",
        "8b554c50809888ac14f67fa21acc3bd85e58f5678ee4f2be5d0041f9a2e62843",
        "https://github.com/livekit/livekit-wakeword/releases/download/v2.2.0/hey_jarvis.onnx",
    ),
    *(
        ModelFile(
            f"{PIPER_DIR}/{name}", digest, f"{RELEASE}/tts-models/vits-piper-pt_BR-faber-medium-int8.tar.bz2", False
        )
        for name, digest in (
            ("pt_BR-faber-medium.onnx", "ee093c2dff254412682496508241ff50ade0cd356288cce1ee1617532fa9fd63"),
            ("tokens.txt", "2619c1a9de1bcf928162f40c583caf39368cfd6b2340c7bcad51dc634411ec36"),  # gitleaks:allow
        )
    ),
)

#: Trained once on Colab (scripts/train_wakeword.md); the file ships in the repository and
#: its sha256 is pinned here in the same commit. Until then no file at this path is loaded.
PT_WAKE_MODEL = f"{WAKE_DIR}/jarvis_pt.onnx"
PT_WAKE_SHA256 = ""
TEMPLATES_DIR = f"{WAKE_DIR}/templates"
ASSETS = Path(__file__).parent / "assets"
#: "Teste de voz." in the local pt_BR voice (CC0 dataset), put before short phrases (plan 2136).
PREFIX_WAV = ASSETS / "prefix_pt.wav"
PREFIX_TEXT = "Teste de voz."


@dataclass(frozen=True)
class Check:
    file: ModelFile
    ok: bool
    problem: str = ""  # "missing" | "wrong sha256"


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def _stamp_file(models_dir: Path) -> Path:
    return models_dir / ".verified.json"


def verify(models_dir: Path, *, files: tuple[ModelFile, ...] = FILES) -> list[Check]:
    """Hash every model file. A file whose size and mtime match the last good hash is not
    hashed again (the encoder weights are 611 MB, about 1.5 s to hash)."""
    stamp_path = _stamp_file(models_dir)
    try:
        stamps: dict[str, list[float]] = json.loads(stamp_path.read_text())
    except (OSError, ValueError):
        stamps = {}
    out: list[Check] = []
    changed = False
    for f in files:
        p = models_dir / f.path
        try:
            st = p.stat()
        except OSError:
            out.append(Check(f, False, "missing"))
            continue
        key = [st.st_size, st.st_mtime]
        if stamps.get(f.path) == key:
            out.append(Check(f, True))
            continue
        good = sha256(p) == f.sha256
        out.append(Check(f, good, "" if good else "wrong sha256"))
        if good:
            stamps[f.path] = key
            changed = True
    if changed:
        with contextlib.suppress(OSError):
            stamp_path.write_text(json.dumps(stamps))
    return out


def pt_wake_ok(models_dir: Path, *, pinned: str | None = None) -> bool:
    """True when the Portuguese wake model is there and matches its pinned sha256. A file
    without a pinned hash, or with another hash, is never loaded."""
    pinned = PT_WAKE_SHA256 if pinned is None else pinned
    path = models_dir / PT_WAKE_MODEL
    return bool(pinned) and path.is_file() and sha256(path) == pinned


def missing_required(checks: list[Check]) -> list[Check]:
    return [c for c in checks if not c.ok and c.file.required]


def link_from(cache: Path, models_dir: Path) -> list[str]:
    """Development helper: symlink an already downloaded set (the research cache layout)
    into ``models_dir``. Returns the relative paths linked. The installer downloads instead."""
    layout = {
        "silero_vad.onnx": cache / "models" / "silero_vad.onnx",
        f"{WAKE_DIR}/hey_jarvis.onnx": cache / "models" / "hey_jarvis.onnx",
        PARAKEET_DIR: cache / f"sherpa-onnx-nemo-{PARAKEET_DIR}",
        PIPER_DIR: cache / "tts" / "vits-piper-pt_BR-faber-medium-int8",
    }
    linked: list[str] = []
    for rel, src in layout.items():
        dest = models_dir / rel
        if not src.exists() or dest.exists():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(src, dest)
        linked.append(rel)
    return linked
