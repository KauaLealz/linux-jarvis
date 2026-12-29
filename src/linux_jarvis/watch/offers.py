"""Offers of the proactive look: the limit, refused kinds and the notification (A2, A3).

* at most one offer per ``watch.offer_every`` (default 10 min); a screen error skips it;
* "Agora não" twice, or "Não sugerir isso" once, ends that kind of offer for good
  (the ``offers`` table decides; memory gets a fixed note written by watch, never the
  offer text, which came from the screen);
* the notification has Quero / Agora não / Não sugerir isso; each reply is an
  ``OfferReplied`` event, so voice ("Jarvis, pode") and the tray answer the same way.

Plan 806-854 and 2285-2297. Owner: watch (K23).
"""

from __future__ import annotations

import datetime as dt
import logging
import sqlite3
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from linux_jarvis import brand
from linux_jarvis.i18n import t
from linux_jarvis.memory import db

log = logging.getLogger(__name__)

Reply = Literal["yes", "not_now", "never", "ignored"]
REPLIES: tuple[str, ...] = ("yes", "not_now", "never", "ignored")

#: Two refusals of the same kind end it (plan 833).
REFUSALS_TO_BLOCK = 2


@dataclass(frozen=True)
class Offer:
    id: int
    at: float
    kind: str
    app: str | None
    text: str
    reply: str | None = None


class OfferBook:
    """The ``offers`` table of jarvis.db: what was offered, the replies, what is blocked."""

    def __init__(self, path: Path) -> None:
        self._conn: sqlite3.Connection = db.connect(path)

    def close(self) -> None:
        self._conn.close()

    def create(self, kind: str, app: str | None, text: str, at: float | None = None) -> Offer:
        at = at if at is not None else time.time()
        cur = self._conn.execute(
            "INSERT INTO offers (at, kind, app, text, reply) VALUES (?, ?, ?, ?, NULL)", (at, kind, app, text)
        )
        return Offer(int(cur.lastrowid or 0), at, kind, app, text)

    def get(self, offer_id: int) -> Offer | None:
        row = self._conn.execute(
            "SELECT id, at, kind, app, text, reply FROM offers WHERE id = ?", (offer_id,)
        ).fetchone()
        return Offer(*row) if row else None

    def latest_open(self) -> Offer | None:
        row = self._conn.execute(
            "SELECT id, at, kind, app, text, reply FROM offers WHERE reply IS NULL ORDER BY id DESC LIMIT 1"
        ).fetchone()
        return Offer(*row) if row else None

    def reply(self, offer_id: int, reply: str) -> Offer | None:
        """Store the reply once (the first answer wins). A real answer may still replace
        "ignored": the notification of an expired offer can stay on screen. Returns the
        offer, None if unknown."""
        if reply not in REPLIES:
            raise ValueError(f"unknown reply {reply!r}")
        self._conn.execute(
            "UPDATE offers SET reply = ? WHERE id = ? AND (reply IS NULL OR (reply = 'ignored' AND ? != 'ignored'))",
            (reply, offer_id, reply),
        )
        return self.get(offer_id)

    def expire_open(self, older_than: float) -> list[int]:
        """Offers nobody answered become "ignored"."""
        rows = self._conn.execute("SELECT id FROM offers WHERE reply IS NULL AND at < ?", (older_than,)).fetchall()
        ids = [int(r[0]) for r in rows]
        if ids:
            self._conn.execute(
                f"UPDATE offers SET reply = 'ignored' WHERE id IN ({','.join('?' * len(ids))})",  # noqa: S608
                ids,
            )
        return ids

    def last_offer_at(self) -> float | None:
        value = self._conn.execute("SELECT MAX(at) FROM offers").fetchone()[0]
        return float(value) if value is not None else None

    def blocked_kinds(self) -> set[str]:
        """Kinds refused for good: one "never" or two "not_now". Never expires."""
        rows = self._conn.execute(
            "SELECT kind FROM offers GROUP BY kind HAVING SUM(reply = 'never') > 0 OR SUM(reply = 'not_now') >= ?",
            (REFUSALS_TO_BLOCK,),
        ).fetchall()
        return {str(r[0]) for r in rows}

    def refused(self, limit: int = 10) -> list[tuple[str, str]]:
        """(kind, text) of the latest refused offers, for the look summary."""
        rows = self._conn.execute(
            "SELECT kind, text FROM offers WHERE reply IN ('not_now', 'never') ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [(str(k), str(v)) for k, v in rows]

    def count_today(self, now: float | None = None) -> int:
        day = dt.datetime.fromtimestamp(now if now is not None else time.time()).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
        return int(self._conn.execute("SELECT COUNT(*) FROM offers WHERE at >= ?", (day.timestamp(),)).fetchone()[0])

    def can_offer(self, kind: str, *, every: float, urgent: bool, now: float | None = None) -> tuple[bool, str]:
        """(allowed, why not). Urgent (a screen error) skips the time limit, never a block."""
        if kind in self.blocked_kinds():
            return False, "kind refused"
        if not urgent:
            last = self.last_offer_at()
            now = now if now is not None else time.time()
            if last is not None and now - last < every:
                return False, "too soon"
        return True, ""


def kind_of(category: str, app: str | None) -> str:
    """Offer kind: what it is about and where ("error:code", "tip:firefox")."""
    return f"{category}:{app or 'desktop'}"


# --------------------------------------------------------------------------- notification


OnReply = Callable[[str], None]


class Notifier(Protocol):
    async def offer(self, offer: Offer, on_reply: OnReply) -> None:
        """Show the offer with three buttons; ``on_reply("yes"|"not_now"|"never"|"ignored")``."""
        ...

    async def info(self, title: str, message: str) -> None:
        """A plain, quiet notification (download finished, look paused)."""
        ...


class DesktopNotify:
    """desktop-notifier on the session bus (plan 2296). No sound is ever set."""

    def __init__(self) -> None:
        self._notifier: Any = None
        self._live: dict[int, Any] = {}  # keep notifications alive so the callbacks fire

    def _get(self) -> Any:
        if self._notifier is None:
            from desktop_notifier import DesktopNotifier

            self._notifier = DesktopNotifier(app_name=brand.NAME)
        return self._notifier

    async def offer(self, offer: Offer, on_reply: OnReply) -> None:
        from desktop_notifier import Button, Urgency

        notifier = self._get()
        answered = False

        def answer(value: str) -> Callable[[], None]:
            def cb() -> None:
                nonlocal answered
                if not answered:
                    answered = True
                    self._live.pop(offer.id, None)
                    on_reply(value)

            return cb

        sent = await notifier.send(
            title=brand.NAME,
            message=offer.text,
            urgency=Urgency.Normal,
            buttons=[
                Button(title=t("watch.button.yes"), on_pressed=answer("yes")),
                Button(title=t("watch.button.not_now"), on_pressed=answer("not_now")),
                Button(title=t("watch.button.never"), on_pressed=answer("never")),
            ],
            on_dismissed=answer("ignored"),
        )
        self._live[offer.id] = sent

    async def info(self, title: str, message: str) -> None:
        from desktop_notifier import Urgency

        await self._get().send(title=title, message=message, urgency=Urgency.Low)
