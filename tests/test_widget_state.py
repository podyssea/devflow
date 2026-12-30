import json
import stat
from pathlib import Path

from devflow.persistence.widget_state import (
    WidgetState,
    load_widget_state,
    save_widget_state,
)


def test_round_trips_through_save_and_load(tmp_path: Path) -> None:
    path = tmp_path / "widget_state.json"
    state = WidgetState(
        x=120, y=80, always_on_top=False, visible=False, mode="collapsed"
    )
    save_widget_state(path, state)
    assert load_widget_state(path) == state


def test_save_is_atomic_and_private(tmp_path: Path) -> None:
    path = tmp_path / "widget_state.json"
    save_widget_state(path, WidgetState(10, 10))
    assert path.exists()
    # Only the intended file remains; no stray temp file left behind.
    assert [item.name for item in tmp_path.iterdir()] == ["widget_state.json"]
    mode = stat.S_IMODE(path.stat().st_mode)
    assert mode == 0o600


def test_missing_file_returns_none(tmp_path: Path) -> None:
    assert load_widget_state(tmp_path / "absent.json") is None


def test_malformed_json_returns_none(tmp_path: Path) -> None:
    path = tmp_path / "widget_state.json"
    path.write_text("{not valid json")
    assert load_widget_state(path) is None


def test_unsupported_version_returns_none(tmp_path: Path) -> None:
    path = tmp_path / "widget_state.json"
    path.write_text(
        json.dumps(
            {
                "version": 999,
                "x": 0,
                "y": 0,
                "always_on_top": True,
                "visible": True,
                "mode": "expanded",
            }
        )
    )
    assert load_widget_state(path) is None


def test_missing_fields_return_none(tmp_path: Path) -> None:
    path = tmp_path / "widget_state.json"
    path.write_text(json.dumps({"version": 1, "x": 0, "y": 0}))
    assert load_widget_state(path) is None


def test_a_file_saved_before_fixed_size_widgets_still_loads(tmp_path: Path) -> None:
    """DEV-017 superseded user-controlled resizing: WidgetState no longer
    carries width/height. A file written by the previous (resizable)
    implementation still has those keys; they must be ignored, not cause
    the whole state (position, pin, visibility) to be discarded. The old
    file also predates the collapsed/expanded mode, so it falls back to
    "expanded" — this replaces the old
    test_width_and_height_are_floored_to_a_usable_minimum assertion, which
    no longer applies now that dimensions aren't persisted at all."""
    path = tmp_path / "widget_state.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "x": 42,
                "y": 84,
                "width": 352,
                "height": 560,
                "always_on_top": True,
                "visible": True,
            }
        )
    )
    state = load_widget_state(path)
    assert state == WidgetState(
        x=42, y=84, always_on_top=True, visible=True, mode="expanded"
    )


def test_unrecognized_mode_falls_back_to_expanded(tmp_path: Path) -> None:
    path = tmp_path / "widget_state.json"
    path.write_text(
        json.dumps(
            {
                "version": 1,
                "x": 0,
                "y": 0,
                "always_on_top": True,
                "visible": True,
                "mode": "something-new-and-unknown",
            }
        )
    )
    state = load_widget_state(path)
    assert state is not None and state.mode == "expanded"


def test_save_failure_does_not_raise_and_leaves_no_temp_file(tmp_path: Path) -> None:
    missing_directory = tmp_path / "does-not-exist" / "widget_state.json"
    # No exception should propagate; local UI state is best-effort only.
    save_widget_state(missing_directory, WidgetState(0, 0))
    assert not missing_directory.exists()
