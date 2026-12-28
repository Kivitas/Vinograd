#!/usr/bin/env python3
"""vinograd panel menu - a small-display, four-button command-line UI.

Built for a headless board (RJ45 Ethernet) with a little character or HDMI
display and physical buttons: UP, DOWN, SELECT, BACK. Everything is a
drop-down list; there is no typing except a digit spinner for coordinates.

  Map      browse the online catalogue (continent > country > region) and
           download exactly ONE extract, with a size confirm and a progress
           bar; reuse or delete maps already on disk.
  Mission  pick an anchor (place / map centre / coordinates), duration,
           ARM switch, output backend, then run. Interlocks are always full.
  Network  link state, address and internet reachability of the RJ45 port.

Inputs (any combination): keyboard arrows/Enter/Backspace (w s e b also),
GPIO buttons through sysfs (--gpio up=5,down=6,select=13,back=19), or a
scripted key string for tests (--keys "DDSB").  Output: curses on a tty, or
plain frames on a pipe (--plain, also used by the tests).  --size COLSxROWS
emulates a small panel, e.g. 20x4 or 16x2.

EXPERIMENT ONLY. Guidance/actuator output may drive real pins when a
hardware backend is selected - read the README warnings first.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import math
import os
import shutil
import socket
import sqlite3
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, ".."))
sys.path.insert(0, HERE)

import osm_catalog  # noqa: E402
import osm_fetch  # noqa: E402

UP, DOWN, SELECT, BACK, PGUP, PGDN = "UP", "DOWN", "SELECT", "BACK", "PGUP", "PGDN"
SCRIPT_KEYS = {"U": UP, "D": DOWN, "S": SELECT, "B": BACK, "P": PGUP, "N": PGDN}


class Quit(Exception):
    """Raised by the UI when the operator quits (or a scripted run ends)."""


# ----------------------------------------------------------------- inputs
class ScriptKeys:
    """Scripted keys, for tests. Raises Quit when exhausted."""

    def __init__(self, keys: str):
        self.keys = [SCRIPT_KEYS[c] for c in keys.upper() if c in SCRIPT_KEYS]

    def read(self, timeout: float = 0.0):
        if not self.keys:
            raise Quit()
        return self.keys.pop(0)

    def poll(self):
        return None  # never steal scripted keys from a blocking read


class LineKeys:
    """Plain terminal without curses: type u/d/s/b (or arrows words) + Enter."""

    def __init__(self, stream=None):
        self.stream = stream or sys.stdin
        self.buf: list[str] = []

    def read(self, timeout: float = 0.0):
        while not self.buf:
            line = self.stream.readline()
            if not line:
                raise Quit()
            self.buf = [c for c in line.strip().upper() if c in SCRIPT_KEYS]
        return SCRIPT_KEYS[self.buf.pop(0)]

    def poll(self):
        return None


class GpioKeys:
    """Debounced press edges from sysfs GPIO (active-low, pull-up wiring).

    `pins` maps UP/DOWN/SELECT/BACK to GPIO numbers. VINOGRAD_SYSFS_ROOT
    redirects /sys for tests. UP/DOWN auto-repeat while held."""

    def __init__(
        self,
        pins: dict[str, int],
        active_low: bool = True,
        debounce_s: float = 0.03,
        repeat_s: float = 0.35,
        repeat_rate_s: float = 0.08,
        base: int = 0,
    ):
        # `base` is added to every pin: newer kernels number sysfs GPIOs from
        # the gpiochip base (see /sys/class/gpio/gpiochip*/base), not from 0.
        self.pins = {k: n + base for k, n in pins.items()}
        pins = self.pins
        self.active_low = active_low
        self.debounce_s, self.repeat_s, self.repeat_rate_s = debounce_s, repeat_s, repeat_rate_s
        self.state = {k: False for k in pins}
        self.since: dict[str, float | None] = {k: None for k in pins}
        self.next_repeat = {k: 0.0 for k in pins}
        root = os.environ.get("VINOGRAD_SYSFS_ROOT") or "/sys"
        self.paths = {k: f"{root}/class/gpio/gpio{n}/value" for k, n in pins.items()}
        for n in pins.values():  # export + input; errors are reported by hardware-check
            for path, val in ((f"{root}/class/gpio/export", str(n)), (f"{root}/class/gpio/gpio{n}/direction", "in")):
                with contextlib.suppress(OSError), open(path, "w") as fh:
                    fh.write(val)

    def _pressed(self, key: str) -> bool:
        try:
            with open(self.paths[key]) as fh:
                raw = fh.read().strip() == "1"
        except OSError:
            return False
        return (not raw) if self.active_low else raw

    def poll(self):
        now = time.monotonic()
        for key in self.pins:
            if not self._pressed(key):
                self.state[key] = False
                self.since[key] = None  # released during debounce = noise
                continue
            if not self.state[key]:
                if self.since[key] is None:
                    self.since[key] = now  # first sighting: start debounce timer
                elif now - self.since[key] >= self.debounce_s:
                    self.state[key] = True
                    self.next_repeat[key] = now + self.repeat_s
                    return key
            elif key in (UP, DOWN) and now >= self.next_repeat[key]:
                self.next_repeat[key] = now + self.repeat_rate_s
                return key
        return None

    def read(self, timeout: float = 0.0):
        end = time.monotonic() + timeout if timeout else None
        while True:
            key = self.poll()
            if key or (end is not None and time.monotonic() >= end):
                return key
            time.sleep(0.005)


# ---------------------------------------------------------------- display
def clip(text: str, width: int) -> str:
    text = str(text).replace("\n", " ")
    return text if len(text) <= width else text[: max(0, width - 1)] + "~" if width > 1 else text[:width]


class PlainDisplay:
    """Prints each frame as a boxed block; the test harness and SSH fallback."""

    def __init__(self, cols: int, rows: int, out=None, boxed: bool = True):
        self.cols, self.rows, self.out, self.boxed = cols, rows, out or sys.stdout, boxed
        self.frames: list[list[str]] = []

    def draw(self, lines: list[str]) -> None:
        lines = [clip(ln, self.cols).ljust(self.cols) for ln in lines[: self.rows]]
        lines += [" " * self.cols] * (self.rows - len(lines))
        self.frames.append(lines)
        if self.boxed:
            print("+" + "-" * self.cols + "+", file=self.out)
            for ln in lines:
                print("|" + ln + "|", file=self.out)
            print("+" + "-" * self.cols + "+", file=self.out)
        else:
            print("\n".join(lines), file=self.out)
        self.out.flush()

    def close(self) -> None:
        pass


class CursesDisplay:
    def __init__(self, size: tuple[int, int] | None):
        import curses

        self.curses = curses
        self.scr = curses.initscr()
        curses.noecho()
        curses.cbreak()
        self.scr.keypad(True)
        self.scr.timeout(20)
        with contextlib.suppress(Exception):
            curses.curs_set(0)
        h, w = self.scr.getmaxyx()
        self.cols = min(size[0], w - 1) if size else w - 1
        self.rows = min(size[1], h) if size else h

    def draw(self, lines: list[str]) -> None:
        self.scr.erase()
        for i, line in enumerate(lines[: self.rows]):
            with contextlib.suppress(Exception):
                self.scr.addstr(
                    i, 0, clip(line, self.cols).ljust(self.cols), self.curses.A_REVERSE if line.startswith(">") else 0
                )
        self.scr.refresh()

    def getkey(self):
        c = self.scr.getch()
        c_ = self.curses
        return {
            c_.KEY_UP: UP,
            c_.KEY_DOWN: DOWN,
            c_.KEY_PPAGE: PGUP,
            c_.KEY_NPAGE: PGDN,
            10: SELECT,
            13: SELECT,
            c_.KEY_ENTER: SELECT,
            c_.KEY_RIGHT: SELECT,
            c_.KEY_BACKSPACE: BACK,
            127: BACK,
            27: BACK,
            c_.KEY_LEFT: BACK,
            ord("w"): UP,
            ord("s"): DOWN,
            ord("e"): SELECT,
            ord("b"): BACK,
            ord("q"): "QUIT",
        }.get(c)

    def close(self) -> None:
        with contextlib.suppress(Exception):
            self.scr.keypad(False)
            self.curses.nocbreak()
            self.curses.echo()
            self.curses.endwin()


class CursesKeys:
    def __init__(self, display: CursesDisplay):
        self.display = display

    def read(self, timeout: float = 0.0):
        end = time.monotonic() + timeout if timeout else None
        while True:
            key = self.display.getkey()
            if key == "QUIT":
                raise Quit()
            if key or (end is not None and time.monotonic() >= end):
                return key

    def poll(self):
        key = self.display.getkey()
        if key == "QUIT":
            raise Quit()
        return key


class Combined:
    """Merge several key sources; the first to produce a key wins."""

    def __init__(self, *sources):
        self.sources = sources

    def read(self, timeout: float = 0.0):
        end = time.monotonic() + timeout if timeout else None
        while True:
            for s in self.sources:
                key = s.poll()
                if key:
                    return key
            if end is not None and time.monotonic() >= end:
                return None
            time.sleep(0.01)

    def poll(self):
        for s in self.sources:
            key = s.poll()
            if key:
                return key
        return None


# --------------------------------------------------------------------- UI
class UI:
    def __init__(self, display, keys):
        self.d, self.keys = display, keys

    # A list of rows with a cursor. Returns the chosen index, or None on BACK.
    def menu(self, title: str, items: list[str], selected: int = 0, hint: str = "") -> int | None:
        if not items:
            self.message([title, "(nothing here)"])
            return None
        rows = self.d.rows
        sel = max(0, min(selected, len(items) - 1))
        body = max(1, rows - 1 - (1 if rows >= 4 and hint else 0))
        while True:
            top = max(0, min(sel - body // 2, len(items) - body))
            lines = [clip(f"{title} {sel + 1}/{len(items)}" if self.d.cols >= 24 else title, self.d.cols)]
            for i in range(top, min(top + body, len(items))):
                mark = ">" if i == sel else " "
                lines.append(mark + items[i])
            if rows >= 4 and hint:
                lines.append(clip(hint, self.d.cols))
            self.d.draw(lines)
            key = self.keys.read()
            if key == UP:
                sel = (sel - 1) % len(items)
            elif key == DOWN:
                sel = (sel + 1) % len(items)
            elif key == PGUP:
                sel = max(0, sel - body)
            elif key == PGDN:
                sel = min(len(items) - 1, sel + body)
            elif key == SELECT:
                return sel
            elif key == BACK:
                return None

    def message(self, lines: list[str], wait: bool = True) -> None:
        self.d.draw(lines)
        if wait:
            self.keys.read()

    def confirm(self, lines: list[str], yes: str = "Yes", no: str = "No") -> bool:
        sel = 0
        while True:
            if self.d.rows < 4:  # 2-row panel: prompt on top, [Yes] No below
                self.d.draw([" ".join(lines), f"[{yes}] {no}" if sel == 0 else f" {yes} [{no}]"])
            else:
                frame = list(lines[: max(1, self.d.rows - 2)])
                frame.append(("> " if sel == 0 else "  ") + yes)
                frame.append(("> " if sel == 1 else "  ") + no)
                self.d.draw(frame)
            key = self.keys.read()
            if key in (UP, DOWN):
                sel ^= 1
            elif key == SELECT:
                return sel == 0
            elif key == BACK:
                return False

    def viewer(self, title: str, lines: list[str]) -> None:
        import textwrap

        width = max(8, self.d.cols)
        lines = [seg for ln in lines for seg in (textwrap.wrap(ln, width, break_long_words=True) or [""])]
        body = max(1, self.d.rows - 1)
        top = 0
        while True:
            self.d.draw([f"{title} {top + 1}/{max(1, len(lines))}", *lines[top : top + body]])
            key = self.keys.read()
            if key == UP:
                top = max(0, top - 1)
            elif key == DOWN:
                top = min(max(0, len(lines) - body), top + 1)
            elif key == PGUP:
                top = max(0, top - body)
            elif key == PGDN:
                top = min(max(0, len(lines) - body), top + body)
            elif key in (SELECT, BACK):
                return

    def number(self, title: str, initial: str = "", charset: str = "0123456789.-") -> str | None:
        """Digit spinner: UP/DOWN cycle the next char, SELECT commits it,
        choosing 'OK' finishes, BACK deletes a char (or cancels when empty)."""
        symbols = [*list(charset), "OK"]
        text, idx = initial, 0
        while True:
            cur = symbols[idx]
            self.d.draw([title, text + ("[" + cur + "]"), "UP/DOWN pick SEL add", "BACK delete"][: self.d.rows])
            key = self.keys.read()
            if key == UP:
                idx = (idx + 1) % len(symbols)
            elif key == DOWN:
                idx = (idx - 1) % len(symbols)
            elif key == SELECT:
                if cur == "OK":
                    return text
                text += cur
            elif key == BACK:
                if not text:
                    return None
                text = text[:-1]

    def progress(self, title: str, done: int, total: int | None, started: float) -> None:
        width = max(4, self.d.cols - 2)
        frac = (done / total) if total else 0.0
        fill = int(width * frac)
        bar = "[" + "#" * fill + "." * (width - fill) + "]"
        rate = done / max(1e-6, time.monotonic() - started)
        info = f"{osm_catalog.human(done)}/{osm_catalog.human(total)}" if total else osm_catalog.human(done)
        self.d.draw([title, bar, f"{info} {rate / 1e6:.1f}MB/s"[: self.d.cols], "BACK = pause"][: self.d.rows])


# -------------------------------------------------------------------- app
DURATIONS = [30, 60, 120, 300, 600, 1800, 3600]
BACKENDS = ["null", "serial", "linux"]


def state_path() -> str:
    """Path to saved panel settings. Empty string disables persistence (tests)."""
    env = os.environ.get("VINOGRAD_PANEL_STATE")
    if env is not None:
        return env
    return os.path.join(ROOT, "storage", "panel_settings.json")


def detect_serial_devices() -> list[str]:
    """Return sorted candidate serial device paths present on this host."""
    import glob

    found: list[str] = []
    for pat in ("/dev/ttyUSB*", "/dev/ttyACM*", "/dev/ttyAMA*", "/dev/serial/by-id/*"):
        found.extend(sorted(glob.glob(pat)))
    return found


# Interlocks have exactly one supported value. The old persisted "none"
# value and any other value load as "full" and log a warning naming the
# source and the raw value.
INTERLOCK_PROFILES = ("full",)


def coerce_interlocks(raw: object, source: str, warnings: list[str] | None = None) -> str:
    if raw == "full":
        return "full"
    message = f"W_CFG_INTERLOCKS_COERCED: {source}={raw!r} loaded as 'full'"
    print(message, file=sys.stderr)
    if warnings is not None:
        warnings.append(message)
    return "full"


class Settings:
    def __init__(self):
        self.anchor = (43.7384, 7.4246)
        self.duration = 60.0
        self.guidance = True
        self.interlocks = INTERLOCK_PROFILES[0]
        self.interlock_warnings: list[str] = []
        self.arm = False
        self.backend = "null"
        self.serial_device = "/dev/ttyUSB0"
        self.hardware_config = "config/hardware.json"
        self.name = "vinograd-panel"
        self.map_label = "(none)"

    def load(self, path: str | None = None) -> None:
        p = state_path() if path is None else path
        if not p or not os.path.exists(p):
            return
        try:
            with open(p, encoding="utf-8") as fh:
                d = json.load(fh)
        except (OSError, ValueError):
            return
        if not isinstance(d, dict):
            return
        raw_anchor = d.get("anchor")
        if (
            isinstance(raw_anchor, list)
            and len(raw_anchor) == 2
            and not any(isinstance(value, bool) for value in raw_anchor)
        ):
            try:
                lat, lon = float(raw_anchor[0]), float(raw_anchor[1])
            except (TypeError, ValueError):
                lat = lon = math.nan
            if math.isfinite(lat) and math.isfinite(lon) and -90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0:
                self.anchor = (lat, lon)
        raw_duration = d.get("duration")
        if isinstance(raw_duration, (int, float)) and not isinstance(raw_duration, bool):
            duration = float(raw_duration)
            if math.isfinite(duration) and duration > 0:
                self.duration = duration
        if isinstance(d.get("guidance"), bool):
            self.guidance = d["guidance"]
        if "interlocks" in d:
            self.interlocks = coerce_interlocks(d.get("interlocks"), p, self.interlock_warnings)
        if isinstance(d.get("arm"), bool):
            self.arm = d["arm"]
        if d.get("backend") in BACKENDS:
            self.backend = d["backend"]
        if isinstance(d.get("serial_device"), str) and d["serial_device"]:
            self.serial_device = d["serial_device"]
        if isinstance(d.get("map_label"), str) and d["map_label"]:
            self.map_label = d["map_label"]

    def save(self, path: str | None = None) -> None:
        p = state_path() if path is None else path
        if not p:
            return
        data = {
            "anchor": [self.anchor[0], self.anchor[1]],
            "duration": self.duration,
            "guidance": self.guidance,
            "interlocks": INTERLOCK_PROFILES[0],
            "arm": self.arm,
            "backend": self.backend,
            "serial_device": self.serial_device,
            "map_label": self.map_label,
        }
        try:
            os.makedirs(os.path.dirname(p), exist_ok=True)
            tmp = p + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
            os.replace(tmp, p)
        except OSError:
            pass


def bbox_around(lat: float, lon: float, km: float) -> str:
    """'minlat,minlon,maxlat,maxlon' for a square of half-width `km` (clamped to the globe)."""
    import math

    dlat = km / 111.0
    dlon = km / (111.0 * max(0.05, math.cos(math.radians(lat))))
    return (
        f"{max(-90.0, lat - dlat):.5f},{max(-180.0, lon - dlon):.5f},"
        f"{min(90.0, lat + dlat):.5f},{min(180.0, lon + dlon):.5f}"
    )


class App:
    def __init__(self, ui: UI, offline: bool = False, persist: bool = True):
        self.ui = ui
        self.s = Settings()
        self.persist = persist
        if persist:
            self.s.load()
        self.offline = offline
        self._nodes: dict | None = None
        self.catalog_source = ""
        self.refresh_next = False

    def _save(self) -> None:
        if self.persist:
            self.s.save()

    # --- catalogue
    def nodes(self) -> dict:
        if self._nodes is None:
            self.ui.message(["Loading map list", "from the internet..."], wait=False)
            if self.offline:
                self._nodes, self.catalog_source = osm_catalog._builtin(), "builtin"
            else:
                self._nodes, self.catalog_source = osm_catalog.load(refresh=self.refresh_next, timeout=8.0)
                self.refresh_next = False
                if self.catalog_source == "builtin":
                    self.ui.message(["No internet:", "short built-in", "list only"])
        return self._nodes

    # --- main
    def main(self) -> None:
        while True:
            pick = self.ui.menu(
                "vinograd",
                ["Map: " + self.s.map_label, "Mission", "Network", "Hardware", "About / safety", "Quit"],
                hint="SEL open BACK quit",
            )
            if pick is None or pick == 5:
                self._save()
                return
            [self.map_menu, self.mission_menu, self.network_screen, self.hardware_screen, self.about][pick]()

    def about(self) -> None:
        self.ui.viewer(
            "About",
            [
                "EXPERIMENT ONLY.",
                "Simulated flight",
                "software; hardware",
                "backends can drive",
                "real pins. Read",
                "README first.",
                "LGPL-3.0",
                "(c) 2026 kivitas",
            ],
        )

    # --- map
    def map_menu(self) -> None:
        while True:
            pick = self.ui.menu(
                "Map",
                [
                    "Browse online",
                    "Downloaded maps",
                    "Bundled world (offline)",
                    "Use current index",
                    "Refresh map list",
                ],
                hint="only the map you pick",
            )
            if pick is None:
                return
            if pick == 0:
                if self.browse(""):
                    return
            elif pick == 1:
                if self.downloaded():
                    return
            elif pick == 2:
                if self.load_source("world", "world overview"):
                    return
            elif pick == 4:
                self._nodes, self.refresh_next = None, True
                self.nodes()
                self.ui.message(["Map list", f"{len(self._nodes)} extracts", self.catalog_source])
            else:
                self.s.map_label = "existing index"
                self.ui.message(["Using existing", "map index"])
                return

    def browse(self, parent: str) -> bool:
        """Dropdown tree. Returns True once a map has been downloaded+loaded."""
        nodes = self.nodes()
        kids = osm_catalog.children(nodes, parent)
        node = nodes.get(parent)
        have = (
            {f[: -len(".osm.pbf")] for f in os.listdir(osm_fetch.maps_dir()) if f.endswith(".osm.pbf")}
            if os.path.isdir(osm_fetch.maps_dir())
            else set()
        )
        entries: list[tuple[str, str, bool]] = []  # label, id, descend
        if node:
            entries.append((f"[this: {node['name']}]", parent, False))
        for k in kids:
            local = k["id"].replace("/", "__") in have
            entries.append(
                (("* " if local else "") + k["name"] + (" >" if k["has_children"] else ""), k["id"], k["has_children"])
            )
        title = osm_catalog.path_of(nodes, parent)[-1] if node else "Regions"
        if self.catalog_source == "builtin" and not parent:
            title = "Regions(offl)"
        sel = 0
        while True:
            pick = self.ui.menu(title, [e[0] for e in entries], sel, hint="* = on disk, > = more")
            if pick is None:
                return False
            sel = pick
            _label, nid, descend = entries[pick]
            if descend:
                if self.browse(nid):
                    return True
            elif self.fetch(nid):
                return True

    def fetch(self, node_id: str) -> bool:
        nodes = self.nodes()
        n = nodes[node_id]
        path = osm_fetch.target_path(node_id)
        cached = os.path.exists(path)
        size = os.path.getsize(path) if cached else osm_catalog.remote_size(n["url"])
        prompt = ["Use cached map?" if cached else "Download map?", f"{n['name']} {osm_catalog.human(size)}"]
        need = (
            0
            if cached or size is None
            else size - (os.path.getsize(path + ".part") if os.path.exists(path + ".part") else 0)
        )
        os.makedirs(osm_fetch.maps_dir(), exist_ok=True)
        free = shutil.disk_usage(osm_fetch.maps_dir()).free
        if need > free:  # physics, not a gate: the write would fail; operator may still try
            if not self.ui.confirm(
                ["LOW DISK", f"need {osm_catalog.human(need)}", f"free {osm_catalog.human(free)}"],
                "Try anyway",
                "Cancel",
            ):
                return False
        elif not self.ui.confirm(prompt, "Yes", "No"):
            return False
        if not cached:
            started = time.monotonic()
            last = [0.0]

            def progress(done: int, total: int | None) -> None:
                now = time.monotonic()
                if now - last[0] >= 0.25:
                    last[0] = now
                    self.ui.progress(n["name"], done, total, started)
                key = self.ui.keys.poll()
                if key == BACK:
                    raise KeyboardInterrupt("paused")

            err = io.StringIO()
            try:
                with contextlib.redirect_stderr(err):
                    rc = osm_fetch.download(node_id, quiet=True, progress=progress)
            except KeyboardInterrupt:
                self.ui.message(["Paused", "Partial file kept;", "download again", "to resume"])
                return False
            if rc != 0:
                self.ui.message(
                    ["Download failed"] + [ln for ln in err.getvalue().splitlines()[-2:]] + ["Retry resumes"]
                )
                return False
        return self.load_source(f"region:{node_id}", n["name"])

    def downloaded(self) -> bool:
        """Maps on disk, including paused (.part) downloads. True once loaded."""
        d = osm_fetch.maps_dir()
        while True:
            names = sorted(os.listdir(d)) if os.path.isdir(d) else []
            files = [f for f in names if f.endswith(".osm.pbf") or f.endswith(".osm.pbf.part")]
            if not files:
                self.ui.message(["No maps on disk", "Use Browse online"])
                return False
            labels = []
            for f in files:
                part = f.endswith(".part")
                stem = f[: -len(".osm.pbf.part")] if part else f[: -len(".osm.pbf")]
                labels.append(
                    f"{'~' if part else ''}{stem.replace('__', '/')} "
                    f"{osm_catalog.human(os.path.getsize(os.path.join(d, f)))}"
                )
            pick = self.ui.menu("On disk", labels, hint="~ = paused download")
            if pick is None:
                return False
            f = files[pick]
            part = f.endswith(".part")
            stem = f[: -len(".osm.pbf.part")] if part else f[: -len(".osm.pbf")]
            node_id = stem.replace("__", "/")
            act = self.ui.menu(
                stem[: self.ui.d.cols - 2], ["Resume download" if part else "Load into index", "Delete file", "Back"]
            )
            if act == 0:
                if part:
                    if node_id not in self.nodes():
                        self.ui.message(["Unknown map id", node_id[: self.ui.d.cols]])
                    elif self.fetch(node_id):
                        return True
                elif self.load_source("pbf:" + os.path.join(d, f), node_id):
                    return True
            elif act == 1 and self.ui.confirm(["Delete?", stem], "Delete", "Keep"):
                os.remove(os.path.join(d, f))

    BIG_EXTRACT = 300 * 1024 * 1024  # above this, offer to index just an area

    def choose_scope(self, path: str) -> tuple[bool, str | None]:
        """(proceed, bbox). Whole-extract indexing of a multi-GB file is slow on
        a small board, so offer 'around a point'; the whole file is still allowed."""
        size = os.path.getsize(path)
        if size < self.BIG_EXTRACT:
            return True, None
        while True:
            pick = self.ui.menu(
                f"Big map {osm_catalog.human(size)}",
                ["Area around point", "Whole extract (slow)"],
                hint="index only what you need",
            )
            if pick is None:
                return False, None
            if pick == 1:
                return True, None
            s = self.s
            src = self.ui.menu("Centre", [f"Anchor {s.anchor[0]:.3f},{s.anchor[1]:.3f}", "Enter coordinates"])
            if src is None:
                continue
            if src == 1:
                self.set_coords()
            rad = self.ui.menu("Radius", ["10 km", "25 km", "50 km", "100 km", "200 km"], 1)
            if rad is None:
                continue
            km = (10, 25, 50, 100, 200)[rad]
            return True, bbox_around(s.anchor[0], s.anchor[1], km)

    def load_source(self, source: str, label: str) -> bool:
        import vinograd

        bbox = None
        local = None
        if source.startswith("region:"):
            local = osm_fetch.target_path(source.split(":", 1)[1])
        elif source.startswith("pbf:"):
            local = source.split(":", 1)[1]
        if local and os.path.exists(local):
            ok, bbox = self.choose_scope(local)
            if not ok:
                return False
        self.ui.message(["Indexing map", label, "please wait..."], wait=False)
        try:
            ok, msg = vinograd.map_load(source, quiet=True, bbox=bbox)
        except Exception as exc:  # report on the panel instead of a traceback
            ok, msg = False, str(exc)
        if not ok:
            self.ui.message(["Map failed", msg[:60]])
            return False
        self.s.map_label = label + (" (area)" if bbox else "")
        centre = self.map_centre()
        if centre:
            self.s.anchor = centre
        self._save()
        self.ui.message(["Map ready", label, "anchor = centre" if centre else ""])
        return True

    # --- anchors
    @staticmethod
    def _index() -> str | None:
        import vinograd

        p = vinograd.index_path()
        return p if os.path.exists(p) else None

    def map_centre(self) -> tuple[float, float] | None:
        """Centre of the densest 1-degree cell (a city, not the middle of the
        sea between islands, which a plain average would give)."""
        p = self._index()
        if not p:
            return None
        with contextlib.closing(sqlite3.connect(p)) as conn:
            cell = conn.execute(
                "SELECT cell_lat, cell_lon, COUNT(*) c FROM osm_features "
                "GROUP BY cell_lat, cell_lon ORDER BY c DESC LIMIT 1"
            ).fetchone()
            if not cell:
                return None
            row = conn.execute(
                "SELECT AVG(centroid_lat), AVG(centroid_lon) FROM osm_features WHERE cell_lat=? AND cell_lon=?",
                (cell[0], cell[1]),
            ).fetchone()
            return (round(row[0], 5), round(row[1], 5))

    def pick_place(self) -> None:
        p = self._index()
        if not p:
            self.ui.message(["No map index", "Load a map first"])
            return
        conn = sqlite3.connect(p)
        try:
            cols = {r[1] for r in conn.execute("PRAGMA table_info(osm_features)")}
            has_subtype = "subtype" in cols
            has_ele = "ele_m" in cols
            categories = [
                "All places",
                "Aerodromes & Pads",
                "Peaks & Terrain",
                "Towers & Structures",
                "Cities & Towns",
            ]
            ci = self.ui.menu("Category", categories)
            if ci is None:
                return
            if ci == 0:
                cat_where = "1=1"
            elif ci == 1:
                cat_where = (
                    "(kind='aeroway' OR subtype IN "
                    "('aerodrome','runway','helipad','launchpad','launch_pad','taxiway','apron') "
                    "OR kind IN ('aerodrome','runway','helipad','launchpad','launch_pad'))"
                    if has_subtype
                    else "kind IN ('aeroway','aerodrome','runway','helipad','launchpad','launch_pad')"
                )
            elif ci == 2:
                cat_where = (
                    "(kind IN ('natural','elevation') OR subtype IN ('peak','volcano','saddle','cliff','ridge','spot') "
                    "OR kind IN ('peak','volcano','saddle','cliff','ridge'))"
                    if has_subtype
                    else "kind IN ('natural','elevation','peak','volcano','saddle','cliff','ridge')"
                )
            elif ci == 3:
                cat_where = (
                    "(kind IN ('man_made','building') OR subtype IN ('tower','mast','chimney','radar') "
                    "OR kind IN ('tower','mast','chimney','radar'))"
                    if has_subtype
                    else "kind IN ('man_made','building','tower','mast','chimney','radar')"
                )
            else:
                cat_where = (
                    "(kind='place' OR subtype IN ('city','town','village','hamlet','suburb') "
                    "OR kind IN ('city','town','village','hamlet','suburb'))"
                    if has_subtype
                    else "kind IN ('place','city','town','village','hamlet','suburb')"
                )

            named = f"name IS NOT NULL AND name<>'' AND {cat_where}"
            first_letter_sql = f"SELECT DISTINCT UPPER(SUBSTR(name,1,1)) c FROM osm_features WHERE {named} ORDER BY c"  # noqa: S608
            letters = [r[0] for r in conn.execute(first_letter_sql)]
            if not letters:
                self.ui.message(["No named places"])
                return
            li = self.ui.menu("First letter", letters)
            if li is None:
                return
            prefix = letters[li]
            limit = 300
            count = conn.execute(
                f"SELECT COUNT(*) FROM osm_features WHERE {named} AND UPPER(SUBSTR(name,1,1))=?",  # noqa: S608 (fixed clauses)
                (prefix,),
            ).fetchone()[0]
            if count > limit:  # too many for one list: narrow by the second letter
                seconds = [
                    r[0]
                    for r in conn.execute(
                        f"SELECT DISTINCT UPPER(SUBSTR(name,1,2)) c FROM osm_features "  # noqa: S608 (fixed clauses)
                        f"WHERE {named} AND UPPER(SUBSTR(name,1,1))=? ORDER BY c",
                        (prefix,),
                    )
                ]
                si = self.ui.menu(f"{prefix}.. ({count})", seconds)
                if si is None:
                    return
                prefix = seconds[si]
            sel_cols = [
                "name",
                "kind",
                "centroid_lat",
                "centroid_lon",
                "subtype" if has_subtype else "''",
                "ele_m" if has_ele else "NULL",
            ]
            rows = conn.execute(
                f"SELECT {', '.join(sel_cols)} FROM osm_features "  # noqa: S608 (fixed clauses)
                f"WHERE {named} AND UPPER(SUBSTR(name,1,{len(prefix)}))=? ORDER BY name LIMIT {limit}",
                (prefix,),
            ).fetchall()
        finally:
            conn.close()

        def _fmt_place(r) -> str:
            name, kind, _la, _lo, subtype, ele_m = r
            tag = (subtype or kind or "").strip()
            ele_txt = ""
            if ele_m is not None:
                ele_f = float(ele_m)
                ele_txt = f"{round(ele_f)}m" if abs(ele_f - round(ele_f)) < 0.05 else f"{ele_f:g}m"
            if tag and ele_txt:
                return f"{name} ({tag} {ele_txt})"
            if tag:
                return f"{name} ({tag})"
            if ele_txt:
                return f"{name} ({ele_txt})"
            return str(name)

        pi = self.ui.menu("Places " + prefix, [_fmt_place(r) for r in rows])
        if pi is not None:
            self.s.anchor = (round(rows[pi][2], 5), round(rows[pi][3], 5))
            self.ui.message(["Anchor set", rows[pi][0], f"{self.s.anchor[0]},{self.s.anchor[1]}"])

    def set_coords(self) -> None:
        lat = self.ui.number("Latitude -90..90", f"{self.s.anchor[0]}")
        if lat is None:
            return
        lon = self.ui.number("Longitude -180..180", f"{self.s.anchor[1]}")
        if lon is None:
            return
        try:
            la, lo = float(lat), float(lon)
            if not (-90 <= la <= 90 and -180 <= lo <= 180):
                raise ValueError
        except ValueError:
            self.ui.message(["Invalid", "coordinates"])
            return
        self.s.anchor = (la, lo)

    # --- mission
    def mission_menu(self) -> None:
        s, sel = self.s, 0
        while True:
            items = [
                f"Anchor {s.anchor[0]:.3f},{s.anchor[1]:.3f}",
                f"Duration {int(s.duration)}s",
                f"Guidance {'on' if s.guidance else 'off'}",
                "Interlocks full",
                f"ARM switch {'held' if s.arm else 'off'}",
                f"Output {s.backend}",
                "RUN MISSION",
            ]
            pick = self.ui.menu("Mission" + (" HW OUT" if s.backend != "null" else ""), items, sel)
            if pick is None:
                return
            sel = pick
            if pick == 0:
                a = self.ui.menu("Anchor", ["Pick named place", "Map centre", "Enter coordinates"])
                if a == 0:
                    self.pick_place()
                elif a == 1:
                    c = self.map_centre()
                    if c:
                        s.anchor = c
                    else:
                        self.ui.message(["No map index", "Load a map first"])
                elif a == 2:
                    self.set_coords()
            elif pick == 1:
                d = self.ui.menu(
                    "Duration",
                    [f"{v}s" if v < 120 else f"{v // 60} min" for v in DURATIONS],
                    DURATIONS.index(int(s.duration)) if int(s.duration) in DURATIONS else 1,
                )
                if d is not None:
                    s.duration = float(DURATIONS[d])
            elif pick == 2:
                s.guidance = not s.guidance
            elif pick == 3:
                # Interlock profile is fixed at full; the toggle was removed in 4.0.0.
                self.ui.message(["Interlocks full", "Cannot be disabled", "See docs/safety.md"])
            elif pick == 4:
                s.arm = not s.arm
            elif pick == 5:
                b = self.ui.menu("Output", ["null (sim only)", "serial node", "linux pins"], BACKENDS.index(s.backend))
                if b is not None:
                    s.backend = BACKENDS[b]
            else:
                self._save()
                self.run_mission()
                continue
            self._save()

    def run_mission(self) -> None:
        import argparse as ap
        import vinograd

        s = self.s
        args = ap.Namespace(
            anchor=f"{s.anchor[0]},{s.anchor[1]}",
            city=None,
            duration=s.duration,
            seed=42,
            name=s.name,
            guidance=s.guidance,
            arm=s.arm,
            interlocks="full",
            backend=s.backend,
            hardware_config=s.hardware_config if s.backend != "null" else None,
            serial_device=s.serial_device if s.backend == "serial" else None,
            baud=None,
            hardware=False,
            ack="",
            allow_arming=True,
        )
        self.ui.message(["Running mission", f"{int(s.duration)}s sim", "please wait..."], wait=False)
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                rc = vinograd.mission_run(args)
            except Exception as exc:
                rc = 2
                print(f"error: {exc}", file=err)
        text = [ln for ln in (out.getvalue() + err.getvalue()).splitlines() if ln.strip()]
        text = (
            [*s.interlock_warnings, ("DONE ok" if rc == 0 else f"FAILED rc={rc}")]
            + ([f"HW OUT: {s.backend}"] if s.backend != "null" else [])
            + text
        )
        self.ui.viewer("Result", text)

    # --- hardware
    def hardware_screen(self) -> None:
        import hardware_check

        sel = 0
        while True:
            pick = self.ui.menu(
                "Hardware",
                [
                    f"Port {os.path.basename(self.s.serial_device)}",
                    "Check config & pins",
                    "Send safe frame",
                    "Monitor peripherals",
                ],
                sel,
                hint="serial & GPIO bench",
            )
            if pick is None:
                return
            sel = pick
            if pick == 0:
                devs = detect_serial_devices()
                opts = list(devs)
                if self.s.serial_device not in opts:
                    opts.append(self.s.serial_device + " (not found)")
                psel = self.ui.menu("Serial port", opts, hint=f"{len(devs)} detected")
                if psel is not None:
                    self.s.serial_device = opts[psel].split(" ", 1)[0]
                    self._save()
            elif pick == 1:
                cfg_path = os.path.join(ROOT, self.s.hardware_config)
                try:
                    cfg = hardware_check.load_config(cfg_path)
                    cfg = dict(cfg)
                    cfg["backend"] = self.s.backend
                    cfg["serial_device"] = self.s.serial_device
                    ok, problems = hardware_check.check(cfg)
                    lines = [
                        f"Status: {'OK' if ok else 'PROBLEMS'}",
                        f"Backend: {self.s.backend}",
                        f"Port: {self.s.serial_device}",
                        f"Baud: {cfg.get('baud', 115200)}",
                        f"PWM chip: {cfg.get('pwm_chip')}",
                        f"Ign/Arm: {cfg.get('igniter_pin')}/{cfg.get('arm_pin')}",
                    ]
                    lines += [f"! {p}" for p in problems]
                except (OSError, ValueError) as exc:
                    lines = ["Config unreadable", str(exc)]
                self.ui.viewer("HW Check", lines)
            elif pick == 2:
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    cfg_path = os.path.join(ROOT, self.s.hardware_config)
                    try:
                        cfg = hardware_check.load_config(cfg_path)
                        baud = int(cfg.get("baud", 115200))
                    except (OSError, ValueError):
                        baud = 115200
                    frame = hardware_check.encode_frame(0xFFFFFFFF, 0, 1, 0, 0, 0, 0, 1000)
                    try:
                        import termios

                        baud_map = {
                            9600: termios.B9600,
                            19200: termios.B19200,
                            38400: termios.B38400,
                            57600: termios.B57600,
                            115200: termios.B115200,
                            230400: termios.B230400,
                        }
                        fd = os.open(self.s.serial_device, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
                        try:
                            attrs = termios.tcgetattr(fd)
                            speed = baud_map.get(baud, termios.B115200)
                            attrs[4] = attrs[5] = speed
                            attrs[0] = attrs[1] = attrs[3] = 0
                            attrs[2] = (
                                (attrs[2] & ~(termios.PARENB | termios.CSTOPB | termios.CSIZE))
                                | termios.CS8
                                | termios.CLOCAL
                                | termios.CREAD
                            )
                            termios.tcsetattr(fd, termios.TCSANOW, attrs)
                            os.write(fd, frame)
                        finally:
                            os.close(fd)
                        msg = ["Safe frame sent", self.s.serial_device, f"{baud} 8N1"]
                    except OSError as exc:
                        msg = ["Send failed", self.s.serial_device, str(exc)]
                self.ui.viewer("Safe Frame", msg)
            else:
                self.monitor_peripherals()

    def monitor_peripherals(self) -> None:
        import errno
        import hardware_check
        import termios

        cfg_path = os.path.join(ROOT, self.s.hardware_config)
        try:
            cfg = hardware_check.load_config(cfg_path)
            baud = int(cfg.get("baud", 115200))
        except (OSError, ValueError):
            baud = 115200
        frame = hardware_check.encode_frame(0xFFFFFFFF, 0, 1, 0, 0, 0, 0, 1000)
        try:
            fd = os.open(self.s.serial_device, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        except OSError as exc:
            self.ui.viewer("Monitor", ["Monitor failed", self.s.serial_device, str(exc)])
            return

        keys_tracked = (
            "sonar_m",
            "lidar_m",
            "radar_m",
            "radar_vel",
            "temp_c",
            "pressure_hpa",
            "imu_g",
            "btn_arm",
            "btn_abort",
            "crc_errors",
        )
        latest: dict[str, object] = {k: None for k in keys_tracked}
        rx_buf = ""
        last_tx = 0.0

        def _fmt_v(val) -> str:
            if val is None:
                return "?"
            if isinstance(val, bool):
                return "1" if val else "0"
            if isinstance(val, int):
                return str(val)
            if isinstance(val, float):
                if abs(val - round(val)) < 1e-6:
                    return str(round(val))
                return f"{val:.2f}".rstrip("0").rstrip(".")
            return str(val)

        try:
            baud_map = {
                9600: termios.B9600,
                19200: termios.B19200,
                38400: termios.B38400,
                57600: termios.B57600,
                115200: termios.B115200,
                230400: termios.B230400,
            }
            with contextlib.suppress(termios.error):
                attrs = termios.tcgetattr(fd)
                speed = baud_map.get(baud, termios.B115200)
                attrs[4] = attrs[5] = speed
                attrs[0] = attrs[1] = attrs[3] = 0
                attrs[2] = (
                    (attrs[2] & ~(termios.PARENB | termios.CSTOPB | termios.CSIZE))
                    | termios.CS8
                    | termios.CLOCAL
                    | termios.CREAD
                )
                termios.tcsetattr(fd, termios.TCSANOW, attrs)

            while True:
                now = time.monotonic()
                if now - last_tx >= 0.2:
                    with contextlib.suppress(OSError):
                        os.write(fd, frame)
                    last_tx = now

                while True:
                    try:
                        chunk = os.read(fd, 4096)
                    except OSError as exc:
                        if exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK):
                            break
                        break
                    if not chunk:
                        break
                    rx_buf += chunk.decode("utf-8", "replace")
                    if len(rx_buf) > 8192:
                        rx_buf = rx_buf[-4096:]

                while "\n" in rx_buf:
                    line, rx_buf = rx_buf.split("\n", 1)
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if isinstance(msg, dict):
                        for k in keys_tracked:
                            if k in msg:
                                latest[k] = msg[k]

                r_s = _fmt_v(latest["radar_m"])
                l_s = _fmt_v(latest["lidar_m"])
                s_s = _fmt_v(latest["sonar_m"])
                t_s = _fmt_v(latest["temp_c"])
                p_s = _fmt_v(latest["pressure_hpa"])
                arm_s = _fmt_v(latest["btn_arm"])
                ab_s = _fmt_v(latest["btn_abort"])
                crc_s = _fmt_v(latest["crc_errors"])
                rv_s = _fmt_v(latest["radar_vel"])
                g_s = _fmt_v(latest["imu_g"])

                cols, rows = self.ui.d.cols, self.ui.d.rows
                if rows < 4:
                    if cols < 20:
                        lines = [
                            f"R:{r_s} L:{l_s} S:{s_s}",
                            f"T:{t_s} P:{p_s} A{arm_s}/{ab_s}",
                        ]
                    else:
                        lines = [
                            f"R:{r_s}m L:{l_s}m S:{s_s}m",
                            f"T:{t_s}C P:{p_s} A:{arm_s}/{ab_s}",
                        ]
                elif cols < 24:
                    lines = [
                        "Peripherals",
                        f"R:{r_s}m L:{l_s}m S:{s_s}m",
                        f"T:{t_s}C P:{p_s}",
                        f"ARM:{arm_s} AB:{ab_s} CRC:{crc_s}",
                    ]
                else:
                    lines = [
                        "Peripherals (BACK to exit)",
                        f"R:{r_s}m L:{l_s}m S:{s_s}m RV:{rv_s}",
                        f"T:{t_s}C P:{p_s} ARM:{arm_s} AB:{ab_s}",
                        f"IMU:{g_s}g CRC:{crc_s}",
                    ]
                self.ui.d.draw(lines)
                key = self.ui.keys.read(timeout=0.2)
                if key == BACK:
                    return
        finally:
            os.close(fd)

    # --- network
    def network_screen(self) -> None:
        lines = []
        net = "/sys/class/net"
        ifaces = sorted(i for i in os.listdir(net) if i != "lo") if os.path.isdir(net) else []
        for i in ifaces:

            def rd(name: str, iface: str = i) -> str:
                try:
                    with open(f"{net}/{iface}/{name}") as fh:
                        return fh.read().strip()
                except OSError:
                    return "?"

            state = rd("operstate")
            speed = rd("speed")
            lines.append(f"{i} {state}" + (f" {speed}Mb" if speed not in ("?", "-1") else ""))
        lines.append("IP " + (self._ip() or "none"))
        self.ui.message(["Checking", "internet..."], wait=False)
        lines.append("Internet " + ("OK" if self._online() else "unreachable"))
        lines.append("Catalogue " + (self.catalog_source or "not loaded"))
        self.ui.viewer("Network", lines)

    @staticmethod
    def _ip() -> str | None:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("192.0.2.1", 9))  # no packet is sent for UDP connect
            ip = s.getsockname()[0]
            s.close()
            return ip
        except OSError:
            return None

    @staticmethod
    def _online() -> bool:
        try:
            socket.create_connection(("download.geofabrik.de", 443), timeout=3).close()
            return True
        except OSError:
            return False


# -------------------------------------------------------------------- main
def parse_gpio(spec: str) -> dict[str, int]:
    names = {"up": UP, "down": DOWN, "select": SELECT, "back": BACK}
    if spec.strip().lower() == "auto":
        cfg_path = os.path.join(ROOT, "config", "panel.json")
        try:
            with open(cfg_path, encoding="utf-8") as fh:
                nav = json.load(fh).get("nav", {})
            return {names[k]: int(nav[k]) for k in ("up", "down", "select", "back")}
        except (OSError, ValueError, KeyError) as exc:
            raise SystemExit(f"cannot load nav pins from {cfg_path}: {exc}") from exc
    pins = {}
    for part in spec.split(","):
        k, _, v = part.partition("=")
        if k.strip().lower() not in names or not v.strip().isdigit():
            raise SystemExit(f"bad --gpio entry {part!r}; use up=5,down=6,select=13,back=19 or auto")
        pins[names[k.strip().lower()]] = int(v)
    if len(pins) != 4:
        raise SystemExit("--gpio needs all of up,down,select,back")
    return pins


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--size", default=None, help="panel size COLSxROWS, e.g. 20x4")
    ap.add_argument("--gpio", default=None, help="up=N,down=N,select=N,back=N or 'auto' (config/panel.json)")
    ap.add_argument(
        "--gpio-base", type=int, default=0, help="added to each GPIO number (sysfs gpiochip base on newer kernels)"
    )
    ap.add_argument("--keys", default=None, help="scripted keys U D S B P N (tests)")
    ap.add_argument("--plain", action="store_true", help="print frames instead of curses")
    ap.add_argument("--offline", action="store_true", help="skip the internet catalogue")
    args = ap.parse_args(argv)

    size = None
    if args.size:
        try:
            c, r = args.size.lower().split("x")
            size = (max(16, int(c)), max(2, int(r)))
        except ValueError:
            raise SystemExit("--size must look like 20x4") from None

    gpio = GpioKeys(parse_gpio(args.gpio), base=args.gpio_base) if args.gpio else None
    display = None
    try:
        if args.keys is not None or args.plain or not sys.stdout.isatty():
            display = PlainDisplay(*(size or (20, 4)), boxed=True)
            keys = ScriptKeys(args.keys) if args.keys is not None else LineKeys()
        else:
            display = CursesDisplay(size)
            keys = CursesKeys(display)
        if gpio and args.keys is None:
            keys = Combined(keys, gpio)
        App(UI(display, keys), offline=args.offline, persist=(args.keys is None)).main()
    except (Quit, KeyboardInterrupt):
        pass
    finally:
        if display:
            display.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
