from __future__ import annotations

from pathlib import Path

import pytest

from linux_jarvis import errors
from linux_jarvis.config import Config
from linux_jarvis.paths import Paths
from linux_jarvis.policy.undo import undo


async def test_edit_restores_the_copy(jpaths: Paths, tmp_path: Path) -> None:
    target = tmp_path / "notes.txt"
    target.write_text("new")
    copy = jpaths.undo_dir / "1-notes.txt"
    copy.write_text("old")
    msg = await undo({"kind": "restore", "copy": str(copy), "path": str(target)}, paths=jpaths)
    assert target.read_text() == "old" and "notes.txt" in msg
    target.write_text("again")
    await undo({"restore": str(copy), "to": str(target)}, paths=jpaths)  # the shell's form
    assert target.read_text() == "old"


async def test_copy_outside_the_undo_dir_is_refused(jpaths: Paths, tmp_path: Path) -> None:
    evil = tmp_path / "evil"
    evil.write_text("x")
    with pytest.raises(errors.JarvisError) as exc:
        await undo({"restore": str(evil), "to": str(tmp_path / "t")}, paths=jpaths)
    assert exc.value.code == "undo_bad_copy" and exc.value.fix


async def test_move_goes_back_and_never_overwrites(jpaths: Paths, tmp_path: Path) -> None:
    (tmp_path / "b.txt").write_text("x")
    await undo({"kind": "move", "from": str(tmp_path / "b.txt"), "to": str(tmp_path / "a.txt")}, paths=jpaths)
    assert (tmp_path / "a.txt").exists() and not (tmp_path / "b.txt").exists()
    (tmp_path / "b.txt").write_text("y")
    with pytest.raises(errors.JarvisError):
        await undo({"kind": "move", "from": str(tmp_path / "b.txt"), "to": str(tmp_path / "a.txt")}, paths=jpaths)


async def test_delete_comes_back_from_the_trash(jpaths: Paths, tmp_path: Path) -> None:
    trash = tmp_path / "Trash"
    (trash / "files").mkdir(parents=True)
    (trash / "info").mkdir()
    original = tmp_path / "my docs" / "old.txt"
    (trash / "files" / "old.txt").write_text("content")
    (trash / "info" / "old.txt.trashinfo").write_text(
        f"[Trash Info]\nPath={str(original).replace(' ', '%20')}\nDeletionDate=2026-12-28T10:00:00\n"
    )
    await undo({"kind": "trash", "path": str(original)}, paths=jpaths, trash=trash)
    assert original.read_text() == "content" and not list((trash / "info").iterdir())


async def test_config_goes_back_to_the_old_value(jpaths: Paths) -> None:
    cfg = Config.load(jpaths.config_file)
    cfg.set("watch.interval", "5m")
    cfg.save()
    await undo({"kind": "config", "key": "watch.interval", "old": "1m"}, paths=jpaths)
    assert Config.load(jpaths.config_file).get("watch.interval") == "1m"


async def test_gsettings_and_no_forgotten_memory(jpaths: Paths) -> None:
    ran: list[list[str]] = []

    async def run(argv: list[str]) -> int:
        ran.append(argv)
        return 0

    payload = {"kind": "gsettings", "schema": "org.gnome.desktop.interface", "key": "color-scheme", "old": "'default'"}
    await undo(payload, paths=jpaths, run=run)
    assert ran == [["gsettings", "set", "org.gnome.desktop.interface", "color-scheme", "'default'"]]
    # An old forget row's copy is never written back: forgetting deletes every copy.
    with pytest.raises(errors.JarvisError):
        await undo({"memory_item": {"id": "m1", "kind": "fact", "body": "Ana is a designer"}}, paths=jpaths)


async def test_no_payload_has_no_way_back(jpaths: Paths) -> None:
    with pytest.raises(errors.JarvisError):
        await undo(None, paths=jpaths)
    with pytest.raises(errors.JarvisError):
        await undo({"kind": "teleport"}, paths=jpaths)


async def test_shell_steps_run_in_order_as_commands(jpaths: Paths, tmp_path: Path) -> None:
    trash = tmp_path / "Trash"
    (trash / "files").mkdir(parents=True)
    (trash / "info").mkdir()
    old = tmp_path / "old file.txt"
    (trash / "files" / "old file.txt.2").write_text("x")
    (trash / "info" / "old file.txt.2.trashinfo").write_text(
        f"[Trash Info]\nPath={str(old).replace(' ', '%20')}\nDeletionDate=2026-12-28T10:00:00\n"
    )
    copy = jpaths.undo_dir / "20261228-1-1" / "0-notes.txt"
    copy.parent.mkdir(parents=True)
    copy.write_text("before")
    ran: list[str] = []

    async def shell(command: str) -> tuple[bool, str]:
        ran.append(command)
        return True, ""

    payload = {
        "steps": [
            {"gsettings": "org.gnome.desktop.interface color-scheme", "value": "'default'"},
            {"restore": str(copy), "to": str(tmp_path / "notes.txt")},
            {"trash": str(tmp_path / "new folder")},
            {"move": str(tmp_path / "new" / "a.txt"), "to": str(tmp_path / "a.txt")},
            {"untrash": str(old)},
            {"command": "powerprofilesctl set balanced", "setting": "powerprofilesctl", "value": "balanced"},
        ],
        "complete": True,
    }
    msg = await undo(payload, paths=jpaths, shell=shell, trash=trash)
    assert "6" in msg
    assert ran == [
        "gsettings set org.gnome.desktop.interface color-scheme ''\"'\"'default'\"'\"''",
        f"cp -pf -- {copy} {tmp_path}/notes.txt",
        f"gio trash '{tmp_path}/new folder'",
        f"mv -n -- {tmp_path}/new/a.txt {tmp_path}/a.txt",
        "gio trash --restore trash:///old%20file.txt.2",
        "powerprofilesctl set balanced",
    ]
    partial = await undo({"steps": payload["steps"][:1], "complete": False}, paths=jpaths, shell=shell)
    assert "part way" in partial


async def test_a_failed_step_stops_and_says_how_far_it_got(jpaths: Paths, tmp_path: Path) -> None:
    ran: list[str] = []

    async def shell(command: str) -> tuple[bool, str]:
        ran.append(command)
        return len(ran) == 1, "not allowed"

    steps = [{"trash": str(tmp_path / "x")}, {"trash": str(tmp_path / "y")}, {"trash": str(tmp_path / "z")}]
    with pytest.raises(errors.JarvisError) as exc:
        await undo({"steps": steps, "complete": True}, paths=jpaths, shell=shell)
    assert exc.value.code == "undo_step" and "1 of 3" in exc.value.what and len(ran) == 2
    (tmp_path / "a.txt").write_text("someone else's")
    taken = [{"move": str(tmp_path / "b.txt"), "to": str(tmp_path / "a.txt")}]
    with pytest.raises(errors.JarvisError) as exc:
        await undo({"steps": taken}, paths=jpaths, shell=shell)
    assert exc.value.code == "undo_taken" and len(ran) == 2  # never run, nothing overwritten
    evil = tmp_path / "evil"
    evil.write_text("x")
    with pytest.raises(errors.JarvisError) as exc:
        await undo({"steps": [{"restore": str(evil), "to": str(tmp_path / "t")}]}, paths=jpaths, shell=shell)
    assert exc.value.code == "undo_bad_copy" and len(ran) == 2
