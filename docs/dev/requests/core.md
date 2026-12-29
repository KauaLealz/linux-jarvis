# Requests from core (K03), wave 2

Core works around each item locally today; the integration wave can apply them.

## To foundation

1. **`tools/backends.py`: annotate the `brain` and `mcp` slots.** `Backends` declares
   `shell, desktop, ..., schedule` but not `brain: BrainBackend` and `mcp: McpBackend`, so
   pyright warns on `ctx.backends.mcp`. Add the two annotations. Core reads the slot through
   `core.turn.mcp_of()` until then.
   **Done (foundation bbef103; core, wave 3):** core reads `ctx.backends.mcp`/`.brain`
   directly; `mcp_of` is gone.
2. **`cli.py`: do not print an empty line for a show-only `say`.** Core sends `<show>` blocks as
   `{"ev": "say", "text": "", "show": "..."}` (not spoken). `run_request` prints `msg["text"]`
   first, so a blank line appears before every block. Print `text` only when it is not empty.
3. **`server.py`: let a handler end with `cancelled` explicitly.** Today a handler gets
   `done(state="cancelled")` only by returning `None` with `reply.cancelled` set; raising
   `CancelledError` drops the `done` line (the shielded wait in `_finish` re-raises). Core sets
   `reply.cancelled` itself when the turn was stopped by `jarvis stop` or voice. Proposal:
   honour a returned `protocol.done(...)`-shaped value, or a `RequestCancelled` exception.
4. **`docs/dev/deviations.md`** (core cannot edit it), please add:
   - The fast `stop` stays the daemon's built-in (it already cancels `ctx.current_request()`);
     core does not register a `stop` command. Core also cancels on `StopRequested` events.
   - Show blocks are separate `say` events with empty `text`.
   - Conversation cwd is `$state/claude` (an empty folder Jarvis controls), because the adapter
     applies the cwd's `.claude/settings*.json` and hooks.
   - `JARVIS_ACP_ADAPTER` (full command line) overrides where the adapter is looked up; used by
     tests and the fake adapter (`tests/unit/core/fake_adapter.py`).
   - Piped stdin goes into the context as an `input:` block and turns the external-text mark on.
   - The first sentence took 1.29-1.44 s with sonnet (plan budget 1.0 s for Claude's first
     sentence): see docs/dev/evidence/wave2-core.md.
   - Per-stage timings are not stored per request yet (plan 2660): they go to the technical
     log (`linux_jarvis.core.timings`) and `done.data` until memory adds the column (item 6).
   - At 80-95% of the plan, simple requests go to a separate haiku "quick conversation"
     instead of switching the main conversation's model request by request (a switch rereads
     the whole conversation, plan 1687-1689). The quick one does not see the main one's turns.
   - A change of `rules.md` restarts the conversation (new instructions) and resumes it with
     a summary of the last turns; the external-text mark carries over.
   - Adapter logs: the adapter's stderr goes to `$state/log/acp-YYYY-MM-DD.log`; files older
     than 7 days and `agent.log` lines older than 7 days are dropped at each (re)connect.
   - The real adapter defers WebFetch/WebSearch behind ToolSearch even when they are in
     `tools` (seen live, 2026-12-28): a web request costs one extra ToolSearch round.
5. **New dependency: none.** Core uses `agent-client-protocol` and `mcp`, already pinned.

## To memory (migration)

6. **`turns` per-stage timings.** Plan 2669-2670 asks that each request keeps how long each
   stage took. `turns` has no column for it. Proposal, `migrations/0002_turn_timings.sql`:
   `ALTER TABLE turns ADD COLUMN timings TEXT;` (JSON: wait, context, sources, model_switch,
   first_text, first_say, trips, total). Until then core writes them as one JSON line per turn
   to the technical log (logger `linux_jarvis.core.timings`) and returns them in `done.data`.
   **Done (foundation a98b30b, migration 0003; core, wave 3):** `TurnStore.set_timings` writes
   the JSON into `turns.timings` when the turn ends (also still in the log and `done.data`).

## To policy

7. **`app_permission(app: str, site: str | None = None) -> AppPermission`** (sync, from the
   in-memory apps.toml) on the engine, and in the `PolicyEngine` contract. The context block
   needs it: the active window's title goes only when the app is not blocked, its text only
   for an allowed terminal/editor (plan 1715-1722). Until it exists, core reads the real
   engine's `state.apps` after calling `refresh()` (`core.context._engine_state`, marked
   shortcut; an app not in apps.toml counts as `on_request`). Tested against the real
   `Engine` (`test_context_with_the_real_policy_engine`). Please keep `state.apps`/`state.mode`
   and `refresh()` stable until then, or add the method.
   **Done (foundation 16b6233 `PolicyQueries`; core, wave 3):** core asks
   `policy.app_permission(app, site)` when `isinstance(policy, PolicyQueries)`; the
   `state`/`refresh()` shortcut is deleted. Not `PolicyQueries` (the stub): no title.
8. **`mode` attribute** (current `Mode`) on the engine, for the `mode:` field of the context
   line. Core reads `policy.mode`, then `policy.state.mode`, then the last `ModeChanged`.
   **Done (core, wave 3):** `PolicyQueries.mode`, else the last `ModeChanged`.
   **Done (policy, wave 3), items 7 and 8:** the real `Engine` is `PolicyQueries`:
   `mode`, `mode_until` (both already past a timed mode's deadline, before the poll applies
   it) and `app_permission(app, site=None)`: the stricter of the app's entry and the most
   specific `[sites]` entry; None when neither exists. No refresh, no new-app record, no log
   line. `isinstance(engine, PolicyQueries)` is asserted in `tests/unit/test_policy_types.py`.

## To voice / setup (question channel)

9. **An `AskChannel` for voice, schedule and offer requests** (notification with buttons,
   plan I5). `BrainBackend.submit` has no channel argument, so those requests use
   `NoAskChannel` today (every question is a "no"). Proposal: a slot or a
   `ctx.set_ask_channel(origin, factory)` hook that core reads in `submit`.
   **Done (foundation 16b6233; core, wave 3):** `submit` uses `ctx.ask_channel(req)`; a CLI
   request from a Jarvis terminal (`peer.from_jarvis`) gets `NoAskChannel`.
   **Done (voice, wave 3):** `audio/ask.py` (`NotificationAsk`) and `audio/service.py` (`VoiceAsk`), installed in `VoiceSubsystem.start` with `ctx.set_ask_channel` for `Origin.VOICE`, `SCHEDULE` and `OFFER`. Proven with
   core's `submit` reading `ctx.ask_channel(req)` (evidence wave2-voice.md, "Wave 3 follow-ups").

## To integrations-mcp

10. **`rules_for(app=None, site=None, servers=[])` returns only `rules.md`.** Core puts that
    text in the system prompt (after the base prompt) and strips it from the per-request
    `rules:` line, assuming `rules_for` with an app starts with the same `rules.md` text.
    Please keep that prefix property (or expose `global_rules()` separately).
11. **`call_tool` sets `ctx.external_text = True`** on results (plan 2605-2606). Core also sets it
    after every user-MCP call, so either way it holds.

## To desktop

12. **`site` for the active window.** `ActiveWindowChanged` has no site, and core may not read
    the browser slot, so `rules_for(site=...)` and the app notes use the app only. A `site`
    field on the event (or a non-acting lookup) would let site rules reach the context.
   **Done (foundation bfdc20c `ActiveWindowChanged.site`; core, wave 3):** the site goes to
   `app_permission(app, site)`, `rules_for(site=...)` and `memory.context_block(app=site)`
   when desktop fills it.

## To voice

13. **Pass `origin=Origin.VOICE`**, not `Origin.VOICE.value`, to `brain.submit`
    (`audio/service.py:460`). Core now converts a plain value with `Origin(origin)`, so voice
    requests work either way, but the contract types it as `Origin`.
    **Done (voice, wave 3):** `origin=Origin.VOICE, language=...` (no `extra_context`).
14. `brain.submit` raises `JarvisError` on failure (logged out, quota, Claude silent twice);
    it no longer returns a bare `failed` result. Voice, schedule, watch and capture already
    catch it and say or notify `what`/`fix`.

## To memory

15. **Review edits and the external-text rule.** The review's input is past turns, whose
    answers may quote pages, mails or transcripts. Core now runs every one-shot with the
    external-text mark on, so a `remember` correction through the review's tools needs a yes
    (none: refused). But `memory/review.py:apply_edits` adds `correction` items from the
    parsed answer directly, outside the tools, so the plan's rule (plan 1894-1896, a
    correction or rule after someone else's text needs the user's yes) is skipped there.
    Suggest: `add correction` from the review goes to a pending list the user confirms, or is
    saved as `fact`.
    **Done (memory, wave 3):** saved as `fact`; rules stay refused (`memory/review.py`).

## Decision for the user (decided)

16. **Browser and mail window titles and the external-text mark.** A tab title is written by
    the page (a mail client's by the sender). Today the title goes into the context quoted,
    on one line, at most 200 characters, and does **not** turn the mark on; only the window
    text does. Turning it on for browser/mail titles closes a small injection path, but with
    a browser in front most of the time the mark would stay on for the whole conversation,
    so every send/change asks even in auto mode. Recommendation: keep it off and let the
    window text (when read) turn it on; revisit if a title injection shows up in the proof
    tasks.
    **Decided by the user (wave 3):** keep it off; the title goes quoted, at most 200
    characters; only window text that is read turns the mark on. Applied as is.

## To foundation and capture (wave 3)

17. **A shared `ListenChanged` event** in `core/events.py`:
    `ListenChanged(Event)`: `active: bool`, `app: str`, `call: bool = False`, posted by capture
    when a capture starts and when it ends. Why: the O7 context line ("listening to Firefox
    (a meeting): answer in writing inside <show>") needs to know a capture runs, and capture's
    own events live in `audio.capture.engine`, an acting module core may not import. Until
    then core recognizes `CaptureLineAdded`/`CaptureEnded` by class name
    (`core/service.py:_on_capture`, marked shortcut), so the line appears from the first
    transcribed line, not from the start.
