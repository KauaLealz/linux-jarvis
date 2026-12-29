"""Probe (not a pytest test): copy a password with the real wl-copy and see it cleared.

Run inside tests/desktop/probe_headless_run.sh (isolated headless GNOME, its own Wayland
display, so the user's clipboard is never touched):
    probe_headless_run.sh /usr/bin/python3 tests/desktop/probe_clipboard.py
The password is a random 32-character one made here; it is never printed.

Headless Mutter has no keyboard on its seat, so wl-copy/wl-paste cannot reach its
clipboard ("This seat has no keyboard"). With ``x11`` the probe starts a private rootless
Xwayland (display :97) on the headless compositor and uses the xclip path instead:
    probe_headless_run.sh /usr/bin/python3 tests/desktop/probe_clipboard.py x11
"""

# ruff: noqa
# pyright: basic, reportOptionalSubscript=false
import asyncio, os, secrets, string, subprocess, sys

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2] / "src"))
from linux_jarvis import errors
from linux_jarvis.integrations.vault.clipboard import Clipboard


X11 = sys.argv[1:] == ["x11"]
ENV = dict(os.environ)
if X11:
    ENV.pop("WAYLAND_DISPLAY", None)
    ENV["DISPLAY"] = ":97"


def paste() -> tuple[int, bytes]:
    argv = ["xclip", "-selection", "clipboard", "-o"] if X11 else ["wl-paste", "--no-newline"]
    r = subprocess.run(argv, capture_output=True, timeout=5, env=ENV)
    return r.returncode, r.stdout


async def main() -> None:
    secret = bytearray(
        "".join(secrets.choice(string.ascii_letters + string.digits + "!@#$%") for _ in range(32)), "ascii"
    )
    xw = (
        subprocess.Popen(["Xwayland", ":97", "-noreset"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if X11
        else None
    )
    await asyncio.sleep(1.5 if X11 else 0)
    clip = Clipboard(env=ENV, clear_after=2.0)
    print("display:", ENV.get("DISPLAY") if X11 else ENV.get("WAYLAND_DISPLAY"), "copy argv:", clip.commands()[0][:2])
    await clip.copy_secret(secret)
    await asyncio.sleep(0.3)
    code, out = paste()
    print(
        f"after copy: paste exit {code}, holds the password: {bytes(out) == bytes(secret)}, pending clears: {clip.pending}"
    )
    await asyncio.sleep(2.5)
    code, out = paste()
    print(
        f"after 2 s: paste exit {code}, holds the password: {bytes(out) == bytes(secret)}, bytes on clipboard: {len(out)}, pending clears: {clip.pending}"
    )
    bad = Clipboard(env=dict(ENV, WAYLAND_DISPLAY="no-such-display-0") if not X11 else dict(ENV, DISPLAY=":96"))
    try:
        await bad.copy_secret(secret)
        print("failing tool: no error (BUG)")
    except errors.JarvisError as exc:
        print(f"failing tool: {exc.code}: {exc.what} | {exc.fix}")
    for i in range(len(secret)):
        secret[i] = 0
    if xw is not None:
        xw.terminate()
        xw.wait(5)


asyncio.run(main())
