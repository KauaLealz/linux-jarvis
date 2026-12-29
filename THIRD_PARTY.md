# Third-party notices

linux-jarvis's own code is MIT (see [LICENSE](LICENSE)). Everything below keeps its own
license. This repository does not include any of the dependencies or models; `uv` and
`packaging/install.sh` download them from their sources. The two exceptions that are in
the repository are listed first.

These notes are a survey, not legal advice.

## Files in this repository that are not MIT

| File | Origin | License |
|---|---|---|
| `packaging/apparmor/jarvis-bwrap` | A renamed copy of Ubuntu's `bwrap-userns-restrict` AppArmor profile (apparmor 5.0) | GPL-2.0 |
| `src/linux_jarvis/audio/assets/prefix_pt.wav` | “Teste de voz.” spoken by the Piper pt_BR “faber” voice | recorded as CC0 in `audio/models.py`; confirm against the voice's model card before release |

## Projects that inspired the design

The design borrows these ideas. Code reused from any of them keeps its original notice in
the file that holds it.

| Part | Repository | License | What we took |
|---|---|---|---|
| Seeing and driving apps | [vercel-labs/agent-desktop](https://github.com/vercel-labs/agent-desktop) | Apache-2.0 | The numbered list of elements |
| Apps on Linux | [agent-sh/computer-use-linux](https://github.com/agent-sh/computer-use-linux) | MIT | How to wake up Chrome's accessibility |
| Screen agent | [simular-ai/Agent-S](https://github.com/simular-ai/Agent-S) | Apache-2.0 | Checking past experience before acting |
| Looking at the screen on its own | [GeneralUserModels/gum](https://github.com/GeneralUserModels/gum) | MIT | Understanding what you are doing, and measuring confidence before suggesting |
| Getting better with use | [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent) | MIT | Short memory with a fixed limit, and routines it refines itself |
| Personal assistant | [openclaw/openclaw](https://github.com/openclaw/openclaw) | MIT | Memory in text files, tidied in the background |
| Meetings | [Zackriya-Solutions/meetily](https://github.com/Zackriya-Solutions/meetily) | MIT | Microphone and computer sound on separate tracks |
| Names in Meet | [vivek-nexus/transcriptonic](https://github.com/vivek-nexus/transcriptonic) | MIT | Where the name and the text sit in the captions |
| Voice conversation | [pipecat-ai/pipecat](https://github.com/pipecat-ai/pipecat) | BSD-2-Clause | Interruptions and turn taking |

## Python dependencies

Direct dependencies from `pyproject.toml`, with the license in each package's metadata at
the version in `uv.lock`. Transitive packages are listed in `uv.lock`; each carries its
own license in its metadata.

| Package | Version | License |
|---|---|---|
| agent-client-protocol | 1.2.0 | Apache-2.0 |
| mcp | 2.4.1 | MIT |
| sherpa-onnx, sherpa-onnx-core | 1.13.8 | Apache-2.0 (see the espeak-ng note below) |
| livekit-wakeword | 2.2.0 | Apache-2.0 |
| edge-tts | 7.4.3 | LGPL-3.0-only AND MIT |
| stream2sentence | 1.2.1 | Apache-2.0 |
| miniaudio | 1.73 | MIT |
| pulsectl-asyncio (and pulsectl) | 1.3.2 | MIT |
| apscheduler | 3.11.4 | MIT |
| sqlalchemy | 2.1.10 | MIT |
| typer | 0.30.2 | MIT |
| rich | 15.0.0 | MIT |
| textual | 8.2.8 | MIT |
| desktop-notifier | 6.3.0 | MIT |
| keyring | 25.7.0 | MIT |
| tomlkit | 0.15.3 | MIT |
| watchfiles | 1.3.0 | MIT |
| rapidfuzz | 4.0.1 | MIT |
| numpy | 2.6.0 | BSD-3-Clause AND 0BSD AND MIT AND CC0-1.0 |
| dbus-fast | 5.2.0 | MIT |
| packaging | 26.4 | Apache-2.0 OR BSD-2-Clause |

Development only: pytest, pytest-asyncio, ruff, pyright and pip-audit, each under its
own license.

## Models and programs the installer downloads

| What | Source | License |
|---|---|---|
| NVIDIA Parakeet TDT 0.6B v3 (int8, sherpa-onnx export), speech to text | [k2-fsa/sherpa-onnx releases](https://github.com/k2-fsa/sherpa-onnx/releases) | **CC BY 4.0**: “Parakeet TDT 0.6B v3” by NVIDIA, used unmodified apart from the int8 export by the sherpa-onnx project |
| Silero VAD, speech detection | sherpa-onnx releases, from [snakers4/silero-vad](https://github.com/snakers4/silero-vad) | MIT |
| `hey_jarvis.onnx`, wake word | [livekit/livekit-wakeword releases](https://github.com/livekit/livekit-wakeword/releases) | see the release (the project is Apache-2.0) |
| Piper pt_BR “faber” voice, local speech | sherpa-onnx releases, from [Piper](https://github.com/rhasspy/piper) | see the voice's model card; the archive includes `espeak-ng-data` (GPL-3.0) |
| claude-agent-acp 0.120.1, the ACP adapter | [agentclientprotocol/claude-agent-acp releases](https://github.com/agentclientprotocol/claude-agent-acp/releases) | see the project |
| Window Calls, GNOME extension | [extensions.gnome.org](https://extensions.gnome.org) | see the extension |
| `rbw` (only with `--vaultwarden`) and the other apt packages | Ubuntu archive | their own licenses |

Claude Code is not installed by this project. Each person installs the official Claude
Code and signs in with their own account, under Anthropic's terms.

Speech through Edge TTS uses Microsoft's online speech service through an unofficial
client (`edge-tts`); it is subject to Microsoft's terms.

### espeak-ng

espeak-ng is GPL-3.0. The plan treats the local voice, which needs it, as an optional
extra. Today two pieces bring it in: the sherpa-onnx wheel ships espeak-ng code for
Piper voices, and the Piper voice archive ships `espeak-ng-data`. Both are downloaded
from their own projects at install time and are not part of this repository.
