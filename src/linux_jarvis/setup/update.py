"""``jarvis update``: show what changes, install next to the current version, switch, and
go back if the service does not come up in 30 s (plan 2793-2797; K28).

Layout made by ``packaging/install.sh`` (``$JARVIS_INSTALL_ROOT`` overrides the root)::

    ~/.local/share/linux-jarvis/
        install.json             {"version": "0.1.0", "source": "<git url or path>"}
        src/                     a git clone of the source, used to fetch new tags
        versions/<v>/src         the source of one version (git archive of the tag)
        versions/<v>/venv        its venv (system site packages, versions from uv.lock)
        venv -> versions/<v>/venv   what the service runs (ExecStart in jarvis.service)

Versions compare as PEP 440 (``0.1.0.dev0`` < ``0.1.0``). A tag is installed only when the
package built from it reports the same version, so the 30 s check cannot wait for a
version that will never answer. Rolling back also puts back the database copy that the
new version's migration wrote (``memory/db.py``: ``jarvis.db.v<old>-<time>.bak``).

Every side effect goes through ``Host`` so tests can run the whole flow. Owner: setup.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from packaging.version import InvalidVersion, Version

from linux_jarvis import brand, errors, i18n, paths
from linux_jarvis.i18n import t

START_TIMEOUT = 30.0  # seconds for the new version to answer (plan 2795)
PYTHON = "/usr/bin/python3"  # Ubuntu's, so the venv sees PyGObject and Atspi

i18n.register(
    "setup.update",
    {
        "en": {
            "update.not_installed.what": "{name} was not installed with the installer, so there is nothing to update here.",  # noqa: E501
            "update.not_installed.fix": "Install it with packaging/install.sh, or in a source checkout run: git pull && uv sync",  # noqa: E501
            "update.fetch_failed.what": "Could not check for a new version: {detail}",
            "update.fetch_failed.fix": "Check the internet connection and try again: {slug} update",
            "update.latest": "You already have the newest version ({version}).",
            "update.found": "New version: {old} → {new}",
            "update.changes": "What changes:",
            "update.deps": "Library versions that change:",
            "update.confirm": "Update now? [Y/n] ",
            "update.no_tty.what": "Updating needs your yes, and there is no terminal to ask in.",
            "update.no_tty.fix": "Run it in a terminal: {slug} update",
            "update.cancelled": "Not updated.",
            "update.installing": "Installing {new} next to {old}…",
            "update.install_failed.what": "Installing {new} failed: {detail}",
            "update.install_failed.fix": "Nothing changed; {old} is still in use. Try again later: {slug} update",
            "update.switching": "Switching to {new} and restarting the service…",
            "update.done": "Updated to {new}.",
            "update.rolled_back.what": "{new} did not start within {seconds} s, so {name} went back to {old}.",
            "update.rolled_back.fix": "See why with: journalctl --user -u {unit} -n 50. Then: {slug} doctor --report",
            "update.db_restored": "The database went back to the copy made before {new} changed it.",
            "update.mismatch": "the package built from {tag} says it is version {found}",
        },
        "pt": {
            "update.not_installed.what": "O {name} não foi instalado pelo instalador, então não há o que atualizar aqui.",  # noqa: E501
            "update.not_installed.fix": "Instale com packaging/install.sh, ou, numa cópia do código, rode: git pull && uv sync",  # noqa: E501
            "update.fetch_failed.what": "Não consegui procurar uma versão nova: {detail}",
            "update.fetch_failed.fix": "Confira a internet e tente de novo: {slug} update",
            "update.latest": "Você já tem a versão mais nova ({version}).",
            "update.found": "Versão nova: {old} → {new}",
            "update.changes": "O que muda:",
            "update.deps": "Bibliotecas que mudam de versão:",
            "update.confirm": "Atualizar agora? [S/n] ",
            "update.no_tty.what": "Atualizar precisa do seu sim, e não há terminal para perguntar.",
            "update.no_tty.fix": "Rode num terminal: {slug} update",
            "update.cancelled": "Não atualizei.",
            "update.installing": "Instalando a {new} ao lado da {old}…",
            "update.install_failed.what": "A instalação da {new} falhou: {detail}",
            "update.install_failed.fix": "Nada mudou; a {old} continua em uso. Tente mais tarde: {slug} update",
            "update.switching": "Trocando para a {new} e reiniciando o serviço…",
            "update.done": "Atualizado para a {new}.",
            "update.rolled_back.what": "A {new} não ligou em {seconds} s, então o {name} voltou para a {old}.",
            "update.rolled_back.fix": "Veja o motivo com: journalctl --user -u {unit} -n 50. Depois: {slug} doctor --report",  # noqa: E501
            "update.db_restored": "O banco voltou para a cópia feita antes de a {new} mudá-lo.",
            "update.mismatch": "o pacote feito a partir da {tag} diz que é a versão {found}",
        },
    },
)


@dataclass(frozen=True)
class Layout:
    root: Path

    @classmethod
    def default(cls, env: Mapping[str, str] | None = None) -> Layout:
        env = os.environ if env is None else env
        custom = env.get(brand.env("INSTALL_ROOT"))
        if custom:
            return cls(Path(custom))
        home = Path(env.get("HOME") or Path.home())
        return cls(Path(env.get("XDG_DATA_HOME") or home / ".local/share") / brand.DIST)

    @property
    def info_file(self) -> Path:
        return self.root / "install.json"

    @property
    def src(self) -> Path:
        return self.root / "src"

    @property
    def versions(self) -> Path:
        return self.root / "versions"

    @property
    def venv(self) -> Path:
        return self.root / "venv"

    def version_dir(self, version: str) -> Path:
        return self.versions / version

    def info(self) -> dict[str, Any] | None:
        try:
            data = json.loads(self.info_file.read_text())
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and data.get("version") else None

    def save_info(self, data: Mapping[str, Any]) -> None:
        tmp = self.info_file.with_suffix(".tmp")
        tmp.write_text(json.dumps(dict(data), indent=2) + "\n")
        tmp.replace(self.info_file)

    def switch(self, target: Path) -> None:
        """Point ``venv`` at ``target`` atomically (a new symlink renamed over the old one)."""
        tmp = self.root / "venv.new"
        if tmp.is_symlink() or tmp.exists():
            tmp.unlink()
        tmp.symlink_to(target)
        os.replace(tmp, self.venv)

    def current_target(self) -> Path | None:
        return Path(os.readlink(self.venv)) if self.venv.is_symlink() else None


def _real_run(cmd: Sequence[str], env: Mapping[str, str] | None = None, cwd: Path | None = None) -> tuple[int, str]:
    full_env = {**os.environ, **(env or {})}
    try:
        out = subprocess.run(list(cmd), capture_output=True, text=True, env=full_env, cwd=cwd, timeout=900, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return 127, str(exc)
    return out.returncode, (out.stdout + out.stderr).strip()


def _real_restart() -> None:
    subprocess.run(["systemctl", "--user", "restart", brand.SERVICE_UNIT], check=False, capture_output=True, timeout=30)


def _real_stop() -> None:
    subprocess.run(["systemctl", "--user", "stop", brand.SERVICE_UNIT], check=False, capture_output=True, timeout=30)


def _real_alive_version() -> str | None:
    from linux_jarvis import protocol

    try:
        data = protocol.call("ping", timeout=1.0)
    except errors.JarvisError:
        return None
    return str(data.get("version")) if isinstance(data, dict) else None


def _real_ask(prompt: str) -> bool | None:
    """True/False from the terminal, None when there is no terminal to ask in."""
    if not sys.stdin.isatty():
        return None
    try:
        answer = input(prompt).strip().lower()
    except EOFError:
        return None
    return answer in ("", "y", "yes", "s", "sim")


@dataclass
class Host:
    run: Callable[..., tuple[int, str]] = _real_run
    restart: Callable[[], None] = _real_restart
    stop: Callable[[], None] = _real_stop
    alive_version: Callable[[], str | None] = _real_alive_version
    ask: Callable[[str], bool | None] = _real_ask
    say: Callable[[str], None] = print
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic
    start_timeout: float = START_TIMEOUT
    log: list[str] = field(default_factory=list)


def _bare(tag: str) -> str:
    return tag.removeprefix("v")


def parse_version(text: str) -> Version | None:
    try:
        return Version(text.strip())
    except InvalidVersion:
        return None


def same_version(a: str | None, b: str) -> bool:
    va = parse_version(a or "")
    return va is not None and va == parse_version(b)


@dataclass
class Plan:
    old: str
    new: str
    tag: str
    changes: list[str]
    deps: list[str]


class Updater:
    def __init__(self, layout: Layout, host: Host | None = None, db_file: Path | None = None) -> None:
        self.layout = layout
        self.host = host or Host()
        self.db_file = db_file

    def _git(self, *args: str) -> tuple[int, str]:
        return self.host.run(["git", "-C", str(self.layout.src), *args])

    def check(self) -> Plan | None:
        """Fetch tags and return what would change, or None when already up to date."""
        info = self.layout.info()
        if info is None or not (self.layout.src / ".git").exists():
            raise errors.JarvisError(
                t("update.not_installed.what"), t("update.not_installed.fix"), code="not_installed"
            )
        old = str(info["version"])
        current = parse_version(old) or Version("0")
        rc, out = self._git("fetch", "--tags", "--force", "--quiet", "origin")
        if rc != 0:
            detail = (out.splitlines() or [f"exit {rc}"])[-1]
            raise errors.JarvisError(
                t("update.fetch_failed.what", detail=detail), t("update.fetch_failed.fix"), code="fetch"
            )
        rc, out = self._git("tag", "--list", "v*")
        versions = {x.strip(): v for x in out.splitlines() if (v := parse_version(_bare(x.strip()))) is not None}
        tags = list(versions)
        newer = [x for x, v in versions.items() if v > current and not v.is_prerelease]
        if not newer:
            return None
        tag = max(newer, key=versions.__getitem__)
        old_tag = f"v{old}" if f"v{old}" in tags else ""
        span = f"{old_tag}..{tag}" if old_tag else tag
        _, log = self._git("log", "--oneline", "--no-merges", "-n", "15", span)
        deps: list[str] = []
        if old_tag:
            _, diff = self._git("diff", old_tag, tag, "--", "pyproject.toml")
            deps = [
                line
                for line in diff.splitlines()
                if line[:1] in "+-"
                and not line.startswith(("+++", "---"))
                and '"' in line
                and any(op in line for op in ("==", ">=", "<"))
            ]
        return Plan(old, _bare(tag), tag, [x for x in log.splitlines() if x.strip()], deps)

    def install(self, plan: Plan) -> Path:
        """Build ``versions/<new>`` next to the current one. Raises with the reason."""
        dest = self.layout.version_dir(plan.new)
        if dest.exists():
            shutil.rmtree(dest)
        (dest / "src").mkdir(parents=True)
        archive = dest / "src.tar"
        rc, out = self._git("archive", "--format=tar", "-o", str(archive), plan.tag)
        if rc != 0:
            raise RuntimeError((out.splitlines() or [f"exit {rc}"])[-1])
        with tarfile.open(archive) as tar:
            tar.extractall(dest / "src", filter="data")
        archive.unlink()
        venv = dest / "venv"
        # The installer drops its own uv in <root>/bin when the computer had none.
        uv = "uv" if shutil.which("uv") else str(self.layout.root / "bin/uv")
        for cmd, env in (
            ([uv, "venv", "--system-site-packages", "--python", PYTHON, str(venv)], None),
            (
                [uv, "sync", "--frozen", "--no-dev", "--no-editable", "--project", str(dest / "src")],
                {"UV_PROJECT_ENVIRONMENT": str(venv)},
            ),
            ([str(venv / "bin/python"), "-c", "import linux_jarvis.daemon"], None),
        ):
            rc, out = self.host.run(cmd, env=env)
            if rc != 0:
                raise RuntimeError((out.splitlines() or [f"exit {rc}"])[-1])
        # The 30 s check waits for this exact version in ``ping``; a tag whose pyproject says
        # something else would always roll back, so it is refused before switching.
        rc, out = self.host.run(
            [str(venv / "bin/python"), "-c", f"import importlib.metadata as m; print(m.version({brand.DIST!r}))"]
        )
        found = (out.strip().splitlines() or ["?"])[-1].strip() if rc == 0 else "?"
        if not same_version(found, plan.new):
            raise RuntimeError(t("update.mismatch", tag=plan.tag, found=found))
        return venv

    def wait_for(self, version: str) -> bool:
        deadline = self.host.monotonic() + self.host.start_timeout
        while self.host.monotonic() < deadline:
            if same_version(self.host.alive_version(), version):
                return True
            self.host.sleep(0.5)
        return False

    def switch_and_verify(self, plan: Plan, venv: Path) -> None:
        previous = self.layout.current_target()
        started = time.time()
        self.layout.switch(venv)
        self.host.restart()
        if self.wait_for(plan.new):
            info = self.layout.info() or {}
            self.layout.save_info({**info, "version": plan.new, "previous": plan.old, "updated": time.time()})
            self.prune(keep={plan.new, plan.old})
            return
        self.host.stop()  # the new version must not hold the database while it goes back
        restored = self.restore_database(started, plan.new)
        if previous is not None:
            self.layout.switch(previous)
        self.host.restart()
        self.wait_for(plan.old)
        shutil.rmtree(self.layout.version_dir(plan.new), ignore_errors=True)
        what = t("update.rolled_back.what", new=plan.new, old=plan.old, seconds=f"{self.host.start_timeout:g}")
        if restored:
            what += " " + t("update.db_restored", new=plan.new)
        raise errors.JarvisError(what, t("update.rolled_back.fix", unit=brand.SERVICE_UNIT), code="rolled_back")

    def restore_database(self, since: float, new: str) -> bool:
        """Put back the copy the new version's migration made (``memory/db.py`` writes it next
        to the database before migrating). The migrated file is kept aside, not deleted."""
        db = self.db_file
        if db is None or not db.exists():
            return False
        copies = [p for p in db.parent.glob(f"{db.name}.v*.bak*") if p.stat().st_mtime >= since - 1]
        if not copies:
            return False  # nothing was migrated
        first = min(copies, key=lambda p: p.stat().st_mtime)  # before the first migration step
        os.replace(db, db.with_name(f"{db.name}.from-{new}-{time.strftime('%Y%m%d-%H%M%S')}.bak"))
        for suffix in ("-wal", "-shm"):
            db.with_name(db.name + suffix).unlink(missing_ok=True)
        shutil.copy2(first, db)
        db.chmod(0o600)
        return True

    def prune(self, keep: set[str]) -> None:
        """Remove every version but the current and the previous one."""
        if not self.layout.versions.is_dir():
            return
        for d in self.layout.versions.iterdir():
            if d.is_dir() and d.name not in keep:
                shutil.rmtree(d, ignore_errors=True)

    def update(self) -> int:
        say = self.host.say
        plan = self.check()
        if plan is None:
            say(t("update.latest", version=(self.layout.info() or {}).get("version", "?")))
            return 0
        say(t("update.found", old=plan.old, new=plan.new))
        if plan.changes:
            say(t("update.changes"))
            for line in plan.changes:
                say(f"  {line}")
        if plan.deps:
            say(t("update.deps"))
            for line in plan.deps:
                say(f"  {line.strip()}")
        answer = self.host.ask(t("update.confirm"))
        if answer is None:
            raise errors.JarvisError(t("update.no_tty.what"), t("update.no_tty.fix"), code="no_tty")
        if not answer:
            say(t("update.cancelled"))
            return 1
        say(t("update.installing", new=plan.new, old=plan.old))
        try:
            venv = self.install(plan)
        except (RuntimeError, OSError, tarfile.TarError) as exc:
            shutil.rmtree(self.layout.version_dir(plan.new), ignore_errors=True)
            raise errors.JarvisError(
                t("update.install_failed.what", new=plan.new, detail=str(exc)[:200]),
                t("update.install_failed.fix", old=plan.old),
                code="install_failed",
            ) from None
        say(t("update.switching", new=plan.new))
        self.switch_and_verify(plan, venv)
        say(t("update.done", new=plan.new))
        return 0


def run() -> int:
    """Entry point of ``jarvis update``. Exit code."""
    try:
        return Updater(Layout.default(), db_file=paths.resolve().db_file).update()
    except errors.JarvisError as exc:
        sys.stderr.write(exc.render() + "\n")
        return 1
