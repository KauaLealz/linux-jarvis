# Wave 2 evidence: integrations-browser-vault (K13, K14, K27)

Date: 2026-12-28. Real Claude calls: 0. The user's desktop was only read (Atspi
enumeration); every browser interaction ran in the isolated headless GNOME (private session
bus + empty private system bus, temporary XDG dirs). No real vault: `rbw` is **not
installed** on this machine (`command -v rbw` -> missing), so `rbw --version` and the
unlocked check could not run against the real program; a fake `rbw` mimicking 1.15.0's
CLI (verified from its source) was used. The user's clipboard was never touched (a fake
`wl-copy` was used).

Legend: PROVEN = observed in a real channel; CHECKED = unit/fake only; NOT DONE = with reason.

## Requirements

| Code | What | Status |
|---|---|---|
| K13 address | Tab address = the tab's document URL (Gecko `DocURL`, Chromium `URI`), only when its host equals the address bar's | PROVEN (headless GNOME, Firefox + Chrome, section 7); bar edited but not loaded -> None: CHECKED (unit; Atspi cannot type into either bar, so not reproducible headless) |
| K13 private | Private window detection (Firefox title, Chrome name) | PROVEN (headless: Firefox "Private Browsing", Chrome pt-BR "(Modo anônimo)") |
| K13 site | Site = host of the tab; parent-domain lookup for `[sites]` | CHECKED (unit); policy wiring requested (requests D) |
| E1 | Gmail unread search link | CHECKED (unit: exact URL). Not opened by anything yet (requests F) |
| E2 | Compose link; confirmation fields To/Cc/Bcc (all repeated values)/Subject/whole Text | CHECKED (unit). **Not wired**: no question shows them until desktop applies requests F |
| E3 | Calendar day/week/month/agenda links | CHECKED (unit) |
| E4 | New-event link; fields Date/Time (in the link's `ctz` or system zone)/Guests | CHECKED (unit, incl. 22:00 São Paulo crossing midnight UTC). **Not wired** (requests F) |
| K13 notes | Seed app notes for Gmail (+ shortcuts when on) and Calendar | CHECKED (files in `browser/notes/`); import by memory requested (C) |
| S1 | Login: exact host match, question shows site + item, fill, wipe, "login filled" | CHECKED (act tool end to end with real vault backend + fake rbw + fake desktop); `site=candidate.site` requested (B8) |
| S1 refuse | Domain mismatch refused; http tab never gets an https item; tab address without scheme refused | PROVEN for the address side (headless, section 7: Chrome's bar shows no scheme, the backend gives `http://...`, the https item is refused, accounts.google.com refused); match rules CHECKED (unit) |
| S1 lock | Vault closes after 1 h idle (rbw lock_timeout), pinentry is rbw's; status row follows the lock | lock: CHECKED (doctor + fix through the daemon with fake rbw). Status row: PROVEN through the daemon with fake rbw (section 9) |
| S2 | Copy (clipboard cleared after 30 s), generate, save; nothing spoken/shown/sent | Copy + clear: PROVEN with real xclip on a private Xwayland (section 8). Generate/save: CHECKED (fake rbw). **NOT DONE as a feature**: no voice/text entry point (needs a contract change, requests A4) |
| S3 text | Secret filter: vault secrets (keyed digests, constant-time) + generic patterns | CHECKED (function on realistic text, section 5, and unit tests; no outgoing channel observed through it here) |
| S3 image | Refuse image when a password field is open | PROVEN (headless: real Atspi elements of Firefox/Chrome login pages -> True); desktop wiring requested (A1, B6) |
| 32-char | A 32-char password never appears in any text/log | CHECKED (proof script + unit test: results, policy records, debug log, rbw argv) |
| rbw real | `rbw --version` and unlocked check on the real program | NOT DONE: rbw not installed (never configured a vault, as instructed) |

## 1. Live session, read only

```
$ uv run python /tmp/ibv-research/live_address.py     # enumerate browsers, print only hosts
app='Chromium' pid=407947 frame_children=2 private=False host=None (1.5 ms)
app='Google Chrome' pid=1154687 frame_children=2 private=False host=None (1.0 ms)
app='Google Chrome' pid=1154687 frame_children=1 private=False host=None (0.4 ms)
```

Firefox is absent from the live tree (toolkit-accessibility off) and Chrome exposes only
its frame (no `--force-renderer-accessibility`), matching libraries-desktop-audio.md §8.
So the address was proven in the headless session instead.

## 2. Headless GNOME: address, private window, image refusal

Probes are saved in the repo: `tests/desktop/probe_headless_run.sh` (the §15 recipe with
its own home dir) and `tests/desktop/probe_browser_{chrome,firefox}.py`. Each serves a
login page on 127.0.0.1 and opens it in a normal, then a private window.

```
$ tests/desktop/probe_headless_run.sh /usr/bin/python3 tests/desktop/probe_browser_chrome.py
normal: title='Test login - Google Chrome' address='127.0.0.1:36695/login.html' (35 ms) private=False chrome_ui_elements=32 refuse_image=True
after --incognito: title='Test login - Google Chrome' address='127.0.0.1:36695/login.html' (13 ms) private=False ...
after --incognito: title='Test login - Google Chrome (Modo anônimo)' address=None (3 ms) private=True chrome_ui_elements=32 refuse_image=True

$ tests/desktop/probe_headless_run.sh /usr/bin/python3 tests/desktop/probe_browser_firefox.py
normal: title='Test login — Mozilla Firefox' address='http://127.0.0.1:40547/login.html' (29 ms) private=False chrome_ui_elements=40 refuse_image=True
after --private-window: title='Test login — Mozilla Firefox' address='http://127.0.0.1:40547/login.html' (8 ms) ...
after --private-window: title='Test login — Mozilla Firefox Private Browsing' address=None (1 ms) private=True chrome_ui_elements=33 refuse_image=True
```

Found on the way and fixed: Chrome pt-BR marks private windows "(Modo anônimo)" (was
not in the markers); an IP host ("127.0.0.1:port/...") was not taken as an address;
Firefox's first-run "Terms of Use" modal hides the toolbar from Atspi (the probe sets
prefs to skip it; a real profile has accepted it already). Chrome's omnibox exposes
`class: OmniboxViewViews` and the localised name "Barra de endereço e de pesquisa".
No leftover processes (`pgrep` empty after each run).

## 3. Daemon with only these subsystems

```
$ export JARVIS_HOME=/tmp/ibv-home JARVIS_SUBSYSTEMS=integrations.vault,integrations.browser LANG=en_US.UTF-8
$ uv run jarvis && uv run jarvis doctor          # real PATH: rbw missing
● On.
      The password vault program (rbw) is not installed.
      Install it with: sudo apt install rbw, then: rbw config set email <your e-mail> and rbw login.
$ PATH=/tmp/ibv-fakebin/bin:$PATH ... uv run jarvis && uv run jarvis doctor   # fake rbw
  ✓ Service and socket
  ✓ Password vault (rbw)
  ✓ Vault closes after 1 h without use
  ✓ Clipboard tool for copied passwords
# after setting lock_timeout=900 in the fake vault:
  ✗ Vault closes after 1 h without use
      rbw lock_timeout is 900 s.
      rbw config set lock_timeout 3600
$ cat /tmp/ibv-fakebin/argv.log      # every rbw call the daemon made
["unlocked"] ["--version"] ["unlocked"] ["config", "show"] ...
```

## 4. Login, refusal, copy and filter (proof script, fake rbw + fake desktop)

```
$ uv run python /tmp/ibv-research/proof.py
1. act login -> [0] ok: done | changed: filled
   question fields: {'Site': 'mail.google.com', 'Login': 'Gmail - work'} category: login
2. act login on accounts.google.com -> ok: false | reason: no saved login matches this exact site | next: Ask the user to sign in themselves.
3. copy -> password copied; the clipboard clears in 1 s
   clipboard events: ['COPY', 'TERM', 'CLEAR']
4. look text after filter: window: Firefox | Gmail | [3] entry "Password" text "[redacted:password]" | [4] text "your new password is [redacted:password]."
5. 32-char password present in results/records/debug log/rbw argv: False (log 276 bytes, argv lines 5)
```

"[0] ok: done" comes from the fake desktop; the real step must say only "login filled"
(requests B1).

## 5. Secret filter on a realistic text

```
De: banco@exemplo.com.br
Seu código de verificação é [redacted:code]. Não compartilhe.
Cartão final [redacted:card], CPF [redacted:cpf], CNPJ [redacted:cnpj].
.env: ANTHROPIC_API_KEY=[redacted:api key] DB_PASSWORD=[redacted:password]
git remote: https://ana:[redacted:api key]@github.com/ana/site.git
Reunião amanhã às 14:00 com a Ana, pedido 12345, ano 2026, telefone (11) 3456-7890.
vault login typed: [redacted:password]

340200 chars filtered in 207 ms
```

## 6. Checks

```
$ uv run pytest -q tests/unit/vault tests/unit/browser tests/test_import_boundaries.py tests/contract
$ uv run ruff check / ruff format --check / pyright   (my paths and tests)
```
Results are in the final report of this wave (all green at commit time).

## Fix pass (review findings)

### 7. Headless GNOME: the address is the document URL, checked against the bar

Probe `tests/desktop/probe_address_document.py` serves `http://127.0.0.1:<port>/login.html`
and checks a Google item (`https://accounts.google.com/`) and two local items (the `http`
URL and the same URL with `https`).

```
$ tests/desktop/probe_headless_run.sh /usr/bin/python3 tests/desktop/probe_address_document.py firefox
loaded: bar='http://127.0.0.1:34057/login.html' address='http://127.0.0.1:34057/login.html' (34 ms) google_item=refused local_item='Local test'
$ tests/desktop/probe_headless_run.sh /usr/bin/python3 tests/desktop/probe_address_document.py chrome
loaded: bar='127.0.0.1:33843/login.html' address='http://127.0.0.1:33843/login.html' (42 ms) google_item=refused local_item='Local test'
set_text_contents on the bar -> False; bar now '127.0.0.1:33843/login.html', focused=False
```

Chrome's bar has no scheme; the backend now gives the document's `http://` URL, so the
`https` item is refused (before the fix the tab address was `127.0.0.1:.../login.html`
and the http check never ran). Document attributes seen: Firefox `{'MimeType', 'DocURL'}`,
Chrome `{'Title', 'MimeType', 'DocType', 'URI'}`; hidden tabs' documents are not SHOWING,
and iframes sit inside the top document, which the walk never enters. Typing into either
bar through Atspi did not work (Chrome `set_text_contents` -> False; Firefox the same in the
reviewer's probe), so the "edited bar, page focused" case is covered by unit tests only
(`test_text_typed_in_the_bar_but_not_loaded_is_refused`).

### 8. Clipboard copy and clear with a real tool (isolated display)

Headless Mutter has no keyboard on its seat, so `wl-copy`/`wl-paste` cannot reach its
clipboard ("This seat has no keyboard"). The probe starts a private rootless Xwayland
(`:97`) on the headless compositor and uses the xclip path; `clear_after` = 2 s.

```
$ tests/desktop/probe_headless_run.sh /usr/bin/python3 tests/desktop/probe_clipboard.py x11
display: :97 copy argv: ['/usr/bin/xclip', '-selection']
after copy: paste exit 0, holds the password: True, pending clears: 1
after 2 s: paste exit 0, holds the password: False, bytes on clipboard: 0, pending clears: 0
failing tool: vault_clipboard_failed: The clipboard tool xclip failed (exit code 1), so nothing was copied. | ...
```

Found on the way and fixed: the clear step (`xclip -i /dev/null`) forks a child that kept
the captured pipes open, so each clear waited its 3 s timeout and logged a false "could not
clear". It now runs without pipes.

### 9. Status row follows the lock (daemon, fake rbw)

```
$ JARVIS_HOME=/tmp/ibv-home2 JARVIS_SUBSYSTEMS=integrations.vault,integrations.browser PATH=/tmp/ibv-fakebin/bin:$PATH uv run jarvis
$ uv run jarvis status --json   -> integrations.vault: 'vault open'
# fake vault locked; 62 s later (older than the 60 s refresh age):
$ uv run jarvis status --json; uv run jarvis status --json   -> 'vault locked'
$ cat /tmp/ibv-fakebin/argv.log   -> ["unlocked"] ["unlocked"]   (no unlock window, no timer reset)
```

### 10. Checks after the fix pass

```
$ uv run pytest -q tests/unit/vault tests/unit/browser tests/test_import_boundaries.py tests/contract
73 passed
$ uv run ruff check / ruff format --check / pyright on integrations/browser, integrations/vault,
  tests/unit/{browser,vault}, tests/desktop/probe_*.py -> all clean, 0 errors
```

## Wave 3 follow-ups

| Item | Status | Evidence |
|---|---|---|
| A1/A2 re-exports: `address.py`, `sites.py`, `filter.py` stay stdlib-only | CHECKED | `test_contract_helpers_stay_stdlib_only` imports the three in a fresh interpreter and lists every non-stdlib module loaded: only the `linux_jarvis` packages on the way. Mutation: `import gi` appended to `filter.py` makes it fail (`['gi', 'gi._e...', 'gio', ...]`); reverted |
| Stale "Not in the SecretFilter protocol yet" comment in `filter.py` | DONE | removed; the method stays (desktop's backend reads it through the `secrets` slot) |
| A4 vault side: `site_target`, `save_clipboard_password`, `Clipboard.read_secret` | PROVEN (clipboard read, real xclip, isolated display) / CHECKED (save through fake rbw) / BLOCKED (real rbw: `rbw` not installed, needs: sudo apt install rbw) | below |
| A4 `password` act step wired in `tools/act.py` and `desktop/` | NOT DONE here | outside this owner's paths (desktop owns `tools/act.py` and `desktop/`); exact wiring written in `docs/dev/requests/integrations-browser-vault.md` A4. Not wired at the time of this commit (`git status` on `src/linux_jarvis/tools`, `src/linux_jarvis/desktop`: clean) |
| Items generated or saved from an `http://` tab | CHECKED | the item URI keeps `http://` (before: always `https://`, so login on that same http page refused the item): `test_generated_on_an_http_page_is_found_there_again` |

What changed:

- `Clipboard.read_secret()` runs `wl-paste --no-newline --type text/plain` (Wayland) or
  `xclip -selection clipboard -o` (X11), reads into a preallocated bytearray (select with a
  3 s deadline), drops one trailing line break, refuses empty, multi-line or over 1024
  bytes (`vault_empty_clipboard`), wipes the read buffer and returns a fresh bytearray.
- `RbwVault.save_clipboard_password(target)` = `save_password(target, read_secret())`
  (rbw's stdin, wiped in `finally`, learned by the secret filter).
- `site_target(tab_url)`: item named after the tab's host; None for non-http(s) tabs.

Real clipboard read (isolated headless GNOME, private rootless Xwayland `:97`, the user's
clipboard never touched; throwaway probe `/tmp/ibv-w3/probe_paste.py`, same recipe as
section 8):

```
$ PROBE_HOME=/tmp/ibv-w3/home LANG=C.UTF-8 tests/desktop/probe_headless_run.sh /usr/bin/python3 /tmp/ibv-w3/probe_paste.py
socket after 300ms
paste argv: ['/usr/bin/xclip', '-selection', 'clipboard', '-o']
read_secret: type bytearray, length 32, equals the copied password: True
after clear: vault_empty_clipboard: The clipboard has no password to save.
```

Checks:

```
$ uv run pytest -q tests/unit/browser tests/unit/vault tests/test_import_boundaries.py tests/contract
79 passed in 7.36s
$ uv run ruff check / ruff format --check / pyright on integrations/browser, integrations/vault, tests/unit/{browser,vault}
All checks passed! / 24 files already formatted / 0 errors, 0 warnings, 0 informations
$ command -v rbw gitleaks   -> (none): real rbw save and the secret scan stay BLOCKED
```

## Wave 3 fix pass: the filter knows the whole vault (S3, plan 2593-2596)

Finding: the secret filter knew only the passwords used in this run (login, copy,
generate, save). A vault password shown in a window (notes app, `.env` in an editor, a
terminal) and not used since start was not removed. Fixed at the root:

- `Rbw.on_unlocked` is called each time an rbw call finds the vault unlocked.
- `VaultService` then runs `RbwVault.learn_vault()` once per run in the background: `rbw
  list --raw`, then `rbw get` for each login item, each password hashed into the filter
  (keyed digest) and wiped. `rbw unlocked` is checked before each `get` and the load stops
  on a lock, so it never opens rbw's unlock window. Notes and cards are not read.
- Vault locked at start: nothing is read; the load runs the first time the vault is seen
  unlocked (a login, the status refresh).
- shortcut: items added outside Jarvis after the load are known only once used here;
  evolve: reload when `rbw list` changes.

| Item | Status | Evidence |
|---|---|---|
| Unused vault password removed from text | CHECKED | `test_filter_knows_every_vault_password_not_only_used_ones` (fake rbw); fails with the hook removed |
| Locked vault: no read, no unlock window; learned after unlock | CHECKED | `test_locked_vault_is_learned_once_the_user_unlocks_it` |
| Stops when the vault locks mid-load | CHECKED | `test_learn_vault_stops_when_the_vault_locks`; fails without the per-item `rbw unlocked` |
| Load at daemon start | PROVEN (daemon, fake rbw) | below |
| With the real rbw | BLOCKED | `rbw` not installed (needs: sudo apt install rbw) |

```
$ JARVIS_HOME=/tmp/vault-s3/home JARVIS_SUBSYSTEMS=integrations.vault PATH=/tmp/vault-s3/bin:$PATH uv run jarvis
● On.
$ cat /tmp/vault-s3/argv.log
["unlocked"] ["unlocked"] ["list", "--raw"] ["unlocked"] ["get", "--", "id-gmail"] ["unlocked"] ["get", "--", "id-google"] ["unlocked"] ["get", "--", "id-bank"]
$ grep "secret filter" .../state/log/daemon.jsonl
{"level": "info", "logger": "linux_jarvis.integrations.vault.backend", "msg": "secret filter knows 3 vault passwords"}
$ grep -c "<32-char password>" daemon.jsonl argv.log  -> 0, 0
# same with the fake vault locked:
$ cat /tmp/vault-s3/argv2.log
["unlocked"]
```

Cost: `redact` on 20 000 characters of code with 500 learned passwords took 146 ms (233 ms
with one password holding a space, which makes its length slide over the whole text).

```
$ uv run pytest -q tests/unit/vault tests/unit/browser tests/unit/mcp tests/test_import_boundaries.py tests/contract
126 passed
$ uv run ruff check / ruff format --check / pyright on integrations/vault, tests/unit/vault -> clean, 0 errors
```
