import fcntl
import json
import os
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path

from devflow.persistence.configuration import validate_configuration_structure

REGISTRY_VERSION = 1
LOCK_RETRY_INTERVAL_SECONDS = 0.05
LOCK_TIMEOUT_SECONDS = 2.0


class RegistryLocked(Exception):
    """Another process is holding the registry lock past the retry bound."""


class RegistryError(Exception):
    """A registry mutation could not be completed as requested."""


@dataclass(frozen=True)
class ProfileEntry:
    """Minimal metadata identifying a registered profile.

    Deliberately excludes anything from the profile's own configuration
    (credentials, workflows, SSH settings, history) - the registry is only
    ever a pointer list, never a copy of profile data.
    """

    id: str
    display_name: str
    data_directory: Path


@dataclass(frozen=True)
class ProfileRegistry:
    profiles: tuple[ProfileEntry, ...] = ()
    preferred_profile_id: str | None = None

    def find(self, profile_id: str) -> ProfileEntry | None:
        return next((p for p in self.profiles if p.id == profile_id), None)

    def find_by_path(self, canonical_path: Path) -> ProfileEntry | None:
        return next(
            (p for p in self.profiles if p.data_directory == canonical_path), None
        )

    @property
    def preferred(self) -> ProfileEntry | None:
        if self.preferred_profile_id is None:
            return None
        return self.find(self.preferred_profile_id)


def default_registry_directory() -> Path:
    """A dedicated location, independent of every profile's own data
    directory (including the unconfigured default one) - so the registry
    can never collide with, or need to be nested inside, profile contents.

    `DEVFLOW_PROFILES_DIR` overrides it, mirroring `DEVFLOW_DATA_DIR` - used
    by native verification to exercise a real registry without ever
    touching the developer's actual one.
    """
    override = os.environ.get("DEVFLOW_PROFILES_DIR")
    if override:
        return Path(override).expanduser().resolve()
    return Path.home() / "Library" / "Application Support" / "DevFlow Profiles"


def default_registry_path() -> Path:
    return default_registry_directory() / "registry.json"


def _lock_path(path: Path) -> Path:
    return path.parent / ".registry.lock"


SQLITE_MAGIC = b"SQLite format 3\x00"


def _looks_like_devflow_config(path: Path) -> bool:
    """Reuses the real, existing DevFlow configuration schema and loader
    (`validate_configuration_structure`, backed by `YamlConfiguration` and
    the `Configuration` pydantic model) rather than an ad hoc check, so
    registration accepts exactly the configurations the app itself would
    actually accept - a supported `schema_version` (rejecting an
    unsupported version or a Boolean, which an `isinstance(x, int)` check
    would have wrongly accepted), valid project/environment/workflow
    structure, and resolved cross-references. This never resolves
    credentials, executes workflows, connects remotely, or initialises
    persistence - every check it reuses is pure data validation - and
    never surfaces the resulting diagnostic text, which could otherwise
    echo field paths from the configuration's own structure.
    """
    return validate_configuration_structure(path)


def _looks_like_devflow_history(path: Path) -> bool:
    """A profile that has never synced has no history.sqlite3 yet - that is
    fine. One that exists but isn't even a SQLite file is a strong signal
    of an unrelated directory that merely reused the filename."""
    if not path.exists():
        return True
    try:
        with path.open("rb") as handle:
            header = handle.read(len(SQLITE_MAGIC))
    except OSError:
        return False
    return header == SQLITE_MAGIC


def validate_candidate_directory(candidate: Path, registry_directory: Path) -> str:
    """Structural-only validation of a directory offered for registration.

    `config.yaml` is the one artifact a DevFlow profile is defined by - the
    other three marker files are incidental runtime output a never-synced
    profile may not have yet, and are too generic a filename on their own
    to reliably identify anything (a stray devflow.lock or an unrelated
    database file named history.sqlite3 must not be mistaken for a real
    profile). Returns "" if the directory is acceptable, or a human
    readable reason otherwise. Brand new/empty directories are rejected:
    registration is only for existing profile directories, never implicit
    profile creation.
    """
    try:
        resolved = candidate.expanduser().resolve()
    except OSError:
        return "Could not resolve that path."
    if not resolved.exists():
        return "That directory does not exist."
    if not resolved.is_dir():
        return "That path is not a directory."
    resolved_registry = registry_directory.expanduser().resolve()
    if resolved == resolved_registry or resolved_registry in resolved.parents:
        return (
            "The profile registry's own storage location cannot be "
            "registered as a profile."
        )
    if not os.access(resolved, os.R_OK | os.W_OK | os.X_OK):
        return "That directory is not readable and writable."
    config_path = resolved / "config.yaml"
    if not config_path.exists():
        return (
            "That directory does not contain a config.yaml and cannot be "
            "recognized as an existing DevFlow profile."
        )
    if not _looks_like_devflow_config(config_path):
        return (
            "The config.yaml in that directory does not look like a "
            "DevFlow configuration file (missing or invalid schema_version)."
        )
    if not _looks_like_devflow_history(resolved / "history.sqlite3"):
        return (
            "The history.sqlite3 in that directory does not look like a "
            "DevFlow run-history database."
        )
    return ""


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    """Hold a short-lived, bounded-wait exclusive lock across a full
    read-modify-write transaction, so concurrent DevFlow processes updating
    the shared registry can never silently lose one another's writes.
    """
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    deadline = time.monotonic() + LOCK_TIMEOUT_SECONDS
    with _lock_path(path).open("a") as handle:
        while True:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise RegistryLocked(
                        "Another DevFlow process is updating the profile "
                        "registry. Try again in a moment."
                    ) from None
                time.sleep(LOCK_RETRY_INTERVAL_SECONDS)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def _parse_entry(raw: object) -> ProfileEntry | None:
    if not isinstance(raw, dict):
        return None
    try:
        profile_id = raw["id"]
        display_name = raw["display_name"]
        data_directory = raw["data_directory"]
        if not (
            isinstance(profile_id, str)
            and profile_id
            and isinstance(display_name, str)
            and display_name
            and isinstance(data_directory, str)
            and data_directory
        ):
            return None
        path = Path(data_directory)
        if not path.is_absolute():
            # Every entry this module has ever written stores a resolved,
            # absolute `data_directory` (see `register_profile`) - a
            # relative one is a sign of hand-editing or corruption, not a
            # legitimate entry this registry produced itself.
            return None
        return ProfileEntry(profile_id, display_name, path)
    except (KeyError, TypeError):
        return None


@dataclass(frozen=True)
class RegistryLoadResult:
    registry: ProfileRegistry
    was_readable: bool
    skipped_entries: int


def _read_raw(path: Path) -> RegistryLoadResult:
    """Tolerant load: a missing file is a fresh, empty registry. A file
    that fails to parse, fails top-level schema validation, or violates
    the registry's own identity invariants (duplicate IDs, duplicate
    canonical paths, or an unresolvable preferred-profile value) is also
    treated as empty in memory (the app stays usable) but is reported as
    unreadable so callers can preserve it before ever overwriting it, and
    so startup resolution blocks on explicit recovery rather than
    guessing. A malformed *individual* profile entry (bad shape, wrong
    types, a non-absolute path) is skipped rather than discarding its
    well-formed siblings - that is a different, lesser case than a
    cross-entry identity violation.
    """
    if not path.exists():
        return RegistryLoadResult(ProfileRegistry(), True, 0)
    try:
        raw = json.loads(path.read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return RegistryLoadResult(ProfileRegistry(), False, 0)
    if not isinstance(raw, dict):
        return RegistryLoadResult(ProfileRegistry(), False, 0)
    version = raw.get("version")
    # Strict type check, not `!=`: Python considers `True == 1` and
    # `1.0 == 1`, so a naive `!=` comparison would silently accept a
    # Boolean or float masquerading as the supported integer version.
    if type(version) is not int or version != REGISTRY_VERSION:
        return RegistryLoadResult(ProfileRegistry(), False, 0)
    raw_profiles = raw.get("profiles")
    if not isinstance(raw_profiles, list):
        return RegistryLoadResult(ProfileRegistry(), False, 0)

    entries: list[ProfileEntry] = []
    skipped = 0
    seen_ids: set[str] = set()
    seen_paths: set[Path] = set()
    for item in raw_profiles:
        entry = _parse_entry(item)
        if entry is None:
            skipped += 1
            continue
        if entry.id in seen_ids or entry.data_directory in seen_paths:
            # A duplicate ID or canonical path is a violation of the
            # registry's own identity invariants, not an isolated bad
            # entry - silently keeping "whichever one was seen first"
            # would let ambiguous profile identity quietly determine the
            # execution context. Treat the whole file as unreadable so it
            # is preserved and recovery is explicit, same as a corrupted
            # file.
            return RegistryLoadResult(ProfileRegistry(), False, 0)
        seen_ids.add(entry.id)
        seen_paths.add(entry.data_directory)
        entries.append(entry)

    preferred_raw = raw.get("preferred_profile_id")
    if preferred_raw is None:
        preferred: str | None = None  # explicitly absent/null - no preference set
    elif isinstance(preferred_raw, str) and preferred_raw:
        preferred = preferred_raw
    else:
        # Present but the wrong type, or an empty string - this is
        # registry corruption, not "no preference configured". Treating
        # it as None here would silently select the default when the
        # intended preference cannot actually be determined.
        return RegistryLoadResult(ProfileRegistry(), False, 0)

    return RegistryLoadResult(ProfileRegistry(tuple(entries), preferred), True, skipped)


def load_registry(path: Path | None = None) -> RegistryLoadResult:
    return _read_raw(path if path is not None else default_registry_path())


def _write_raw(path: Path, registry: ProfileRegistry) -> None:
    payload = {
        "version": REGISTRY_VERSION,
        "preferred_profile_id": registry.preferred_profile_id,
        "profiles": [
            {
                "id": entry.id,
                "display_name": entry.display_name,
                "data_directory": str(entry.data_directory),
            }
            for entry in registry.profiles
        ],
    }
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp_name: str | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(
            dir=str(path.parent), prefix=".registry-", suffix=".tmp"
        )
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(json.dumps(payload, indent=2))
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    except OSError:
        if tmp_name is not None:
            with suppress(OSError):
                os.unlink(tmp_name)
        raise


def _preserve_corrupt_file(path: Path) -> bool:
    """Copies an existing, unreadable registry file aside before any
    mutation is allowed to replace it. Returns whether preservation
    actually succeeded - callers must refuse to proceed if not, since
    silently overwriting an unpreserved corrupt file would destroy it
    with no way back. The backup name includes a random component (not
    just a timestamp) so two processes preserving the same corrupt file
    at the same wall-clock second can never collide or clobber each
    other's backup, and the backup is written with the same private
    (0o600) permissions as the registry itself.
    """
    if not path.exists():
        return True  # nothing to preserve
    try:
        contents = path.read_bytes()
    except OSError:
        return False
    backup = path.with_name(
        f"{path.name}.corrupt-{int(time.time())}-{uuid.uuid4().hex[:8]}"
    )
    try:
        with backup.open("xb") as handle:  # exclusive create - never overwrites
            handle.write(contents)
        os.chmod(backup, 0o600)
    except OSError:
        with suppress(OSError):
            backup.unlink()
        return False
    return True


def _transaction(
    path: Path, mutate: Callable[[ProfileRegistry], ProfileRegistry]
) -> ProfileRegistry:
    """Run one read-modify-write cycle under the registry lock, reloading
    fresh contents from disk first so a concurrent writer's update is never
    silently lost. A corrupted on-disk file must be successfully preserved
    before this (or any future) write is allowed to replace it - if
    preservation itself fails, the mutation is refused outright rather
    than risk losing the original contents.
    """
    with _locked(path):
        current = _read_raw(path)
        if not current.was_readable and not _preserve_corrupt_file(path):
            raise RegistryError(
                "The existing profile registry could not be read, and a "
                "safe backup of it could not be created, so this change "
                "was not applied. Check disk space and permissions for "
                f"{path.parent}."
            )
        updated = mutate(current.registry)
        _write_raw(path, updated)
        return updated


def register_profile(
    path: Path, display_name: str, data_directory: Path
) -> ProfileEntry:
    reason = validate_candidate_directory(data_directory, path.parent)
    if reason:
        raise RegistryError(reason)
    canonical = data_directory.expanduser().resolve()
    new_id = uuid.uuid4().hex

    def mutate(registry: ProfileRegistry) -> ProfileRegistry:
        existing = registry.find_by_path(canonical)
        if existing is not None:
            raise RegistryError(
                f"This directory is already registered as '{existing.display_name}'."
            )
        entry = ProfileEntry(new_id, display_name, canonical)
        return ProfileRegistry(
            (*registry.profiles, entry), registry.preferred_profile_id
        )

    updated = _transaction(path, mutate)
    entry = updated.find(new_id)
    assert entry is not None
    return entry


def rename_profile(path: Path, profile_id: str, display_name: str) -> None:
    def mutate(registry: ProfileRegistry) -> ProfileRegistry:
        if registry.find(profile_id) is None:
            raise RegistryError("That profile is no longer registered.")
        profiles = tuple(
            entry
            if entry.id != profile_id
            else ProfileEntry(entry.id, display_name, entry.data_directory)
            for entry in registry.profiles
        )
        return ProfileRegistry(profiles, registry.preferred_profile_id)

    _transaction(path, mutate)


def remove_profile(path: Path, profile_id: str) -> None:
    """Removes only the registry entry - never touches the profile's own
    data directory or its contents."""

    def mutate(registry: ProfileRegistry) -> ProfileRegistry:
        profiles = tuple(e for e in registry.profiles if e.id != profile_id)
        preferred = registry.preferred_profile_id
        if preferred == profile_id:
            preferred = None
        return ProfileRegistry(profiles, preferred)

    _transaction(path, mutate)


def set_preferred_profile(path: Path, profile_id: str | None) -> None:
    def mutate(registry: ProfileRegistry) -> ProfileRegistry:
        if profile_id is not None and registry.find(profile_id) is None:
            raise RegistryError("That profile is no longer registered.")
        return ProfileRegistry(registry.profiles, profile_id)

    _transaction(path, mutate)
