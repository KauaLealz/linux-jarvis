"""An image of one window (plan 2005-2007, 2582-2585; S3).

The Screenshot portal captures the whole screen, so the picture is cropped to the
requested window (Window Calls gives its frame). It is refused when a blocked app (or a
private or new one) overlaps the window, and when a password field is open in it or in
anything on top of it: no image is sent with a password field on screen (S3).
"""

from __future__ import annotations

import contextlib
import os
import time
from dataclasses import dataclass
from pathlib import Path

from linux_jarvis import errors

Rect = tuple[int, int, int, int]


@dataclass(frozen=True)
class Shot:
    """The last image of a window: where it is on screen and its scale."""

    path: str
    rect: Rect
    scale: float = 1.0


def intersects(a: Rect, b: Rect) -> bool:
    ax, ay, aw, ah = a
    bx, by, bw, bh = b
    return ax < bx + bw and bx < ax + aw and ay < by + bh and by < ay + ah


def refused(what: str, fix: str) -> errors.JarvisError:
    return errors.JarvisError(what, fix, code="image_refused")


def crop(source: str, rect: Rect, out_dir: Path) -> tuple[str, float]:
    """Crop the screen capture to ``rect`` (logical pixels). GLib thread (GdkPixbuf).

    shortcut: assumes a display scale of 1 (logical = physical pixels); evolve with
    Mutter's DisplayConfig.GetCurrentState for HiDPI and mixed-scale monitors."""
    import gi  # type: ignore[import-not-found]

    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf  # type: ignore[import-not-found]

    pix = GdkPixbuf.Pixbuf.new_from_file(source)
    x, y, w, h = rect
    scale = 1.0
    sx, sy = max(0, int(x * scale)), max(0, int(y * scale))
    sw = max(1, min(int(w * scale), pix.get_width() - sx))
    sh = max(1, min(int(h * scale), pix.get_height() - sy))
    sub = pix.new_subpixbuf(sx, sy, sw, sh)
    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = out_dir / f"{time.strftime('%Y%m%d-%H%M%S')}-look-{os.getpid()}-{time.monotonic_ns() % 10**6}.png"
    sub.savev(str(path), "png", [], [])
    os.chmod(path, 0o600)
    return str(path), scale


def remove_capture(source: str) -> None:
    """The portal writes the full-screen file somewhere of its own: never keep it."""
    with contextlib.suppress(OSError):
        os.unlink(source)
