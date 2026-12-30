from collections.abc import Sequence
from pathlib import Path
from typing import Protocol

from PySide6.QtCore import QObject, Signal

from devflow.persistence.location import DataDirectoryBusy, lock_data_directory
from devflow.persistence.profiles import (
    ProfileEntry,
    ProfileRegistry,
    RegistryError,
    RegistryLocked,
    load_registry,
    register_profile,
    remove_profile,
    rename_profile,
    set_preferred_profile,
    validate_candidate_directory,
)
from devflow.presentation.controller import DesktopController


class HasActive(Protocol):
    @property
    def active(self) -> bool: ...


class ProfileController(QObject):
    """A focused lifecycle collaborator, alongside `DesktopController`,
    owning the profile registry and the controlled-switch sequence. Never
    performs live in-process switching: a successful switch always ends in
    `DesktopController.begin_profile_switch` driving the existing clean
    shutdown path, followed by a brand new OS process for the destination.
    """

    changed = Signal()

    def __init__(
        self,
        registry_path: Path,
        current_directory: Path,
        controller: DesktopController,
        confirmations: Sequence[HasActive] = (),
    ) -> None:
        super().__init__()
        self._registry_path = registry_path
        self.current_directory = current_directory.expanduser().resolve()
        self._controller = controller
        self._confirmations = tuple(confirmations)
        self.registry = ProfileRegistry()
        self.registry_message = ""
        self.reload()

    def attach_confirmations(self, confirmations: Sequence[HasActive]) -> None:
        """Wire in the confirmation-dialog owners (compact widget, main
        window, containers page) once they exist - constructing them
        requires `controller`, which this object is itself constructed
        with before those presentation surfaces exist."""
        self._confirmations = tuple(confirmations)

    def reload(self) -> None:
        result = load_registry(self._registry_path)
        self.registry = result.registry
        if not result.was_readable:
            self.registry_message = (
                "The profile registry could not be read (it may be "
                "corrupted, from an unsupported version, or contain an "
                "ambiguous profile entry). It has not been modified. "
                "Registering or changing a profile will preserve the "
                "existing file alongside a fresh one before writing any "
                "change; previously registered profiles must be "
                "registered again."
            )
        elif result.skipped_entries:
            noun = "entry was" if result.skipped_entries == 1 else "entries were"
            self.registry_message = (
                f"{result.skipped_entries} invalid profile {noun} skipped "
                "when loading the registry."
            )
        else:
            self.registry_message = ""
        self.changed.emit()

    @property
    def current_entry(self) -> ProfileEntry | None:
        return self.registry.find_by_path(self.current_directory)

    @property
    def preferred_entry(self) -> ProfileEntry | None:
        return self.registry.preferred

    # ---- registry management --------------------------------------------

    def register(self, directory: Path, display_name: str) -> str:
        try:
            register_profile(self._registry_path, display_name, directory)
        except (RegistryError, RegistryLocked) as error:
            return str(error)
        self.reload()
        return ""

    def rename(self, profile_id: str, display_name: str) -> str:
        try:
            rename_profile(self._registry_path, profile_id, display_name)
        except (RegistryError, RegistryLocked) as error:
            return str(error)
        self.reload()
        return ""

    def remove(self, profile_id: str) -> str:
        try:
            remove_profile(self._registry_path, profile_id)
        except (RegistryError, RegistryLocked) as error:
            return str(error)
        self.reload()
        return ""

    def set_preferred(self, profile_id: str | None) -> str:
        try:
            set_preferred_profile(self._registry_path, profile_id)
        except (RegistryError, RegistryLocked) as error:
            return str(error)
        self.reload()
        return ""

    # ---- switching -------------------------------------------------------

    def _external_blockers(self) -> list[str]:
        """Conditions that make switching unsafe *right now*, independent
        of whether a switch is already underway - these are rechecked once
        more immediately after the switching gate is established."""
        controller = self._controller
        blockers = []
        if controller.can_cancel:
            blockers.append("A sync is currently running.")
        remote = controller.remote
        if remote is not None and remote.service.active:
            blockers.append("A remote operation is in progress.")
        if any(dialog.active for dialog in self._confirmations):
            blockers.append("A confirmation dialog is pending a response.")
        if remote is not None and remote.service.acknowledging:
            blockers.append("An unknown-outcome acknowledgement is being saved.")
        return blockers

    def switch_blockers(self) -> list[str]:
        controller = self._controller
        blockers = []
        if controller.quitting:
            blockers.append("DevFlow is already shutting down.")
        if controller.switching:
            blockers.append("A profile switch is already in progress.")
        blockers.extend(self._external_blockers())
        return blockers

    def request_switch(self, profile_id: str) -> str:
        """Validate and, if safe, begin switching to `profile_id`.

        Returns "" once the switch has begun - the process will shut down
        and relaunch against the destination shortly. Returns a human
        readable reason, with nothing changed, if it could not proceed.
        """
        entry = self.registry.find(profile_id)
        if entry is None:
            return "That profile is no longer registered."
        destination = entry.data_directory
        if destination == self.current_directory:
            return "This is already the active profile."

        reason = validate_candidate_directory(destination, self._registry_path.parent)
        if reason:
            return reason

        # Advisory only: confirms no other live process currently holds the
        # destination, but reserves nothing. The destination process's own
        # lock acquisition after relaunch remains authoritative - this does
        # not eliminate the (unavoidable, narrow) race between this probe
        # and that later acquisition.
        try:
            with lock_data_directory(destination):
                pass
        except DataDirectoryBusy:
            return (
                f"'{entry.display_name}' is already open in another "
                "DevFlow window. Close it before switching."
            )
        except OSError:
            return "Could not access the destination profile's directory."

        blockers = self.switch_blockers()
        if blockers:
            return blockers[0]

        self._controller.begin_profile_switch(destination)

        # Recheck immediately after establishing the gate: the probe above
        # can yield to the Qt event loop, leaving a narrow window in which
        # a confirmation dialog or mutation could have started. If so,
        # back the gate out rather than tear down a session that just
        # became unsafe to interrupt. Nothing has been shut down yet -
        # `begin_profile_switch` only flips the gate, it does not start it.
        recheck = self._external_blockers()
        if recheck:
            self._controller.abort_profile_switch()
            return recheck[0]
        self._controller.confirm_profile_switch()
        return ""
