
## From watch (wave 3 review fixes)

1. **L2 "me avisa quando o download acabar" has no path from a request.** Only the raw
   `watch` socket command (`{"for": "download", "note": "..."}`) arms the one-shot watch;
   the `jarvis watch` CLI takes only an interval, none of the 11 tools can arm it, and the
   `run` sandbox hides the socket. Watch already handles `WatchFor(kind="download",
   note=..., turn_id=...)` from the bus. Needed, owners core/schedule/foundation (shared
   contracts): a tool path Claude can call, for example `schedule(when="after download",
   do="<what to say>")` in `tools/schedule.py` posting `WatchFor` (tool schema budget in
   `tests/contract/tool_schema.json`), plus `jarvis watch --for download [--note ...]` in
   `cli.py` for the terminal. Until then L2 is NOT DONE (wave3-system.md).
   **Done (schedule fix pass):** `schedule(action="add", when="after download", do=<notice>)`
   posts `WatchFor` (policy: edit); `jarvis watch --for download [--note TEXT]`. Proof with real
   Claude: `docs/dev/evidence/fix-schedule-l2-l3.md`.
2. **Lock state unknown is treated as unlocked by policy and voice.** Watch now retries
   `org.gnome.ScreenSaver` until it answers (`watch/sources.py`), so a timeout at login no
   longer leaves `ScreenLocked` unposted for good. Still open, owners policy/voice: without
   the watch subsystem (`JARVIS_SUBSYSTEMS` without `watch`) or off GNOME, nobody posts
   `ScreenLocked`, and `policy/engine.py` (`self.locked = False`) and `audio/service.py`
   (`self.locked = False`) start as unlocked. Ask `GetActive` yourself as
   `schedule/lock.py` does, and treat "not known yet" as locked for voice requests
   (plan 1115-1117, 2561-2618).
   **Done (policy + voice, fix pass):** both start a `schedule.lock.ScreenLockWatch`
   (`policy/service.py` and `audio/service.py` `_watch_lock`). Until it answers the state is
   `None`: policy refuses voice requests as `locked` (`engine.facts`), voice holds the request
   and runs only sound commands. The first answer fills only a state no `ScreenLocked` event
   set; `ActiveChanged` always applies. Cannot ask (not GNOME, no session bus): unlocked, as
   schedule does. Foundation, optional: `ScreenLockWatch` is now used by three modules and
   could move to a shared module.
3. **Core's "quota back" message waits for a new quota update.** Watch now ends its 95%
   pause once `resets_at` has passed (`watch/look.py` `current_quota`). `core/service.py`
   `_on_quota` still says "quota back" only when an update arrives; owner core: call
   `conn.quota_status()` (or post `QuotaUpdate`) when `resets_at` passes.
   **Done (core, fix pass):** over 95% `core/service.py` arms a timer for `resets_at` + 60 s
   that calls `AcpBrain.refresh_quota()` (`quota_status`, posts `QuotaUpdate`); a stale
   answer re-arms it 60 s later. Test `test_quota_back_is_said_when_the_reset_time_passes`.

## From shell (fix pass)

1. **policy: `jarvis undo` must apply shell's new `command` undo step** (settings changed with
   dconf, xdg-settings, xdg-mime, pactl, powerprofilesctl, nmcli radio). One line in
   `policy/undo.py` `step_command`; exact change in `docs/dev/requests/shell.md` ("policy: apply
   the `command` undo step").
   **Done (policy, fix pass):** `step_command` returns the `command` line as it is.

## From memory (wave 3 review fixes)

1. **Core must drop the live conversation after a forget (M1).** Memory posts
   `memory.events.MemoryForgotten`; core should close `conversation` and `quick`, skip the
   recap (`resume_pending = False`) and open the conversation with `persist=False`. Full
   text: `docs/dev/requests/memory.md` request 19. Until then the forgotten text can still
   come back from the open conversation's history.
   **Done (core, fix pass):** `TurnRunner.forgotten()` (on `MemoryForgotten`) closes
   `conversation` and `quick` before the next prompt (never under the running turn, which
   may be the one that called forget; at once when idle), sets `resume_pending = False`, and
   every conversation now opens with `persistSession: false`. Tests
   `test_a_forget_drops_the_conversations_without_a_recap`, `..._while_idle_...`.

## From core (fix pass)

1. **Disk full outside core (failure row "Disco cheio").** Core now turns `SQLITE_FULL` on the
   `turns` insert into `JarvisError` `disk_full` with a fix (`core/store.py` `start`). Still
   open: owner policy, `policy/log.py` `ActionLog.insert` raises a bare
   `sqlite3.OperationalError`; owner memory, the memory writes do the same. Catch
   `sqlite3.OperationalError` with `exc.sqlite_errorcode & 0xFF == sqlite3.SQLITE_FULL` (and
   `OSError` `errno.ENOSPC` for file writes) and raise one `JarvisError` with a fix. If more
   than one owner needs it, foundation could add `is_disk_full(exc) -> bool` to `memory/db.py`.
   **Memory part done (memory fix pass):** `MemoryService.run`, the one door to the memory
   thread, turns `SQLITE_FULL` and `ENOSPC`/`EDQUOT` into `JarvisError` `memory_disk_full`
   ("Free some space on the disk, then ask again."); `memory.store.disk_full(exc)` is the test.
   **Policy part done (fix pass):** `ActionLog.insert` raises `JarvisError` `disk_full` with a
   fix. Memory part still open. Owner tools, to know: `runtime.authorized` calls `record` after
   `perform`, so on a full disk a done action comes back to Claude as `ok: false` (disk full).
2. **Voice says nothing when a request fails with a non-JarvisError** (owner voice).
   `audio/service.py` `submit` ends with `except Exception: log.exception(...)`. Say or
   notify a generic failure there too ("something went wrong; `jarvis doctor` shows more"),
   so a voice request never fails in silence.
   **Done (voice, fix pass):** `submit` posts `Say` "Something went wrong with that request;
   jarvis doctor shows more." (spoken, or a notification without voice).
3. **Done (desktop + watch fix pass): Atspi listeners make blocking calls on every event.**
   `atspi.EventTap` checks a time gate before any call into an event's source (a text-changed
   source once per 0.1 s, at most 30 showing sources a second, nothing for 2 s after a call
   that timed out), and it is the daemon's one text-changed listener: watch starts its own
   `TypingListener` (now gated the same way) only when desktop is not running. Tests:
   `test_event_tap_gates_time_before_calling_into_the_source`,
   `test_one_text_changed_listener_for_the_daemon`. Evidence:
   `docs/dev/evidence/desktop-watch-fix-pass.md`. Original request: (owners desktop and watch). GLib
   jobs now run at default priority (`core/events.py` `GLibLoop.call`), so an event burst no
   longer starves `look`/`act` and the watchdog ping outright. Still open:
   `watch/sources.py` (~193) and `desktop/atspi.py` (~401) call `event.source.get_state_set()`
   for every `object:text-changed:insert` before their throttle, and `EventTap._showing`
   calls `get_role_name`/`get_application`/`get_name` for every `state-changed:showing`. Put
   a time gate before any call into the source, and register the text-changed listener once
   (shared) instead of in both modules.

## From tools (fix pass)

1. **`state/outputs/` is never pruned (plan 952, M1).** `tools/result.py` `shorten` writes the
   full text of long tool results there (window text, transcripts, MCP results, `run` output,
   piped input) and `desktop/backend.py` writes cropped window images there. Nothing deletes
   them: `memory/retention.py` covers only database rows and the change log. Owner memory: in
   `retention.purge` (or next to it, every `EVERY` seconds), delete files in
   `paths.outputs_dir` whose mtime is older than `privacy.keep_conversations_days` (images
   after a day is fine too), and clear it where forget already removes the other copies
   of conversation text (M1). Plain `Path.iterdir()` + `stat().st_mtime` + `unlink(missing_ok=True)`.
   **Done (memory fix pass):** `retention.expire_files` deletes outputs older than
   `privacy.keep_conversations_days` and pictures (`.png`, `.jpg`) after one day;
   `retention.drop_copies` (forget) deletes the outputs that quote the forgotten text.
2. **One secret filter for every tool result (optional hardening).** `run` and `terminal`
   now filter their own output (`tools/run.py` `filtered`). Owner core: `core/bridge.py` could
   pass every Jarvis tool result through `backends.secrets.redact` once, so a new tool cannot
   forget it.
   **Done (core, fix pass):** `core/bridge.py` `_redacted` filters every text item of a Jarvis
   tool result once. Without a running filter the text passes (run/terminal withhold their
   own output then); failing closed there would stop every tool while vault is off.
3. **Memory that steers Claude loses the external-text mark (follow-up).** `remember` now asks
   before saving a profile item, app note or correction after someone else's text was read.
   Owners memory/core, if the question turns out too frequent in M4 (app notes after reading
   menus): store "from outside text" on the item and set `req.external_text` when such an item
   enters the context block or a `recall` result, then drop the question for `app`.
   **Deferred (memory fix pass):** not cheap. The item line format (`files.py`), the index
   (`memories`, a shared schema) and core's context reader would all change, and window titles
   no longer set the mark (user decision), so the question is rarer. Revisit with M4 data.

## From core (fix pass 2)

1. **shell: Claude's file search found nothing in acceptance task 1** (owner shell). Claude
   ran `grep -r --exclude-dir='.*' ... .` twice. GNU grep matches `--exclude-dir` against
   command-line folders too, so `.` itself was skipped: exit 1 in 0.0 s, then "Não achei".
   Core gives the right guidance (base prompt: `run` first, plan 1624-1657) and the folder is
   the home by default, so the cause is the command, not the context. Suggested in shell:
   `run`'s result could add a `note:` when a recursive grep/find ends with exit 1 in under
   0.1 s while an exclude glob matches the start folder (`.*` against `.`), e.g. "the
   exclude pattern also skipped the start folder; use --exclude-dir='.?*'". The tool
   description (`tools/run.py`, schema budget) could say that `cwd` defaults to home.
   The task's other wrong turn (the claude.ai Google Drive connector) is fixed in core:
   claude.ai connectors no longer reach Claude Code (`ENABLE_CLAUDEAI_MCP_SERVERS=false`,
   `strictMcpConfig`).

## From memory (fix pass)

1. **Owner core: post each Jarvis tool call on the bus, so a task that worked becomes a recipe
   by itself (task 18, plan 912).** Memory now saves the recipe without Claude's help: at
   `RequestDone(state="done")` a turn with 2+ tool calls, no `recipe` call and at least one
   acting step that worked (`run` with `changes`, `terminal`, `open`, `act`) becomes
   `memory/recipes/<first six words>.toml`, `says` = the request, so the next same request
   gets `recipes: <name>` in the context (`memory/recipes.py` `from_turn`, `service.py`
   `_learn_turn`). It only needs the calls. In `core/bridge.py` `_call`, after
   `raw = await self.server.call_tool(name, args)` (Jarvis tools only, not `route.user`):

   ```python
   from linux_jarvis.memory.events import ToolCalled
   runtime.host().bus.post(ToolCalled(turn_id=req.turn_id, tool=name, args=dict(args),
                                      ok=not text.startswith("ok: false")))
   ```

   Proved in a throwaway copy with that post added: `tests.tasks run 18 --fake` with the
   explicit `recipe save` removed from the script saved `junta-as-linhas-com-error-do`, the
   repeat's prompt had `recipes: junta-as-linhas-com-error-do (worked 0 times)` and the
   recipe ran ("step 1 run: ok", 3 ERROR lines). Unit test:
   `tests/unit/memory/test_service.py::test_a_new_task_that_learns_a_recipe`.
   **Done (core + memory fix pass):** `core/bridge.py` posts it for every Jarvis tool call
   (`test_each_jarvis_tool_call_is_posted_for_memory`). Evidence:
   `docs/dev/evidence/fix-core-memory-18.md`.
2. **Owner core: run an exact repeat's recipe before the first prompt (degree 2, plan 168 and
   1635: "1 a 2" trips).** Through the `recipe` tool a repeat costs 2 trips (the call, then the
   answer), so a task Claude did in one call (task 18 real run: 2 trips) can never use "at
   most half" (M3). When the request equals a `says` phrase of a recipe in use (same words
   after `keywords.fold` and whitespace collapse, not the fuzzy `match`, because learned
   recipes have no params and would replay the old file names), run
   `tools.call("recipe", {"action": "run", "name": ...})` under `using_request(req)` before the
   prompt and send its result in the first prompt ("recipe X already ran for this request:
   ...; tell the user the result; do not redo it"): 1 trip. Then `memory/recipes.py`
   `LEARN_MIN_CALLS` can drop to 1 (memory).
   **Done (core + memory fix pass):** `core/turn.py` `_repeat` runs the recipe that
   `memory.recipes.exact` finds (a `{param}` in a `says` phrase takes words; an empty param
   never runs) and puts a `recipe:` line in the first prompt; a failure is counted by the
   recipe tool and Claude does the task. `LEARN_MIN_CALLS = 1`. Real run in the lab: 3 trips,
   then 1.
3. **Owner tests/tasks, after 1 and 2: task 18's fake script** should stop calling
   `recipe save` (real Claude did not), and the repeat should expect the learned name
   `junta-as-linhas-com-error-do` or no tool call at all once 2 lands.
   **Written, not committed (core + memory fix pass):** the hunk (no `recipe save`, the
   repeat only answers; `--fake` 3 -> 1 trips) is in the working tree of
   `tests/tasks/catalog.py`, which also holds the tests/tasks fixer's open edits.
   **Done (tests/tasks fix pass 2):** committed with that pass; the check also wants a
   `recipe` action in the repeat's turn (`test_task_18_repeats_through_the_learned_recipe`).
4. **Owner core (prompts): `prompts/base.md` "Learning"** says to save a recipe only "when a
   task with several steps worked". With 1 landed, memory saves it anyway; the line could add
   "with its params" guidance only (`recipe save` with `{param}` placeholders), which the
   learned recipes lack.
   **Deferred (core + memory fix pass):** the base prompt is verbatim from the plan, and
   memory now saves recipes without Claude.

## From schedule (fix pass)

1. **watch: say so when a `WatchFor` cannot be kept.** The `schedule` tool now arms L2 by
   posting `WatchFor` on the bus, which cannot see whether watch runs or the Downloads folder
   exists. The `watch` socket command refuses then (`watch.for.download_off`); the bus path
   keeps quiet, so Claude says "I'll tell you" and nothing comes. Owner watch: in
   `on_watch_for`, when `self.downloads` is None or not running, show the same what + fix as a
   notification right away instead of adding the one-shot.
2. **voice/setup: scheduled requests can ask only while voice runs.** `audio/service.py`
   installs the `schedule` and `offer` question channels (`NotificationAsk`, no microphone
   needed). When voice is off or fails to start (no mic, `JARVIS_SUBSYSTEMS` without it), core
   gets `NoAskChannel` and every question of a routine is a "no" (L3 runs the recipe only if
   its steps need no yes). Owners voice/setup: install `NotificationAsk` for `schedule` and
   `offer` from a subsystem that always runs (setup or tray), or before voice can fail.

## From shell (fix pass 2)

1. **Done (tests/tasks fix pass): `busy_process` copies bash and runs a busy loop.**
   **Owner tests/tasks (harness): task 2's busy process never runs on this PC.**
   `fixtures.busy_process` symlinks `prova-lenta` to `/usr/bin/yes`. Here `yes` is uutils
   coreutils (`/usr/lib/cargo/bin/coreutils/yes`), which exits at once on a renamed link
   ("Security violation: Requested utility `prova-lenta` does not match executable name"), so
   task 2 checks for a process that is not there. Copy a non-multicall binary instead, for
   example `shutil.copy("/bin/bash", link)` and spawn `[str(link), "-c", "while :; do :; done"]`
   (comm is `prova-lenta`, one full core). Proof run that did this by hand:
   `docs/dev/evidence/fix-shell.md`.
2. **To know (all owners): `run` with a non-zero exit is now `ok: false`.** The result is
   `fail("the command exited with code N", ..., text="exit: N\n<output>")`, so the action log
   and the request step show a failure, and `result.ok` is False for callers (voice's direct
   commands now notify the failure; policy's undo step already reads it as False).

## From tests/tasks (fix pass)

1. **Owner shell: stopping a request does not stop a `run` command in the write box (plan
   1662, V5).** Found by the redesigned task 17 (`tests.tasks run 17 --fake`): the stop lands
   while `for i in ...; do echo $i > lista/$i.txt; sleep 1; done` runs (`run`, `changes`), the
   turn ends `cancelled` only ~4 s later, and the loop keeps writing (4 files at the stop, 7
   three seconds later). `sandbox.execute` sends SIGTERM to the process group of `bwrap`, but
   the write box starts `bwrap ... --new-session`, which puts `bash` in a session (and group)
   of its own: `bwrap` dies, `bash` and its loop live on (`--die-with-parent` does not stop
   it). Reproduced without Jarvis: `bwrap --bind / / --die-with-parent --new-session bash -c
   '<loop>'`, `killpg(bwrap, SIGTERM)`: bwrap gone in 0.0 s, files 2 -> 5 in the next 3 s.
   Fix in one place (`sandbox.execute` or the box argv): kill the box's whole tree, e.g.
   `--unshare-pid` in the write box too (bwrap is then the namespace's init: when it dies,
   the kernel ends everything inside), or a cgroup/scope per command. Then task 17 passes in
   `--fake` (its check: "nothing more was written after the stop").
   **Done (shell fix pass 3):** the write box drops `--new-session` (bwrap already starts in
   a session of its own, so no terminal), and the stop's killpg reaches bash and its loop.
   Task 17 passes in `--fake` and `--real` (lab): 1 -> 1 file. `docs/dev/evidence/fix-shell-3.md`.

## From desktop + watch (fix pass)

1. **Owner tests/tasks: answer the new-app question as the person would (tasks 11, 15).** In
   the lab the urgent notification has nobody to click it, so the first request on a new app
   ends with "X is a new app and the user has not answered". The harness should answer it
   the way the person would: after the request starts, watch the desktop status
   (`jarvis status --json`, row "waiting for your answer") or `AppWindowOpened(is_new=True)`,
   then send the same `apps set <id> allowed` the `jarvis apps` screen sends, and say in the
   task's notes that the person answered. Task 30 keeps its own "blocked" step. Use the app
   id Jarvis shows (now the GTK 4 application id, e.g. `br.dev.jarvis.Prova30`, never
   `python3.14`). Lab limits found here, not product bugs, are in
   `docs/dev/evidence/desktop-watch-fix-pass.md` ("The headless lab"): no window is ever
   focused (task 14), Firefox ignores text set through the accessibility tree while its
   window is not focused and there is no keyboard portal (task 11), and there is no window
   position or Screenshot backend for the picture (task 15).
   **Done (acceptance-2):** Firefox's question was already answered (`FIREFOX_OK`, tests/tasks
   fix pass); task 15 now names the person's "Liberar" for Prova 15 (`Task.notify`), test
   `test_the_person_allows_the_new_app_they_asked_to_use`. In the run the question was
   answered and the task then failed on the lab's missing window picture.

## From acceptance-2 (docs/dev/evidence/acceptance-2.md)

1. **Owner shell: the write box cannot use `/dev/null` or `/dev/urandom` (task 12).**
   `sandbox.write_box` starts `bwrap --bind / /`, and a bind is nodev, so every device under
   `/dev` gives "Permission denied": `echo hi 2>/dev/null > x.txt` exits 1, and LibreOffice
   aborts with `rtl_random_getBytes(): cannot read random device`. Any `2>/dev/null` in a
   `changes=true` command fails. Replayed through `ShellImpl.run` and by hand:
   `bwrap --bind / / --new-session bash -c 'echo x > /dev/null'` fails; adding
   `--dev-bind /dev /dev` after `--bind / /` fixes both. The write box is already the real
   system, so this adds no access the person's own shell lacks.
   **Done (shell fix pass 3):** `--dev-bind /dev /dev`; task 12 passes in `--real` (lab). `docs/dev/evidence/fix-shell-3.md`.
2. **Owner shell: the `--exclude-dir` hint depends on the whole line's exit code (task 1).**
   `ShellImpl._hints` returns early when the line exits 0. Claude's line was
   `cd ~; grep -rliI -e 'fub[aá]' --exclude-dir='.*' ... . 2>/dev/null | head -20; echo ---; find ...`.
   `find` ended it with 0, so no hint was shown, and the grep searched nothing again.
   `commands.grep_skips_start(command)` is true whatever the exit code (such a grep never
   searches), so check it before the exit-code gate.
   **Done (shell fix pass 3):** checked before the exit-code gate.
3. **Owner shell: the after-check ignores a leading `cd`.** With the default folder (home),
   `cd ~/jarvis-provas/t12r; echo hi > x.txt` reports `check: /home/<user>/x.txt does NOT
   exist`, while the file is in `t12r`. Claude reads that note, so it can doubt work that
   was done. `effects.prepare` should resolve paths after a leading `cd DIR` (and keep the
   undo copy there).
   **Done (shell fix pass 3):** `prepare` follows `cd DIR`; a `cd` known only at run time
   (`cd $d`) stops the after-check with a note instead of guessing.
4. **Still open, owner shell:** "From tests/tasks (fix pass)" item 1 (a stopped request
   leaves its write-box command running). The real run showed it: 1 file at the stop, 4
   files 3 s later, and Claude said "o primeiro comando continuou rodando".
   **Done (shell fix pass 3):** see that item.
5. **Done (core + memory fix pass):** "From memory (fix pass)" items 1 and 2. Task 18 took 3
   trips, then 3 again, with no recipe saved or run; now 3, then 1 (real, lab).
6. **Owner tests/tasks:**
   - **Task 2's fixture.** The busy process starts right before the question. Claude saw
     `prova-lenta` at 100% with an elapsed time of 00:02 on a 16-core PC that was 93% idle,
     and called it a short spike. Start it at least 60 s before the question, so `ps` and
     the load average show a real hog.
   - **Downloads.** In the lab, Firefox downloads to the real `~/Downloads` (HOME is real).
     Task 13 moved its file out, but a failed run would leave it there. Give the lab's
     Firefox a download folder under the task's folder, for example through the profile's
     `browser.download.dir` pref.
   - **Task 29.** It passes when the watch never looked: in the lab no window is active, so
     every look is skipped. Block or fail it when no look ran during the 3 minutes.
   - **Task 3.** The Claude Code that Jarvis launches in tmux loads the person's own
     `~/.claude`, including MCP servers such as `firefox`, which drives the real browser.
     It cannot run in the lab until it has an isolated Claude Code setup. Until then it
     runs only on the person's desktop.
   - **Done (tests/tasks fix pass 2, `docs/dev/evidence/fix-tasks-2.md`):** task 2 waits
     60 s after starting the busy process (`--real`) and counts `prova-l+`; the lab's
     `tests/tasks/lab/env.sh` gives Firefox its own profile and Downloads folder (and its
     own tmux folder), and `--notifications` refuses without it; task 29 fails unless the
     watch made a proactive read; task 3 starts Jarvis's tmux server itself with a scratch
     Claude Code setup and a project in `/tmp` (`fixtures.ClaudeBox`), and passed real in
     the lab (10.2 s, 5 trips, the "O Claude Code terminou" notice seen).

## From acceptance-3 (docs/dev/evidence/acceptance-3.md)

1. **Owner memory: one learned recipe's name blocks learning for unrelated tasks (task 18).**
   `MemoryService._learn_turn` returns when `recipes.match(request)` finds any recipe, and
   `match` scores names too. Task 12 left `abre-o-documento-home-user-jarvis-provas-t12-carta-fodt`
   (its name is the first 6 words of a request full of path). As a phrase it scores WRatio 86
   (limit 82) against task 18's "Junta as linhas com ERROR do arquivo /home/user/jarvis-provas/t18/app.log ...",
   only through `home user jarvis provas`. So task 18's first run learned nothing and the
   repeat took 3 trips (2 before). It passed alone in fix-core-memory-18.md. The same false hit
   also puts the wrong recipe in the context's `recipes:` line. Possible fix: skip learning only
   when `exact` matches, or score `says` phrases only (not names), and keep path words out of names.
2. **Owner memory: a follow-up was learned as a recipe.** "continua" (task 17's resume) became
   `continua.toml`, with says `["continua"]` and task 17's write loop as its step. A later bare
   "continua" matches `exact` and runs that loop before Claude (after one list question). Requests
   that only make sense in the conversation (short follow-ups like "continua", "de novo", "sim")
   should not become recipes.
3. **Owner shell: a read command that times out returns nothing (task 1).** Claude's first,
   correct search (`grep -rIil -e "goiabada" ~ --include=... | head; find ~ ...`) hit `run`'s
   default 30 s timeout on a cold disk cache and came back as "the command took over 30 s and
   was stopped", with no output and no hint. Claude then searched only the usual folders and
   answered "Não achei". Warm, the same line takes 9.1 s and finds the file first. Return the
   output so far and a hint (a longer `timeout`, up to the maximum, or `--exclude-dir='.?*'`).
4. **Owner tests/tasks:** `~/.cache/jarvis-tasks/` holds 9 old run folders (2026-12-28
   23:30-00:11) with fixture copies, among them `t01/notas/cozinha-2025-03.txt`, which any
   home-wide search finds. Remove them and keep runs out of the person's home. The lab's
   Firefox profile could also turn off the translation popup (task 11 had to close it first).
5. **Owner voice (low):** with `JARVIS_AUDIO_OUT=null` (miniaudio's NULL backend, made to run
   the whole pipeline silently), every answer still went to edge-tts ("edge-tts gave no audio in
   1.5 s (TimeoutError); local voice takes over"). In the lab and in proof runs the answer text
   leaves the PC with nobody listening. An offline switch for such runs (local voice only) would
   keep them local.

## From acceptance-4 (docs/dev/evidence/acceptance-4.md)

1. **Owner shell (with core for the prompt): task 1 still fails, and the 4b0d5fe hint
   cannot save it on this home.** Claude's first line was
   `grep -rIil -e 'goiabada' ~ --exclude-dir=.cache --exclude-dir=node_modules --exclude-dir=.git | xargs -r grep -il 'fub' | head; find ~ ...`
   with about 60 s of timeout. Replayed in the read box without Claude, that grep takes
   144.2 s here (flatpak trees under `~/.local/share`), so the hint's `timeout=120` also
   fails; with `--exclude-dir='.?*'` it takes 28.7 s and the fixture is the first line. The
   output so far was empty because `xargs` holds every name until grep ends. After the
   timeout Claude searched names to depth 4 and contents in Documentos, Downloads and Notas
   only, and answered "Não achei", though the hint says a few folders can miss the file.
   Options: lead the hint with the hidden-folder exclude (it is the one that fits), or give
   the base prompt one whole-home search line that skips hidden folders by default.
