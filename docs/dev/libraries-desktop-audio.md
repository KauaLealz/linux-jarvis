# Desktop and audio libraries: verified APIs

Verified on 2026-12-28 on the target machine: Ubuntu 26.04, GNOME Shell 50.1 on Wayland, Python
3.14.4 (`/usr/bin/python3`, system PyGObject), Intel i7-13620H (16 threads), 15 GB RAM.
Scratch venv: `/tmp/jarvis-research-da/.venv` (`uv venv --system-site-packages`). Probe scripts are
in `/tmp/jarvis-research-da/` (gone after reboot). Models were downloaded to
`~/.cache/jarvis-research-da/` (714 MB, safe to delete) because `/tmp` is a RAM-backed tmpfs.

Labels used below:

- **Verified**: ran on this machine.
- **Source**: read in the pinned package's code, its docs, or D-Bus introspection, but not run.
- **Unverified**: a claim nobody has checked yet, with the reason.

Safety notes: nothing in these probes touched the microphone, played audio, injected input,
changed GSettings or installed a GNOME extension. The headless GNOME runs (section 15) used a
private session bus, a private stand-in for the system bus and temporary XDG dirs. The user's
`~/.config/dconf/user` timestamp did not change.

## Pinned versions and Python 3.14 wheels

| Piece | Version | Wheel on cp314 | Notes |
|---|---|---|---|
| sherpa-onnx | 1.13.8 | `cp314-manylinux_2_17_x86_64` + `sherpa-onnx-core` py3 | Newest is 2.0.4 (2026-12-09). The plan stays on 1.13 |
| livekit-wakeword | 2.2.0 | `py3-none-any` | Pulls `onnxruntime` 1.32.0 (cp314 wheel) and numpy 2.6.0 |
| edge-tts | 7.4.3 | py3 | aiohttp 3.14.5 |
| stream2sentence | 1.2.1 | py3 | Default tokenizer needs no extras |
| miniaudio | 1.73 | `cp314-manylinux_2_24/2_28` | |
| pulsectl-asyncio | 1.3.2 | py3 | Uses pulsectl 24.12.0 |
| libtmux | 0.70.0 | py3 | Needs the `tmux` binary, which is **not installed yet** |
| APScheduler | 3.11.4 | py3 | With SQLAlchemy 2.1.10 |
| desktop-notifier | 6.3.0 | py3 | Uses dbus-fast 5.2.0 (cp314 wheel) |
| dbus-fast | 5.2.0 | cp314 | For portal and Window Calls calls without GTK |
| Atspi (gi) | 2.60.4 | system | `gir1.2-atspi-2.0` |
| AyatanaAppIndicator3 (gi) | 0.5.94 (apt candidate) | system | **Not installed**. Only `libayatana-appindicator3-1` is present |
| tmux / parec / espeak-ng / gitleaks | 3.6a / 17.0 / 1.52.0 / 8.16.0 (apt candidates) | | **Not installed** when this was written |

Every Python package installed from a wheel; nothing was built from source.

---

## 1. sherpa-onnx 1.13.8: Silero VAD + Parakeet TDT v3

### Model downloads (verified sha256)

| File | URL | Size | sha256 |
|---|---|---|---|
| `silero_vad.onnx` | `https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx` | 643,854 | `9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6` |
| `sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8.tar.bz2` | `https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8.tar.bz2` | 488,140,948 | `45894326b0394a80b928be7f80dad937e94275acd0ebbd8de356c95f4d539f9d` |
| inside: `encoder.int8.onnx` (42 MB) | | | `d3b34b1c10a55f1346d8d7d9ab20e162ecda65dc128c3eb46cc80580d5e126ec` |
| inside: `encoder.int8.weights` (611 MB) | | | `20ae5418d9d0a91e0ebe711d1c308dc01b63995aa7e46da42ab2b4e53106e98f` |
| inside: `decoder.int8.onnx` (12 MB) | | | `0222a86147299d4dee90edf95b6d13827edb42ad8b7c9cf0b2582f030937c0b5` |
| inside: `joiner.int8.onnx` (6.4 MB) | | | `cbd02f3696e9944970111fb439d9c3fd365a80374565f13f2b9c7007d253fc98` |
| inside: `tokens.txt` | | | `d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d` |

The release also has `silero_vad_v4.onnx`, `silero_vad_v5.onnx` and `silero_vad.int8.onnx`. These
tests used only `silero_vad.onnx`.

Gotcha: the encoder now ships with an **external weights file** (`encoder.int8.weights`) and an
`ort.config` (`session.disable_prepacking=1`). Keep every file in the same directory, and hash all
of them, not only the `.onnx` files.

### Verified snippet (VAD in 32 ms blocks, then offline decode)

```python
import sherpa_onnx, numpy as np
D = "~/.cache/.../sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8"  # expanded path
rec = sherpa_onnx.OfflineRecognizer.from_transducer(
    encoder=f"{D}/encoder.int8.onnx", decoder=f"{D}/decoder.int8.onnx",
    joiner=f"{D}/joiner.int8.onnx", tokens=f"{D}/tokens.txt",
    model_type="nemo_transducer", num_threads=4, decoding_method="greedy_search")

cfg = sherpa_onnx.VadModelConfig()
cfg.silero_vad.model = "silero_vad.onnx"
cfg.silero_vad.threshold = 0.5
cfg.silero_vad.min_silence_duration = 0.4    # 0.8 for long dictation
cfg.silero_vad.min_speech_duration = 0.25
cfg.silero_vad.window_size = 512             # 32 ms at 16 kHz, same as the parec block
cfg.silero_vad.max_speech_duration = 20
cfg.sample_rate = 16000
vad = sherpa_onnx.VoiceActivityDetector(cfg, buffer_size_in_seconds=30)

for block in blocks_of_512_float32:          # float32 in [-1, 1]
    vad.accept_waveform(block)
    while not vad.empty():
        seg = vad.front                       # .start (samples), .samples
        s = rec.create_stream(); s.accept_waveform(16000, np.asarray(seg.samples, np.float32))
        rec.decode_stream(s); print(s.result.text)
        vad.pop()
# vad.flush() at end of stream; vad.reset() between utterances
```

Other members: `VoiceActivityDetector.is_speech_detected()`, `current_segment`, `CircularBuffer`
(for the 2 s pre-roll), and `TenVadModelConfig` as an alternative VAD.

### Measured (verified)

The test audio was generated with edge-tts (pt-BR Antonio and en-GB Ryan), decoded to 16 kHz mono,
and padded with 0.5 s of silence before and 1 s after.

| What | Result |
|---|---|
| Load, page cache warm | 1.82 s (2 threads), 2.05 s (4 threads), 3.58 s (1 thread) |
| RSS after load | 652–665 MB |
| Peak RSS while decoding | 787 MB on 5 s of audio, **982 MB on 20 s** (the plan's "about 0.9 GB" holds for 20 s segments) |
| Decode a 4.7 s sentence | 1 thread: 0.93–0.95 s · 4 threads: 0.46–0.63 s · 2 threads: 0.77 s for a 3.8 s VAD segment |
| Decode 20 s (4 threads) | 1.19 s |
| Decode a short segment (0.5–1 s) | 90–140 ms |
| VAD CPU | 5.1 ms per second of audio, +20 MB RSS |
| Accuracy | "Jarvis, abre o editor de texto e escreve uma lista de compras." came back exactly. So did "Teste de voz." and "Voice test" |
| Short-phrase language bug | "Pausa." cut by the VAD to **0.49 s → "Pause"** (wrong language). The same word with 1.4 s of silence around it came back as "Pausa." |
| The plan's prefix trick | A recorded pt-BR phrase + 0.2 s gap + the short phrase came back as "Teste de voz. Pausa." in 0.28 s with 4 threads. **The trick works** |

Gotchas:
- `result.lang` is empty for Parakeet, so no language ID comes back with the text.
- The plan's 1.6–22 s load range is about a cold disk. A warm cache loads in about 2 s.
- The VAD trims tight. Short commands lose the context Parakeet uses to pick the language, so
  consider keeping about 0.3 s of pre-roll from the circular buffer as well as the prefix trick.

### Local Portuguese TTS for the V9 fallback (verified)

The VITS/Piper pt_BR voices run on sherpa-onnx 1.13.8. They come from the `tts-models` release:
`https://github.com/k2-fsa/sherpa-onnx/releases/download/tts-models/<name>.tar.bz2`.

| Model (int8) | Archive sha256 | Load | Extra RSS | 3.6 s sentence generated in | RTF (real-time factor, 2 threads) |
|---|---|---|---|---|---|
| `vits-piper-pt_BR-faber-medium-int8` (21 MB) | `dbc8b1d7d729fd417ea78a350ed35696c928770ac93513d3f507bd4e88eee3fd` | 1.98 s | ~225 MB (includes first ORT init) | 838 ms | 0.236 |
| `vits-piper-pt_BR-cadu-medium-int8` (21 MB) | `78f1caf0a74cc6cb8dedaff87affd232ee653d5b0394d4cf4d2e97ecbfa5ff3d` | 1.24 s | ~38 MB | 970 ms | 0.256 |

To check that the speech was clear, the output went back through Parakeet. Both voices came back
word for word: "Não consegui falar com o serviço de voz. Estou usando a voz local."

```python
d = ".../vits-piper-pt_BR-faber-medium-int8"
tts = sherpa_onnx.OfflineTts(sherpa_onnx.OfflineTtsConfig(
    model=sherpa_onnx.OfflineTtsModelConfig(
        vits=sherpa_onnx.OfflineTtsVitsModelConfig(model=f"{d}/pt_BR-faber-medium.onnx",
             tokens=f"{d}/tokens.txt", data_dir=f"{d}/espeak-ng-data"),
        num_threads=2),
    max_num_sentences=1))
audio = tts.generate(text, sid=0, speed=1.0)   # audio.samples (float), audio.sample_rate == 22050
```

Gotchas: the progress callback fires once per sentence, so the first audio arrives only after the
whole sentence is generated (about 0.25 × its length). Feed one sentence at a time from
stream2sentence. Each archive bundles its own `espeak-ng-data`, so the system `espeak-ng` is not
needed.

Other options in the release, none tested: `pt_BR-jeff-medium`, `pt_BR-miro-high`,
`pt_BR-dii-high`, `pt_BR-edresson-low`, the `pt_PT-*` voices, `kokoro-int8-multi-lang-v1_0/v1_1`
(132–147 MB, Portuguese quality unknown), `supertonic-3`. Plain `espeak-ng` (1.52.0, not installed)
is the smallest fallback but sounds robotic. Piper faber or cadu is the better V9 voice. The plan
says 2.0 broke the Portuguese voices; that was not re-checked on 2.0.4.

---

## 2. livekit-wakeword 2.2.0

### Pretrained "hey jarvis": exists (verified)

GitHub release `livekit/livekit-wakeword` v2.2.0 (2026-12-16) has `hey_jarvis.onnx`
(7,406,177 bytes, sha256 `8b554c50809888ac14f67fa21acc3bd85e58f5678ee4f2be5d0041f9a2e62843`) and
`hey_jarvis_micro.tflite`. Download it with
`gh release download v2.2.0 -R livekit/livekit-wakeword -p hey_jarvis.onnx`. The README gives it
a bench score of 0.914 and a default threshold of 0.5. It says the model gives 0.5–2.5 false
alarms per hour on conversational speech.

### API (source + verified)

```python
from livekit.wakeword import WakeWordModel
m = WakeWordModel(models=["hey_jarvis.onnx"])   # sample_rate=16000 by default; other rates are resampled
score = m.predict(block_int16_or_float)["hey_jarvis"]  # any length; returns the max over the completed 80 ms steps
m.reset()                                        # after a detection; returns to the warmed-up state
```

The model runs one step per 80 ms (`FRAME_SAMPLES=1280`) and buffers the remainder internally, so
32 ms parec blocks are fine. The state warms up on 2 s of silence at load. `.tflite` (micro)
models are rejected in Python. `WakeWordListener` needs PyAudio, so it is not usable here: feed
`predict()` from parec instead.

Measured: load 0.18 s, CPU 17–19 ms per second of audio. Scores on edge-tts audio, so smoke tests
only and not a measure of accuracy:

| Clip | Max score |
|---|---|
| "Hey Jarvis." (en-GB Ryan) | 0.531 |
| "Jarvis, que horas são?" (pt-BR Antonio) | 0.037 |
| Other Portuguese sentences | 0.002–0.052 |

This confirms the plan: the stock model needs the English "hey jarvis", and a bare Portuguese
"Jarvis" does not fire it. The plan's thresholds of 0.95 to answer and 0.5–0.95 to confirm are far
above what synthetic speech scored. Calibrate them on the user's voice.

### Train CLI (source: `livekit/wakeword_train/cli.py`)

The plan's command is valid as written:
`setup --wakeword "jarvis" --language pt --say "djárvis" --eval --hard-negative ... ; train --wakeword "jarvis" --type standard`.

- `setup` flags: `-w/--wakeword`, `--config`, `-l/--language` (ISO 639-1), `--plan build|ship|scale`
  (TTS concurrency 5/20/50), `--concurrency`, `--clips N` (multiple of the defaults), `--eval`,
  `--pronounce WORD=ARPABET` (English only), `--say` (non-English: spell it the way it sounds),
  `--hard-negative` (repeatable), `-y/--yes`, `--preview`.
- `train` flags: `--type standard|micro`, `--steps`, `-o/--out`. `eval` takes `--type`, `--model`,
  `--media` and `--json`. `listen` takes model paths and `--threshold 0.5`.
- Training needs the `[train]` extra (torch, torchaudio and others) and Python 3.12+. The README
  installs it with `uv tool install --python 3.13`. It also needs a CUDA GPU, Apple silicon or
  Colab; LiveKit Cloud credentials (`LIVEKIT_URL`, `LIVEKIT_API_KEY`, `LIVEKIT_API_SECRET`); and a
  one-time download of about 4 GB. The default setup generates 1,650 clips, which cost about $1.60
  of LiveKit Inference and is covered by the free $2.50 of credit. The output file is named after
  the phrase (`jarvis.onnx`); set `model_name` in the YAML to change it.
- Non-English phrases get no automatic hard negatives, so pass your own, as the plan does.

---

## 3. edge-tts 7.4.3 (verified, with real synthesis)

```python
c = edge_tts.Communicate(text, "pt-BR-AntonioNeural", rate="+0%", volume="+0%", pitch="+0Hz",
                         boundary="SentenceBoundary", connect_timeout=10, receive_timeout=60,
                         max_retries=2, retry_delay=1.0)
async for chunk in c.stream():
    if chunk["type"] == "audio": feed(chunk["data"])       # MP3 bytes
    # other chunk types: "SentenceBoundary" / "WordBoundary" with offset and duration
```

The output is MP3 at 24 kHz, 48 kbps, mono.

| Request | Time to first audio byte | Total |
|---|---|---|
| "Teste de voz." Antonio (2 runs) | 863 ms, 814 ms | 1.28 s, 1.06 s |
| "Voice test." Ryan | 943 ms | 1.24 s |
| 63-character pt sentence | — | 7.85 s once (slow outlier) |

Gotchas:
- The first try at that 63-character sentence failed with
  `edge_tts.exceptions.ConnectionClosedBeforeAudio` (close code 1006). A retry 5 s later worked.
  Plan for transient failures and keep the plan's 1.5 s switch to the local voice. The 7.85 s
  outlier shows the total time also varies a lot.
- **`en-GB-RyanNeural` is missing from `list_voices()`**, which lists only Hollie and Oliver for
  en-GB, yet synthesis with Ryan still works. Microsoft may drop it. Fall back to
  `en-GB-OliverNeural`, and don't check voices against `list_voices()`.
- `pt-BR-AntonioNeural` is listed (Male).

## 4. stream2sentence 1.2.1 (verified)

```python
for s in stream2sentence.generate_sentences(token_iter, tokenizer="rule-based", language="pt",
        minimum_sentence_length=8, minimum_first_fragment_length=8,
        quick_yield_single_sentence_fragment=True, never_split_numbers=True):
    speak(s)
# async version: generate_sentences_async(async_iter, ...)
```

Measured with 10 ms per token:

- With these options, the first fragment "Claro. Abri o editor de texto e escrevi a lista:" came
  out at 103 ms. With the defaults, the first whole sentence came out at 176 ms.
- "2.5" was not split.
- "Claro." (6 letters) joins the next fragment because of the 8-character minimum.

Gotcha: `tokenizer="nltk"` and `"stanza"` need the `stream2sentence[nltk]` or `[stanza]` extras.
Without them, the call raises `ModuleNotFoundError`. The default `"rule-based"` needs nothing.

## 5. miniaudio 1.73 (verified with the NULL backend, so no sound)

```python
pcm = miniaudio.decode(mp3_bytes, output_format=miniaudio.SampleFormat.SIGNED16,
                       nchannels=1, sample_rate=24000).samples   # array('h')
def gen():
    required = yield b""                     # prime
    pos = 0
    while pos < len(pcm) and not stop.is_set():
        chunk = pcm[pos:pos + required]; pos += required
        required = yield chunk
dev = miniaudio.PlaybackDevice(output_format=miniaudio.SampleFormat.SIGNED16, nchannels=1,
        sample_rate=24000, buffersize_msec=60, app_name="jarvis")   # backends=[...] optional
g = gen(); next(g); dev.start(g)
dev.stop(); dev.close()                       # immediate stop
```

Measured:

- Decoding a 28 KB MP3 (4.7 s of audio) took 2.7 ms. So decode each edge-tts sentence whole; no
  streaming MP3 decoder is needed.
- With `Backend.NULL`, `dev.stop()` returned in under 0.1 ms. A generator that only checks a stop
  flag noticed it 44 ms later with a 60 ms buffer. To stop within 30 ms, call `dev.stop()` and
  don't wait for the buffer to drain.
- `PlaybackDevice` defaults to `buffersize_msec=200`, so set 60 explicitly.
- Enumerating devices with `miniaudio.Devices(backends=[Backend.PULSEAUDIO]).get_playbacks()`
  works here. That is read-only.

Unverified: how quickly real PulseAudio-on-PipeWire output goes silent after `stop()`, because
that would mean playing audio. Set `app_name` so jarvisd can recognise, and skip ducking, its own
sink-input in pulsectl.

## 6. pulsectl-asyncio 1.3.2: detect a call (verified read-only)

The server reports "PulseAudio (on PipeWire 1.6.2)", protocol 15.0.0.

```python
async with pulsectl_asyncio.PulseAsync("jarvis") as pulse:
    for si in await pulse.sink_input_list():     # apps playing
        cl = await pulse.client_info(si.client)
        pid = cl.proplist.get("pipewire.sec.pid")          # host pid, works for Flatpak
        app = cl.proplist.get("pipewire.access.portal.app_id") or si.proplist.get("application.name")
    so = await pulse.source_output_list()          # apps recording (mic open)
    async for ev in pulse.subscribe_events(pulsectl.PulseEventMaskEnum.sink_input,
                                           pulsectl.PulseEventMaskEnum.source_output):
        ev.facility, ev.t, ev.index                # t: new / change / remove
```

How to spot a call:

1. Keep a map from index to (pid, app), filled on `new` events. On `remove` the object is already
   gone, so the map is the only record.
2. The same pid with a `source_output` and a `sink_input` for more than 1.2 s is a call.

Gotchas seen here:
- **Flatpak apps** (Spotify): the sink-input proplist has no `application.process.id`. The client
  has `application.process.id = "4"`, which is the pid inside the sandbox. Use the client's
  `pipewire.sec.pid` (host pid) and `pipewire.access.portal.app_id` (`com.spotify.Client`)
  instead.
- A `speech-dispatcher-dummy` sink-input is always present. Ignore it, and Jarvis's own streams.
  GNOME's volume meters ("Peak detect") also open source-outputs (source: known behaviour, not seen
  here).
- Ducking calls exist: `sink_input_volume_set`, `sink_input_mute`, `module_load(name, args)` and
  `module_unload(idx)`.

### parec --monitor-stream (source; parec not installed)

```
parec --monitor-stream=<sink-input index> --property=node.dont-reconnect=true \
      --format=s16le --rate=16000 --channels=1 --client-name=jarvis --raw
```

`<sink-input index>` is pulsectl's `si.index`. `pw-record` and `pw-cat` are already installed. A
native option without the PulseAudio tools would be `pw-record --target <object.serial> --rate
16000 --channels 1 --format s16 -`. That is unverified: it needs a real capture.

## 7. PipeWire echo cancel (source: docs and the module binary; nothing loaded)

The pieces are present: `/usr/lib/x86_64-linux-gnu/pipewire-0.3/libpipewire-module-echo-cancel.so`
and the AEC engines `spa-0.2/aec/libspa-aec-webrtc.so` and `libspa-aec-null.so`.

There are two ways to create the AEC source the plan mentions, and both end when Jarvis ends:

1. **Through pipewire-pulse, at runtime, with no config file.** Recommended. The argument names
   below come from the module's help string:
   ```python
   idx = await pulse.module_load("module-echo-cancel",
       "source_name=jarvis_aec_source sink_name=jarvis_aec_sink "
       f"source_master={mic_source} sink_master={speaker_sink} "
       "aec_method=webrtc rate=16000 channels=1")
   ...
   await pulse.module_unload(idx)
   ```
   The other arguments are `source_properties`, `sink_properties`, `channel_map` and `aec_args`.
2. **The native module inside a child `pipewire -c jarvis-aec.conf` process.** Use
   `context.modules = [{ name = libpipewire-module-echo-cancel args = { capture.props = {...}
   source.props = { node.name = "jarvis_aec_source" } sink.props = {...} playback.props = {...}
   monitor.mode = false } }]`. Killing the child removes the nodes.

Gotcha: the AEC removes only audio that goes **through its sink**. Point the miniaudio TTS output
at `jarvis_aec_sink`, or use the native `monitor.mode = true`, which reads the default sink's
monitor so every app's audio is cancelled. That second path is unverified. Both options are
unverified on this machine: loading a module would change the user's live audio graph.

---

## 8. Atspi through PyGObject (verified live read-only, and in headless GNOME)

```python
import gi; gi.require_version("Atspi", "2.0"); from gi.repository import Atspi
Atspi.set_timeout(800, 15000)          # module-level: method timeout ms, startup timeout ms
desk = Atspi.get_desktop(0)
apps = [desk.get_child_at_index(i) for i in range(desk.get_child_count())]
app.get_name(), app.get_process_id(), app.get_toolkit_name(), app.get_toolkit_version()

def walk(root, cap=900):                # visible elements only, iterative, capped
    out, stack = [], [root]
    while stack and len(out) < cap:
        o = stack.pop()
        if o is None: continue
        try:
            if o is not root and not o.get_state_set().contains(Atspi.StateType.SHOWING): continue
            out.append(o)
            stack.extend(o.get_child_at_index(k) for k in range(o.get_child_count() - 1, -1, -1))
        except GLib.Error: pass        # dead or slow app: skip
    return out

win.clear_cache()                       # or clear_cache_single(); set_cache_mask(Atspi.Cache.*)
e.get_interfaces()                      # ['Accessible','Action','Component','EditableText','Text']
Atspi.Action.do_action(e, 0); Atspi.Action.get_action_name(e, i); Atspi.Action.get_n_actions(e)
Atspi.Text.get_text(e, 0, -1)
Atspi.EditableText.set_text_contents(e, "texto")
Atspi.EditableText.insert_text(e, pos, text, len(text.encode()))   # length is in BYTES
e.get_state_set().contains(Atspi.StateType.FOCUSED | EDITABLE | ACTIVE | VISIBLE ...)
lst = Atspi.EventListener.new(cb); lst.register("object:text-changed")  # needs a GLib main loop
```

Measured in headless GNOME (gnome-calculator and gnome-text-editor, GTK 4.22.4):

| What | Result |
|---|---|
| Walk the calculator | 104 visible elements in 35–57 ms |
| Walk the editor | 82 visible elements |
| `do_action` per call | 0.1–0.2 ms. It returns before the effect lands: 7 + 2 = was read back as "9" 0.5 s later |
| `set_text_contents` | Worked |
| Events in 2 s | `children-changed` and `state-changed:showing` (lots), `text-changed:insert`, `property-change:accessible-name` |
| `window:*` events from GTK4 | **None**. This confirms the plan's 2 s window-list poll |

Gotchas:
- `e.get_text_iface().get_text(0, n)` raises `TypeError`, because it resolves to the deprecated
  `Accessible.get_text`. Always call the interface functions unbound, as `Atspi.Text.get_text(e, ...)`.
- `insert_text` takes its length **in UTF-8 bytes**. Passing the character count of
  "Olá do Jarvis ^~ ç" dropped the final "ç".
- `get_action_name` gives a DeprecationWarning, but Atspi 2.60 has no `Atspi.Action.get_name`.
  Keep `get_action_name` or use `get_localized_name`.
- `Atspi.set_timeout` is global; there is no per-app timeout. Its first argument is the 0.8 s
  limit the plan wants.
- Live session (read-only): 10 apps (gnome-shell, GTK3 helpers, gjs, Chromium, Google Chrome and
  two Electron apps). **Firefox is absent**, because toolkit-accessibility is false. Every
  Chromium-based app shows only its `frame`, two elements in total. There were harmless
  `dbind-WARNING` messages about stale at-spi2 sockets.

### Waking Chrome and Chromium accessibility (verified in headless GNOME, Google Chrome)

Each case launched a fresh Chrome with a temporary profile and checked the tree after 4 s and 8 s:

| How | Result |
|---|---|
| No flag, any number of tree walks | 2 elements |
| Set `org.a11y.Status.ScreenReaderEnabled=true` at runtime | 2 elements |
| Set `IsEnabled=true` before launch | 2 elements |
| `ACCESSIBILITY_ENABLED=1` in the environment | 2 elements |
| GSettings `toolkit-accessibility=true` or `screen-reader-enabled=true` before launch (isolated dconf) | 2 elements |
| **`--force-renderer-accessibility`** | **38 elements**, with the page's button and entry visible after 4 s |

So the only wake-up that worked here is launching Chrome, Chromium or Electron apps with
`--force-renderer-accessibility`, for example through a `.desktop` override. The plan's "a read
request wakes it" did not reproduce. Manually enabling it in `chrome://accessibility` was not
tested.

## 9. Window Calls extension (source; not installed)

- Repository `ickyicky/window-calls`. `metadata.json` says version 1.18, UUID
  `window-calls@domandoman.xyz`, and shell-version 45–51.
- On extensions.gnome.org it is pk 4724. For shell 50 the site serves version 22,
  `version_tag 78642`.
- D-Bus: destination `org.gnome.Shell`, path `/org/gnome/Shell/Extensions/Windows`, interface
  `org.gnome.Shell.Extensions.Windows`.
- Methods: `List() → s` (JSON) and, all taking a window id `u`: `Details → s`, `GetTitle → s`,
  `GetFrameRect → s`, `GetFrameBounds → s`, `MoveToWorkspace(u,u)`, `MoveResize(u,i,i,u,u)`,
  `Resize(u,u,u)`, `Move(u,i,i)`, `MakeFullscreen`, `Maximize`, `Minimize`, `Unmaximize`,
  `Unminimize`, `Activate`, `Close`, `MakeAbove`, `UnmakeAbove`.
- `List` fields: `wm_class`, `wm_class_instance`, `title`, `pid`, `id`, `frame_type`,
  `window_type`, `width`, `height`, `x`, `y`, `focus`, `fullscreen`, `in_current_workspace`,
  `workspace`. `Details` adds `maximized`, `monitor`, `role`, `canclose/canmaximize/canminimize`,
  `area*` and the frame rectangle.
- Call it as `gdbus call --session --dest org.gnome.Shell --object-path
  /org/gnome/Shell/Extensions/Windows --method org.gnome.Shell.Extensions.Windows.List`.
- Security gotcha: the extension never checks who is calling. Any process on the session bus can
  list and **close** windows, so Jarvis's sandboxed shell must not have the session bus.
- Unverified on this machine, because installing extensions is off limits. It could be tested in
  the isolated headless session (section 15) by unpacking it into its temporary `XDG_DATA_HOME`,
  if the user agrees.

## 10. XDG desktop portal: RemoteDesktop, ScreenCast and Screenshot (introspection only; no session started)

Here: xdg-desktop-portal 1.21.1 with xdg-desktop-portal-gnome 50.0.

| Interface | Version | Properties |
|---|---|---|
| RemoteDesktop | 2 | `AvailableDeviceTypes=7` |
| ScreenCast | 5 | sources 7, cursor modes 7 |
| Screenshot | 2 | |
| InputCapture | 1 | |
| Clipboard | 1 | |

RemoteDesktop methods: `CreateSession`, `SelectDevices`, `Start`, `NotifyPointerMotion`,
`NotifyPointerMotionAbsolute(o, a{sv}, u stream, d x, d y)`, `NotifyPointerButton(o, a{sv}, i
button, u state)`, `NotifyPointerAxis`, `NotifyPointerAxisDiscrete`, `NotifyKeyboardKeycode`,
`NotifyKeyboardKeysym(o, a{sv}, i keysym, u state)`, `NotifyTouch*` and `ConnectToEIS → h`.

The flow, from the flatpak/xdg-desktop-portal XML docs:

1. `CreateSession({handle_token, session_handle_token})`.
2. `SelectDevices(session, {types: 3 (keyboard|pointer), persist_mode: u 2, restore_token: s})`.
3. `ScreenCast.SelectSources(session, {types: 1 (monitor)})` on the **same session**.
   `NotifyPointerMotionAbsolute` needs a stream node id, and only ScreenCast provides one.
4. Optionally, `Clipboard.RequestClipboard(session, {})` **before** Start.
5. `Start(session, "", {handle_token})`.

Every call returns a Request path. Subscribe to
`/org/freedesktop/portal/desktop/request/<sender_without_colon_dots_as_underscores>/<token>`
`Response(u code, a{sv} results)` before making the call. The Start results carry `devices`,
`clipboard_enabled`, `streams` `a(ua{sv})` and `restore_token`.

`persist_mode`: 0 = do not persist, 1 = while the app runs, 2 = until revoked. The restore token
works **once**. Save the new token from each Start response. If restoring fails, the portal shows
the dialog again.

ScreenCast v5 still uses the node id. The `pipewire-serial` property arrives in v6, which this
machine does not have.

Screenshot: `Screenshot("", {handle_token, interactive: false, modal: false})` → `Response` with
`uri` (a file://). That captures the **whole screen**, so crop it to the window using Window Calls
`GetFrameRect`. The portal cannot capture a single window without the interactive dialog.

Python: use dbus-fast (`MessageBus().connect()`, `bus.introspect(...)`,
`get_proxy_object(...).get_interface(...)`, `Variant('u', 2)`) or `Gio.DBusProxy`.

Unverified: whether GNOME shows a permission prompt for the first non-interactive screenshot from
an unsandboxed app, and how persist_mode=2 behaves for a host (non-Flatpak) app. Both need a real
session on the user's desktop.

## 11. desktop-notifier 6.3.0 (API verified; buttons sent inside headless GNOME)

```python
from desktop_notifier import DesktopNotifier, Button, Urgency
n = DesktopNotifier(app_name="Jarvis")
nid = await n.send(title="Jarvis", message="...", urgency=Urgency.Critical,
                   buttons=[Button(title="Quero", on_pressed=on_yes), Button(title="Agora não", on_pressed=on_no)],
                   on_clicked=..., on_dismissed=..., timeout=-1)
await n.get_capabilities(); await n.get_current_notifications(); await n.clear(nid)
```

- Live GNOME 50.1 server (read-only calls): spec 1.2, capabilities `actions`, `body`,
  `body-markup`, `icon-static`, `persistence`, `sound`.
- In the isolated shell, `get_capabilities()` returned BUTTONS, URGENCY, ON_CLICKED, ON_DISMISSED,
  TIMEOUT, SOUND and others, and `send()` returned an id.
- Unverified: whether the `on_pressed` callback fires, because the headless session has no input.
  Callbacks run only while the asyncio loop runs and the `DesktopNotifier` object stays alive.
- Known, unverified: GNOME ignores the expire timeout, and Critical notifications stay until the
  user dismisses them.

## 12. AppIndicator for the tray (source; the gir packages are not installed)

The Ubuntu AppIndicators extension is enabled and ACTIVE (shell-version 45–50). Its menu client
speaks **only `com.canonical.dbusmenu`**: `dbusMenu.js` contains no `org.gtk.Menus` code.

- Use `gir1.2-ayatanaappindicator3-0.1` (0.5.94):
  `gi.require_version("AyatanaAppIndicator3","0.1")`,
  `AyatanaAppIndicator3.Indicator.new(id, icon, IndicatorCategory.APPLICATION_STATUS)`,
  `set_status(ACTIVE)`, `set_menu(Gtk.Menu)`. It needs **GTK 3** and a GTK main loop, so run it in
  its own small process or thread. Don't mix it with GTK4.
- `gir1.2-ayatanaappindicatorglib-2.0` (2.0.1) is a GLib-only rewrite that uses `Gio.Menu` and
  `Gio.SimpleActionGroup` exported as `org.gtk.Menus` (`Indicator.new(id, icon, category)`;
  upstream example `simple-client-python.py`). Its menu will probably **not** show in GNOME's
  extension. Unverified.
- No GTK at all: implement StatusNotifierItem plus `com.canonical.dbusmenu` with dbus-fast. About
  200 lines, unverified.

## 13. libtmux 0.70.0 (API from the package; tmux not installed, nothing ran)

```python
srv = libtmux.Server(socket_name="jarvis")            # same as tmux -L jarvis; also timeout=, tmux_bin=
sess = srv.new_session(session_name="t1", start_directory=cwd, window_command=None,
                       environment={...}, x=200, y=50)
pane = sess.active_window.active_pane
pane.send_keys("make test", enter=True, literal=True)  # suppress_history=, reset=
lines = pane.capture_pane(start=-200, join_wrapped=True, trim_trailing=True)
srv.set_hook("pane-died", 'run-shell "jarvis hook pane-died #{pane_id} #{pane_dead_status}"')
srv.wait_for("done-t1")                                 # blocks until something runs `tmux -L jarvis wait-for -S done-t1`
```

Driving it by events instead of polling: libtmux has **no public event API**. Its `ControlMode` is
`libtmux._internal` and exists for tests. Use one of these:

1. **Control mode.** Run `tmux -L jarvis -C attach -t <session>` as an asyncio subprocess and
   parse the `%output %<pane> <octal-escaped>`, `%window-close`, `%sessions-changed`, `%exit` and
   `%subscription-changed` notifications. Subscribe to pane state with `refresh-client -B
   'state:%*:#{pane_current_command}|#{pane_dead}|#{pane_dead_status}'`, which reports at most
   once a second.
2. **Hooks and signals.** Set `remain-on-exit on` and a `pane-died` / `pane-exited` hook that calls
   `run-shell` to send a message to jarvisd's socket. For each command, append
   `; tmux -L jarvis wait-for -S done-<id>`.

Gotcha: the OSC 133 hooks (`pane-command-finished`, `pane-command-started`, `pane-shell-prompt`)
are **tmux 3.8+** (tmux CHANGES "3.7c to 3.8"). Ubuntu's candidate is **3.6a**, so don't design
around them.

## 14. APScheduler 3.11.4 + SQLAlchemyJobStore (verified: missed reminders run at boot)

```python
from apscheduler.schedulers.asyncio import AsyncIOScheduler   # BackgroundScheduler was used in the test
from apscheduler.jobstores.sqlalchemy import SQLAlchemyJobStore
from apscheduler.events import EVENT_JOB_MISSED, EVENT_JOB_EXECUTED
s = AsyncIOScheduler(jobstores={"default": SQLAlchemyJobStore(url="sqlite:///~/.local/share/jarvis/jobs.db")},
                     job_defaults={"misfire_grace_time": None, "coalesce": True, "max_instances": 1},
                     timezone="America/Sao_Paulo")
s.add_listener(on_event, EVENT_JOB_MISSED | EVENT_JOB_EXECUTED)
s.add_job("jarvis.reminders:fire", "date", run_date=when, args=[reminder_id], id=f"rem-{reminder_id}",
          replace_existing=True)
s.start()
```

Test: the job was added for now + 2 s, the process stopped before it fired, and a new process
started 5 s later:

- The `misfire_grace_time=None` job **fired at boot**.
- A job with `misfire_grace_time=1` raised `EVENT_JOB_MISSED` ("missed by 0:00:03.3") and was
  deleted.
- No jobs remained afterwards.

Gotchas:
- The 3.x default `misfire_grace_time` is 1 s, so without `None` a reboot silently drops reminders.
- A missed `date` job is removed from the store, so tell the user from the MISSED listener.
- Jobs are pickled. Pass an importable `"module:function"` with plain arguments, never a lambda or
  a bound method.

## 15. Headless GNOME for desktop tests (verified: works on this machine)

There is no `mutter` binary, but `gnome-shell --headless` works. Script used, at
`/tmp/jarvis-research-da/headless/run.sh`:

```bash
H=$(mktemp -d); mkdir -p $H/{run,config,data,cache,state}; chmod 700 $H/run
unset DISPLAY WAYLAND_DISPLAY DBUS_SESSION_BUS_ADDRESS AT_SPI_BUS_ADDRESS PULSE_SERVER PIPEWIRE_REMOTE \
      SESSION_MANAGER XDG_SESSION_TYPE XDG_CURRENT_DESKTOP XDG_SESSION_DESKTOP
export XDG_RUNTIME_DIR=$H/run XDG_CONFIG_HOME=$H/config XDG_DATA_HOME=$H/data \
       XDG_CACHE_HOME=$H/cache XDG_STATE_HOME=$H/state
export GSETTINGS_BACKEND=memory   # or dconf: XDG_CONFIG_HOME already isolates the dconf db
# empty private bus standing in for the SYSTEM bus (no logind/GDM/NetworkManager)
dbus-daemon --session --address=unix:path=$H/run/sysbus --nofork --nopidfile & SYSBUS=$!
export DBUS_SYSTEM_BUS_ADDRESS=unix:path=$H/run/sysbus
dbus-run-session -- bash -c '
  gnome-shell --headless --wayland --no-x11 --wayland-display=jarvis-test-0 \
              --virtual-monitor 1280x800 > '"$H"'/shell.log 2>&1 & SHELL=$!
  until [ -S "$XDG_RUNTIME_DIR/jarvis-test-0" ]; do sleep 0.1; done
  export WAYLAND_DISPLAY=jarvis-test-0
  "$@"                                  # e.g. python test.py, which launches gnome-calculator
  kill $SHELL; wait $SHELL' bash "$@"
kill $SYSBUS
```

Measured:

- The Wayland socket appeared after 300 ms. gnome-calculator and gnome-text-editor showed up in
  the at-spi tree 3.8 s after launch. A full test run took about 20 s.
- The at-spi bus and registry start by D-Bus activation on the private bus. Nothing extra is
  needed.
- No processes were left over (checked with `pgrep`).

Isolation findings, each of which mattered:
- **Without the stand-in system bus**, gnome-shell logged "Registering session with GDM",
  "Registering display with GDM" and "Will monitor session 2", which is the user's real logind
  session. With the empty private bus it logs ServiceUnknown errors and runs fine.
- With `DBUS_SYSTEM_BUS_ADDRESS` pointing at a path that does not exist, the shell starts but apps
  never appear in the tree after 20 s. Use an empty bus, not a missing one.
- `GSETTINGS_BACKEND=memory` is per process, so one process cannot change a setting for another.
  When a test needs shared settings (a11y keys, for example), use the dconf backend with the
  temporary `XDG_CONFIG_HOME`. The user's `~/.config/dconf/user` stayed untouched; its mtime is
  16:00, before every run.
- The shell also activates evolution-data-server, goa-daemon, ibus and xdg-desktop-portal (gtk
  fallback; no PipeWire, so no screencast) on the private bus, all under the temporary dirs.
- There is no input path to real devices. The `--debug-control` flag exists, but was not tried.

Unverified: CI without a GPU. "Obtained a high priority EGL context" here means it used the
Intel GPU through EGL, and a llvmpipe fallback was not tested.

## Unverified claims, collected

- Real-device stop latency for miniaudio; the parec and pw-record captures; loading the echo-cancel
  module. All three would use the user's live audio.
- Window Calls on GNOME 50 (not installed); the portal permission prompts and how persist_mode=2
  behaves for a host app.
- The desktop-notifier button callback; the AyatanaAppIndicator3 and Glib variants (gir not
  installed); libtmux and tmux behaviour (tmux not installed).
- The Chrome wake-up by "read request" from the plan (did not reproduce). Only
  `--force-renderer-accessibility` is proven.
- Wake-word accuracy and thresholds on a real voice; Parakeet accuracy on real microphone audio.
- Whether sherpa-onnx 2.0.x broke the pt TTS voices (the plan says so; not re-checked).
