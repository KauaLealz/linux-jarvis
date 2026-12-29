"""Music ducking: on hearing the name, other apps get quieter until the request ends.

Plan 2132-2134: "the volume of the other apps drops until the end of the request,
except in a call". Jarvis's own streams (app name ``jarvis``) and the always-present
speech-dispatcher stream are left alone. Volumes are restored exactly, per stream.

The saved volumes are also written to ``store`` before any volume drops, so a daemon
killed while music is ducked (watchdog, out of memory) puts them back at the next start
(``restore_leftovers``); otherwise pipewire-pulse would keep 30% as the app's volume.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

LEVEL = 0.3
SKIP_APPS = ("jarvis", "speech-dispatcher")

PulseFactory = Callable[[], contextlib.AbstractAsyncContextManager[Any]]


@contextlib.asynccontextmanager
async def _pulse() -> AsyncIterator[Any]:
    import pulsectl_asyncio

    async with pulsectl_asyncio.PulseAsync("jarvis-duck") as pulse:
        yield pulse


def _volume(values: list[float]) -> Any:
    import pulsectl

    return pulsectl.PulseVolumeInfo(values)


class Ducker:
    def __init__(
        self,
        pulse: PulseFactory = _pulse,
        *,
        level: float = LEVEL,
        make_volume: Callable[[list[float]], Any] = _volume,
        store: Path | None = None,
    ) -> None:
        self.pulse = pulse
        self.level = level
        self.make_volume = make_volume
        self.store = store  # where the saved volumes survive a crash; None = memory only
        self.saved: dict[int, list[float]] = {}
        self._lock = asyncio.Lock()  # two quick wakes must not save already-lowered volumes

    @property
    def active(self) -> bool:
        return bool(self.saved)

    async def duck(self, *, in_call: bool = False) -> int:
        """Lower every other app's stream. Returns how many were lowered (0 in a call)."""
        async with self._lock:
            if in_call or self.saved:
                return 0
            try:
                async with self.pulse() as pulse:
                    found: dict[int, tuple[str, list[float]]] = {}
                    for si in await pulse.sink_input_list():
                        app = str((si.proplist or {}).get("application.name", "")).lower()
                        if any(app.startswith(s) for s in SKIP_APPS):
                            continue
                        found[si.index] = (app, list(si.volume.values))
                    self._write(found)  # before any volume drops
                    for index, (_app, values) in found.items():
                        self.saved[index] = values
                        await pulse.sink_input_volume_set(index, self.make_volume([v * self.level for v in values]))
            except Exception:
                log.warning("ducking failed", exc_info=True)
            return len(self.saved)

    async def restore(self) -> int:
        async with self._lock:
            saved, self.saved = self.saved, {}
            if not saved:
                return 0
            restored = 0
            try:
                async with self.pulse() as pulse:
                    alive = {si.index for si in await pulse.sink_input_list()}
                    for index, values in saved.items():
                        if index in alive:
                            await pulse.sink_input_volume_set(index, self.make_volume(values))
                            restored += 1
            except Exception:
                log.warning("restoring volumes failed", exc_info=True)
            else:
                self._write({})
            return restored

    async def restore_leftovers(self) -> int:
        """Put back volumes a killed daemon left ducked. Only streams that are still the same
        app at the lowered volume are touched (the sound server may reuse an index, and the
        user may have changed the volume since)."""
        if self.store is None or not self.store.exists():
            return 0
        async with self._lock:
            try:
                raw = json.loads(self.store.read_text(encoding="utf-8"))
                left = {int(k): (str(v["app"]), [float(x) for x in v["values"]]) for k, v in raw.items()}
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                log.warning("ignoring an unreadable %s", self.store.name)
                left = {}
            restored = 0
            try:
                if left:
                    async with self.pulse() as pulse:
                        for si in await pulse.sink_input_list():
                            hit = left.get(si.index)
                            if hit is None:
                                continue
                            app, values = hit
                            now = list(si.volume.values)
                            same_app = str((si.proplist or {}).get("application.name", "")).lower() == app
                            lowered = len(now) == len(values) and all(
                                abs(n - v * self.level) < 0.01 for n, v in zip(now, values, strict=True)
                            )
                            if same_app and lowered:
                                await pulse.sink_input_volume_set(si.index, self.make_volume(values))
                                restored += 1
            except Exception:
                log.warning("restoring leftover volumes failed", exc_info=True)
                return 0
            self._write({})
            if restored:
                log.info("restored %d volume(s) left ducked by the last run", restored)
            return restored

    def _write(self, found: dict[int, tuple[str, list[float]]]) -> None:
        if self.store is None:
            return
        if not found:
            with contextlib.suppress(FileNotFoundError):
                self.store.unlink()
            return
        self.store.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.store.with_suffix(".tmp")
        tmp.write_text(json.dumps({str(i): {"app": a, "values": v} for i, (a, v) in found.items()}), encoding="utf-8")
        os.replace(tmp, self.store)
