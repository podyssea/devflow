import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from devflow.persistence.profiles import (
    ProfileEntry,
    load_registry,
    validate_candidate_directory,
)


class DataDirectoryBusy(Exception):
    pass


def default_data_directory() -> Path:
    """The application data directory used when no profile has been set up
    at all: unchanged from before profile management existed, so a
    developer who never registers a profile sees no behavioral change."""
    return Path.home() / "Library" / "Application Support" / "DevFlow"


def data_directory() -> Path:
    """Tier 1 of startup precedence only: an explicit environment
    override, or today's existing default. Does not consult the profile
    registry - see `resolve_startup_directory` for full precedence."""
    override = os.environ.get("DEVFLOW_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    return default_data_directory()


#: Tiers that require the caller to show an explicit recovery interface
#: rather than open anything automatically.
BLOCKING_TIERS = ("preferred-broken", "registry-broken")


@dataclass(frozen=True)
class StartupResolution:
    directory: Path
    tier: str  # "override" | "preferred" | "default" | "preferred-broken" | "registry-broken"
    broken_reason: str = ""
    broken_entry: ProfileEntry | None = None

    @property
    def needs_recovery(self) -> bool:
        return self.tier in BLOCKING_TIERS


def resolve_startup_directory(registry_path: Path) -> StartupResolution:
    """Deterministic startup precedence:

    1. Explicit `DEVFLOW_DATA_DIR` override - bypasses the registry
       entirely and never changes the preferred profile.
    2. A preferred registered profile, if one is configured and its
       directory still validates.
    3. The existing default directory, unchanged, if no preference has
       ever been configured (or the registry has never been created at
       all - a developer who has never touched profile management sees no
       behavioral change).

    Explicitly distinguished startup conditions:

    - Registry file absent (never created): tier "default", silent -
      there is no preference recorded to fail to honor.
    - Registry valid, no preferred profile set: tier "default", silent.
    - Registry valid, preferred profile valid: tier "preferred", silent.
    - Registry valid, preferred profile's entry missing or its directory
      no longer validates: tier "preferred-broken" - we know a preference
      *was* configured and can no longer honor it, so this blocks on
      explicit recovery rather than silently falling through.
    - Registry present but malformed JSON, wrong/unsupported schema
      version, or otherwise unreadable: tier "registry-broken" - this is
      deliberately treated the same as a broken preference (blocks on
      recovery) rather than like "registry absent", because we cannot
      tell whether a preference was configured inside the unreadable
      file. Assuming "none" here would risk silently booting into an
      unrelated client's data the one time it would matter most.
      `directory` is an inert placeholder in both blocking tiers - the
      caller must resolve a real destination through the recovery
      interface before constructing anything against it.

    `DEVFLOW_DATA_DIR` always bypasses every registry condition above,
    including a fully unreadable registry file.
    """
    override = os.environ.get("DEVFLOW_DATA_DIR")
    if override:
        return StartupResolution(Path(override).expanduser().resolve(), "override")

    result = load_registry(registry_path)
    if not result.was_readable:
        return StartupResolution(
            default_data_directory(),
            "registry-broken",
            "The profile registry file exists but could not be read - it "
            "may be corrupted or from an unsupported version. It was left "
            "untouched; registering or changing a profile will preserve "
            "it alongside a fresh registry.",
        )

    preferred_id = result.registry.preferred_profile_id
    if preferred_id is None:
        return StartupResolution(default_data_directory(), "default")

    entry = result.registry.find(preferred_id)
    if entry is None:
        return StartupResolution(
            default_data_directory(),
            "preferred-broken",
            "The preferred profile is no longer registered.",
        )
    reason = validate_candidate_directory(entry.data_directory, registry_path.parent)
    if reason:
        return StartupResolution(
            default_data_directory(), "preferred-broken", reason, entry
        )
    return StartupResolution(entry.data_directory, "preferred")


@contextmanager
def lock_data_directory(directory: Path) -> Iterator[None]:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (directory / "devflow.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise DataDirectoryBusy(
                "DevFlow is already open for this application data directory."
            ) from None
        yield
