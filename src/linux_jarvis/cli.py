"""The ``jarvis`` command (plan 433-571; I1, I2, I3, I7, I8).

``jarvis stop``, ``jarvis mute [off]`` and the hidden ``jarvis _hook`` take a fast
path that imports only stdlib modules (protocol, paths, i18n, errors): open the
socket, send one line, exit. Everything else builds the typer app lazily.

``jarvis "open the project"`` (any first word that is not a command) is a text
request; text piped on stdin is added as context (``npm test 2>&1 | jarvis "why?"``)
or is the request itself when there are no arguments. ``--json`` prints the raw
protocol events, one per line, for scripts (questions too, followed by an
``{"ev": "answer"}`` line with what this terminal answered); ``jarvis --json status``
works like ``jarvis status --json``.

Handlers may return ``{"message": "..."}``: the CLI prints it. Owner: foundation (K02).
"""

from __future__ import annotations

import os
import sys
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from typing import Any

# Commands of the plan's table (plus the hidden hook). Anything else is a request.
COMMANDS = (
    "talk",
    "quit",
    "stop",
    "mute",
    "mode",
    "listen",
    "watch",
    "status",
    "log",
    "undo",
    "apps",
    "memory",
    "rules",
    "mcp",
    "setup",
    "doctor",
    "update",
    "_hook",
)
FAST = ("stop", "mute", "_hook")
JSON_COMMANDS = ("status",)  # commands with their own --json option

EXIT_OK, EXIT_FAIL, EXIT_NOT_RUNNING, EXIT_CANCELLED = 0, 1, 3, 130


def _err(exc: Exception) -> int:
    from linux_jarvis import errors

    if isinstance(exc, errors.JarvisError):
        sys.stderr.write(exc.render() + "\n")
        return EXIT_NOT_RUNNING if exc.code == "daemon_not_running" else EXIT_FAIL
    raise exc


def _fail(exc: Exception, json_mode: bool) -> int:
    """``_err``; in JSON mode also a ``done`` line on stdout, so a script can parse it."""
    import json

    from linux_jarvis import errors, protocol

    if json_mode and isinstance(exc, errors.JarvisError):
        print(json.dumps(protocol.done(protocol.STATE_FAILED, error=exc.to_wire()), ensure_ascii=False), flush=True)
    return _err(exc)


# --------------------------------------------------------------------------- fast path


def _fast(argv: list[str]) -> int:
    from linux_jarvis import errors, protocol
    from linux_jarvis.i18n import t

    cmd = argv[0]
    try:
        if cmd == "stop":
            protocol.call("stop", timeout=2.0)
            print(t("cli.stopped"))
        elif cmd == "mute":
            on = not (len(argv) > 1 and argv[1] == "off")
            protocol.call("mute", timeout=2.0, on=on)
            print(t("cli.muted") if on else t("cli.unmuted"))
        else:
            return _hook(argv[1:])
    except errors.JarvisError as exc:
        return _err(exc)
    return EXIT_OK


def _hook(argv: list[str]) -> int:
    """Claude Code hook (Stop, Notification, PermissionRequest) -> daemon -> answer.

    Fail-safe: if Jarvis is not running, exit 0 with no output so Claude Code falls
    back to its own prompt.
    """
    import json

    from linux_jarvis import brand, errors, protocol

    event = argv[0] if argv else ""
    raw = sys.stdin.read() if not sys.stdin.isatty() else ""
    try:
        payload = json.loads(raw) if raw.strip() else {}
    except json.JSONDecodeError:
        payload = {"raw": raw}
    try:
        data = protocol.call(
            "hook",
            timeout=protocol.HOOK_TIMEOUT,
            event=event or payload.get("hook_event_name", ""),
            payload=payload,
            terminal=os.environ.get(brand.env("TERMINAL_ID")),
        )
    except errors.JarvisError:
        return EXIT_OK
    if isinstance(data, dict):
        if data.get("stdout"):
            sys.stdout.write(str(data["stdout"]))
        return int(data.get("exit_code", 0))
    return EXIT_OK


# --------------------------------------------------------------------------- requests


def _read_tty_line(prompt: str, timeout: float) -> str | None:
    """Read an answer from the terminal (even when stdin is a pipe). None on timeout."""
    import select

    try:
        # Unbuffered bytes: a text "r+" open of /dev/tty raises UnsupportedOperation (an
        # OSError: not seekable), so every question used to count as unanswered at once.
        tty = open("/dev/tty", "r+b", buffering=0)  # noqa: SIM115 - closed below
    except OSError:
        return None
    try:
        tty.write(prompt.encode())
        ready, _, _ = select.select([tty], [], [], timeout)
        if not ready:
            tty.write(b"\n")
            return None
        return tty.readline().decode(errors="replace").strip()
    finally:
        tty.close()


YES_WORDS = {"y", "yes", "s", "sim"}


def _answer_ask(msg: dict[str, Any], json_mode: bool) -> str:
    from linux_jarvis.i18n import t

    title = str(msg.get("title", ""))
    fields = msg.get("fields") or {}
    options = [str(o) for o in (msg.get("options") or ["yes", "no"])]
    timeout = float(msg.get("timeout", 60))
    out = sys.stderr if json_mode else sys.stdout
    out.write(f"? {title}\n")
    for key, value in fields.items():
        out.write(t("cli.ask.fields", key=key, value=value) + "\n")
    out.flush()
    if options[:2] == ["yes", "no"] and len(options) == 2:
        line = _read_tty_line(f"  {t('cli.ask.yes_no')} ", timeout)
        value = "yes" if line is not None and line.lower() in YES_WORDS else "no"
    else:
        line = _read_tty_line(f"  [{' / '.join(options)}] ", timeout)
        value = line if line in options else options[-1]
    if line is None:
        out.write(t("cli.ask.timeout", seconds=f"{timeout:g}") + "\n")
    return value


def run_request(text: str, *, context: str = "", json_mode: bool = False) -> int:
    """Send a text request and stream its events. Ctrl+C cancels only this request."""
    return session("ask", json_mode=json_mode, text=text, stdin=context or None)


def session(cmd: str, *, json_mode: bool = False, show: Any = None, **args: Any) -> int:
    """Send one request and stream its events until ``done``: spoken text and steps are
    printed, questions are answered in this terminal, ``show(data)`` prints the result
    (default: ``data["message"]``). Ctrl+C cancels only this request."""
    import json

    from linux_jarvis import errors, protocol
    from linux_jarvis.i18n import t

    try:
        client = protocol.Client(timeout=None)
    except errors.JarvisError as exc:
        return _fail(exc, json_mode)
    cancelled = False
    with client:
        client.send(protocol.request(cmd, tty=sys.stdout.isatty(), **args))
        while True:
            try:
                msg = client.read()
            except KeyboardInterrupt:
                if cancelled:
                    return EXIT_CANCELLED
                cancelled = True
                client.send(protocol.CANCEL)
                client.settimeout(protocol_grace())
                continue
            except errors.JarvisError as exc:
                return _fail(exc, json_mode)
            if msg is None:
                return _fail(errors.protocol_error(), json_mode)
            ev = msg.get("ev")
            if json_mode:
                print(json.dumps(msg, ensure_ascii=False), flush=True)
            if ev == protocol.EV_SAY and not json_mode:
                if msg.get("text"):  # a <show> block comes with empty text
                    print(msg["text"], flush=True)
                if msg.get("show"):
                    print(msg["show"], flush=True)
            elif ev == protocol.EV_STEP and not json_mode:
                print(f"{'✓' if msg.get('ok') else '✗'} {msg.get('text', '')}", flush=True)
            elif ev == protocol.EV_ASK:
                ask_id = int(msg.get("id", 0))
                value = _answer_ask(msg, json_mode)
                client.send(protocol.answer(ask_id, value))
                if json_mode:
                    print(json.dumps({"ev": "answer", "id": ask_id, "value": value}, ensure_ascii=False), flush=True)
            elif ev == protocol.EV_DONE:
                state = msg.get("state")
                if state == protocol.STATE_FAILED:
                    if json_mode:
                        return EXIT_FAIL
                    return _err(errors.JarvisError.from_wire(msg.get("error")))
                if state == protocol.STATE_CANCELLED:
                    if not json_mode:
                        print(t("cli.cancelled"))
                    return EXIT_CANCELLED
                data = msg.get("data")
                if json_mode:
                    return EXIT_OK
                if show is not None:
                    show(data)
                elif isinstance(data, dict) and data.get("message"):
                    print(data["message"])
                return EXIT_OK


def protocol_grace() -> float:
    from linux_jarvis.server import CANCEL_GRACE

    return CANCEL_GRACE + 2.0


def stream(cmd: str, printer: Any, **args: Any) -> int:
    """Stream a command's events (log -f, listen); questions are answered here. Ctrl+C
    only closes this screen."""
    from linux_jarvis import errors, protocol

    try:
        with protocol.Client(timeout=None) as client:
            client.send(protocol.request(cmd, follow=True, tty=sys.stdout.isatty(), **args))
            while (msg := client.read()) is not None:
                if msg.get("ev") == protocol.EV_DONE:
                    if msg.get("state") == protocol.STATE_FAILED:
                        return _err(errors.JarvisError.from_wire(msg.get("error")))
                    return EXIT_OK
                if msg.get("ev") == protocol.EV_ASK:
                    client.send(protocol.answer(int(msg.get("id", 0)), _answer_ask(msg, False)))
                    continue
                printer(msg)
    except KeyboardInterrupt:
        return EXIT_OK
    except errors.JarvisError as exc:
        return _err(exc)
    return EXIT_OK


# --------------------------------------------------------------------------- start


def _unit_installed() -> bool:
    from pathlib import Path

    from linux_jarvis import brand

    home = Path.home()
    config = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config")
    data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share")
    return any((d / "systemd/user" / brand.SERVICE_UNIT).exists() for d in (config, data))


def start_daemon() -> None:
    """Start jarvisd in the background: through systemd when the unit is installed
    (and JARVIS_HOME is not set), otherwise as a detached process."""
    import subprocess

    from linux_jarvis import brand, paths

    p = paths.resolve().ensure()
    if _unit_installed() and not os.environ.get(brand.env("HOME")):
        subprocess.run(
            ["systemctl", "--user", "start", "--no-block", brand.SERVICE_UNIT],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return
    log = open(p.daemon_log, "ab")  # noqa: SIM115 - handed to the child
    try:
        subprocess.Popen(
            [sys.executable, "-m", "linux_jarvis.daemon"],
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )
    finally:
        log.close()


def wait_for_daemon(timeout: float) -> dict[str, Any] | None:
    import time

    from linux_jarvis import errors, protocol

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            data = protocol.call("status", timeout=max(0.1, deadline - time.monotonic()))
            return data if isinstance(data, dict) else {}
        except errors.JarvisError:
            time.sleep(0.03)
    return None


def start_or_show() -> int:
    """``jarvis``: show the state if running, else start in the background (< 1 s)."""
    from rich.text import Text

    from linux_jarvis import errors, paths, protocol
    from linux_jarvis.i18n import t
    from linux_jarvis.screens import setup as setup_screen
    from linux_jarvis.screens.status import make_console, started_line

    console = make_console()
    try:
        data = protocol.call("status", timeout=1.0)
        console.print(started_line(data or {}))
        return EXIT_OK
    except errors.JarvisError as exc:
        if exc.code != "daemon_not_running":
            return _err(exc)
    start_daemon()
    data = wait_for_daemon(0.8)
    if data is None:
        line = Text("● ", style="yellow")
        line.append(t("state.starting"))
        console.print(line)
    else:
        console.print(started_line(data))
    p = paths.resolve()
    if setup_screen.first_run_pending(p) and sys.stdin.isatty():
        try:
            return setup_screen.run(p)
        except errors.JarvisError:
            console.print(t("cli.first_run_later"))
    return EXIT_OK


# --------------------------------------------------------------------------- typer app


def build_app() -> Any:
    """The typer app. Built lazily so the fast path never imports typer or rich."""
    from typing import Annotated, Any

    import typer

    from linux_jarvis import errors, protocol
    from linux_jarvis.i18n import t

    # Annotations are strings (``from __future__ import annotations``); typer resolves
    # them against this module's globals, so the lazily imported names must live there.
    globals().update(Annotated=Annotated, typer=typer, Any=Any)

    app = typer.Typer(
        add_completion=True,
        no_args_is_help=False,
        invoke_without_command=True,
        rich_markup_mode=None,
        context_settings={"help_option_names": ["-h", "--help"]},
        help="Your voice assistant for Ubuntu. Run without arguments to start it, or pass a request in quotes.",
    )

    def call(cmd: str, **args: Any) -> Any:
        try:
            return protocol.call(cmd, timeout=30.0, **args)
        except errors.JarvisError as exc:
            raise typer.Exit(_err(exc)) from None

    def say(data: Any, default: str = "") -> None:
        if isinstance(data, dict) and data.get("message"):
            typer.echo(data["message"])
        elif default:
            typer.echo(default)

    def as_json(data: Any) -> None:
        import json

        typer.echo(json.dumps(data, ensure_ascii=False, indent=2))

    @app.callback()
    def root(ctx: typer.Context) -> None:
        if ctx.invoked_subcommand is None:
            raise typer.Exit(start_or_show())

    @app.command(help="Listen to the next request by voice, without the wake word (Super+J).")
    def talk() -> None:
        call("talk")
        typer.echo(t("cli.talk"))

    @app.command(help="Turn it off.")
    def quit() -> None:
        try:
            protocol.call("quit", timeout=5.0)
        except errors.JarvisError as exc:
            if exc.code == "daemon_not_running":
                typer.echo(t("cli.not_running_quit"))
                return
            raise typer.Exit(_err(exc)) from None
        typer.echo(t("cli.quit"))

    @app.command(help="Stop whatever it is doing, right now.")
    def stop() -> None:  # normally served by the fast path
        raise typer.Exit(_fast(["stop"]))

    @app.command(help="Close the microphone ('mute off' opens it again).")
    def mute(off: Annotated[str | None, typer.Argument(metavar="[off]")] = None) -> None:
        raise typer.Exit(_fast(["mute", *([off] if off else [])]))

    @app.command(help="Change the mode: careful, balanced or auto. Loosening asks for a click.")
    def mode(
        name: Annotated[str, typer.Argument(metavar="careful|balanced|auto")],
        for_: Annotated[str | None, typer.Option("--for", help="Only for a while, e.g. 1h.")] = None,
    ) -> None:
        if name not in ("careful", "balanced", "auto"):
            raise typer.Exit(_err(errors.bad_argument(f"unknown mode {name!r}", "mode")))
        seconds = _duration_arg(for_, "mode") if for_ else None
        say(call("mode", mode=name, for_seconds=seconds), t(f"mode.{name}"))

    @app.command(help="Listen to the app playing sound and show the transcript ('listen off' stops).")
    def listen(off: Annotated[str | None, typer.Argument(metavar="[off]")] = None) -> None:
        if off == "off":
            say(call("listen", on=False))
            return

        def show(msg: dict[str, Any]) -> None:
            if msg.get("ev") == protocol.EV_LINE:
                typer.echo(f"{msg.get('speaker') or '—'}: {msg.get('text', '')}")
            elif msg.get("text"):
                typer.echo(str(msg["text"]))

        raise typer.Exit(stream("listen", show, on=True))

    @app.command(help="Change how often it looks at the screen: 30s, 1m, 5m or off. --for download: tell you once.")
    def watch(
        interval: Annotated[str | None, typer.Argument(metavar="30s|1m|5m|off")] = None,
        for_: Annotated[str | None, typer.Option("--for", help="Tell you once it happens: download.")] = None,
        note: Annotated[str, typer.Option("--note", help="What the notice says.")] = "",
    ) -> None:
        if for_:
            say(call("watch", **{"for": for_, "note": note}))
            return
        if interval is None:
            raise typer.Exit(_err(errors.bad_argument("give an interval or --for download", "watch")))
        seconds = None if interval == "off" else _duration_arg(interval, "watch")
        say(call("watch", interval=interval, seconds=seconds))

    @app.command(help="Show what it is doing now.")
    def status(json_out: Annotated[bool, typer.Option("--json", help="Machine-readable output.")] = False) -> None:
        data = call("status")
        if json_out:
            as_json(data)
            return
        from linux_jarvis.screens.status import render

        render(data or {})

    @app.command(help="Show what it did and who allowed it; -f follows live.")
    def log(follow: Annotated[bool, typer.Option("-f", "--follow", help="Follow live.")] = False) -> None:
        def show(msg: dict[str, Any]) -> None:
            if msg.get("ev") == protocol.EV_LOG:
                typer.echo(str(msg.get("line", "")))

        if follow:
            raise typer.Exit(stream("log", show))
        data = call("log")
        for line in (data or {}).get("lines", []) if isinstance(data, dict) else []:
            typer.echo(line)

    @app.command(help="Undo the last action.")
    def undo() -> None:
        # A session, not a call: putting a file back may ask (the step runs through ``run``).
        raise typer.Exit(session("undo"))

    @app.command(help="Change what each app and site allows.")
    def apps() -> None:
        from linux_jarvis import paths
        from linux_jarvis.screens import apps as screen

        try:
            raise typer.Exit(screen.run(paths.resolve()))
        except errors.JarvisError as exc:
            raise typer.Exit(_err(exc)) from None

    @app.command(help="Show, search and fix what it remembers, recipes included.")
    def memory(query: Annotated[str, typer.Argument()] = "") -> None:
        from linux_jarvis import paths
        from linux_jarvis.screens import memory as screen

        try:
            raise typer.Exit(screen.run(paths.resolve(), query))
        except errors.JarvisError as exc:
            raise typer.Exit(_err(exc)) from None

    @app.command(help="Open your rules in your editor.")
    def rules() -> None:
        raise typer.Exit(_open_rules())

    @app.command(help="Import, turn on and turn off your MCP servers.")
    def mcp(
        action: Annotated[str, typer.Argument(metavar="[import|on|off]")] = "list",
        name: Annotated[str | None, typer.Argument()] = None,
    ) -> None:
        if action not in ("list", "import", "on", "off"):
            raise typer.Exit(_err(errors.bad_argument(f"unknown action {action!r}", "mcp")))

        def show(data: Any) -> None:
            servers = data.get("servers") if isinstance(data, dict) else None
            for server in servers or []:
                label = server.get("name", "")
                if server.get("up"):
                    typer.echo(f"  ✓ {label} ({t('cli.mcp.tools', n=server.get('tools', 0))})")
                elif server.get("on"):
                    typer.echo(f"  ✗ {label}")
                    if server.get("error"):
                        typer.echo(f"      {server['error']}")
                else:
                    typer.echo(f"  – {label}")
            say(data)

        if action in ("import", "on"):  # they ask questions, and connecting can take ~35 s (R4)
            raise typer.Exit(session("mcp", show=show, action=action, name=name))
        show(call("mcp", action=action, name=name))

    @app.command(help="Run the first analysis again.")
    def setup() -> None:
        from linux_jarvis import paths
        from linux_jarvis.screens import setup as screen

        try:
            raise typer.Exit(screen.run(paths.resolve()))
        except errors.JarvisError as exc:
            raise typer.Exit(_err(exc)) from None

    @app.command(help="Check every part and offer the fix; --report writes a file without personal data.")
    def doctor(report: Annotated[bool, typer.Option("--report", help="Write a report file.")] = False) -> None:
        if report:
            data = call("doctor_report")
            typer.echo(t("cli.doctor.report_saved", path=(data or {}).get("path", "?")))
            return
        raise typer.Exit(_doctor(call("doctor") or {}, call))

    @app.command(help="Show what changes, update, and roll back if something fails.")
    def update() -> None:
        try:
            from linux_jarvis.setup import update as updater
        except ImportError:
            raise typer.Exit(_err(errors.not_built("feature.updating"))) from None
        raise typer.Exit(updater.run())

    @app.command(name="_hook", hidden=True)
    def hook_cmd(event: Annotated[str, typer.Argument()] = "") -> None:
        raise typer.Exit(_hook([event] if event else []))

    return app


def _duration_arg(text: str, cmd: str) -> float:
    from linux_jarvis import errors
    from linux_jarvis.config import parse_duration

    try:
        seconds = parse_duration(text)
    except ValueError as exc:
        raise SystemExit(_err(errors.bad_argument(str(exc), cmd))) from None
    if seconds is None:
        raise SystemExit(_err(errors.bad_argument("off is not allowed here", cmd)))
    return seconds


def _doctor(data: dict[str, Any], call: Any) -> int:
    from linux_jarvis.i18n import t
    from linux_jarvis.screens.status import make_console

    console = make_console()
    failed = 0
    for check in data.get("checks", []):
        ok = bool(check.get("ok"))
        failed += not ok
        mark = "[green]✓[/green]" if ok else "[red]✗[/red]"
        console.print(f"  {mark} {check.get('name', '')}", highlight=False)
        if not ok:
            if check.get("detail"):
                console.print(f"      {check['detail']}", highlight=False, markup=False)
            if check.get("fixable") and sys.stdin.isatty():
                line = _read_tty_line(f"      {t('cli.doctor.fix_now')} [S/n] ", 120)
                if line is not None and (line or "s").lower() in YES_WORDS:  # Enter is yes; no answer is no
                    call("doctor", fix=f"{check.get('subsystem')}:{check.get('name')}")
            elif check.get("fix"):
                console.print(f"      {check['fix']}", highlight=False, markup=False)
    for name in data.get("not_built", []):
        console.print(f"  – {name}: {t('status.not_built')}", highlight=False, markup=False)
    return EXIT_OK if failed == 0 else EXIT_FAIL


def _open_rules() -> int:
    import shlex
    import subprocess

    from linux_jarvis import paths
    from linux_jarvis.i18n import t

    p = paths.resolve().ensure()
    if not p.rules_file.exists():
        p.rules_file.write_text("# Your rules. Plain text for Claude, read before every request.\n")
        p.rules_file.chmod(0o600)
        print(t("cli.rules.created", path=p.rules_file), flush=True)
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR")
    cmd = [*shlex.split(editor), str(p.rules_file)] if editor else ["xdg-open", str(p.rules_file)]
    return subprocess.call(cmd)


# --------------------------------------------------------------------------- entry


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in FAST and not {"-h", "--help"} & set(args[1:]):
        return _fast(args)
    json_mode = "--json" in args
    words = [a for a in args if a != "--json"]
    is_request = bool(words) and words[0] not in COMMANDS and not words[0].startswith("-")
    piped = stdin_is_piped()
    if is_request:
        return run_request(" ".join(words), context=sys.stdin.read() if piped else "", json_mode=json_mode)
    if not words and piped:  # echo "open the project" | jarvis
        text = sys.stdin.read().strip()
        if text:
            return run_request(text, json_mode=json_mode)
        if json_mode:  # a script piped nothing: answer in JSON, not with the start screen
            from linux_jarvis import errors
            from linux_jarvis.i18n import t

            empty = errors.JarvisError(t("cli.empty_pipe.what"), t("cli.empty_pipe.fix"), code="bad_argument")
            return _fail(empty, True)
        args = []
    if words and words[0] in COMMANDS:
        # --json anywhere goes to the command that has it (status); the others ignore it.
        args = [words[0], *(["--json"] if json_mode and words[0] in JSON_COMMANDS else []), *words[1:]]
    app = build_app()
    try:
        app(args=args, prog_name=_prog(), standalone_mode=True)
    except SystemExit as exc:
        code = exc.code
        return code if isinstance(code, int) else (0 if code is None else 1)
    return EXIT_OK


def stdin_is_piped() -> bool:
    """True when stdin is a pipe or a redirected file (``cmd | jarvis``, ``jarvis < f``).

    A terminal, /dev/null or a socket is not read: reading an inherited stdin that never
    closes would hang. Scripts that run ``jarvis "..."`` inside a read loop should pass
    ``< /dev/null``.
    """
    import stat

    try:
        mode = os.fstat(sys.stdin.fileno()).st_mode
    except (OSError, ValueError, AttributeError):
        return False
    return stat.S_ISFIFO(mode) or stat.S_ISREG(mode)


def _prog() -> str:
    from linux_jarvis import brand

    return brand.SLUG


if __name__ == "__main__":
    sys.exit(main())
