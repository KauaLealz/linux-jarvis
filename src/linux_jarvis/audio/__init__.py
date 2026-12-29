"""Audio: microphone, wake word, speech-to-text, speech, direct commands (K15-K18, K29; V1-V9).

Plan 574-634 and 2085-2219. Runs on the audio thread (DaemonContext.audio_loop).

* mic.py        parec on the raw and the echo-cancelled source, 32 ms blocks, 2 s ring buffer,
                Bluetooth mic only in calls, echo-cancel module arguments (K15)
* vad.py        Silero in sherpa-onnx, adaptive end of speech 0.4 / 0.8 s (K15)
* stt.py        Parakeet v3, early start after 0.15 s, Portuguese prefix retry, language (K15, V2)
* names.py      names from memory fix the transcription (K15)
* wake.py       livekit-wakeword 0.95 / 0.5 with transcription check; plan-B templates (K16, V1)
* tts.py        edge-tts + stream2sentence + miniaudio, local Piper voice, beep (K17, K29; V3, V7, V9)
* bargein.py    talking over Jarvis pauses, then cancel / resume / next request (K17, V5)
* pipeline.py   the voice loop: idle, listening, working, follow-up 8 s (K15-K18; V4)
* commands.py   direct commands by sound, run through tools.call("run") (K18, V6)
* quiet.py      quiet hours: answers in writing (K18, V8)
* ducking.py    other apps quieter while a request runs, not in calls
* hotkeys.py    Super+J / Super+Shift+J GNOME shortcuts, for the installer (K18)
* calibrate.py  one-minute echo and name calibration (K17)
* models.py     model files, sha256, layout; assets/prefix_pt.wav
* events.py     WakeHeard, VoicePaused, VoiceResumed, ModeRequested, Heard
* ask.py        questions as a notification with buttons (schedule, offer; voice adds speech) (I5)
* service.py    the "voice" subsystem: talk command, events, status, doctor, ask channels

Owner: voice. The capture/ subpackage (app audio for ``listen``) is owned by capture.
api.py is the shared contract (owner: foundation, K02).
"""
