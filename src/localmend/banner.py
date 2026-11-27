"""The startup banner: the name in block letters, shown only to a person at a terminal.

Shown by `localmend` (no command) and `localmend serve`. Never on doctor/report/check
output (people paste that into issues), and skipped when the output isn't a terminal,
with NO_COLOR, with --quiet, or in a window too narrow to draw it.
"""
from __future__ import annotations

import os
import shutil
import sys

ART = (
    "██╗      ██████╗  ██████╗ █████╗ ██╗     ███╗   ███╗███████╗███╗   ██╗██████╗ ",
    "██║     ██╔═══██╗██╔════╝██╔══██╗██║     ████╗ ████║██╔════╝████╗  ██║██╔══██╗",
    "██║     ██║   ██║██║     ███████║██║     ██╔████╔██║█████╗  ██╔██╗ ██║██║  ██║",
    "██║     ██║   ██║██║     ██╔══██║██║     ██║╚██╔╝██║██╔══╝  ██║╚██╗██║██║  ██║",
    "███████╗╚██████╔╝╚██████╗██║  ██║███████╗██║ ╚═╝ ██║███████╗██║ ╚████║██████╔╝",
    "╚══════╝ ╚═════╝  ╚═════╝╚═╝  ╚═╝╚══════╝╚═╝     ╚═╝╚══════╝╚═╝  ╚═══╝╚═════╝ ",
)
COLOR = "\x1b[38;2;74;21;32m"   # very dark maroon #4a1520
DIM = "\x1b[2m"
RESET = "\x1b[0m"
TAGLINE = "fixes and diagnoses local AI for coding agents"


def _enable_vt(stream) -> bool:
    """Windows consoles need virtual-terminal mode for colors; True if it's on."""
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        k = ctypes.windll.kernel32
        h = k.GetStdHandle(-11 if stream is sys.stdout else -12)   # stdout / stderr
        mode = ctypes.c_uint32()
        if not k.GetConsoleMode(h, ctypes.byref(mode)):
            return False
        return bool(k.SetConsoleMode(h, mode.value | 0x0004))   # ENABLE_VIRTUAL_TERMINAL_PROCESSING
    except Exception:
        return False


def text(version: str, stream=None) -> str | None:
    """The banner for this stream, or None when it shouldn't be shown."""
    stream = stream or sys.stderr
    if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
        return None
    if not getattr(stream, "isatty", lambda: False)():
        return None
    if shutil.get_terminal_size((0, 0)).columns < len(ART[0]):
        return None
    try:
        ("".join(ART) + TAGLINE + "·").encode(getattr(stream, "encoding", None) or "utf-8")
    except (UnicodeEncodeError, LookupError):
        return None
    if not _enable_vt(stream):
        return None
    art = "\n".join(COLOR + line.rstrip() + RESET for line in ART)
    return f"\n{art}\n{DIM}v{version} · {TAGLINE}{RESET}\n"


def show(version: str, stream=None) -> None:
    stream = stream or sys.stderr
    t = text(version, stream)
    if t:
        print(t, file=stream, flush=True)
