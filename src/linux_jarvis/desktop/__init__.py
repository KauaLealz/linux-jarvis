"""Desktop: read and use apps through the accessibility tree (K10, K11, K12; C2-C4, P4).

service.py (subsystem: registers the "desktop" backend, runs the 2 s window watcher,
doctor checks), backend.py (DesktopBackend: look, open, plan_act, act), atspi.py (GLib
thread: frames, the chunked walk of visible elements, 900 cap, 0.8 s per call, direct
actions), model.py (Element, Listing, the numbered text, what changed), classify.py
(policy category of act steps, pt+en button names), act.py (step ladder: direct action,
focus + paste, portal input, click by position), portal.py (RemoteDesktop session,
keysyms for shortcuts, Screenshot), windows.py (Window Calls, app ids, new-app watcher),
apps.py (apps.toml reads, storing the new-app answer), launch.py (open: resolve and
systemd-run), image.py (crop to the window), bus.py (dbus-fast session bus), strings.py.
Plan 1951-2018. Acting module: only linux_jarvis.tools may import it (api.py excepted).
Owner: desktop.
"""
