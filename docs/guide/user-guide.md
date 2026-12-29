# User guide

How to live with Jarvis day to day. Install and the command list are in the
[README](../../README.md); this guide covers what happens after.

## Asking

- **By voice.** Say “Jarvis” and your request in one breath (“Jarvis, open the
  project”), or press **Super+J** and talk. For a few seconds after an answer you can
  follow up without the name.
- **By text.** `jarvis "open the project"` in any terminal. The steps show up as they
  happen; Ctrl+C cancels only that request. Pipe text in as context:
  `npm test 2>&1 | jarvis "why did it fail?"`.
- **Language.** It follows your Ubuntu language (Portuguese or English). Set
  `language = "pt"` or `"en"` in `config.toml` to force one.

Some short phrases work without Claude and answer within a second: “stop everything”,
“cancel that”, “continue”, “volume up”/“volume down”, “pause the music”, “next song”,
“lock the screen”, “mute yourself”, “stop listening”, “stop looking”, “careful mode”,
“balanced mode”, “auto mode”, “what time is it”, “what day is it”, and the Portuguese
forms of each. While it is talking, a single “stop” is enough.

## Answering questions

When an action needs your yes, the question shows the real action (command, recipient,
content), where the request was born: in the terminal for a text request, spoken and in a
notification with buttons for a voice request. Answer “yes” or “no”. **No answer in 60
seconds is a no.**

A routine (recipe) asks once, at the start, for every step that needs a yes.

## Apps and sites

Each app has one of three permissions:

| Permission | What Jarvis may do | Suggested for |
|---|---|---|
| Allowed | Look on its own and use it | browser, editor, terminal, files, LibreOffice |
| Only when I ask | Read and use it inside one of your requests; never look on its own | chats, e-mail, contacts |
| Blocked | Nothing, until you change it | banks, finance, password managers |

- The first time a new app opens, a notification asks: Allow, Only when I ask, Block.
- Banking sites start blocked and web e-mail starts as “only when I ask”. Private
  browser windows are always left out.
- `jarvis apps` shows the whole list: arrows to pick and change, `/` to search, Enter to
  save, Esc to leave.
- **Tightening is immediate; loosening needs your click on the screen.** A video, another
  person talking or Jarvis itself cannot loosen anything. The choices live in
  `~/.config/jarvis/apps.toml`, which Claude can read but not change.

## Modes

`careful`, `balanced` (default) and `auto`; the table is in the README. Change with
`jarvis mode`, by voice (“careful mode”) or from the tray icon. `jarvis mode auto --for 1h`
goes back after an hour. Some things are never delegated in any mode: paying, sudo, the
vault's master password, verification codes, deleting for good, giving someone access.

## Memory and recipes

- “Remember that Ana is the designer” saves it; “forget that” removes it from the files,
  the index and the copies.
- Memory is plain text under `~/.local/share/jarvis/memory/`. `jarvis memory` lists,
  searches, edits and undoes changes, recipes included.
- After a new task works, it saves a **recipe** with the steps and their parameters, and
  reuses it next time. A recipe that fails twice in a row stops being used until it is
  saved again.
- **Teach it:** say “learn this”, do the task once, then say “done”. It turns what you did
  into a recipe.
- Passwords, codes and document numbers are filtered out before anything is saved.
  Conversation text is kept 30 days (`privacy.keep_conversations_days`); what became
  memory stays until you delete it.
- Text from sites, e-mails and meetings never becomes a rule on its own.

## Reminders and routines

“Remind me at 3 pm to call Ana”, “every weekday at 9, summarize my unread e-mail”. At the
set time each reminder runs as a request, with the same permissions as one you make then.
With the screen locked, reminders show no details and wait for you to unlock.

A morning summary can run every day: set `schedule.morning_summary = "08:00"` in
`config.toml`.

## Looking at the screen (offers)

In balanced and auto mode it looks at allowed apps every minute and may offer help, for
example when a test fails in a terminal. It only offers; it cannot act from a look.
Answer “not now”, or “never suggest that” to stop that kind of offer.
`jarvis watch 5m` looks less often; `jarvis watch off` stops it. When your Claude plan
passes 80% of its limit it looks every 5 minutes; past 95% it stops looking and tells you
when the quota is back.

## Calls and app audio

`jarvis listen` (or asking it to listen to a call) transcribes the app that is playing
sound, after your yes. Blocked apps are refused. `jarvis listen off` stops. It can then
summarize the call and, with your yes, save notes or create tasks through your MCP
servers.

## Your MCP servers and rules

- `jarvis mcp` lists your servers. `jarvis mcp import` brings the ones you use in
  Claude Code; `jarvis mcp import <name>` brings one. `jarvis mcp on|off <name>` turns a
  server on or off. Tokens go to the Ubuntu keyring, never to a file.
- When a server is turned on, you choose whether its read-only actions run without
  asking; everything else follows the mode, and a new action asks the first time.
- `jarvis rules` opens `~/.config/jarvis/rules.md` in your editor. Rules can make it
  more careful, never less. Per-server rules go in `~/.config/jarvis/rules/<server>.md`.
- Examples: [`docs/examples/mcp.json`](../examples/mcp.json),
  [`docs/examples/rules.md`](../examples/rules.md),
  [`docs/examples/rules/meet.md`](../examples/rules/meet.md).

## Tray icon

The icon in the top bar shows the mode and lets you close the microphone, stop listening,
stop looking and turn Jarvis off, without a terminal. It turns orange while the mouse and
keyboard are in use.

## Settings

`~/.config/jarvis/config.toml` (created with defaults):

| Key | Default | What it does |
|---|---|---|
| `language` | `auto` | `auto`, `pt` or `en` |
| `voice.portuguese` / `voice.english` | Antonio / Ryan (Edge TTS) | the voices |
| `voice.follow_up_seconds` | `8` | how long it waits for a follow-up without the name |
| `voice.quiet_hours` | `22:00-07:30` | in this window it answers only in writing |
| `voice.keep_model_loaded` | `true` | `false` frees about 0.9 GB when idle |
| `voice.microphone` | `auto` | which microphone; never a Bluetooth headset by default |
| `keys.talk` / `keys.stop` | `<Super>j` / `<Super><Shift>j` | the two shortcuts |
| `watch.interval` / `watch.offer_every` | `1m` / `10m` | how often it looks, and at most one offer per |
| `claude.default` / `quick` / `deep` | `sonnet` / `haiku` / `opus` | models for normal requests, looks and memory review, and hard tasks |
| `privacy.keep_conversations_days` | `30` | how long conversation text is kept |
| `privacy.keep_audio` | `false` | keep voice recordings |
| `schedule.morning_summary` | `off` | a time like `"08:00"` |

Speech is generated by Microsoft Edge TTS (the text to speak goes to Microsoft). When it
does not answer in time, a local voice speaks instead.

## Where things live

| Path | What |
|---|---|
| `~/.config/jarvis/` | `config.toml`, `apps.toml`, `mcp.json`, `rules.md`, `rules/` |
| `~/.local/share/jarvis/` | memory, the database, reminders, models |
| `~/.local/state/jarvis/` | the technical log (no screen or speech content, 7 days), long outputs, undo copies |
| `~/.local/share/linux-jarvis/` | the installed program and its versions |

## When something is wrong

1. `jarvis doctor` checks every part (Claude Code, app reading, Window Calls, microphone,
   voice, MCP servers) and offers the fix.
2. Every error says what happened and how to fix it, for example: “Claude Code is not
   signed in: `claude auth login`”.
3. `jarvis log` shows what it read, did and asked, and who allowed it.
4. To report a bug, attach the file from `jarvis doctor --report`; it contains no personal
   data. Security problems go privately, see [SECURITY.md](../../SECURITY.md).

## Update and remove

`jarvis update` shows what changes, installs the new version next to the current one and
switches; if the service does not come up in 30 seconds, it goes back. The database is
copied before each migration.

`packaging/install.sh --remove` removes the service, the environment, the models and the
settings the installer changed, then asks before deleting memory and configuration.
