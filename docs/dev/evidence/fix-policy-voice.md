# Fix pass: policy, voice and the secret filter

Date: 2026-12-28. No real Claude call, microphone, speaker or live desktop was used.

## Lock state at start, without the watch subsystem (PROVEN, private bus)

Real daemon with `JARVIS_SUBSYSTEMS=policy`, `JARVIS_HOME` in a temp dir, a private
`dbus-daemon --session` and a stand-in `org.gnome.ScreenSaver` (GetActive = true). The
policy service asks the screen saver itself (`schedule.lock.ScreenLockWatch`); then the
stand-in flips to false and emits `ActiveChanged`:

```
at start: engine.locked = True | voice look allowed = False locked
after unlock: engine.locked = False | voice look allowed = True mode:balanced
daemon exit 0
```

Until the first answer the state is "not known yet": policy refuses voice requests as
`locked`, voice holds the request (CHECKED: `tests/unit/policy/test_engine.py`,
`tests/unit/policy/test_service.py`, `tests/unit/voice/test_service.py`).

## Other items (CHECKED, unit tests)

- `jarvis undo` runs shell's `command` step (`test_undo.py`).
- A full disk while writing the action log raises `disk_full` with a fix (`test_engine.py`,
  SQLite `max_page_count`).
- A voice request that crashes says "Something went wrong with that request; jarvis doctor
  shows more." (`test_service.py`).
- Dates: the local fallback filter (used when the vault filter is not running, as in the K32
  run 1) masked `2026-12-29T15:00` as `•••29T15:00`; it now keeps ISO dates and times and
  `29.12.2026`. The vault filter's card pattern no longer joins two ISO dates
  (`2026-11-29 2026-12-02` was `[redacted:card]`: 3 of 1460 sampled date texts,
  0 of 14600 after). CPF, CNPJ and Luhn cards are still masked in both (`test_engine.py`,
  `tests/unit/vault/test_filter.py`).
