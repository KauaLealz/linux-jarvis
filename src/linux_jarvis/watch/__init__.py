"""Watch: the local watcher and the proactive look (K22, K23; A1-A5, L2).

events.py (new event types, trigger words once a day, the timeline), sources.py
(notifications on the session bus, screen lock, typing via Atspi, downloads folder),
look.py (every minute: may look? changed? good time? -> one Haiku call without tools),
offers.py (at most one offer per 10 min, refused kinds end for good, the notification),
strings.py (en/pt), service.py (wiring, ``watch`` command, status row, doctor).
Plan 806-854 and 2250-2300. Reads windows only through linux_jarvis.tools (look), so
policy applies. Owner: watch.
"""
