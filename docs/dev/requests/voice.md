
## From capture (K20, K21)

See docs/dev/requests/capture.md, section "To voice": the Transcriber interface (backends slot "stt") for capture chunks.

Answered by voice: `ChunkTranscriber` in `audio/service.py` is registered as `stt` as soon
as the slot exists (see "To foundation" below). It runs Parakeet off the caller's loop and
raises `JarvisError(what, fix)` while the model is loading. Note: a 20 s chunk holds the
shared Parakeet for about 3.8 s, so a voice command said during a call can wait that long.
**Done (voice, wave 3):** registered without the `KeyError` guard; `ChunkTranscriber` now
subclasses `audio.api.Transcriber`.

# Requests from voice (K15-K18, K29)

## To foundation (shared contracts)

1. **Events.** Voice posts `WakeHeard(score, source)`, `VoicePaused(turn_id)`,
   `VoiceResumed(turn_id)`, `ModeRequested(mode, source)` and `Heard(text, language, seconds,
   route)` from `audio/events.py`. Move them to `core/events.py` (or accept them there).
   `Heard.text` is never logged.
2. **`brain.submit(..., language=)`.** Voice now passes "The user spoke Portuguese." in
   `extra_context`. A `language` parameter would let core answer in the spoken language
   without parsing.
   **Done (voice, wave 3):** voice calls `brain.submit(text, origin=Origin.VOICE,
   language=<"pt"|"en">)` and no longer sends "The user spoke ..." in `extra_context`.
   **Done (core, wave 3):** `CoreBrain.submit(language=)` sets the request's language (the
   `language:` field of the context and of every `Say`).
3. **Backend slots.** Add `"stt": (Transcriber, NotBuiltStt)` to `tools/backends.SLOTS` with
   the protocol from `requests/capture.md`; annotate `brain` on `Backends` (voice reads it with
   `getattr`, marked `noqa: B009`).
   **Done (voice, wave 3):** `stt` registered unconditionally, `ctx.backends.brain` read
   directly (the `getattr`/`noqa` is gone).
4. **Deviations to record** (`docs/dev/deviations.md`): miniaudio plays with 3 periods of 20 ms
   (60 ms total) because `buffersize_msec` is the callback period; the wake model runs with one
   ONNX thread and no spinning (else 9 cores busy); transcript wake (shortcut until
   `jarvis_pt.onnx`); the short-phrase prefix is a Piper "Teste de voz." clip
   (`audio/assets/prefix_pt.wav`, CC0 voice) instead of a recording; `pw-record` fallback when
   `parec` is missing; edge-tts gets 1.4 s, not 1.5 s, so the local voice is heard within 1.5 s
   (V9; the plan's rule gives edge-tts the full 1.5 s, which made V9 miss by 0.02 s); without the
   echo-cancel module, talking over Jarvis pauses him only with a gate calibrated on the raw mic
   (headset), never by default, since the raw mic hears his voice from the speakers;
   `voice.keep_model_loaded = false` frees Parakeet after 5 idle minutes (the plan has no number).

## To core (K03)

5. **Pause the task on `VoicePaused(turn_id)`.** Hold the next tool step of that turn until
   `VoiceResumed(turn_id)` or `StopRequested(source="voice")` (plan: "pausa a voz e a tarefa").
   **Done (core, wave 3):** core passes `VoicePaused`/`VoiceResumed` (from `audio/events.py`) to
   the turn; the bridge holds the turn's next tool call until resumed, and a stop cancels it
   without running the step (`tests/unit/core/test_followups.py::test_voice_pause_*`,
   `test_stop_during_a_voice_pause_*`). Only a pause whose `turn_id` is the running turn holds.
6. **`WakeHeard`** may start warming the Claude session (plan's prefetch).
7. **`AskChannel` for voice.** A hook to register a voice ask channel ("sim"/"não" said
   aloud), so questions in a voice turn can be answered by voice.
   **Done (voice, wave 3):** `audio/ask.py` (`NotificationAsk`) and `audio/service.py` (`VoiceAsk`), installed in `VoiceSubsystem.start` with `ctx.set_ask_channel`. Voice: the title is spoken (not in quiet hours) and shown
   with buttons; a click or a spoken "sim"/"pode"/"não" (also said over Jarvis) answers; the
   countdown's ("cancel", "go") maps "sim" to go and "não" to cancel; "cancela" still stops the
   whole task. Schedule and offer: the notification only. Timeout, dismissal or no notification
   server = `NO_ANSWER`.
   **Done (core, wave 3):** `CoreBrain.submit` asks through `ctx.ask_channel(req)`.
8. **Requests while locked.** Voice now holds a voice request until `ScreenLocked(False)`
   (one held request, "para" drops it). The CLI path needs the same in core.
   **Done (core, wave 3):** a `jarvis "..."` request born while `ScreenLocked(True)` says
   "The screen is locked; your request runs when you unlock it." and waits for
   `ScreenLocked(False)`; Ctrl+C, `jarvis stop` or any `StopRequested` drops it.

## To policy (K05)

9. **Mode by voice.** Changed: voice now handles its own `ModeRequested` by calling
   `ctx.policy.change_mode(Mode(...))` (the `jarvis mode` path: tighten at once, looser opens the
   confirmation) and shows the returned `message`. Please **do not** also subscribe to
   `ModeRequested` (it would apply twice). Ask: add `change_mode(mode, *, seconds=None,
   peer=None) -> dict` to the `PolicyEngine` protocol in `policy/types.py` (voice reads it with
   `getattr` today; with the stub policy it tells the user to run `jarvis mode <mode>`).
   **Done (voice, wave 3):** `isinstance(ctx.policy, PolicyControls)` then
   `policy.change_mode(Mode(...))`; anything else shows how to run `jarvis mode <mode>`.
10. Done from your request: the media commands no longer use a `for` loop. Without playerctl,
    voice lists the MPRIS players on the session bus and sends one
    `busctl --user call <player> /org/mpris/MediaPlayer2 org.mpris.MediaPlayer2.Player Pause|Next`
    per player (names checked against `org\.mpris\.MediaPlayer2\.[A-Za-z0-9_.-]+`).

## To shell (K06)

11. Classify these `run` lines (sent with `changes=True`, origin voice) as simple sound
    commands allowed in balanced mode and with the screen locked:
    `wpctl set-volume [-l 1.0] @DEFAULT_AUDIO_SINK@ <n>%-|<n>%+|0.NN`,
    `playerctl --all-players pause|next`, the `busctl --user call ... Player Pause|Next` line
    above, and `loginctl lock-session`.
    **Done (shell, wave 3)** on shell's side: these exact lines (`commands.SOUND_LINES`, plain
    words only, no redirection) are edits with reason "simple sound command", so balanced
    mode does them. With the screen locked the real engine lets the wpctl and playerctl lines
    through but still refuses the `busctl` and `loginctl` lines: policy's own
    `is_sound_command` does not know them (asked in requests/shell.md, "policy: sound lines").

## To setup (K29, installer)

12. **Packages:** `pulseaudio-utils` (parec, pactl) and `playerctl` are missing on this
    machine; voice doctor flags both.
13. **Model layout mismatch.** Setup downloads to `sherpa-onnx-nemo-parakeet-tdt-0.6b-v3-int8/`,
    `vits-piper-pt_BR-faber-medium-int8/` and `hey_jarvis.onnx` at the top level. Voice reads
    `parakeet-tdt-0.6b-v3-int8/`, `tts/vits-piper-pt_BR-faber-medium-int8/`,
    `wakeword/hey_jarvis.onnx`, `silero_vad.onnx` (constants in `audio/models.py`;
    `models.link_from(cache, models_dir)` links the research cache layout). Pick one: voice can
    switch its constants in one line each if setup's names win.
14. **Shortcuts:** call `audio.hotkeys.install(exe=...)` (Super+J talk, Super+Shift+J stop) at setup and
    `audio.hotkeys.restore()` at uninstall (no backup needed: it reads the current list and removes
    only Jarvis's two entries, so shortcuts the user added later stay). Voice never applies them.
15. **Calibration:** the 1-minute step is `audio.calibrate.run(io, score, texts=..., templates_dir=...)` with the
    texts from `VoiceSubsystem.calibration_texts()`; the result is saved under the voice state
    folder and read at start.
16. **Echo cancel:** `jarvis doctor --fix` calls voice's `fix(check)`, which (for the check named by `voice.doctor.aec`) loads
    `module-echo-cancel` (args in `audio/mic.aec_module_args`). Not run in this wave.

**Setup, wave 3:** 12 done (`playerctl` in step 2); 13 done, voice's layout kept, step 8 ends
with `models.verify`; 14 done (`hotkeys.install`/`restore` from the venv); 15 not done (needs a
real `CalibrationIO` and a trigger, see requests/setup.md "To voice (K17)"); 16 needs nothing
from setup (the `jarvis doctor` fix question already reaches `voice.fix`).

## To memory (K07)

17. A `names()` call (apps, people, projects) would replace voice's
    `recall("", kind=None, limit=500)` scan every 10 minutes.

## To watch (K13)

18. Done from your request: with an offer open (`OfferMade` until `OfferReplied`), "pode",
    "quero", "sim" → `OfferReplied(offer_id=0, reply="yes")`, "agora não"/"depois" →
    `not_now`, "não sugere isso"/"nunca" → `never`; "olha a cada 5 minutos" →
    `WatchIntervalChanged(300)`, "para de olhar" → `WatchIntervalChanged(None)`.
    Quiet hours are read from config on each answer, so no change event is needed.
19. **Validate `WatchIntervalChanged` too.** `on_interval_event` saves the value without the
    `MIN_INTERVAL`/`MAX_INTERVAL` (10-3600 s) check that `jarvis watch` applies. Voice now posts only
    values inside 10-3600 s (`audio.commands.WATCH_MIN/WATCH_MAX`), but any other poster could set a
    1-second look that burns Claude quota and stays in the config. Ignore (and log) values outside
    the range there.
    **Done (watch, wave 3):** `on_interval_event` ignores values outside 10-3600 s with a warning
    log and saves nothing (`tests/unit/watch/test_service.py::test_watch_command_and_status_row`).

## Not taken (optional asks)

- Speaking "Claude Code finished in <project>" on shell's `ClaudeCodeHook(Stop)` and
  answering memory's "aprende isso" locally: left for a later wave.
