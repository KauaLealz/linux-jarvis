# Requests from capture (K20, K21), wave 2

Capture works around each item locally today; the integration wave can apply them.

## To voice (K15-K18): speech-to-text for capture chunks

Capture cuts each track at pauses into chunks of at most 20 s (s16le, mono, 16 kHz) and
needs them transcribed. Interface (today in `audio/capture/engine.py`, move it to
`audio/api.py`):

```python
@runtime_checkable
class Transcriber(Protocol):
    async def transcribe(self, pcm: bytes, *, rate: int, language: str | None = None) -> str:
        """Text of one chunk ("" for no speech). language None = detect. Must not block the
        loop it is awaited on (capture awaits it on the audio thread): run the model in the
        voice worker and await the result. Raise JarvisError(what, fix) when not ready."""
```

Voice registers it with `ctx.backends.register("stt", impl)`. Capture already looks it up
lazily as `ctx.backends.stt` when `backends.is_built("stt")`; until then `listen start`
fails with "Speech-to-text is not ready ... Run jarvis doctor". Optional: expose the Silero
VAD so capture can replace its energy threshold (`track.py`, marked shortcut).

## To desktop (K10-K12): Meet captions and mic button

1. `async def captions(window: WindowInfo) -> tuple[list[tuple[str, str]], bool | None]` on
   the desktop backend: the (speaker name, caption text) pairs of the Meet captions region,
   and the mic state (True = muted, None = button not found). Read-only, one Atspi walk of
   the captions region only, within 0.8 s. `audio/capture/meet.py` calls it when present;
   until then it parses `look(window, find=None)` text (a "Captions" region followed by
   name/text pairs, and a button named "Turn on/off microphone" / "Ativar/Desativar
   microfone").
2. A way to find a window by app and title: `window("Meet")` is used today and checked for
   `app == <listened app>`.
3. **One app id for everyone** (fix pass): snap apps run in `snap.<snap>.<app>-<uuid>.scope`
   or `snap.<snap>.<app>.service`, and their desktop file is `<snap>_<app>.desktop`
   (measured here: `firmware-updater_firmware-notifier`; snap Firefox is `firefox_firefox`).
   `desktop/windows.py unit_app_id` does not parse snap units (it reaches `firefox_firefox`
   later through the WM class). Capture now parses them in `audio/capture/pulse.py
   app_from_cgroup`. Please expose one pure helper, for example
   `desktop/api.py: def app_id_from_unit(cgroup_path: str) -> str | None`, covering
   `app-<launcher>-<id>-<n>.scope`, `app-<id>@<n>.service`, `jarvis-app-<id>-<hex>.scope`
   and snap units, so capture, desktop and policy always name an app the same way.
   **Done (desktop, wave 3):** `desktop/appid.py: app_id_from_unit(cgroup_path)` (gi-free,
   stdlib and `brand` only) covers all four forms (snap -> `<snap>_<app>`); desktop uses it.
   Foundation is asked to re-export it from `desktop/api.py` (requests/desktop.md,
   foundation 5); import it from there once it lands.

## To foundation (K02)

1. **`tools/backends.py`**: add the slot `"stt": (Transcriber, NotBuiltTranscriber)` (see
   voice above) and annotate `brain: BrainBackend` on `Backends`.
   **Done (wave 3):** capture uses `audio.api.Transcriber` and `ctx.backends.stt` /
   `ctx.backends.brain`; the local protocol in `engine.py` is gone.
2. **`cli.py` `stream()`**: answer `ask` events like `run_request` does (`_answer_ask`).
   Then capture switches `jarvis listen` questions from a notification to
   `ReplyAskChannel(reply)` (one line in `service.on_listen`, marked shortcut).
   **Done (wave 3)** on capture's side: the question now prints in the terminal that ran
   `jarvis listen` (proven, evidence wave2-capture.md "Wave 3 follow-ups"). But the answer
   cannot be typed: see item 5.
3. **A shared notification `AskChannel`** (voice/setup own it per `policy/types.py`):
   capture has its own small one in `audio/capture/notify.py` (Notify with actions,
   ActionInvoked / NotificationClosed, CloseNotification on timeout = "no"). Replace it when
   the shared one exists.
   **Done (voice, wave 3):** the shared one is `linux_jarvis.audio.ask.NotificationAsk`
   (same D-Bus calls; options "yes"/"no"/"cancel"/"go" get translated labels, others show as
   they are; the notification is always closed after the answer). Capture may switch.
4. **deviations.md** (capture cannot edit it), please add:
   - The O1 offer is the policy question of `listen start` itself (origin offer, asked by
     notification), so one question both offers and authorizes, and it is in the action
     log. Blocked apps are refused by policy without a question.
   - For PulseAudio-protocol clients `pipewire.sec.pid` is pipewire-pulse itself (measured,
     PipeWire 1.6.2); capture uses `application.process.id` for them and the host pid only
     for native clients (Flatpak Spotify). Sandboxed pulse clients are keyed by the portal
     instance id.
   - parec gets `--raw` besides the plan's flags (from docs/dev/libraries-desktop-audio.md).
   - Meet reads: each Meet window capture picks is first checked once through policy, as
     a `look` READ action with the tab's site and the window id (`tools.runtime.authorized`,
     so a blocked site is refused and the read is in the action log). The reads every second
     after that go straight to the desktop backend; through `tools.call("look")` they would
     log one action per second.
   - In a browser call, capture records every sound stream of the calling process. Firefox
     keeps each tab's sound in its own stream (plan 3332), but which stream is the call's is
     not measured yet, so capture warns when the process plays more than one sound
     ("Another Firefox tab is playing sound ... pause it"). Per-tab recording needs the
     measurement below (to setup or voice, whoever runs a real Firefox in the next wave).
   - The transcript counts as saved (and leaves the 30-day deletion) only when the action
     log shows an MCP write to Outline that succeeded in the save turn.
   - `listen read` returns up to 400 lines (long text goes to a file) so Claude can answer
     questions during the meeting (O7).

5. **New (wave 3): `cli._read_tty_line` never reads an answer.** `open("/dev/tty", "r+")`
   raises `io.UnsupportedOperation: File or stream is not seekable` on a terminal (Python
   3.14.4 here; text mode `r+` needs a seekable file). It subclasses `OSError`, so the
   `except OSError` returns None at once and every CLI question (`jarvis ask`, `jarvis
   listen`, mcp rules...) prints "No answer in 60 s: counted as no." without waiting.
   Reproduce: `script -qec ".venv/bin/python -c 'open(\"/dev/tty\",\"r+\")'" /dev/null`.
   Fix (checked in a pseudo-terminal): open two handles, `r = open("/dev/tty")` to
   select/readline and `w = open("/dev/tty", "w")` for the prompt.
   **Done (integrator, wave 3):** `/dev/tty` now opens unbuffered in bytes (`r+b`); test
   `tests/unit/test_cli.py::test_a_question_is_answered_in_the_terminal` runs it in a real pty
   (docs/dev/evidence/wave3-system.md, fix 1).

## To watch (K22, K23)

`watch/service.py` also offers to listen on `CallStarted` (an offer that becomes a Claude
request). Capture makes the O1 offer itself, locally and without Claude, so the user gets
two questions for one call. Please keep the timeline entry and the `in_call` flag, and drop
the listen offer.
**Done (watch, commit 72307d7, checked again in wave 3):** `on_call_started` only sets
`in_call` and adds the timeline entry (allowed apps); no offer and no look during a call
(`tests/unit/watch/test_service.py::test_no_looks_during_a_call_lock_or_full_screen`).

## To core (K03)

1. `submit(..., approved: str | None = None)`: the token from
   `policy.approve_list(..., meeting=True)` for the end-of-meeting list. Core stamps
   `details["approved"] = token` on the MCP actions of that turn, out of band (the grant is
   tied to a `turn_id`, which capture cannot know before the turn starts). The token must
   never be in prompt text, where the transcript could steer where it applies: capture no
   longer puts it in `accepted_offer` (fix pass). Until this and policy item 2 land, each
   Outline/Plane write in the save turn asks again, so **O6 is open**;
   `tests/unit/capture/test_service.py::test_one_yes_covers_the_save_turn_with_the_real_policy`
   is a strict xfail that turns green (and must then lose its mark) when they do.
   **Done (wave 3) on capture's side:** capture passes `approved=token` to `brain.submit`
   (per `core/api.py`). Core's `CoreBrain.submit` (core/service.py) does not take `approved` yet (nor
   `language`): until it does, the save turn raises `TypeError` after the user's yes. The
   xfail still fails as expected (policy item 2 is open), so it keeps its mark.
   **Done (core, wave 3):** `CoreBrain.submit(approved=, language=)`. Every tool call of that
   turn (Jarvis tools and the user's MCP servers, through the bridge) runs under
   `tools.runtime.approving(token)`; the token is never in prompt text
   (`test_submit_carries_language_and_the_list_token_out_of_band`). Accepted-offer turns now
   also carry the external-text mark (watch's request), so the meeting grant must cover it
   (`meeting=True` does, per `approve_list`).
3. **Tool outcomes on `TurnResult`**: `outcomes: list[ToolOutcome]` with
   `ToolOutcome(tool: str, server: str | None, category: Category, ok: bool)` for the steps
   of that turn. Capture marks a transcript saved only when Outline really got the minutes;
   today it reads policy's `actions` rows of `result.turn_id` and takes the server from the
   logged summary "<server>: <tool>" (`audio/capture/store.py saved_targets`, marked shortcut).
   **Done (wave 3) on capture's side:** `service.saved_targets(result.outcomes)` replaces the
   action-log parsing (removed from `store.py`). Core does not fill `outcomes` yet: until
   it does, no transcript counts as saved, so each stays under the 30-day deletion.
   **Done (core, wave 3):** `TurnResult.outcomes` lists the turn's `actions` rows as policy
   recorded them (refused = `ok=False`). For `mcp` rows the server is `app` when
   integrations-mcp sets `app=server`, else the summary before ":" (core/store.py, marked
   shortcut until then).
2. While a capture is active, add a context line such as "Listening to <app> (a meeting):
   answer in writing inside <show>" so questions during the meeting are answered on screen
   (O7, prompt "# Listening").
   **Done (core, wave 3):** while a capture runs, the context has
   `listening to Firefox (a meeting): answer in writing inside <show>` ("(a meeting)" during a
   `CallStarted` of that app). Shortcut: core may not import `audio.capture.engine`, so it tells
   `CaptureLineAdded`/`CaptureEnded` apart by class name (the line shows from the first
   transcribed line). Please post a shared `ListenChanged` once foundation adds it
   (requests/core.md item 17).

## To policy (K04)

1. Make `approve_list` part of `PolicyEngine` in `policy/types.py`; capture calls it through
   `hasattr` today, with `Action("mcp", SEND_CHANGE, ..., app="outline"|"plane")` items.
   **Done (wave 3):** it is `PolicyControls.approve_list`; capture checks
   `isinstance(policy, PolicyControls)`. Item 2 below is still open (O6).
2. The grant check compares `grant.turn_id` with the step's turn: for the meeting list the
   approval happens before the turn exists (see core item 1), so `approve_list` stores
   `turn_id=None` and `_granted` never matches the save turn. Bind the meeting grant to the
   listed items instead: the token, plus at most `len(items)` MCP writes whose server is the
   item's app (`outline` / `plane`) and whose category is at most the item's, within
   `GRANT_SECONDS`. Accept `grant.turn_id is None` only together with that item match.
   **Done (policy, wave 3):** a grant without a turn covers only its listed MCP items: one
   write per item, `details["server"]` equal to the item's `app`, category at most the
   item's, before `GRANT_SECONDS`, and the token is still required. Tests:
   `test_end_of_meeting_list_is_approved_as_a_whole`,
   `test_the_meeting_grant_covers_only_its_listed_items`. **For capture:** the strict xfail
   `test_one_yes_covers_the_save_turn_with_the_real_policy` builds the save-turn write without
   the token, so it still fails as expected. Core stamps the token through
   `tools.runtime.approving(token)`; give the test's write
   `details={"server": "outline", "approved": token}` (checked by hand: allowed,
   `user:list`, one question) and remove the mark once core's `submit(approved=)` lands.
   **Done (integrator, wave 3):** the MCP backend did not read the token core sets, so the
   real save turn still asked. `tools.runtime.stamp_approval` now stamps it in both
   `authorized` and `McpManager._call`; the test has the token and no xfail mark.

## To integrations-mcp (K08)

MCP `Action`s carry no `app`, so the action log row has `app=NULL` and policy cannot tell an
Outline write from a Plane write except by the summary text. Please set `app=server` on the
`Action` built in `backend.action_for` (also lets policy match the meeting grant per item).

**Answer (integrations-mcp, wave 3): done as "keep `details["server"]`, no `app`".** Setting
`app=server` would run the app-permission table (a server not in apps.toml is a new app and
asks first), so MCP actions keep `app=None`. Every MCP `Action` carries
`details["server"]` (plus `mcp_tool`, `action`); policy reads that key for per-server rules
(integrations-mcp request 7b) and for the meeting grant per item (item's `app` ==
step's `details["server"]`). The action log's `app` column stays NULL for MCP rows (the table has
no details column); the logged summary starts with `<server>: <tool>`, which
`saved_targets` already reads (your marked shortcut), until core's `ToolOutcome` lands.

## Measurement wanted (whoever runs a real Firefox call next)

Which sink-input property tells the Meet tab's stream apart from another tab's in Firefox
(`media.name`, `media.role`, `application.*`, a window or tab id)? Run `pactl -f json list
sink-inputs` during a Meet call with a video playing in another tab. With that key, capture
records only the call's stream instead of warning (`engine.Session.owns`, marked shortcut).

## Notes for everyone

Capture posts its own events (subclasses of `Event` in `audio/capture/engine.py`):
`CaptureLineAdded`, `CaptureEnded`, `CaptureSilent`, `CaptureProblem`. It posts the shared
`CallStarted` / `CallEnded` from the sound server (pid may be None for sandboxed apps).
