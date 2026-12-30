import json
import os
import stat
import threading
import time
from pathlib import Path

import pytest

from devflow.persistence.profiles import (
    ProfileEntry,
    RegistryError,
    RegistryLocked,
    _locked,
    load_registry,
    register_profile,
    remove_profile,
    rename_profile,
    set_preferred_profile,
    validate_candidate_directory,
)

VALID_CONFIG = """schema_version: 1
projects:
  - id: client-a
    name: Client A
    environments:
      - id: development
        name: Development
        sync_workflow: sync-demo
workflows:
  - id: sync-demo
    name: Simulate sync
    step:
      type: local_command
      command:
        executable: /bin/true
"""


def _make_profile_dir(root: Path, name: str) -> Path:
    # Nested under its own "profiles" subdirectory, kept separate from the
    # registry's own storage location - mirrors the real layout, where the
    # registry lives at a dedicated path independent of every profile.
    directory = root / "profiles" / name
    directory.mkdir(parents=True)
    (directory / "config.yaml").write_text(VALID_CONFIG)
    return directory


@pytest.fixture
def registry_path(tmp_path: Path) -> Path:
    return tmp_path / "registry-home" / "registry.json"


# ---- schema, persistence, atomic writes ------------------------------------


def test_register_then_load_round_trips(tmp_path: Path, registry_path: Path) -> None:
    profile_dir = _make_profile_dir(tmp_path, "client-a")
    entry = register_profile(registry_path, "Client A", profile_dir)
    result = load_registry(registry_path)
    assert result.was_readable
    assert result.registry.profiles == (
        ProfileEntry(entry.id, "Client A", profile_dir.resolve()),
    )


def test_registry_file_is_atomic_and_private(
    tmp_path: Path, registry_path: Path
) -> None:
    profile_dir = _make_profile_dir(tmp_path, "client-a")
    register_profile(registry_path, "Client A", profile_dir)
    assert registry_path.exists()
    mode = stat.S_IMODE(registry_path.stat().st_mode)
    assert mode == 0o600
    # No stray atomic-write temp file left behind (the lock file itself is
    # expected to persist between transactions).
    leftovers = [p.name for p in registry_path.parent.iterdir()]
    assert registry_path.name in leftovers
    assert not any(name.startswith(".registry-") for name in leftovers)


def test_preferred_profile_is_set_and_cleared(
    tmp_path: Path, registry_path: Path
) -> None:
    profile_dir = _make_profile_dir(tmp_path, "client-a")
    entry = register_profile(registry_path, "Client A", profile_dir)
    set_preferred_profile(registry_path, entry.id)
    assert load_registry(registry_path).registry.preferred_profile_id == entry.id
    set_preferred_profile(registry_path, None)
    assert load_registry(registry_path).registry.preferred_profile_id is None


# ---- corruption recovery ----------------------------------------------------


def test_missing_registry_file_is_a_fresh_empty_registry(
    tmp_path: Path, registry_path: Path
) -> None:
    result = load_registry(tmp_path / "absent.json")
    assert result.was_readable
    assert result.registry.profiles == ()
    assert result.registry.preferred_profile_id is None


def test_malformed_json_is_treated_as_empty_but_reported_unreadable(
    registry_path: Path,
) -> None:
    registry_path.parent.mkdir(parents=True)
    registry_path.write_text("{not valid json")
    result = load_registry(registry_path)
    assert not result.was_readable
    assert result.registry.profiles == ()


def test_unsupported_version_is_treated_as_empty_but_reported_unreadable(
    registry_path: Path,
) -> None:
    registry_path.parent.mkdir(parents=True)
    registry_path.write_text(json.dumps({"version": 999, "profiles": []}))
    result = load_registry(registry_path)
    assert not result.was_readable


def test_one_malformed_entry_is_skipped_without_discarding_its_siblings(
    tmp_path: Path, registry_path: Path
) -> None:
    good_dir = _make_profile_dir(tmp_path, "client-a")
    registry_path.parent.mkdir(parents=True)
    registry_path.write_text(
        json.dumps(
            {
                "version": 1,
                "preferred_profile_id": None,
                "profiles": [
                    {
                        "id": "ok",
                        "display_name": "Good",
                        "data_directory": str(good_dir),
                    },
                    {"id": "bad", "display_name": ""},
                ],
            }
        )
    )
    result = load_registry(registry_path)
    assert result.was_readable
    assert result.skipped_entries == 1
    assert len(result.registry.profiles) == 1
    assert result.registry.profiles[0].id == "ok"


def test_corrupted_registry_is_preserved_before_the_next_write(
    tmp_path: Path, registry_path: Path
) -> None:
    registry_path.parent.mkdir(parents=True)
    registry_path.write_text("{not valid json")
    profile_dir = _make_profile_dir(tmp_path, "client-a")
    register_profile(registry_path, "Client A", profile_dir)
    backups = list(registry_path.parent.glob("registry.json.corrupt-*"))
    assert len(backups) == 1
    assert backups[0].read_text() == "{not valid json"
    # The new write is clean and reflects the registration.
    assert load_registry(registry_path).was_readable


# ---- duplicate / symlink detection -----------------------------------------


def test_duplicate_canonical_path_is_rejected(
    tmp_path: Path, registry_path: Path
) -> None:
    profile_dir = _make_profile_dir(tmp_path, "client-a")
    register_profile(registry_path, "Client A", profile_dir)
    with pytest.raises(RegistryError):
        register_profile(registry_path, "Client A Again", profile_dir)


def test_symlink_alias_is_detected_as_a_duplicate(
    tmp_path: Path, registry_path: Path
) -> None:
    profile_dir = _make_profile_dir(tmp_path, "client-a")
    alias = tmp_path / "client-a-alias"
    alias.symlink_to(profile_dir)
    register_profile(registry_path, "Client A", profile_dir)
    with pytest.raises(RegistryError):
        register_profile(registry_path, "Client A Alias", alias)


# ---- registration validation -------------------------------------------------


def test_nonexistent_directory_is_rejected(tmp_path: Path, registry_path: Path) -> None:
    reason = validate_candidate_directory(tmp_path / "nope", tmp_path / "registry-dir")
    assert reason


def test_empty_unrelated_directory_is_rejected(
    tmp_path: Path, registry_path: Path
) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    reason = validate_candidate_directory(empty, tmp_path / "registry-dir")
    assert reason
    assert "config.yaml" in reason


def test_lock_only_directory_is_rejected(tmp_path: Path, registry_path: Path) -> None:
    """DEV-024: a directory containing only a devflow.lock (e.g. left
    behind by an aborted attempt) must not be mistaken for a real
    profile - config.yaml is the one artifact that actually defines one."""
    directory = tmp_path / "lock-only"
    directory.mkdir()
    (directory / "devflow.lock").write_text("")
    reason = validate_candidate_directory(directory, tmp_path / "registry-dir")
    assert reason
    assert "config.yaml" in reason


def test_unrelated_directory_with_generic_filenames_is_rejected(
    tmp_path: Path, registry_path: Path
) -> None:
    """A directory that happens to reuse DevFlow's generic marker
    filenames for something else entirely must still be rejected - having
    the right names is not sufficient, the content must look right too."""
    directory = tmp_path / "unrelated"
    directory.mkdir()
    (directory / "config.yaml").write_text("not: a-devflow-config\n")
    (directory / "history.sqlite3").write_text("not actually sqlite at all")
    (directory / "widget_state.json").write_text("{}")
    reason = validate_candidate_directory(directory, tmp_path / "registry-dir")
    assert reason
    assert "schema_version" in reason


def test_history_file_that_is_not_sqlite_is_rejected(
    tmp_path: Path, registry_path: Path
) -> None:
    directory = tmp_path / "fake-history"
    directory.mkdir()
    (directory / "config.yaml").write_text(VALID_CONFIG)
    (directory / "history.sqlite3").write_text("definitely not a sqlite file")
    reason = validate_candidate_directory(directory, tmp_path / "registry-dir")
    assert reason
    assert "history.sqlite3" in reason


def test_legitimate_profile_without_history_yet_is_accepted(
    tmp_path: Path, registry_path: Path
) -> None:
    """A profile that has config.yaml but has never actually run a sync
    yet (no history.sqlite3 written) is still a legitimate, registrable
    profile - history.sqlite3 is incidental runtime output, not identity."""
    directory = tmp_path / "never-synced"
    directory.mkdir()
    (directory / "config.yaml").write_text(VALID_CONFIG)
    assert validate_candidate_directory(directory, tmp_path / "registry-dir") == ""


def test_legitimate_profile_with_real_sqlite_history_is_accepted(
    tmp_path: Path, registry_path: Path
) -> None:
    import sqlite3

    directory = tmp_path / "with-history"
    directory.mkdir()
    (directory / "config.yaml").write_text(VALID_CONFIG)
    connection = sqlite3.connect(directory / "history.sqlite3")
    connection.execute("CREATE TABLE runs (id TEXT)")
    connection.commit()
    connection.close()
    assert validate_candidate_directory(directory, tmp_path / "registry-dir") == ""


def test_registry_storage_directory_itself_is_rejected(
    tmp_path: Path, registry_path: Path
) -> None:
    registry_dir = tmp_path / "DevFlow Profiles"
    registry_dir.mkdir()
    reason = validate_candidate_directory(registry_dir, registry_dir)
    assert reason


def test_unreadable_candidate_is_rejected(tmp_path: Path, registry_path: Path) -> None:
    profile_dir = _make_profile_dir(tmp_path, "client-a")
    os.chmod(profile_dir, 0o000)
    try:
        reason = validate_candidate_directory(profile_dir, tmp_path / "registry-dir")
        assert reason
    finally:
        os.chmod(profile_dir, 0o700)


# ---- rename / remove never touch the directory ------------------------------


def test_rename_only_changes_registry_metadata(
    tmp_path: Path, registry_path: Path
) -> None:
    profile_dir = _make_profile_dir(tmp_path, "client-a")
    entry = register_profile(registry_path, "Client A", profile_dir)
    rename_profile(registry_path, entry.id, "Renamed")
    updated = load_registry(registry_path).registry.find(entry.id)
    assert updated is not None
    assert updated.display_name == "Renamed"
    assert updated.data_directory == profile_dir.resolve()
    assert profile_dir.exists()
    assert (profile_dir / "config.yaml").exists()


def test_remove_deletes_only_the_registry_entry(
    tmp_path: Path, registry_path: Path
) -> None:
    profile_dir = _make_profile_dir(tmp_path, "client-a")
    entry = register_profile(registry_path, "Client A", profile_dir)
    remove_profile(registry_path, entry.id)
    assert load_registry(registry_path).registry.profiles == ()
    assert profile_dir.exists()
    assert (profile_dir / "config.yaml").exists()


def test_removing_the_preferred_profile_clears_the_preference(
    tmp_path: Path, registry_path: Path
) -> None:
    profile_dir = _make_profile_dir(tmp_path, "client-a")
    entry = register_profile(registry_path, "Client A", profile_dir)
    set_preferred_profile(registry_path, entry.id)
    remove_profile(registry_path, entry.id)
    assert load_registry(registry_path).registry.preferred_profile_id is None


# ---- concurrency -------------------------------------------------------------


def test_concurrent_registrations_never_lose_an_update(
    tmp_path: Path, registry_path: Path
) -> None:
    directories = [_make_profile_dir(tmp_path, f"client-{i}") for i in range(8)]

    def worker(directory: Path, index: int) -> None:
        register_profile(registry_path, f"Client {index}", directory)

    threads = [
        threading.Thread(target=worker, args=(directory, index))
        for index, directory in enumerate(directories)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    result = load_registry(registry_path)
    assert result.was_readable
    assert len(result.registry.profiles) == len(directories)
    resolved = {entry.data_directory for entry in result.registry.profiles}
    assert resolved == {directory.resolve() for directory in directories}


def test_registry_lock_times_out_cleanly_when_held(
    tmp_path: Path, registry_path: Path
) -> None:
    registry_path.parent.mkdir(parents=True, exist_ok=True)
    released = threading.Event()

    def hold_lock() -> None:
        with _locked(registry_path):
            released.wait(10)

    holder = threading.Thread(target=hold_lock)
    holder.start()
    time.sleep(0.1)  # let the holder actually acquire the lock first
    try:
        profile_dir = _make_profile_dir(tmp_path, "client-a")
        with pytest.raises(RegistryLocked):
            register_profile(registry_path, "Client A", profile_dir)
    finally:
        released.set()
        holder.join()
