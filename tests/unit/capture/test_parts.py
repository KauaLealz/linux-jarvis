"""Pure parts of capture: app ids, call detection, chunking, captions, store, summary."""

from __future__ import annotations

import json
import time

import pytest

from linux_jarvis.audio.api import TranscriptLine
from linux_jarvis.audio.capture.detect import CallDetector
from linux_jarvis.audio.capture.meet import Caption, CaptionBook, parse_captions, parse_muted, similarity
from linux_jarvis.audio.capture.pulse import Stream, app_from_cgroup, make_stream
from linux_jarvis.audio.capture.store import CaptureStore
from linux_jarvis.audio.capture.summary import parse, render, save_request, transcript_text
from linux_jarvis.audio.capture.track import RATE, Chunker, Track, parec_source, parec_stream
from linux_jarvis.paths import Paths
from tests.unit.capture.audio import FakeParec, silence, tone

# ------------------------------------------------------------------ pulse


def test_app_from_cgroup() -> None:
    base = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/"
    assert app_from_cgroup(base + "app-gnome-firefox-369918.scope") == "firefox"
    assert app_from_cgroup(base + "app-flatpak-com.spotify.Client-3251646045.scope") == "com.spotify.Client"
    assert app_from_cgroup(base + "app-gnome-google\\x2dchrome-4242.scope") == "google-chrome"
    assert app_from_cgroup(base + "app-gnome-org.gnome.Nautilus-12.scope") == "org.gnome.Nautilus"
    assert app_from_cgroup(base + "firefox-mcp.service") is None
    # snap apps take their desktop-file id, as desktop and policy see the same window
    snap_ff = "snap.firefox.firefox-0b4c2a5e-9d7f-4c1a-8e3b-1f2a3b4c5d6e.scope"
    assert app_from_cgroup(base + snap_ff) == "firefox_firefox"
    notifier = "snap.firmware-updater.firmware-notifier.service"  # as seen on this machine
    assert app_from_cgroup(base + notifier) == "firmware-updater_firmware-notifier"
    assert app_from_cgroup(base + "snap.slack.slack.6f1d2c3b-aaaa-4bbb-8ccc-0123456789ab.scope") == "slack_slack"
    # apps the open tool started
    assert app_from_cgroup(base + "jarvis-app-org.gnome.Calculator-a1b2c3.scope") == "org.gnome.Calculator"


def test_flatpak_uses_host_pid_and_portal_id() -> None:
    client = {
        "pipewire.sec.pid": "999999999",
        "application.process.id": "4",
        "pipewire.access.portal.app_id": "com.spotify.Client",
    }
    s = make_stream("play", 7, {"application.name": "Spotify"}, client, own_pid=1)
    assert s == Stream(7, "play", "com.spotify.Client", 999999999, "Spotify", proc="pid:999999999")


def test_pulse_clients_use_their_own_pid_not_pipewire_pulse(monkeypatch: pytest.MonkeyPatch) -> None:
    from linux_jarvis.audio.capture import pulse

    monkeypatch.setattr(pulse, "_is_pulse_server", lambda pid: pid == 5660)
    client = {"pipewire.sec.pid": "5660", "application.process.id": "4321", "application.name": "Firefox"}
    s = make_stream("play", 1, {}, client, own_pid=1)
    assert s is not None and (s.pid, s.proc) == (4321, "pid:4321")
    # A Flatpak app on the PulseAudio protocol: no host pid, the portal instance names the process.
    flat = {
        "pipewire.sec.pid": "5660",
        "application.process.id": "2",
        "pipewire.access": "flatpak",
        "pipewire.access.portal.app_id": "us.zoom.Zoom",
        "pipewire.access.portal.instance_id": "77",
    }
    z = make_stream("rec", 2, {}, flat, own_pid=1)
    assert z is not None and (z.app, z.pid, z.proc) == ("us.zoom.Zoom", None, "flatpak:77")


def test_own_and_noise_streams_are_ignored() -> None:
    assert make_stream("play", 1, {"application.name": "speech-dispatcher-dummy"}, {}) is None
    assert make_stream("rec", 2, {"media.name": "Peak detect", "application.name": "x"}, {}) is None
    assert make_stream("rec", 3, {}, {"application.name": "jarvis", "pipewire.sec.pid": "5"}) is None  # parec
    assert make_stream("play", 4, {}, {"pipewire.sec.pid": "77"}, own_pid=77) is None  # the daemon's TTS


# ------------------------------------------------------------------ detect


def streams(*items: tuple[str, int, int]) -> list[Stream]:
    return [Stream(i, kind, f"app{pid}", pid) for kind, i, pid in items]  # type: ignore[arg-type]


def test_call_needs_mic_and_sound_from_the_same_pid_for_1_2_s() -> None:
    d = CallDetector()
    both = streams(("play", 1, 10), ("rec", 2, 10))
    assert d.update(both, 100.0) == []
    assert d.update(both, 101.1) == []
    started = d.update(both, 101.25)
    assert [(c.started, c.pid) for c in started] == [(True, 10)]
    assert d.update(both, 105.0) == []  # once
    ended = d.update(streams(("play", 1, 10)), 106.0)  # the mic was released
    assert [(c.started, c.pid) for c in ended] == [(False, 10)]


def test_different_processes_are_not_a_call() -> None:
    d = CallDetector()
    s = streams(("play", 1, 10), ("rec", 2, 11))
    d.update(s, 0.0)
    assert d.update(s, 5.0) == []


def test_short_overlap_is_not_a_call() -> None:
    d = CallDetector()
    d.update(streams(("play", 1, 10), ("rec", 2, 10)), 0.0)
    d.update(streams(("play", 1, 10)), 1.0)  # mic closed after 1 s
    assert d.update(streams(("play", 1, 10), ("rec", 3, 10)), 1.5) == []  # timer restarted
    assert d.update(streams(("play", 1, 10), ("rec", 3, 10)), 2.8)[0].started


# ------------------------------------------------------------------ chunking


def test_chunks_cut_at_pauses_and_at_20_seconds() -> None:
    c = Chunker(1000.0)
    pcm = silence(0.5) + tone(1.0) + silence(1.0) + tone(25.0) + silence(1.0)
    chunks = [ch for i in range(0, len(pcm), 3000) for ch in c.feed(pcm[i : i + 3000])] + c.flush()
    assert len(chunks) == 3
    first, long1, long2 = chunks
    assert first.start == pytest.approx(1000.5, abs=0.25)
    assert first.end - first.start == pytest.approx(1.6, abs=0.3)  # speech + the 0.6 s pause
    assert long1.end - long1.start == pytest.approx(20.0, abs=0.05)
    assert long1.start == pytest.approx(1002.5, abs=0.25)
    assert long2.end - long2.start == pytest.approx(5.6, abs=0.3)
    assert all(len(ch.pcm) <= 20 * RATE * 2 for ch in chunks)


def test_silence_and_clicks_make_no_chunk() -> None:
    c = Chunker(0.0)
    assert c.feed(silence(5.0)) == [] and c.flush() == []
    assert c.feed(tone(0.1) + silence(2.0)) == []  # under 0.3 s of speech


def test_parec_commands_are_the_plan_commands() -> None:
    cmd = parec_stream(42)
    assert cmd[:2] == ["parec", "--monitor-stream=42"]
    for flag in ("--property=node.dont-reconnect=true", "--format=s16le", "--rate=16000", "--channels=1"):
        assert flag in cmd
    assert "--client-name=jarvis" in cmd
    assert parec_source("alsa_input.mic")[1] == "--device=alsa_input.mic"


async def test_muted_track_drops_the_audio() -> None:
    got = []
    proc = FakeParec(tone(2.0), eof=True)

    async def spawner(argv: list[str]) -> FakeParec:
        return proc

    track = Track("mic", ["parec"], started_at=0.0, on_chunk=lambda _t, ch: got.append(ch), spawner=spawner)
    track.muted = True
    await track.run()
    assert got == []


# ------------------------------------------------------------------ captions


def test_caption_names_go_to_the_most_similar_line_within_3_s() -> None:
    book = CaptionBook()
    book.add([Caption("Ana Souza", "vamos fechar o prazo")], 100.0)
    book.add([Caption("Ana Souza", "vamos fechar o prazo na sexta")], 101.0)  # grows, same caption
    book.add([Caption("Bruno", "eu fico com o relatório")], 101.5)
    assert book.name_for("vamos fechar o prazo na sexta-feira", 99.5, 102.0) == "Ana Souza"
    assert book.name_for("eu fico com o relatorio", 101.0, 103.0) == "Bruno"
    assert book.name_for("assunto que ninguém legendou", 101.0, 103.0) is None  # never guessed
    assert book.name_for("vamos fechar o prazo na sexta", 110.0, 112.0) is None  # outside the 3 s window


def test_short_or_ambiguous_lines_get_no_name() -> None:
    book = CaptionBook()
    book.add([Caption("Ana", "ok vamos começar então")], 100.0)
    book.add([Caption("Bruno", "ok eu concordo com isso")], 100.2)
    assert book.name_for("ok", 100.0, 100.5) is None  # both captions have it: a tie is no name
    assert book.name_for("ok vamos", 100.0, 100.5) == "Ana"  # all its words in Ana's, one in Bruno's
    assert book.name_for("ok vamos começar", 100.0, 100.5) == "Ana"
    assert book.name_for("ok concordo com isso", 100.0, 100.5) == "Bruno"
    solo = CaptionBook()
    solo.add([Caption("Ana", "sim")], 10.0)
    assert solo.name_for("sim", 10.0, 10.5) == "Ana"  # one caption, the whole line in it


def test_own_captions_are_skipped() -> None:
    book = CaptionBook()
    book.add([Caption("You", "bom dia a todos")], 10.0)
    assert book.name_for("bom dia a todos", 10.0, 11.0) is None
    assert similarity("Bom DIA, a todos!", "bom dia a todos") == 1.0


MEET_SNAPSHOT = """window: Firefox | Meet - abc-defg-hij
[10] button "Turn off microphone (ctrl + d)" on
[11] button "Turn off camera (ctrl + e)"
[40] region "Captions"
[41] image "Ana Souza"
[42] text "Ana Souza"
[43] text "vamos fechar o prazo na sexta."
[44] text "Bruno Lima"
[45] text "eu fico com o relatório"
[50] region "Participants"
[51] text "Someone else"
[52] text "not a caption"
"""


def test_parse_meet_snapshot() -> None:
    assert parse_captions(MEET_SNAPSHOT) == [
        Caption("Ana Souza", "vamos fechar o prazo na sexta."),
        Caption("Bruno Lima", "eu fico com o relatório"),
    ]
    assert parse_muted(MEET_SNAPSHOT) is False
    assert parse_muted('[3] button "Ativar microfone (ctrl + d)"') is True
    assert parse_muted('[3] button "Turn on microphone"') is True
    assert parse_muted('[3] button "Mute"') is None  # unknown: ask before recording the user
    assert parse_captions('[1] button "x"') == []


# ------------------------------------------------------------------ store


def test_unsaved_transcripts_go_after_30_days(jpaths: Paths) -> None:
    store = CaptureStore(jpaths.db_file)
    now = time.time()
    old = store.open_capture("firefox", "Meet", now - 31 * 86400)
    store.add_line(old, TranscriptLine(now - 31 * 86400, "hello", "others"))
    store.close_capture(old, now - 31 * 86400 + 60)
    saved = store.open_capture("firefox", "Meet", now - 40 * 86400)
    store.mark_saved(saved, "outline+plane")
    recent = store.open_capture("firefox", "Meet", now - 86400)
    assert store.purge(now) == 1
    assert store.lines(old) == []
    assert {r[0] for r in store.conn.execute("SELECT id FROM captures")} == {saved, recent}
    assert store.conn.execute("SELECT COUNT(*) FROM capture_lines").fetchone()[0] == 0  # cascade
    store.close()


def test_lines_come_back_in_time_order(jpaths: Paths) -> None:
    store = CaptureStore(jpaths.db_file)
    cid = store.open_capture("zoom", "Zoom", 0.0)
    store.add_line(cid, TranscriptLine(5.0, "second", "you"))
    store.add_line(cid, TranscriptLine(2.0, "first", "others"))
    assert [x.text for x in store.lines(cid)] == ["first", "second"]
    assert [x.text for x in store.lines(cid, last=1)] == ["second"]
    store.close()


# ------------------------------------------------------------------ summary


def test_summary_parse_render_and_save_text() -> None:
    answer = "Here:\n" + json.dumps(
        {
            "title": "Sprint",
            "summary": "We planned the sprint.",
            "decisions": ["Ship on Friday"],
            "tasks": [
                {"task": "Write the report", "owner": "Bruno", "due": "2026-12-31"},
                {"task": "Book room", "owner": ""},
            ],
        }
    )
    m = parse(answer)
    assert m.title == "Sprint" and m.decisions == ("Ship on Friday",)
    assert m.tasks[0].owner == "Bruno" and m.tasks[1].owner == "unknown"
    shown = render(m)
    assert "Write the report — Bruno (2026-12-31)" in shown and "Book room — no owner" in shown
    text = save_request(m, 0.0)
    assert "Outline" in text and "Plane" in text and "Write the report | owner: Bruno" in text
    assert parse("not json at all").summary == "not json at all"


def test_transcript_text_marks_unnamed_lines() -> None:
    text = transcript_text([TranscriptLine(65.0, "oi", None), TranscriptLine(70.0, "olá", "you")], 0.0)
    assert "[01:05] (no name): oi" in text and "[01:10] you: olá" in text


def test_the_summary_gets_what_is_left_of_the_minute() -> None:
    from linux_jarvis.audio.capture.summary import summary_timeout

    assert summary_timeout(0) == 60.0
    assert summary_timeout(25.0) == 35.0  # 5 s for the tracks + 20 s of drain
    assert summary_timeout(70.0) == 15.0  # never less than 15 s
