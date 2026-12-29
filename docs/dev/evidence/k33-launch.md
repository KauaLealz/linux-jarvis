# K33 public launch material (plan 1277-1327, 2988-2990)

Status words: PROVEN (observed in a real channel), CHECKED (tests or static checks only),
BLOCKED (needs something missing here), NOT DONE.

| Requirement | Status | Evidence |
|---|---|---|
| README in English: what, requirements, install, first run, commands, privacy table (plan 1071-1098), limits | CHECKED | `README.md`; every command checked against the real CLI below |
| User guide in English | CHECKED | `docs/guide/user-guide.md`; settings keys from `config.py` `DEFAULT_TOML` |
| Portuguese README | CHECKED | `docs/guide/README.pt-BR.md` |
| SECURITY.md, private disclosure | CHECKED | private vulnerability reporting must be turned on in the GitHub repository settings when it goes public |
| LICENSE MIT | CHECKED | `LICENSE` exists (MIT, “linux-jarvis contributors”); `pyproject.toml` `license = "MIT"` |
| Credits and dependency licenses | CHECKED | `THIRD_PARTY.md`: 9 inspiring repos (plan 3524-3568), direct deps with license from installed metadata, models (Parakeet CC BY 4.0 credited), espeak-ng GPL note, two non-MIT files in the repo |
| CONTRIBUTING.md | CHECKED | includes “Renaming the product” |
| CI: ruff, pyright, pytest unit+contract+security, gitleaks, pip-audit, headless GNOME 24.04 + 26.04, audio on fixed recordings | CHECKED (written, not run) | `.github/workflows/ci.yml`; YAML parses; GitHub Actions cannot run here. Security layer: `tests/security/test_threats.py` (hidden instruction, blocked app, password on screen, `jarvis mode auto` from inside), 4 passed here. Audio job: models + recordings, then `pytest -m audio tests/audio`, never run in CI yet |
| CI: time regression (plan: 20% over a stage budget fails the change) | CHECKED (partly) | only the context stage runs without models: `tests/unit/measure/test_stage_time.py`. End of speech is bounded in tests/audio; transcription, Claude's first sentence and speech have no CI gate (they need models, Claude or network; the K01 kit measures them) |
| CI desktop layer with Firefox, Chrome and LibreOffice (plan 2685-2733) | NOT DONE | the desktop job installs only GNOME apps (calculator, text editor, Ptyxis) |
| `.gitleaks.toml` | CHECKED | TOML parses; gitleaks not installed, so the allowlist is not exercised |
| Examples with fake hosts | CHECKED | `docs/examples/mcp.json` (`*.example.com`, `${VAR}` tokens), `rules.md`, `rules/meet.md` |
| Name in one place | PROVEN | `scripts/check_brand.py` passes, and fails when a file gains a spot (below) |
| Secret scan of the full history with gitleaks | BLOCKED | needs: `sudo apt install gitleaks` (or the CI job) |
| Secret and personal-data scan of the full history by regex | PROVEN (2026-12-28, HEAD and history; see “Re-scan”) | below |

## Commands in the docs exist in cli.py

```
$ JARVIS_HOME=/tmp/k33/home uv run jarvis --help        (Commands section)
  talk quit stop mute mode listen watch status log undo apps memory rules mcp setup doctor update
$ for c in mode status log doctor mcp mute listen watch; do uv run jarvis $c --help; done   (options found)
mode: careful|balanced|auto --for | status: --json | log: -f, --follow | doctor: --report
mcp: [import|on|off] | mute: [off] | listen: [off] | watch: 30s|1m|5m|off | memory: [query]
$ (python) every `jarvis <word>` in README, guides, SECURITY, CONTRIBUTING vs the CLI
missing in CLI: []
```

## Brand check

```
$ uv run python scripts/check_brand.py
✓ the name lives in brand.py (33 known spot(s) left; --list shows them)
exit 0
$ (KNOWN['tools/act.py']=0; KNOWN without daemon.py)
✗ src/linux_jarvis/daemon.py: 1 string(s) hard-code the name (allowed 0). ...
✗ src/linux_jarvis/tools/act.py: 1 string(s) hard-code the name (allowed 0). ...
exit 1
```

The 33 spots belong to other owners (audio, desktop, memory, policy, setup, shell, tools,
foundation). They are a ratchet: the check fails if a file gains one, and `--list` shows
them for a rename.

## Gate and tests

```
$ uv run pytest tests/unit tests/contract tests/test_import_boundaries.py -m "not desktop and not audio" -q
1138 passed, 1 xfailed in 131.20s
$ uv run pytest tests/unit/test_prompts.py tests/unit/core/test_pure.py tests/unit/memory/test_store.py -q   (after the name masking)
45 passed in 0.26s
$ uv export --frozen --no-hashes --no-emit-project > req.txt && uv run pip-audit -r req.txt --no-deps --disable-pip
No known vulnerabilities found
$ uv run ruff check scripts/check_brand.py && uv run ruff format --check scripts/check_brand.py
All checks passed! / 1 file already formatted
```

The whole-repo `ruff check`, `ruff format --check` and `pyright` currently fail only on
files another owner has not committed yet (`scripts/measure/`, `tests/tasks/`).

## History scan (96 commits, `git log -p --all`)

Token formats (Anthropic, OpenAI, GitHub, GitLab, Slack, AWS, Google, Stripe, JWT,
private keys, npm, Hugging Face): every hit is a made-up fixture in the secret-filter
tests or the filter patterns themselves. No real secret.

Personal data, masked:

| Where | What | Fixed in the working tree |
|---|---|---|
| commit metadata, all 96 commits | author/committer: the owner's full name and a personal `ka***@gmail.com` address | no: needs a history rewrite or a fresh repository (owner's decision) |
| `docs/dev/evidence/wave2-shell.md` (commit 9486699) | the owner's home path `/home/k***` (3 lines) | yes, now `/home/user` |
| `tests/unit/core/test_pure.py`, `tests/unit/memory/test_store.py`, `tests/unit/test_prompts.py` | the owner's first name as test data (with a city in one) | yes, now “Alex” / “João” |
| `docs/dev/evidence/wave2-integrations-mcp.md` | the names of the owner's real MCP servers | no: names only, no hosts or tokens; left for the owner |

No hostname of this machine, no private IP or `.lan`/`.local` host of the owner, no other
e-mail address outside `example.com`-style fakes.

## Re-scan (2026-12-28, 112 commits, HEAD and `git log -p --all`)

Commit 5e3fefd (after the masking in 2e6c8d0) added the owner's first name again in
`wave3-system.md`, and `wave2-setup.md` named the microphone model. Both are masked in the
working tree now ("Alex", "U***"). Search: the first name (with and without accent), the
home path `/home/k*`, the login name, the microphone model, `@gmail.com`.

| Pattern | Working tree | History (removed or masked lines still in old commits) |
|---|---|---|
| first name | 0 | 11 lines (test data before 2e6c8d0; the 5e3fefd line) |
| home path and login name | 0 | 6 lines (wave2-shell.md before 2e6c8d0) |
| microphone model | 0 | 1 line (wave2-setup.md) |
| `@gmail.com` | only the masked mention above | 0 outside commit metadata |

The history still holds them, and the commit metadata holds the full name and e-mail. Only
a history rewrite or a fresh repository removes them before the repository goes public
(owner's decision). `wave2-setup.md` still lists the machine's CPU, screen, project count
and app list (no names or paths of people); left for the owner.
