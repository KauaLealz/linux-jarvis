"""The downloads watcher on a real temporary folder (inotify through watchfiles)."""

from __future__ import annotations

import asyncio
import os
from pathlib import Path

from linux_jarvis.watch.sources import DownloadWatcher


async def _wait(cond: object, timeout: float = 6.0) -> None:
    for _ in range(int(timeout / 0.05)):
        if callable(cond) and cond():
            return
        await asyncio.sleep(0.05)
    raise AssertionError("timed out")


async def test_temp_file_renamed_to_final_is_a_finished_download(tmp_path: Path) -> None:
    done: list[str] = []
    w = DownloadWatcher(tmp_path, done.append)
    w.start()
    await asyncio.sleep(0.3)
    # Firefox: placeholder + .part, then the .part replaces the placeholder
    (tmp_path / "a.zip").write_bytes(b"")
    part = tmp_path / "a.zip.part"
    part.write_bytes(b"x" * 1000)
    await asyncio.sleep(1.2)
    assert done == []  # still downloading
    os.replace(part, tmp_path / "a.zip")
    await _wait(lambda: done == [str(tmp_path / "a.zip")])
    # Chrome: "Unconfirmed N.crdownload" renamed to the real name
    tmp = tmp_path / "Unconfirmed 4242.crdownload"
    tmp.write_bytes(b"y" * 10)
    await asyncio.sleep(1.2)
    os.replace(tmp, tmp_path / "report.pdf")
    await _wait(lambda: len(done) == 2)
    assert done[1] == str(tmp_path / "report.pdf")
    # a plain copy into the folder is not a download finishing
    (tmp_path / "notes.txt").write_text("hi")
    await asyncio.sleep(1.5)
    assert len(done) == 2
    await w.stop()
    assert not w.running


async def test_missing_folder_is_reported(tmp_path: Path) -> None:
    w = DownloadWatcher(tmp_path / "nope", lambda p: None)
    w.start()
    await asyncio.sleep(0.1)
    assert "does not exist" in w.error
    await w.stop()
