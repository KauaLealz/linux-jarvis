"""Pure rules of the watcher: triggers, change, gates, summary, offers, downloads."""

from __future__ import annotations

import asyncio
import datetime as dt
import time
from pathlib import Path

from linux_jarvis.watch import events, look, sources
from linux_jarvis.watch.events import Entry, Timeline, TriggerLog
from linux_jarvis.watch.offers import OfferBook, kind_of

# ----------------------------------------------------------------- triggers


def test_trigger_words_pt_and_en_whole_words_accents_ignored() -> None:
    assert events.trigger_line("ok\nBuild FAILED: exit 2") == "Build FAILED: exit 2"
    assert events.trigger_line("Erro ao salvar o arquivo") == "Erro ao salvar o arquivo"
    assert events.trigger_line("Exceção não tratada") == "Exceção não tratada"
    assert events.trigger_line("Permission denied (publickey)") is not None
    assert events.trigger_line("O programa falhou") is not None
    assert events.trigger_line("terror movies and errorless typing") is None
    assert events.trigger_line("all good") is None


def test_same_trigger_counts_once_per_day() -> None:
    log = TriggerLog()
    day1 = dt.datetime(2026, 12, 28, 10).timestamp()
    key = events.trigger_key("screen:code", "Error 12 at line 40")
    assert log.first_today(key, day1)
    # digits do not make it a new trigger
    assert not log.first_today(events.trigger_key("screen:code", "Error 13 at line 41"), day1 + 60)
    assert log.first_today(events.trigger_key("screen:code", "Other error"), day1 + 60)
    assert log.first_today(key, day1 + 86400)


def test_private_window_titles() -> None:
    assert events.private_title("Gmail — Navegação privativa do Mozilla Firefox")
    assert events.private_title("News - Mozilla Firefox Private Browsing")
    assert events.private_title("Nova guia - Google Chrome (anônima)")
    assert not events.private_title("Inbox - Gmail - Mozilla Firefox")


def test_timeline_drops_repeats_and_old_entries() -> None:
    tl = Timeline(horizon=600)
    now = time.time()
    tl.add(Entry(now - 900, "window", "firefox", "old"))
    tl.add(Entry(now - 10, "window", "firefox", "Gmail"))
    tl.add(Entry(now - 5, "window", "firefox", "Gmail"))
    assert [e.text for e in tl.recent("window", now=now)] == ["Gmail"]


# ----------------------------------------------------------------- change


def test_digits_do_not_count_as_change() -> None:
    before = look.fingerprint("window: clock\n[1] label 10:41:07\n[2] progress 41%")
    fresh, n = look.new_text(before, "window: clock\n[3] label 10:42:59\n[4] progress 97%")
    assert fresh == [] and n == 0


def test_thirty_new_characters_needed() -> None:
    before = look.fingerprint("[1] text hello")
    _f, small = look.new_text(before, "[1] text hello\n[2] text short")
    _f, big = look.new_text(before, "[1] text hello\n[2] text ModuleNotFoundError: no module named x")
    assert small < look.MIN_NEW_CHARS <= big
    assert look.new_text(None, "[1] text hello")[1] > 0


def test_long_result_file_line_is_ignored() -> None:
    text = "a\n... 900 characters omitted; full text: /tmp/x/outputs/1.txt\nb"
    assert look.fingerprint(text) == ["a", "b"]


# ----------------------------------------------------------------- gates


def test_quiet_hours_wrap_midnight() -> None:
    def at(h: int, m: int) -> dt.datetime:
        return dt.datetime(2026, 12, 28, h, m)

    assert look.in_quiet_hours("22:00-07:30", at(23, 0))
    assert look.in_quiet_hours("22:00-07:30", at(7, 29))
    assert not look.in_quiet_hours("22:00-07:30", at(7, 30))
    assert not look.in_quiet_hours("22:00-07:30", at(12, 0))
    assert look.in_quiet_hours("13:00-14:00", at(13, 30))
    assert not look.in_quiet_hours("", at(23, 0))


def test_moment_gates() -> None:
    noon = dt.datetime(2026, 12, 28, 12)
    m = look.Moment(typed_at=100.0, quiet_hours="22:00-07:30")
    assert m.bad_reason(102.0, noon) == "typing"
    assert m.bad_reason(103.5, noon) == ""
    m.fullscreen = True
    assert m.bad_reason(200.0, noon) == "fullscreen"
    m.fullscreen = False
    m.in_call = "zoom"
    assert m.bad_reason(200.0, noon) == "in a call"
    m.in_call = None
    assert m.bad_reason(200.0, dt.datetime(2026, 12, 28, 23)) == "quiet hours"


# ----------------------------------------------------------------- summary and reply


def test_summary_fits_1500_and_keeps_what_was_refused() -> None:
    tl = Timeline()
    now = time.time()
    for i in range(10):
        tl.add(Entry(now - 60 + i, "window", "code", f"file{i}.py - project"))
    tl.add(Entry(now - 5, "notification", "slack", "Ana: build is red"))
    fresh = [f"[{i}] text {'x' * 150}" for i in range(40)]
    s = look.build_summary(
        now=now,
        timeline=tl,
        window="window: code | main.py",
        fresh=fresh,
        trigger="screen in code: Error",
        refused=[("tip:code", "Want me to format this file?")],
    )
    assert len(s) <= look.SUMMARY_LIMIT
    for part in ("Time:", "Windows:", "Notifications: ", "Trigger: screen in code", "New text in", "format this"):
        assert part in s


def test_parse_reply() -> None:
    assert look.parse_reply("<quiet/>") is None
    assert look.parse_reply("  <quiet />\n") is None
    assert look.parse_reply("") is None
    assert look.parse_reply("O build falhou por falta do numpy; quer que eu instale?\nextra") == (
        "O build falhou por falta do numpy; quer que eu instale?"
    )
    assert len(look.parse_reply("x" * 1000) or "") <= look.REPLY_LIMIT


# ----------------------------------------------------------------- offers


def test_offer_limit_urgent_and_refused_kinds(tmp_path: Path) -> None:
    book = OfferBook(tmp_path / "j.db")
    t0 = 1_000_000.0
    tip = kind_of("tip", "code")
    assert book.can_offer(tip, every=600, urgent=False, now=t0) == (True, "")
    o1 = book.create(tip, "code", "Want me to format it?", at=t0)
    assert book.can_offer(tip, every=600, urgent=False, now=t0 + 300) == (False, "too soon")
    assert book.can_offer("error:code", every=600, urgent=True, now=t0 + 300) == (True, "")
    assert book.can_offer(tip, every=600, urgent=False, now=t0 + 601)[0]
    book.reply(o1.id, "not_now")
    assert tip not in book.blocked_kinds()
    o2 = book.create(tip, "code", "Format it now?", at=t0 + 700)
    book.reply(o2.id, "not_now")
    assert tip in book.blocked_kinds()
    # blocked even for urgent offers, and it never expires
    assert book.can_offer(tip, every=600, urgent=True, now=t0 + 10**7) == (False, "kind refused")
    o3 = book.create("error:firefox", "firefox", "x", at=t0 + 800)
    book.reply(o3.id, "never")
    assert "error:firefox" in book.blocked_kinds()
    assert [k for k, _ in book.refused()] == ["error:firefox", tip, tip]
    # first answer wins
    assert (book.reply(o3.id, "yes") or o3).reply == "never"


def test_unanswered_offers_become_ignored(tmp_path: Path) -> None:
    book = OfferBook(tmp_path / "j.db")
    old = book.create("tip:x", "x", "old", at=100.0)
    book.create("tip:x", "x", "new", at=10_000.0)
    assert book.expire_open(older_than=5_000.0) == [old.id]
    assert (book.get(old.id) or old).reply == "ignored"
    assert book.latest_open() is not None and (book.latest_open() or old).text == "new"


def test_offers_today(tmp_path: Path) -> None:
    book = OfferBook(tmp_path / "j.db")
    now = time.time()
    book.create("tip:a", "a", "today", at=now)
    book.create("tip:a", "a", "two days ago", at=now - 2 * 86400)
    assert book.count_today(now) == 1


# ----------------------------------------------------------------- sources


def test_parse_notify_prefers_desktop_entry() -> None:
    class V:
        value = "org.gnome.Evolution"

    body = ["Evolution", 0, "", "New mail", "From Ana", [], {"desktop-entry": V()}, -1]
    assert sources.parse_notify(body) == ("org.gnome.Evolution", "New mail", "From Ana")
    assert sources.parse_notify(["Slack", 0, "", "Build failed", "", [], {}, -1]) == ("Slack", "Build failed", "")
    assert sources.parse_notify([1, 2]) is None


ADDED, MODIFIED, DELETED = 1, 2, 3


def test_download_finished_firefox_chrome_and_cancel() -> None:
    def ex(p: str) -> bool:
        return True

    d = "/home/u/Downloads/"
    firefox = [(DELETED, d + "a.zip.part"), (MODIFIED, d + "a.zip")]
    assert sources.finished(firefox, ex) == [d + "a.zip"]
    chrome = [(DELETED, d + "Unconfirmed 123.crdownload"), (ADDED, d + "report.pdf")]
    assert sources.finished(chrome, ex) == [d + "report.pdf"]
    started = [(ADDED, d + "a.zip"), (ADDED, d + "a.zip.part")]
    assert sources.finished(started, ex) == []
    cancelled = [(DELETED, d + "a.zip.part"), (DELETED, d + "a.zip")]
    assert sources.finished(cancelled, lambda p: False) == []
    plain_copy = [(ADDED, d + "notes.txt")]
    assert sources.finished(plain_copy, ex) == []


def test_downloads_dir_from_user_dirs(tmp_path: Path) -> None:
    cfg = tmp_path / "cfg"
    cfg.mkdir()
    (cfg / "user-dirs.dirs").write_text('XDG_DOWNLOAD_DIR="$HOME/Baixados"\n')
    env = {"HOME": str(tmp_path), "XDG_CONFIG_HOME": str(cfg)}
    assert sources.downloads_dir(env) == tmp_path / "Baixados"
    assert sources.downloads_dir({"HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "no")}) == (
        tmp_path / "Downloads"
    )


# ----------------------------------------------------------------- review fixes


def test_one_edited_character_counts_one_and_moved_lines_none() -> None:
    line = "[1] text " + "a sentence the user is typing in the editor, word by word"
    before = look.fingerprint(line)
    fresh, n = look.new_text(before, line + ".")
    assert len(fresh) == 1 and n == 1 < look.MIN_NEW_CHARS
    two = "[1] text first paragraph of the page\n[2] text second paragraph of the page"
    swapped = "[2] text second paragraph of the page\n[1] text first paragraph of the page"
    assert look.new_text(look.fingerprint(two), swapped)[1] == 0
    _f, added = look.new_text(before, line + "\n[2] text ModuleNotFoundError: no module named requests")
    assert added >= look.MIN_NEW_CHARS


def test_error_alert() -> None:
    assert look.error_alert(['[3] text "build failed"', '[9] alert "Build failed: exit 2"']) == (
        '[9] alert "Build failed: exit 2"'
    )
    assert look.error_alert(['[9] alert "Saved"', '[4] text "Re: build failed"']) is None


def test_trigger_counts_only_when_marked() -> None:
    log = TriggerLog()
    key = events.trigger_key("screen:code", "Error")
    assert not log.seen_today(key)
    log.mark(key)
    assert log.seen_today(key)


def test_late_answer_replaces_ignored(tmp_path: Path) -> None:
    book = OfferBook(tmp_path / "j.db")
    o = book.create("tip:x", "x", "old", at=100.0)
    book.expire_open(older_than=200.0)
    assert (book.reply(o.id, "yes") or o).reply == "yes"
    assert (book.reply(o.id, "never") or o).reply == "yes"  # the first real answer wins
    o2 = book.create("tip:x", "x", "new", at=300.0)
    book.reply(o2.id, "never")
    assert (book.reply(o2.id, "ignored") or o2).reply == "never"


async def test_screen_lock_watch_retries_until_the_screen_saver_answers() -> None:
    """A failure at login (gnome-shell not on the bus yet) must not leave the lock state
    unknown for good: policy and voice read it from this watch."""
    states: list[bool] = []
    tries: list[int] = []

    class Flaky(sources.ScreenSaverWatch):
        RETRY = (0.0,)

        async def _connect(self) -> str | None:
            tries.append(1)
            if len(tries) < 3:
                return "TimeoutError: introspect"
            self.on_locked(True)
            self.available = True
            return None

    watch = Flaky(states.append)
    await watch.start()  # the first try fails; start returns, retries go on in the background
    assert len(tries) == 1 and not watch.available
    for _ in range(50):
        if watch.available:
            break
        await asyncio.sleep(0.01)
    assert len(tries) == 3 and states == [True] and watch.available
    await watch.stop()


def test_quota_pause_ends_once_the_reset_time_passed() -> None:
    now = [1_000_000.0]
    looker = look.Looker(
        read=None,  # type: ignore[arg-type]
        brain=None,  # type: ignore[arg-type]
        system_prompt=str,
        offer=None,  # type: ignore[arg-type]
        refused=list,
        timeline=Timeline(),
        wall=lambda: now[0],
    )
    looker.interval = 60.0
    looker.quota_percent = 96.0
    looker.quota_resets = dt.datetime.fromtimestamp(now[0] + 3600).isoformat()  # local, as QuotaUpdate gives
    assert looker.paused_for_quota() and looker.effective_interval() is None
    now[0] += 3601
    assert not looker.paused_for_quota() and looker.effective_interval() == 60.0
    looker.quota_resets = dt.datetime.fromtimestamp(now[0] + 60, tz=dt.UTC).isoformat()  # brain's ISO with zone
    assert looker.paused_for_quota()
    looker.quota_resets = None  # no reset time known: the pause holds until a new quota
    assert looker.paused_for_quota()
