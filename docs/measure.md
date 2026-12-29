# The measurement kit (K01, version 0.0)

You run this kit once, on your own PC. It measures what only your PC can tell: your
voice and microphone, the echo from your speakers, how fast Claude answers with your
login, Edge TTS on your internet, Gmail, Calendar and Meet in your browser, the apps you
use, and how much memory and processor Jarvis uses. You get one number for each line of
the 2-second time budget (plan 1597-1621), a pass or fail against its target, and the
plan's fallback for each line that fails. Those numbers decide what changes before the
0.1 build.

## Before you start

- The microphone you always use, and a headset for step 3.
- Gmail open in your browser and logged in, Google Calendar, and a Meet test call
  (a call with only you in it).
- Claude Code logged in (`claude`), and `claude-agent-acp` installed by the installer, or
  `JARVIS_ACP_ADAPTER=/path/to/claude-agent-acp`.
- The voice models from the installer. Before you install, you can point
  `JARVIS_RESEARCH_CACHE` at the research download instead.
- For step 9, start Jarvis with the voice on (`jarvis`).

Check what is missing first. The dry run records, sends, reads and saves nothing:

```sh
uv run python -m scripts.measure --dry-run
```

## Run it

```sh
uv run python -m scripts.measure
```

Each step says what it will do and waits for you. Press **Enter** to start it, **Esc** to
skip it, and **q** to stop the kit. When you stop, everything measured so far is still
saved. If you only want some steps, use `--only stt,claude`, and `--skip weight` leaves a
step out. A second run on the same day updates only the rows it measured, so you can run
`--only weight` later.

| Step | What you do | What it measures | Default size |
|---|---|---|---|
| `wake` | Call "Jarvis", "Ei, Jarvis" or "Hey Jarvis", then talk without the name | Calls answered (target 19 of 20); false alarms per hour | 20 calls, 10 min (`--calls`, `--talk-minutes`) |
| `stt` | Read the phrases shown on screen | Word error; commands recognized; end of speech; wait for the transcription | 20 requests, 10 commands (`--requests`, `--commands`) |
| `echo` | Say "Para" over him, once on the speakers and once with the headset | Time until he pauses (target 0.5 s); pauses when nobody talked; whether what you said was understood | 2 takes |
| `claude` | Nothing | Time to Claude's first whole sentence, for sonnet and haiku; the ACP round trip | 20 per model (`--claude`, `--models`) |
| `tts` | Nothing | Time until Edge TTS sends the first audio | 20 sentences (`--tts`) |
| `context` | Nothing | Memory search time, on a private copy of your memory | 20 searches |
| `web` | Bring Gmail (inbox, then one message), Calendar and Meet to the front | Time of one read, and the number of elements | 3 reads each (`--reads`) |
| `apps` | Bring Firefox (Snap), VS Code, Slack and a Flatpak app to the front | Whether the app can be read, and its number of elements | 3 reads each |
| `weight` | Keep working with Jarvis on | Peak memory (target 1.5 GB); processor use (target 5% of one core) | 60 min (`--weight-minutes`) |

`--count N` sets the calls, requests, commands, Claude prompts and TTS sentences all to N.
The `claude` step uses `N x models` requests of your Claude plan, 40 by default.

## What it keeps, and what it never does

- Reading windows goes through Jarvis's own `look` tool, with a policy that allows only
  reads. Nothing is clicked, typed or sent. An app or site that `apps.toml` blocks stays
  blocked. `apps.toml` is only read, never written.
- Only numbers are saved: times, element counts, scores and errors. No window text, no
  audio, and nothing from the free-talk part. The transcripts of the phrases you read are
  printed on screen so you can see the errors, but they are not saved.
- The memory search runs on a temporary copy of your memory. The copy is deleted at the end.
- Results go to `~/.local/state/jarvis/measure-<date>.json` and `.md`.

## Simulate (for developers)

```sh
uv run python -m scripts.measure --simulate
```

This runs every step with no hardware, no network and no Claude plan usage:

- the recordings from `tests/audio/make_fixtures.py` stand in for the microphone;
- the fake ACP adapter (`tests/unit/core/fake_adapter.py`) stands in for Claude;
- a fake desktop stands in for the windows, read through the same `look` tool;
- the local Piper voice stands in for edge-tts;
- the kit's own process stands in for jarvisd in the weight step.

It writes `measure-<date>-simulate.*`, which never mixes with the real numbers.

## How each budget line is measured

| Line | Measured as |
|---|---|
| End of speech | From the last loud block of your voice to the voice loop's end mark (Silero and `vad.Endpointer`). It uses the requests, because those are the phrases that go to Claude. The detail also shows the commands. |
| Transcription | Parakeet starts at 0.15 s of silence, as in the voice loop. The number is the part of the decode left after the pause ends. |
| Context | `MemoryCore.context` on the copy of your memory. The window is read when the name is heard (plan 1598), so its read time is in the `web` and `apps` rows. |
| ACP | Round trip of a small call (quota status) on the same connection Claude's prompts use. |
| Claude | From sending the prompt (with the real context block) to the first sentence that `core.stream` cuts. A one-sentence answer counts at the end of the turn, which is when Jarvis would speak it. |
| Synthesize and play | Edge TTS first audio plus the time to start playing. That start time is measured in the echo step; when the echo step did not run, the plan's 0.17 s is used. |

Targets the plan does not give a number for are marked "assumed" in the report: 10% word
error for requests, and 9 of 10 commands recognized.
