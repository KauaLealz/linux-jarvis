"""The tray icon process: ``python -m linux_jarvis.tray.indicator`` (I6; K19).

AyatanaAppIndicator3 needs GTK 3 and a GTK main loop, and GNOME's AppIndicator
extension only reads ``com.canonical.dbusmenu`` menus (docs/dev/libraries-desktop-audio.md
section 12), so the icon lives in its own small process instead of the daemon's GLib
thread. It reads the state file the daemon writes and sends clicks over the socket like any
client; it runs in its own systemd scope (``tray/service.py``), so policy does not see the
clicks as coming from Jarvis itself.
"""

from __future__ import annotations

import logging
import sys
import threading
from pathlib import Path
from typing import Any

from linux_jarvis import brand, errors, i18n, paths, protocol
from linux_jarvis.i18n import t
from linux_jarvis.tray import menu

log = logging.getLogger(__name__)
POLL_MS = 500


def load_gi() -> tuple[Any, Any, Any]:
    """(Gtk, GLib, AppIndicator). Raises ImportError/ValueError when the gir is missing."""
    import gi  # type: ignore[import-not-found]

    gi.require_version("Gtk", "3.0")
    gi.require_version("AyatanaAppIndicator3", "0.1")
    from gi.repository import AyatanaAppIndicator3, GLib, Gtk  # type: ignore[import-not-found]

    return Gtk, GLib, AyatanaAppIndicator3


def send(command: tuple[str, dict[str, Any]]) -> None:
    """Send one click to the daemon (off the GTK thread; the answer is not awaited)."""
    cmd, args = command

    def work() -> None:
        try:
            protocol.call(cmd, timeout=10.0, **args)
        except errors.JarvisError as exc:
            log.warning("tray %s failed: %s", cmd, exc.what)

    threading.Thread(target=work, name=f"tray-{cmd}", daemon=True).start()


class Indicator:
    def __init__(self, state_path: Path) -> None:
        self.Gtk, self.GLib, self.AI = load_gi()
        self.state_path = state_path
        self.state = menu.read_state(state_path) or menu.TrayState()
        self._mtime = 0.0
        self._building = False
        self.ind = self.AI.Indicator.new(
            brand.SLUG, menu.icon(self.state), self.AI.IndicatorCategory.APPLICATION_STATUS
        )
        self.ind.set_icon_theme_path(str(menu.ICON_DIR))
        self.ind.set_title(brand.NAME)
        self.ind.set_status(self.AI.IndicatorStatus.ACTIVE)
        self.rebuild()
        self.GLib.timeout_add(POLL_MS, self.poll)

    def poll(self) -> bool:
        try:
            mtime = self.state_path.stat().st_mtime
        except OSError:
            return True
        if mtime != self._mtime:
            self._mtime = mtime
            state = menu.read_state(self.state_path)
            if state is not None and state != self.state:
                self.state = state
                self.rebuild()
        return True

    def rebuild(self) -> None:
        Gtk = self.Gtk
        i18n.set_language(self.state.language)
        self._building = True
        gmenu = Gtk.Menu()
        group: list[Any] = []
        for item in menu.items(self.state):
            if item.separator_before:
                gmenu.append(Gtk.SeparatorMenuItem())
            if item.radio:
                widget = Gtk.RadioMenuItem.new_with_label_from_widget(group[0] if group else None, item.label)
                group.append(widget)
                widget.set_active(item.active)
            else:
                widget = Gtk.MenuItem.new_with_label(item.label)
            widget.set_sensitive(item.enabled)
            if item.command is not None:
                widget.connect("activate", self.on_activate, item)
            gmenu.append(widget)
        gmenu.show_all()
        self.ind.set_menu(gmenu)
        self.ind.set_icon_full(menu.icon(self.state), t("tray.mode", mode=t(f"mode.{self.state.mode}")))
        self._building = False

    def on_activate(self, widget: Any, item: menu.Item) -> None:
        if self._building or item.command is None:
            return
        if item.radio and not widget.get_active():
            return  # the radio item that was switched off
        send(item.command)
        if item.radio:
            # GTK already checked the clicked mode, but policy may hold a looser one for the
            # click on its notification. Put the radio back on the mode in force; the state
            # file moves it when ModeChanged arrives.
            self.GLib.idle_add(self._rebuild_once)

    def _rebuild_once(self) -> bool:
        self.state = menu.read_state(self.state_path) or self.state
        self.rebuild()
        return False


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    try:
        indicator = Indicator(menu.state_file(paths.resolve().runtime_dir))
    except (ImportError, ValueError) as exc:
        sys.stderr.write(f"tray icon unavailable: {exc}\n")
        return 2
    indicator.Gtk.main()
    return 0


if __name__ == "__main__":
    sys.exit(main())
