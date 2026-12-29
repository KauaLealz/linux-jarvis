"""Probe (not a pytest test): read the tab address of firefox in an isolated headless GNOME.

Run inside the recipe of docs/dev/libraries-desktop-audio.md section 15 (private session
bus + empty private system bus), e.g.  run.sh /usr/bin/python3 tests/desktop/probe_browser_firefox.py
Serves a local login page on 127.0.0.1, opens it in a normal and then a private window,
and prints the address read through Atspi, the private flag and the image-refusal check.
Evidence: docs/dev/evidence/wave2-integrations-browser-vault.md.
"""

# ruff: noqa
# pyright: basic, reportMissingImports=false, reportArgumentType=false
import asyncio, os, shutil, subprocess, sys, time, http.server, threading, functools
import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2] / "src"))
from linux_jarvis.desktop.api import WindowInfo
from linux_jarvis.integrations.browser.backend import AtspiBrowser
from linux_jarvis.integrations.browser.address import AtspiNode, _walk
from linux_jarvis.integrations.vault.filter import image_must_be_refused

Atspi.set_timeout(800, 15000)
import tempfile

SITE = tempfile.mkdtemp(prefix="ibv-site-")
open(SITE + "/login.html", "w").write(
    "<!doctype html><title>Test login</title><h1>Sign in</h1><form><input aria-label=User>"
    "<input type=password aria-label=Password><button type=button>Sign in</button></form>"
)
handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=SITE)
srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{srv.server_address[1]}/login.html"
prof = os.environ["XDG_RUNTIME_DIR"] + "/../ff-prof"
prof2 = prof + "2"
prefs = "\n".join(
    'user_pref("%s", %s);' % kv
    for kv in [
        ("termsofuse.bypassNotification", "true"),
        ("termsofuse.acceptedVersion", "999"),
        ("termsofuse.acceptedDate", '"1700000000000"'),
        ("datareporting.policy.dataSubmissionPolicyBypassNotification", "true"),
        ("browser.aboutwelcome.enabled", "false"),
        ("browser.startup.homepage_override.mstone", '"ignore"'),
        ("trailhead.firstrun.didSeeAboutWelcome", "true"),
        ("browser.shell.checkDefaultBrowser", "false"),
    ]
)
for d in (prof, prof2):
    os.makedirs(d, exist_ok=True)
    open(d + "/user.js", "w").write(prefs)
env = dict(os.environ, GNOME_ACCESSIBILITY="1", MOZ_ENABLE_WAYLAND="1")
p = subprocess.Popen(
    ["firefox", "--no-remote", "--profile", prof, url], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
)


class InlineGlib:
    async def run(self, fn, *a, timeout=0.8):
        return fn(*a)


class El:
    def __init__(self, n):
        self.role = n.role()
        self.showing = n.showing()
        self.attributes = n.attributes()


def frames():
    d = Atspi.get_desktop(0)
    out = []
    for i in range(d.get_child_count()):
        a = d.get_child_at_index(i)
        if a and "irefox" in (a.get_name() or ""):
            for k in range(a.get_child_count()):
                f = a.get_child_at_index(k)
                if f:
                    out.append((a, f))
    return out


async def report(tag):
    b = AtspiBrowser(InlineGlib(), Atspi)
    for app, f in frames():
        win = WindowInfo("w", "firefox", f.get_name() or "", pid=app.get_process_id(), focused=True)
        t0 = time.perf_counter()
        addr = await b.current_url(win)
        ms = (time.perf_counter() - t0) * 1000
        priv = await b.is_private(win)
        els = [El(n) for n in _walk(AtspiNode(Atspi, f))]
        # page elements too (walk skips the page): look for the password field in the whole frame
        allels = []
        st = [f]
        while st and len(allels) < 900:
            o = st.pop()
            try:
                if o is not f and not o.get_state_set().contains(Atspi.StateType.SHOWING):
                    continue
                n = AtspiNode(Atspi, o)
                allels.append(El(n))
                st.extend(o.get_child_at_index(k) for k in range(o.get_child_count()))
            except Exception:
                pass
        print(
            f"{tag}: title={f.get_name()!r} address={addr!r} ({ms:.0f} ms) private={priv} "
            f"chrome_ui_elements={len(els)} refuse_image={image_must_be_refused(allels)}"
        )


async def main():
    await asyncio.sleep(10)
    await report("normal")
    q = subprocess.Popen(
        ["firefox", "--no-remote", "--profile", prof2, "--private-window", url],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    await asyncio.sleep(8)
    await report("after --private-window")
    q.terminate()
    q.wait(10)


asyncio.run(main())
p.terminate()
p.wait(10)
shutil.rmtree(prof, ignore_errors=True)
shutil.rmtree(prof2, ignore_errors=True)
srv.shutdown()
