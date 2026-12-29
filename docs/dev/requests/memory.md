# Requests from memory (K07, K24-K26)

## To core (K03)

1. **Call the memory context lines.** When building the context block (plan 1706-1720),
   call `await backends.memory.context_block(text, app=<active app id or site>, names=())`
   and put the returned lines (`profile:`, `memories:`, `rules:`, `recipes:`, `learning:`,
   `app notes:`) between the active window line and `---`. It already applies the limits
   (six items, 1200 characters, profile capped at 1500). Duck-typed until request 4 lands.
   **Done (core, wave 3):** core calls `backends.memory.context_block(text, app=<site or app
   id>)` and puts the lines after the window lines; the app's `rules.md` part joins memory's
   `rules:` line (or goes right after `profile:`/`memories:`). Core's own memories, recipes and
   app-notes lines are gone.
2. **Review session tools.** `oneshot(kind="review", tools="memory")` exposes the memory
   tools; they need a request to pass `runtime.authorized`. Run them under
   `runtime.using_request(RequestContext(origin=Origin.SCHEDULE))` (or a dedicated origin)
   for the length of the session. Memory labels everything written during the review as
   origin "review". The answer can also carry edits as text lines
   (`add | kind | about | text`, `update | id | text`, `forget | id`); memory applies those.
3. **Turns and actions are read by memory** (review input) and **purged after 30 days**
   (`privacy.keep_conversations_days`) by memory's retention: turns (actions cascade),
   offers, unsaved captures.

## To foundation (K02)

4. **`MemoryBackend.context_block`** in `memory/api.py`:
   `async def context_block(self, request: str, *, app: str | None = None, names: Sequence[str] = ()) -> str`;
   `NotBuiltMemory.context_block` returns `""` (no memory, no lines).
5. **`Backends` annotations** for `brain: BrainBackend` and `mcp: McpBackend` (the slots
   exist but are not annotated; memory reads `getattr(backends, "brain")`).
   **Done (memory, wave 3):** `memory/service.py` reads `backends.brain` directly.
6. **An approval contextvar in `tools/runtime.py`.** Policy offers
   `approve_list(title, actions, req) -> token` and honours `Action.details["approved"]`,
   but a recipe runs its steps with `tools.call`, which builds each Action inside the
   other tools. Proposal: `runtime.approving(token)` context manager; `authorized` merges
   `details["approved"] = token` into every action under it (as it does for
   `external_text`). Then `tools/recipe.py` switches from its ask wrapper
   (`memory/asking.StepApproval`) to policy's grant. **Fix pass: this is now the
   security-relevant one.** Until it lands, `StepApproval` answers only policy's own
   question ("Allow this? ...", "Action" field) for the step that is running, once per
   step, when the action names the step's tool and quotes one of its values; every other
   question (mic, MCP import, capture, a second question in the same step) reaches the
   user. Policy then logs those steps as `decided_by="user"` (the user's yes was to the
   whole list); with the grant they would be `user:list`, which is more honest.
   **Done (memory, wave 3):** `tools/recipe.py` calls `PolicyControls.approve_list`
   ("Run the routine “<name>”?", every step) when a step is above open/read, and runs the
   steps inside `tools.runtime.approving(token)`; policy logs them `user:list`.
   `StepApproval` is gone from `memory/asking.py`. A user-only step stops the recipe
   before anything runs; a no to the list runs nothing (not a recipe failure).
7. **`jarvis memory` subcommands** (optional): the screen covers M5; for scripts,
   `jarvis memory --json <query>` could call the `memory` socket command (`action=search`).

## To policy (K04)

8. **`forget` has no undo payload any more.** Forgetting deletes every copy (M1), and the
   undo payload was one. `jarvis undo` should say that a forgotten item cannot be
   restored; edits and removals made by the review are undone in `jarvis memory`.
   **Done (policy, wave 3):** `jarvis undo` on a `forget` row says the item cannot be
   restored and points to `jarvis memory`. An old `memory_item` payload is never written
   back any more (the restore code is gone).
9. The recipe tool asks once through `req.ask` with the strictest step category and every
   step in `fields` (`Step 1`, `Step 2`, ...); please keep asking through `ctx.ask` so the
   wrapper sees the yes (until request 6).

## To voice / tray / setup

10. **Events to show:** `memory.events.WeeklySummaryReady(text, count)` once a week (a
    notification with "open jarvis memory"), `RecipeRepeated(name, runs)` (third run: the
    answer already suggests scheduling), `RecipeLearned(name, steps)`, `MemoryReviewed`.
11. **"aprende isso" / "pronto"** are detected by memory on `RequestStarted`; the request
    still reaches Claude, and the context carries a `learning:` line. Voice may answer
    them locally instead ("Ok, I'm watching. Say done when you finish.").

## To desktop (K10-K12)

12. "aprende isso" sees only `AppWindowOpened` / `ActiveWindowChanged`. An event for user
    actions inside a window (Atspi focus/activate, the URL of a new tab) would let lessons
    record more than which apps were opened.

## To watch (K22, K23)

13. Offers older than 30 days are deleted by retention, including `reply = 'never'`. A
    refused kind of offer must be saved as a correction (`remember(kind="correction")`)
    so it never expires (plan 2418).

## Fix pass (review findings)

### To foundation (K02)

14. **Index on `memories(kind, about)`** in `memory/schema.sql` (a migration):
    `CREATE INDEX memories_kind_about ON memories (kind, about COLLATE NOCASE);`.
    The profile, app notes and app names are read by kind on every request; without it
    each read is a full scan (4 ms at 50k items, three per context block). Until it lands,
    `memory/index.py` creates it with `IF NOT EXISTS` and that exact name, so the
    migration only needs `IF NOT EXISTS` too.
    **Done (memory, wave 3):** migration 0002 creates it; `memory/index.py` no longer does.
15. **`RequestDone.trips: int | None = None`** in `core/events.py` (core fills it from the
    turn's count of trips to Claude). Recipe runs store `trips` NULL until the turn ends;
    `memory/service.py` already reads `getattr(ev, "trips", None)` and fills the rows of
    that turn (M3: "at most half the trips to Claude" is measured from `recipe_runs`).
    **Done (core, wave 3):** `RequestDone(trips=<the turn's trips>)`.
    **Done (memory, wave 3):** `memory/service.py` passes `ev.trips` to `fill_trips`.
16. **`docs/dev/deviations.md`, two lines to record:**
    - Search: when every word of a request matches more than 2000 items, memory ranks by
      "has every word / has some word" + recency + usefulness instead of bm25 (bm25 reads
      every posting list: 30-60 ms at 50k). Rare words still use bm25.
    - Journal: a line per finished request with the steps that worked, without the request
      text (conversation text stays 30 days, plan 952; the journal stays until deleted).

### To core (K03)

17. **Review session tool calls** (request 2): memory recognizes them as the headless
    request `oneshot` builds (`origin=SCHEDULE`, `turn_id=None`) while a review runs, and
    labels them "review". The review may not add, change or remove rules or corrections;
    those calls fail with "The memory review cannot add, change or remove a rule or a
    correction". If `oneshot` ever gets its own origin, tell memory (`store._from_review`).

## Wave 3 follow-ups

### To policy (K04)

18. **Which actions would ask.** A recipe asks its one question (`approve_list`) whenever
    a step is above open/read, because memory cannot tell which steps policy would let
    through in the current mode (an edit-only recipe asks once in balanced mode, where its
    steps alone would not). Proposal, on `PolicyQueries`:
    `def would_ask(self, action: Action, ctx: RequestContext) -> bool` (the table only, no
    question, no log). Then the recipe lists only the steps that would ask and asks
    nothing when none would.

### Answered for other owners

- core request 15 (review edits and the external-text rule): an `add | correction` line
  from the review is saved as a `fact` (`memory/review.py:apply_edits`); rules stay refused
  and the review still cannot change or remove a rule or a correction. Before this it was
  dropped, never written as a correction.
- watch, "To memory": `source="watch"` corrections are accepted; memory items never
  expire (retention purges only turns, actions, offers and unsaved captures), and a watch
  correction no longer replaces another one about a different app (all have
  `about="watch"`, and the text-similarity merge took the older one's place).
- integrations-browser-vault C: `memory/seed.py` imports `gmail.md` and `calendar.md` into
  `memory/apps/<site>.md` on start when the file does not exist; `gmail-shortcuts.md`
  (it has `when:`) stays out.

## Wave 3 review fixes

### To core (K03)

19. **Drop the conversation after a forget (M1, plan task 20).** Memory now posts
    `memory.events.MemoryForgotten(item_id, kind)` after the user forgets an item (tool,
    socket) and after items are removed in `jarvis memory` or by hand (`item_id=""`).
    Every copy memory owns is gone by then (file, index, journal, turns and actions text,
    jarvis.db backups, saved Claude conversations under
    `~/.claude/projects/<state>/claude/`). The live conversation still holds it, so Claude
    can answer from history in the next sentence. Needed in `core/turn.py`: subscribe to
    `MemoryForgotten`, close `self.conversation` and `self.quick`, and set
    `resume_pending = False` so `_earlier()` sends no recap of the turns that said it.
    Also open the conversation with `persist=False`: nothing loads the saved session, and
    with `persistSession: false` Claude Code writes no transcript at all
    (`docs/dev/libraries-claude.md`, section on session/close). Test: forget, then the
    next request opens a new session whose first prompt does not hold the text.
