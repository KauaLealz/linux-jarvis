"""Probe (not a pytest test): the tab address is the document URL, checked against the bar.

Run inside tests/desktop/probe_headless_run.sh (isolated headless GNOME):
    probe_headless_run.sh /usr/bin/python3 tests/desktop/probe_address_document.py firefox|chrome
Serves http://127.0.0.1:<port>/login.html, reads the address through AtspiBrowser, then
writes "accounts.google.com" into the address bar through Atspi EditableText (when the
browser allows it), gives the focus back to the page and reads again.
"""

# ruff: noqa
# pyright: basic, reportMissingImports=false, reportArgumentType=false, reportAttributeAccessIssue=false, reportOptionalMemberAccess=false, reportOptionalIterable=false
import asyncio, functools, http.server, os, shutil, subprocess, sys, tempfile, threading, time
import gi

gi.require_version("Atspi", "2.0")
from gi.repository import Atspi

sys.path.insert(0, str(__import__("pathlib").Path(__file__).resolve().parents[2] / "src"))
from linux_jarvis.desktop.api import WindowInfo
from linux_jarvis.integrations.browser.address import AtspiNode, _bar_address
from linux_jarvis.integrations.browser.backend import AtspiBrowser
from linux_jarvis.integrations.vault.backend import match_entry
from linux_jarvis.integrations.vault.rbw import Entry

Atspi.set_timeout(800, 15000)
WHICH = sys.argv[1]
SITE = tempfile.mkdtemp(prefix="ibv-site-")
open(SITE + "/login.html", "w").write(
    "<!doctype html><title>Test login</title><h1>Sign in</h1><form><input aria-label=User>"
    "<input type=password aria-label=Password></form>"
)
srv = http.server.ThreadingHTTPServer(
    ("127.0.0.1", 0), functools.partial(http.server.SimpleHTTPRequestHandler, directory=SITE)
)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = f"http://127.0.0.1:{srv.server_address[1]}/login.html"
prof = os.environ["XDG_RUNTIME_DIR"] + "/../prof"
os.makedirs(prof, exist_ok=True)
if WHICH == "firefox":
    prefs = [
        ("termsofuse.bypassNotification", "true"),
        ("termsofuse.acceptedVersion", "999"),
        ("termsofuse.acceptedDate", '"1700000000000"'),
        ("datareporting.policy.dataSubmissionPolicyBypassNotification", "true"),
        ("browser.aboutwelcome.enabled", "false"),
        ("browser.startup.homepage_override.mstone", '"ignore"'),
        ("trailhead.firstrun.didSeeAboutWelcome", "true"),
        ("browser.shell.checkDefaultBrowser", "false"),
    ]
    open(prof + "/user.js", "w").write("\n".join('user_pref("%s", %s);' % kv for kv in prefs))
    env = dict(os.environ, GNOME_ACCESSIBILITY="1", MOZ_ENABLE_WAYLAND="1")
    p = subprocess.Popen(
        ["firefox", "--no-remote", "--profile", prof, url],
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    app_id, hint = "firefox", "irefox"
else:
    p = subprocess.Popen(
        [
            "google-chrome",
            "--user-data-dir=" + prof,
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-sync",
            "--disable-gpu",
            "--ozone-platform=wayland",
            "--password-store=basic",
            "--force-renderer-accessibility",
            url,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    app_id, hint = "google-chrome", "hrom"


class InlineGlib:
    async def run(self, fn, *a, timeout=0.8):
        return fn(*a)


def frame():
    d = Atspi.get_desktop(0)
    for i in range(d.get_child_count()):
        a = d.get_child_at_index(i)
        if a and hint in (a.get_name() or "") and a.get_child_count():
            return a, a.get_child_at_index(0)
    return None, None


def find(o, pred, depth=0):
    if depth > 40:
        return None
    try:
        if pred(o):
            return o
        for k in range(o.get_child_count()):
            r = find(o.get_child_at_index(k), pred, depth + 1)
            if r is not None:
                return r
    except Exception:
        pass
    return None


async def read(tag):
    app, f = frame()
    win = WindowInfo("w", app_id, f.get_name() or "", pid=app.get_process_id(), focused=True)
    t0 = time.perf_counter()
    addr = await AtspiBrowser(InlineGlib(), Atspi).current_url(win)
    ms = (time.perf_counter() - t0) * 1000
    bar = _bar_address(AtspiNode(Atspi, f), [])
    item = [Entry("1", "Google", "ana", ("https://accounts.google.com/",))]
    local = [
        Entry("2", "Local test", "ana", (url,)),
        Entry("3", "Local https", "ana", (url.replace("http:", "https:"),)),
    ]
    print(
        f"{tag}: bar={bar!r} address={addr!r} ({ms:.0f} ms) "
        f"google_item={'MATCH' if match_entry(addr or '', item) else 'refused'} "
        f"local_item={(m[0].name if (m := match_entry(addr or '', local)) else 'refused')!r}"
    )
    return f


async def main():
    await asyncio.sleep(12)
    f = await read("loaded")
    bar = find(
        f,
        lambda o: (
            o.get_role_name() == "entry"
            and (
                "urlbar" in str(dict(o.get_attributes() or {}).get("id", ""))
                or "Omnibox" in str(dict(o.get_attributes() or {}).get("class", ""))
            )
        ),
    )
    if bar is None:
        print("bar element not found")
        return
    try:
        bar.grab_focus() if hasattr(bar, "grab_focus") else Atspi.Component.grab_focus(bar)
    except Exception as e:
        print("grab_focus bar:", e)
    try:
        okset = Atspi.EditableText.set_text_contents(bar, "accounts.google.com")
    except Exception as e:
        okset = f"error {e}"
    await asyncio.sleep(0.5)
    print(
        f"set_text_contents on the bar -> {okset}; bar now {Atspi.Text.get_text(bar, 0, -1)!r}, "
        f"focused={bar.get_state_set().contains(Atspi.StateType.FOCUSED)}"
    )
    await read("bar edited, still focused")
    doc = find(f, lambda o: o.get_role_name() == "document web")
    try:
        Atspi.Component.grab_focus(doc)
    except Exception as e:
        print("grab_focus doc:", e)
    await asyncio.sleep(0.5)
    print(
        f"focus to page: bar text {Atspi.Text.get_text(bar, 0, -1)!r}, "
        f"bar focused={bar.get_state_set().contains(Atspi.StateType.FOCUSED)}"
    )
    await read("bar edited, page focused")


asyncio.run(main())
p.terminate()
p.wait(10)
shutil.rmtree(prof, ignore_errors=True)
srv.shutdown()
