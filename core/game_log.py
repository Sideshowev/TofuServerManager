"""Games that write their log to a file of their own.

Most servers print what they do, and Tofu keeps that as the console (logs/tofusm-<id>.log).
A Unity game such as 7 Days to Die prints next to nothing: its log goes to a file, and unless
the game is told where, to a folder in the Windows user's AppData. Tofu's console then shows
a few lines about memory and nothing else, so neither the owner nor Tofu's own "why did it
stop" help can see what went wrong.

For those games Tofu names the log file on the launch line (core/game_defaults.py: own_log)
and a Follower copies every line the game writes there into the console log while it runs.
The console, the crash help, "is it up yet" and the diagnostics zip then all see it."""

from __future__ import annotations

import os
import threading
from typing import Optional

CHUNK = 4 * 1024 * 1024


class Follower:
    def __init__(self, path: str, out_path: str, started: float, from_end: bool = False, poll: float = 1.0):
        self.path, self.out_path, self.started = path, out_path, float(started or 0)
        self.from_end, self.poll = from_end, poll
        self.pos = 0
        self._seen = False
        self._out = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # -- one look at the game's file ---------------------------------------------
    def copy(self, final: bool = False) -> int:
        """Copy what the game wrote since the last look. Returns the number of bytes copied."""
        try:
            st = os.stat(self.path)
        except OSError:
            return 0
        if not self._seen:
            if st.st_mtime < self.started:
                return 0                    # still the file of an earlier run: the game hasn't opened it yet
            self._seen = True
            if self.from_end:
                self.pos = st.st_size
        if st.st_size < self.pos:
            self.pos = 0                    # the game started its log anew
        if st.st_size == self.pos:
            return 0
        try:
            with open(self.path, "rb") as f:
                f.seek(self.pos)
                data = f.read(CHUNK)
        except OSError:
            return 0
        if not final:                       # only whole lines; the rest comes with the next look
            cut = data.rfind(b"\n")
            if cut < 0:
                return 0
            data = data[:cut + 1]
        if not data:
            return 0
        self.pos += len(data)
        if final and not data.endswith(b"\n"):
            data += b"\n"
        try:
            if self._out is None:
                from core import console_log
                self._out = console_log.open_append_only(self.out_path)[0]
            self._out.write(data)
        except Exception as e:
            print(f"[WARN] game log not copied into the console: {e}")
            return 0
        return len(data)

    # -- running it ---------------------------------------------------------------
    def _run(self):
        while not self._stop.wait(self.poll):
            self.copy()
        while self.copy(final=True) >= CHUNK:        # the game has ended: take all that is left
            pass
        self._close()

    def _close(self):
        if self._out is not None:
            try:
                self._out.close()
            except Exception:
                pass
            self._out = None

    def start(self) -> "Follower":
        self._thread = threading.Thread(target=self._run, daemon=True, name="game-log")
        self._thread.start()
        return self

    def finish(self, wait: float = 5.0):
        """The game has ended: copy its last lines (they say why) before anyone reads the console."""
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=wait)
        else:
            while self.copy(final=True) >= CHUNK:
                pass
            self._close()
