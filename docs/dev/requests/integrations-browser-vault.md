# Requests from integrations-browser-vault (wave 2)

Owner: integrations-browser-vault (K13, K14, K27). Each item says what, why and the exact
signature. Until applied, the code works around it locally (noted per item).

The desktop integration note lives here, in sections B and F; `docs/dev/requests/desktop.md`
has a pointer to them (section "From integrations-browser-vault").

**Changed in the fix pass (read before wiring):** `BrowserBackend.current_url` now returns
the URL of the tab's top document (Gecko `DocURL`, Chromium `URI`, always with its scheme,
e.g. `http://www.example.com/login` where Chrome's bar shows `example.com/login`), and only
when its host equals the host in the address bar. Text typed into the bar but not loaded,
a focused bar, or a window whose page is not readable (Chrome started without
`--force-renderer-accessibility`) gives `None`: treat it as an unknown site (D).
The vault refuses a tab address without `http://` or `https://`.

## A. Foundation: contracts

### A1. `integrations/vault/api.py`: image refusal on `SecretFilter`

**Status (wave 3): done, as a re-export.** `vault/api.py` re-exports `ElementInfo` and
`image_must_be_refused` from `vault/filter.py` (a pure function, not a `SecretFilter`
method; deviations.md "Shared contract helpers"). `filter.py` stays stdlib-only, checked by
`tests/unit/browser/test_browser.py::test_contract_helpers_stay_stdlib_only`.

Why: S3, "no image is sent with a password field open" (plan 1029-1031, 2594). The desktop
backend takes the image but cannot import vault internals (import boundary), so the check
must be reachable through the `secrets` slot, which desktop may read.

```python
class ElementInfo(Protocol):          # what desktop already has per walked element
    @property
    def role(self) -> str: ...        # Atspi role name, e.g. "password text"
    @property
    def showing(self) -> bool: ...    # SHOWING state
    @property
    def attributes(self) -> Mapping[str, str]: ...  # Atspi object attributes

@runtime_checkable
class SecretFilter(Protocol):
    def redact(self, text: str) -> str: ...
    def image_must_be_refused(self, elements: Iterable[ElementInfo]) -> bool: ...

class NotBuiltSecretFilter:            # fails closed
    def image_must_be_refused(self, elements) -> bool: return True
```

Implemented today in `integrations/vault/filter.py` (`ElementInfo`,
`VaultSecretFilter.image_must_be_refused`). Proven in headless GNOME: Firefox and Chrome
login pages give `True` (role "password text").

### A2. `integrations/browser/api.py`: private-window markers and the site lookup as pure functions

**Status (wave 3): done, as re-exports.** `browser/api.py` re-exports `host_of`,
`is_private_window` (from `address.py`) and `site_keys`, `lookup_site` (from `sites.py`);
both modules stay stdlib-only (same test as A1).

Why: `WindowInfo.private` is set by desktop, and the site permission lookup is done by
policy; neither may import `integrations.browser` internals. Move these pure functions
(no I/O) into the contract so both use one implementation:

```python
def is_private_window(app: str, *names: str) -> bool        # from browser/address.py
def site_keys(host: str | None) -> list[str]                # from browser/sites.py
def lookup_site[V](host: str | None, sites: Mapping[str, V]) -> tuple[str, V] | None
```

Markers verified in headless GNOME: Firefox "... — Mozilla Firefox Private Browsing",
Chrome pt-BR "... - Google Chrome (Modo anônimo)" (also en "(Incognito)", "(anônima)",
Edge "[InPrivate]"). `api.py` could re-export them from the browser modules (an import
inside its own package passes the boundary test), but that would load behaviour with the
contract; copying the three small bodies (and their constants) keeps `api.py` pure.

Alternative if A2 is refused: add `async def is_private(self, window) -> bool` to
`BrowserBackend` (already implemented on `AtspiBrowser`) and have tools OR it into
`win.private` after `desktop.window()`.

### A3. `tools/runtime.host_of`: opaque addresses have no host

`host_of("about:blank")` returns `"about"` today (`urlsplit("//about:blank")`). Same for
`data:`, `javascript:`, `mailto:`. Use the vault's rule: no `://` and a scheme prefix not
followed by a digit -> `None`. Reference: `integrations/vault/backend.normalized_host`.

### A4. A way to run S2 (copy, generate, save a password) — blocks K27

**Done (desktop, wave 3).** `tools/act.py` wires the step as below (one per call; copy and
save alone and without a `look`; the vault must be `RbwVault`, else "the vault is not
running"); `classify` gives copy LOGIN, generate and save SEND_CHANGE;
`desktop/act.py` fills a generated password into every password field except one named
current/old and answers "new password filled and saved in the vault"; `plan_act` fails
"no password field on this page" before the vault saves anything. The address is checked
again right before the vault call. Proven headless with a stand-in vault on a real GTK 4
form (rbw is not installed here); evidence: `docs/dev/evidence/wave2-desktop.md`,
"Wave 3 follow-ups".

**Status (wave 3): vault side done; the step itself is desktop's to wire.** Foundation
added `password` to `desktop/api.STEP_KINDS` and to the `act` description. What the
vault offers (`integrations/vault/backend.py`; `tools/` may import it):

- `site_target(tab_url, user="") -> SaveTarget | None`: a new item named after the tab's
  host (lowercase punycode), URI `https://<host>/` (`http://` for an http tab); None when
  the tab is not an http(s) page.
- `RbwVault.copy_password(candidate) -> str`: "password copied; the clipboard clears in 30 s".
- `RbwVault.generate_password(save=target) -> Credentials`: saves the new item, returns the
  password for desktop to fill; the caller wipes it.
- `RbwVault.save_clipboard_password(target) -> str` (new): reads the clipboard (wl-paste or
  `xclip -o`) straight into a bytearray, saves it through rbw's stdin, wipes it;
  "password saved in the vault as '<host>'". Empty, several lines or over 1024 bytes:
  `vault_empty_clipboard`, nothing saved.

The exact wiring in `tools/act.py` (owner desktop; it is the vault part of `act`):

```python
from linux_jarvis.integrations.vault.backend import RbwVault, site_target

kinds = [s["password"] for s in steps if "password" in s]
if kinds:
    kind = kinds[0]
    if len(kinds) > 1 or kind not in ("copy", "generate", "save"):
        return fail('one {"password": "copy|generate|save"} step per call', "Fix the steps.")
    if kind != "generate" and len(steps) > 1:
        return fail("a password copy or save step goes alone in its act call", "Split the steps.")
    if any("login" in s for s in steps):
        return fail("a login and a password step cannot share a call", "Split the steps.")
    vault = backends.vault
    if not isinstance(vault, RbwVault):
        return fail("the vault is not running", "Run: jarvis doctor")
    url = await backends.browser.current_url(win)
    if kind == "copy":
        candidate = await vault.find_login(url or "")   # LOGIN, fields Site/Login (like login)
    else:
        target = site_target(url)                        # None -> fail("this page is not an http or https site", ...)
        fields.update({"Site": host_of(url), "Saves as": target.name})
        action = action.stricter(Category.SEND_CHANGE)   # it writes to the vault
# perform(): re-check host_of(current_url(win)) against the same host first (B2), then
#   copy:     return ok(await vault.copy_password(candidate))
#   save:     return ok(await vault.save_clipboard_password(target))
#   generate: creds = await vault.generate_password(save=target)
#             desktop.act(win, steps, credentials=creds, ...) fills it; wipe in finally
```

Desktop: `classify` gives `password` copy LOGIN ("copy the saved password"), generate and
save SEND_CHANGE; `desktop/act.py` fills a generated password into every SHOWING password
field (new + confirm) with `set_text`, like `_login`, and answers only
"new password filled and saved in the vault"; copy and save never reach `desktop.act`.
`site=` of the action is the same host that chose the item or the target (B8).

There is no entry point yet, so K27 cannot be used by voice or text until this lands
(`desktop/api.STEP_KINDS` and `server.KNOWN_COMMANDS` are contracts; no wave owner may
add the step or the command). The vault side is done (`RbwVault.copy_password`,
`generate_password`, `save_password`, all returning text without the secret). Proposal
(recommended first):

1. New `act` step kind `{"password": "copy" | "generate" | "save", ...}` in
   `desktop/api.STEP_KINDS` and `tools/act.py` (schema budget: ~120 characters):
   - `copy`: like login, find the item for the tab's exact host, ask (category LOGIN,
     fields Site/Login), `vault.copy_password(candidate)`; Claude gets
     "password copied; the clipboard clears in 30 s".
   - `generate`: `vault.generate_password(save=SaveTarget(name, user, tab_url))`, then
     desktop fills it into the numbered password field(s) like a login step
     (`credentials=`), wipe; category SEND_CHANGE (it saves to the vault).
   - `save`: read the clipboard into a bytearray (wl-paste, `readinto`), then
     `vault.save_password(target, pw)`; category SEND_CHANGE.
2. Or a socket command `vault` (KNOWN_COMMANDS, owner `integrations.vault`) plus a
   `jarvis vault copy|generate|save` CLI, authorized through `tools.runtime.authorized`.

Both slots must keep "nothing spoken, shown or sent" (plan 1023).

## B. Desktop (tools/act.py, desktop backend): the login step

The vault side of S1 is registered (slot `vault`). For the login to meet plan 1028-1036
and 2470-2478, desktop's part must do:

1. **Answer only "login filled".** For a `{"login": true}` step, `StepResult.text` must be
   exactly `"login filled"` (today the fake returns "done"). Never the username, the item
   name or any field value.
2. **Re-check the address right before typing** (time-of-check/time-of-use: the tab can
   navigate between the question and the fill). In `tools/act.py` `perform()`, before
   `backends.vault.credentials(candidate)`:
   ```python
   now = await backends.browser.current_url(win)
   if host_of(now) != candidate.site:
       return fail("the page changed before the login was filled", "Look again and ask for the login again.")
   ```
   (`host_of` must give the same answer as the vault: see A3; the vault compares the
   lowercased punycode host.)
3. **Type, then wipe at once.** Fill the username field and the password field with
   `Atspi.EditableText.set_text_contents` (or insert_text, whose length is in UTF-8 bytes),
   decoding the password only for that call: `creds.password.decode()` makes one `str`
   that cannot be wiped; keep it local to the call and drop it immediately. Never paste
   the password through the clipboard (other apps could read it). `act.py` already wipes
   in `finally`.
4. **Which fields.** The first SHOWING `password text` element of the focused form is the
   password; the username is the nearest preceding SHOWING entry in the same form (or
   the one with `autocomplete=username`/`type=email` attributes). If no password field
   is showing, fail the step with "no password field on this page".
5. **Filter what comes back.** The snapshot returned after a login (and every `look`) must
   go through `backends.secrets.redact` (the vault taught it the password when it read
   it) and drop the value of `password text` fields (plan 1966, step 4).
6. **Done (desktop, wave 3)** with the pure `vault.api.image_must_be_refused`. **Images.** Before returning `look(image=True)`, call
   `backends.secrets.image_must_be_refused(elements)` with the walked elements (A1) and
   refuse the image when True: "a password field is open, so no image is sent".
7. **Done (desktop, wave 3).** **Private windows.** Set `WindowInfo.private` with `is_private_window(app, title,
   frame_name)` (A2). Chrome's private marker is only in the frame's accessible name
   in some versions; the title carried it in the headless test.

8. **Done (desktop, wave 3)**, also for the `password` step. **One address decides both the question and the item** (security). Today
   `tools/act.py` sets `site = await site_of(win)` (read 1) and then calls
   `current_url(win)` again for `find_login` (read 2). In Autonomous mode, login is
   approved per site (plan 364-365), so `Action.site` from read 1 could approve site A
   while the item matched on read 2 is for site B. When a login candidate exists, build
   the action with the candidate's host:
   ```python
   if candidate is not None:
       site = candidate.site          # the same read that chose the item
   action = Action("act", plan.category, plan.summary, app=win.app, site=site, ...)
   ```
   and keep item 2 (the re-check right before typing). `candidate.site` is the lowercase
   punycode host; `runtime.host_of` should give the same form (A3).

Chrome note (from the headless run): the omnibox is an `entry` named
"Barra de endereço e de pesquisa" with attribute `class: OmniboxViewViews`, but only when
Chrome runs with `--force-renderer-accessibility` (desktop's open/wake-up path).

## C. Memory: seed app notes

`src/linux_jarvis/integrations/browser/notes/` ships `gmail.md`, `gmail-shortcuts.md` and
`calendar.md` (front matter: `about`, `site`, `source: seed`, `keywords`; `when:` on the
shortcuts note). Memory cannot import the browser package, so please import them as
files: `Path(linux_jarvis.__file__).parent / "integrations/browser/notes"`, into
`memory/apps/<site>.md` on first run when the file does not exist yet.
`gmail-shortcuts.md` should be added only when Gmail's keyboard shortcuts are on (plan
2016: "Os atalhos do Gmail entram na ficha do site quando estiverem ligados"); until
someone detects that, leave it out.
**Done (memory, wave 3):** `memory/seed.py` creates `memory/apps/mail.google.com.md` and
`calendar.google.com.md` on start when missing; notes with `when:` stay out.

## D. Policy: the site lookup

Use `lookup_site(host, apps_toml["sites"])` (A2) for `Action.site`, so
`internetbanking.meubanco.com.br` gets the `meubanco.com.br = "blocked"` line. When the
window is a browser and `Action.site` is None (address unknown, e.g. the bar is being
edited), treat the site as unknown, not as "allowed through the app".

**Done (policy, wave 3):** the engine takes the site's entry from
`integrations.browser.api.lookup_site(host, state.sites)` (most specific key wins) in
`authorize` and in `app_permission`. A browser window (`Action.window` set, browser app)
with `site=None` counts as `on_request`: it runs inside the user's request and is never
read on its own (the watcher), whatever the app allows. Browser detection uses
`is_private_window(app, "private browsing")` (marked shortcut) until the api exports
`is_browser` (asked in requests/policy.md).

## E. Setup / installer

- The vault needs `rbw` (plan 2751) and, for copy, `wl-clipboard` (`wl-copy`, present
  here) or `xclip`. Doctor (integrations.vault) reports both.
- `rbw config set lock_timeout 3600` is offered by `jarvis doctor` (fixable check); it is
  rbw's default, and it is an idle timer (verified in rbw 1.15.0 source: every
  decrypt resets it; `rbw unlocked` does not).

## F. Desktop: show the real e-mail and event data before send or save (E2, E4)

`integrations/browser/links.py` has the field builders; nothing calls them yet, so today
no question shows recipient, subject and text (E2, plan 686-687) or date, time and
guests (E4, plan 692-693) from them. `tools/` may import `integrations.browser`.

1. **Done (desktop, wave 3).** **`tools/open.py`**: when the target is a Gmail compose link (`view=cm`) or a Calendar
   new-event link (`action=TEMPLATE` or `/eventedit`), merge the fields into the action:
   ```python
   from linux_jarvis.integrations.browser.links import fields_from_link
   extra = fields_from_link(target) if target.startswith("https://") else None
   fields = {"Open": target, **(extra or {})}
   ```
   `fields_from_link` shows every repeated `to`/`cc`/`bcc`, the whole text (never cut),
   and times in the link's `ctz` zone (or the system's).
2. **Done (desktop, wave 3)**, with one change: desktop may not import `browser.links`,
   so `plan_act` (`desktop/forms.py`) passes the values under `email.*`/`event.*` keys and
   `tools/act.py` calls `email_fields`/`event_fields`; unreadable values give a "Check on
   screen" line. Matched by pt/en element names, not checked on the live sites (no Google
   account in the isolated session). **`act` Send / Save click in Gmail or Calendar** (`desktop.plan_act`): when the
   window's site is `mail.google.com` and the click is the Send button ("Send"/"Enviar"),
   read the compose fields from the same listing (recipients, "Subject"/"Assunto", the
   message body) and put `email_fields(to, subject, text, cc=..., bcc=...)` into
   `ActPlan.fields`; for `calendar.google.com` Save ("Save"/"Salvar"), use
   `event_fields(title, start, end, guests=...)` with the values read from the form. If
   the values cannot be read, the question must say so instead of showing nothing.
