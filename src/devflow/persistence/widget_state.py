import json
import os
import tempfile
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

STATE_VERSION = 1
WidgetMode = Literal["expanded", "collapsed"]
_MODES: tuple[WidgetMode, ...] = ("expanded", "collapsed")


@dataclass(frozen=True)
class WidgetState:
    """Persisted widget position and preferences.

    Deliberately excludes width/height: the widget is fixed-size per mode
    (DEV-017), so only position, pin, visibility, and collapsed/expanded
    mode are meaningful local state.
    """

    x: int
    y: int
    always_on_top: bool = True
    visible: bool = True
    mode: WidgetMode = "expanded"


def load_widget_state(path: Path) -> WidgetState | None:
    """Load persisted widget position and preferences.

    Returns None for a first run, a missing file, or anything that fails to
    parse as a recognized, current-version state — callers fall back to a
    freshly computed default rather than guessing at a partial state.

    A file saved before fixed-size widgets existed may still carry old
    `width`/`height` keys; those are simply ignored rather than rejected,
    so position, pin, and visibility preferences survive the upgrade. A
    missing `mode` key (same reason) defaults to "expanded".
    """
    try:
        raw = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(raw, dict) or raw.get("version") != STATE_VERSION:
        return None
    try:
        mode = raw.get("mode", "expanded")
        if mode not in _MODES:
            mode = "expanded"
        return WidgetState(
            x=int(raw["x"]),
            y=int(raw["y"]),
            always_on_top=bool(raw["always_on_top"]),
            visible=bool(raw["visible"]),
            mode=mode,
        )
    except (KeyError, TypeError, ValueError):
        return None


def save_widget_state(path: Path, state: WidgetState) -> None:
    """Best-effort atomic save; local UI state is not worth failing over."""
    payload = {
        "version": STATE_VERSION,
        "x": state.x,
        "y": state.y,
        "always_on_top": state.always_on_top,
        "visible": state.visible,
        "mode": state.mode,
    }
    tmp_name: str | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent), prefix=".widget_state-", suffix=".tmp"
        )
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload))
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except OSError:
        if tmp_name is not None:
            with suppress(OSError):
                os.unlink(tmp_name)
