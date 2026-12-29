# Contributing

Thanks for helping. Start with [AGENTS.md](AGENTS.md): it has the map of modules, who
owns what, the shared contracts and the rules every change follows.

## Set up

```sh
sudo apt install python3-gi gir1.2-atspi-2.0 gir1.2-ayatanaappindicator3-0.1 tmux bubblewrap pulseaudio-utils
uv venv --system-site-packages --python /usr/bin/python3   # the venv must see Ubuntu's PyGObject
uv sync
```

Run it isolated from your real setup: `JARVIS_HOME=/tmp/jarvis-dev uv run jarvis` puts
config, data, state and the socket under one directory and starts the daemon as a plain
process.

## Before you open a pull request

```sh
uv run ruff check && uv run ruff format --check && uv run pyright
uv run python scripts/check_brand.py
uv run pytest tests/<area>                       # what you touched
uv run pytest tests/unit tests/contract tests/test_import_boundaries.py -m "not desktop and not audio"
```

CI runs the same, plus gitleaks over the whole history, pip-audit over `uv.lock`, and the
desktop tests in a headless GNOME on Ubuntu 24.04 and 26.04
([.github/workflows/ci.yml](.github/workflows/ci.yml)). `pre-commit install` runs the
gate on each commit.

- **Tests never touch the live desktop**: no real input, microphone, speakers,
  `gsettings` or GNOME extensions. Use `tests/fakes.py`. Desktop tests (`-m desktop`) run
  only inside the headless GNOME of `tests/desktop/probe_headless_run.sh`; audio tests
  (`-m audio`) use fixed recordings.
- **No secrets, ever**: not in code, tests, logs or examples. Use `example.com` hosts and
  obviously fake tokens. If you commit one by mistake, rotate it; rewriting history does
  not un-leak it.
- **Every action goes through the permission engine** (`tools.runtime.authorized`).
  Acting modules are imported only by `linux_jarvis.tools`;
  `tests/test_import_boundaries.py` enforces it.
- **Errors say what happened and how to fix it** (`errors.py`). User-facing strings live
  in `i18n` with an English and a Portuguese version.
- **Commits** follow [Conventional Commits](https://www.conventionalcommits.org) in
  English. Hooks always run; never `--no-verify`.
- Where the code differs from the plan, add an entry to `docs/dev/deviations.md`.

## Renaming the product

The name may have to change before the public launch (trademark risk). It lives in one
place, `src/linux_jarvis/brand.py`: the display name, the slug (command, XDG directories,
socket, tmux socket, systemd units), the PyPI name, the environment prefix and the wake
word. Code reads it from there; translated strings write `{name}` or `{slug}`.

To rename:

1. Change the values in `src/linux_jarvis/brand.py`.
2. Change `SLUG`, `NAME` and `DIST` at the top of `packaging/install.sh` to match.
3. Rename `packaging/jarvis.service` to the new `SERVICE_UNIT` and its `Description`, and
   `packaging/apparmor/jarvis-bwrap` with the profile names inside it.
4. In `pyproject.toml`, change `name`, the `[project.scripts]` command and, if you rename
   the import package, `src/linux_jarvis` and `[tool.hatch.build.targets.wheel]`.
5. Run `uv run python scripts/check_brand.py --list`. It lists every string literal in
   `src/` that still hard-codes the old name; replace each with `brand.NAME`,
   `brand.SLUG` or `brand.env(...)`. The check fails if a file gains a new one, so the
   list only shrinks.
6. Train or download a wake-word model for the new name (`scripts/train_wakeword.md`).
7. The prompts in `src/linux_jarvis/prompts/` keep the plan's text verbatim with
   “Jarvis”; `prompts.load()` swaps in `brand.NAME`, so they need no change.
8. Update the README, the guides and the GNOME shortcut names (`jarvis-talk`,
   `jarvis-stop`), then run the full test suite.

## Reporting bugs

Open an issue with the steps, what you expected and what happened, and attach the file
from `jarvis doctor --report` (it contains no personal data). Security problems go
privately: see [SECURITY.md](SECURITY.md).
