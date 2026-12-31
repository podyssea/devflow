import asyncio
import os
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from PySide6.QtCore import QEvent
from PySide6.QtWidgets import QApplication, QMessageBox
from qasync import QEventLoop

from devflow.application.developer_tools import DeveloperTools
from devflow.application.remote import RemoteService
from devflow.application.sync import SyncService
from devflow.integrations.compose import DockerCompose
from devflow.integrations.git_status import LocalGitStatus
from devflow.integrations.local_command import AsyncLocalCommand
from devflow.integrations.macos_launch import MacOSLauncher
from devflow.integrations.ssh import AsyncSSHTransport
from devflow.persistence.configuration import YamlConfiguration
from devflow.persistence.cross_profile_guard import FileMutationGuard
from devflow.persistence.history import SQLiteRunHistory
from devflow.persistence.keychain import MacKeychain, keychain_service
from devflow.persistence.location import (
    DataDirectoryBusy,
    lock_data_directory,
    resolve_startup_directory,
)
from devflow.persistence.profiles import default_registry_path, load_registry
from devflow.persistence.remote_audit import SQLiteRemoteAudit
from devflow.persistence.widget_state import load_widget_state
from devflow.presentation.compact_widget import CompactWidget, default_state
from devflow.presentation.controller import DesktopController
from devflow.presentation.icons import app_icon
from devflow.presentation.profile_controller import ProfileController
from devflow.presentation.profile_recovery import choose_recovery_directory
from devflow.presentation.remote_controller import RemoteController
from devflow.presentation.theme import apply_theme
from devflow.presentation.tray import MenuBar
from devflow.presentation.window import MainWindow
from devflow.workflows.local_sync import LocalSyncWorkflow

RELAUNCH_ACK_TIMEOUT_SECONDS = 10.0
RELAUNCH_ACK_POLL_INTERVAL_SECONDS = 0.2
RELAUNCH_ACK_TERMINATE_GRACE_SECONDS = 3.0

ACK_PATH_ENV = "DEVFLOW_RELAUNCH_ACK_PATH"
ACK_TOKEN_ENV = "DEVFLOW_RELAUNCH_ACK_TOKEN"


class DevFlowApplication(QApplication):
    on_quit: Callable[[], None] | None = None

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Quit and self.on_quit is not None:
            self.on_quit()
            return True
        return super().event(event)


def launch() -> int:
    app = DevFlowApplication([])
    app.setApplicationName("DevFlow")
    # Affects the Dock icon only while this process runs - there is no
    # .app bundle/Info.plist yet (Phase 5 packaging is still future work),
    # so this is not a persistently installed icon. See the Graphite
    # prototype report for this limitation.
    app.setWindowIcon(app_icon())
    app.setQuitOnLastWindowClosed(False)
    app.styleHints().colorSchemeChanged.connect(lambda _: apply_theme(app))
    apply_theme(app)

    registry_path = default_registry_path()
    resolution = resolve_startup_directory(registry_path)
    if resolution.needs_recovery:
        # A corrupted/unreadable/unsupported-version registry can't tell
        # us whether a preference was ever configured, so it is treated
        # exactly like a broken preferred profile here: block on explicit
        # recovery rather than guess. `load_registry` degrades the same
        # way (an empty registry) for both, so the recovery dialog simply
        # has no profiles to list when the file itself is the problem.
        registry = load_registry(registry_path).registry
        chosen = choose_recovery_directory(resolution, registry)
        if chosen is None:
            return 0
        directory = chosen
    else:
        directory = resolution.directory

    relaunch_target: Path | None = None
    try:
        with lock_data_directory(directory):
            service = SyncService(
                YamlConfiguration(directory / "config.yaml"),
                SQLiteRunHistory(directory / "history.sqlite3"),
                LocalSyncWorkflow(AsyncLocalCommand()),
                FileMutationGuard(registry_path.parent),
            )
            tools = DeveloperTools(LocalGitStatus(), MacOSLauncher(), directory)
            loop = QEventLoop(app)
            asyncio.set_event_loop(loop)
            try:
                with loop:
                    relaunch_target = loop.run_until_complete(
                        run_desktop(app, service, tools, registry_path)
                    )
            finally:
                asyncio.set_event_loop(None)
    except DataDirectoryBusy as error:
        QMessageBox.warning(None, "DevFlow", str(error))
        return 1
    except OSError:
        QMessageBox.critical(
            None, "DevFlow", "Could not open the application data directory."
        )
        return 1

    if relaunch_target is not None:
        return _relaunch(relaunch_target, previous=directory)
    return 0


def _spawn(
    directory: Path, *, ack_path: Path | None = None, ack_token: str | None = None
) -> subprocess.Popen:
    env = dict(os.environ)
    env["DEVFLOW_DATA_DIR"] = str(directory)
    if ack_path is not None and ack_token is not None:
        env[ACK_PATH_ENV] = str(ack_path)
        env[ACK_TOKEN_ENV] = ack_token
    else:
        env.pop(ACK_PATH_ENV, None)
        env.pop(ACK_TOKEN_ENV, None)
    return subprocess.Popen(  # noqa: S603
        [sys.executable, "-m", "devflow"],
        env=env,
        start_new_session=True,
    )


def write_relaunch_ack(
    directory: Path, *, status: str = "ok", reason: str = ""
) -> None:
    """Called by the *child* process, once it has genuinely reached the
    ready-state boundary (see `run_desktop`) - destination lock acquired,
    persistence initialisation and configuration loading both actually
    completed (not merely dispatched), required controllers constructed -
    if it was launched as a profile-switch destination. A no-op for an
    ordinary cold start (no ack env vars set).

    `status` is "ok" for a successful handoff, or "failed" if the ready
    state was reached but configuration or persistence initialisation did
    not succeed (`reason` then carries a short explanation) - this lets
    the waiting parent distinguish a definite, reported failure from a
    child that is merely still starting or has silently died, rather than
    only ever learning that *something* went wrong once its bound expires.

    Writes the token it was given back to the path it was given, alongside
    the canonical directory it actually initialised against - both are
    checked by the waiting parent, so neither a stale ack from an earlier
    attempt nor an ack meant for a different directory can be mistaken for
    success.
    """
    ack_path_value = os.environ.get(ACK_PATH_ENV)
    ack_token = os.environ.get(ACK_TOKEN_ENV)
    if not ack_path_value or not ack_token:
        return
    ack_path = Path(ack_path_value)
    payload = f"{ack_token}\n{directory.resolve()}\n{status}\n{reason}"
    tmp_name: str | None = None
    try:
        fd, tmp_name = tempfile.mkstemp(dir=str(ack_path.parent), prefix=".ack-")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.replace(tmp_name, ack_path)
    except OSError:
        if tmp_name is not None:
            with suppress(OSError):
                os.unlink(tmp_name)


def _read_ack(ack_path: Path, token: str, destination: Path) -> tuple[bool, str] | None:
    """Returns `(ok, reason)` for a valid ack matching both this attempt's
    token and the expected destination directory, or `None` if no such ack
    has been written (yet, or ever) - including when the file is present
    but unreadable or does not match, which is treated identically to "not
    there yet" so a transient read hiccup never gets mistaken for failure.
    """
    try:
        contents = ack_path.read_text()
    except OSError:
        return None
    parts = contents.split("\n", 3)
    if len(parts) < 3:
        return None
    recorded_token, recorded_directory, status, *rest = parts
    if recorded_token != token:
        return None
    try:
        if Path(recorded_directory.strip()) != destination.resolve():
            return None
    except OSError:
        return None
    return (status == "ok", rest[0] if rest else "")


def _terminate(process: subprocess.Popen) -> bool:
    """Stop exactly this one spawned child - never any other process.
    Returns whether its exit was actually confirmed (not merely
    attempted) - a caller must not treat an unconfirmed stop as if the
    child were definitely gone."""
    if process.poll() is not None:
        return True
    process.terminate()
    try:
        process.wait(timeout=RELAUNCH_ACK_TERMINATE_GRACE_SECONDS)
        return True
    except subprocess.TimeoutExpired:
        process.kill()
        try:
            process.wait(timeout=RELAUNCH_ACK_TERMINATE_GRACE_SECONDS)
            return True
        except subprocess.TimeoutExpired:
            return False


def _cleanup_ack_dir(ack_dir: Path) -> None:
    with suppress(OSError):
        for item in ack_dir.iterdir():
            item.unlink()
        ack_dir.rmdir()


def _await_ack(
    process: subprocess.Popen,
    ack_path: Path,
    token: str,
    destination: Path,
    *,
    timeout: float,
) -> tuple[str, str]:
    """Polls, bounded, for `process` to either acknowledge readiness for
    `destination` or become unambiguously done trying, without acting on
    the process in any way - purely observes. Returns `(outcome, detail)`:

    - `("ok", "")` - acknowledged a successful handoff.
    - `("failed", reason)` - acknowledged a definite startup failure
      (configuration or persistence initialisation did not succeed);
      `reason` is the short explanation the child reported.
    - `("exited", "")` - the process exited without ever acknowledging
      either way.
    - `("timeout", "")` - the bound expired with the process still
      running and no acknowledgement either way - not itself a failure,
      since a child that is merely slow is never assumed to have failed.

    The acknowledgement is always checked before the exit check on every
    iteration, including the final one at/after the deadline, so a child
    that writes its ack and then happens to exit immediately afterward is
    still correctly treated as a successful handoff.
    """
    deadline = time.monotonic() + timeout
    while True:
        result = _read_ack(ack_path, token, destination)
        if result is not None:
            ok, reason = result
            return ("ok", "") if ok else ("failed", reason)
        if process.poll() is not None:
            return ("exited", "")
        if time.monotonic() >= deadline:
            return ("timeout", "")
        time.sleep(RELAUNCH_ACK_POLL_INTERVAL_SECONDS)


def _offer_previous_profile_recovery(previous: Path, *, reason: str) -> int:
    choice = QMessageBox.warning(
        None,
        "DevFlow",
        f"{reason}\n\nReopen the previous profile at:\n{previous}?",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.Yes,
    )
    if choice != QMessageBox.StandardButton.Yes:
        return 1

    ack_dir = Path(tempfile.mkdtemp(prefix="devflow-relaunch-ack-"))
    try:
        token = uuid.uuid4().hex
        ack_path = ack_dir / "ack"
        try:
            process = _spawn(previous, ack_path=ack_path, ack_token=token)
        except OSError as error:
            # The same failure that broke the destination launch could
            # just as well break this fallback one - never retried
            # further, never left to crash uncaught.
            QMessageBox.critical(
                None,
                "DevFlow",
                f"Could not reopen the previous profile either: {error}\n\n"
                f"Launch DevFlow manually for:\n{previous}",
            )
            return 1

        # Wait for the fallback's own acknowledgement too - a successful
        # Popen call alone is not evidence the previous profile actually
        # came back up, and reporting recovery as successful on that basis
        # alone would be the same false-success bug this whole mechanism
        # exists to avoid. This recovery attempt does not itself retry or
        # terminate-and-recurse on failure - it reports precisely and
        # stops, since it is already the last automatic step.
        outcome, detail = _await_ack(
            process, ack_path, token, previous, timeout=RELAUNCH_ACK_TIMEOUT_SECONDS
        )
        if outcome == "ok":
            return 0
        explanation = {
            "failed": f"also failed to start: {detail}",
            "exited": "also exited before it finished starting up",
            "timeout": "has not yet confirmed it finished starting up",
        }[outcome]
        QMessageBox.critical(
            None,
            "DevFlow",
            f"Reopening the previous profile at:\n{previous}\n\n"
            f"{explanation}.\n\n"
            "Check Activity Monitor for a DevFlow process for this profile "
            "before launching it again manually.",
        )
        return 1
    finally:
        _cleanup_ack_dir(ack_dir)


def _relaunch(destination: Path, *, previous: Path) -> int:
    """Spawn a brand new process for `destination` and wait, bounded, for
    a child-specific startup acknowledgement - not merely for evidence
    that *some* process holds the destination's instance lock, which
    would be satisfied just as well by an unrelated DevFlow instance that
    happened to already be running there. The child only writes this
    acknowledgement (see `write_relaunch_ack`) once it has itself acquired
    the destination lock and reached the ready-state boundary documented
    in `run_desktop` - destination lock acquired, persistence
    initialisation and configuration loading both actually *completed*
    (not merely dispatched), required controllers constructed, and the
    application ready for normal use. A configuration or persistence
    failure at that point is reported back as a definite, explicit
    failure (`"failed"`, below) rather than silently treated as success.

    If the bound expires: a child still starting is given a chance (it is
    never assumed to have failed merely because it is slow), but once the
    bound is reached without acknowledgement, exactly this one spawned
    child is stopped - never left running unmanaged - before the operator
    is offered an explicit, one-time choice to reopen the previous
    profile. Never retried automatically, and never silently falls
    through to an unrelated profile.
    """
    ack_dir = Path(tempfile.mkdtemp(prefix="devflow-relaunch-ack-"))
    try:
        token = uuid.uuid4().hex
        ack_path = ack_dir / "ack"
        try:
            process = _spawn(destination, ack_path=ack_path, ack_token=token)
        except OSError as error:
            return _offer_previous_profile_recovery(
                previous, reason=f"Could not start DevFlow for the new profile: {error}"
            )

        outcome, detail = _await_ack(
            process, ack_path, token, destination, timeout=RELAUNCH_ACK_TIMEOUT_SECONDS
        )

        if outcome == "ok":
            return 0
        if outcome == "failed":
            return _offer_previous_profile_recovery(
                previous,
                reason=f"DevFlow for the new profile could not start: {detail}",
            )
        if outcome == "exited":
            return _offer_previous_profile_recovery(
                previous,
                reason=(
                    "DevFlow for the new profile exited before it finished starting up."
                ),
            )

        # outcome == "timeout": still running, never acknowledged either
        # way. One final, narrow-window check immediately before stopping
        # it - minimizes (though, as with any polling scheme, can never
        # fully eliminate) the chance of stopping a child that became
        # ready a moment too late for the bounded wait above to observe.
        result = _read_ack(ack_path, token, destination)
        if result is not None:
            ok, reason = result
            if ok:
                return 0
            return _offer_previous_profile_recovery(
                previous,
                reason=f"DevFlow for the new profile could not start: {reason}",
            )

        confirmed = _terminate(process)
        if not confirmed:
            # Stopping it could not be confirmed either - offering to
            # reopen the previous profile now risks leaving it running
            # unmanaged alongside a fresh launch. Report precisely and
            # stop here rather than launch anything automatically.
            QMessageBox.critical(
                None,
                "DevFlow",
                "DevFlow for the new profile did not confirm it finished "
                "starting up, and could not be confirmed stopped either "
                f"(pid {process.pid}).\n\n"
                "Check Activity Monitor for a DevFlow process and quit it "
                f"manually, then reopen the previous profile at:\n{previous}",
            )
            return 1
        return _offer_previous_profile_recovery(
            previous,
            reason=(
                "DevFlow for the new profile did not confirm it finished "
                f"starting up within {RELAUNCH_ACK_TIMEOUT_SECONDS:.0f} "
                "seconds, so it was stopped."
            ),
        )
    finally:
        _cleanup_ack_dir(ack_dir)


async def run_desktop(
    app: DevFlowApplication,
    service: SyncService,
    tools: DeveloperTools,
    registry_path: Path,
) -> Path | None:
    directory = service.configuration_path.parent
    compose = DockerCompose()
    remote = RemoteController(
        RemoteService(
            AsyncSSHTransport(MacKeychain(keychain_service(directory))),
            compose,
            compose,
            SQLiteRemoteAudit(directory / "history.sqlite3"),
            FileMutationGuard(registry_path.parent),
        ),
        directory,
    )
    await remote.initialize()
    controller = DesktopController(service, tools, remote)
    profiles = ProfileController(registry_path, directory, controller)
    window = MainWindow(controller, profiles)
    tray = MenuBar(controller, profiles)
    # "Open DevFlow Window" is the only path to the full application; the
    # tray icon's own click/activation restores the widget instead (DEV-015:
    # the widget is primary, the full window is opened only explicitly).
    tray.open_requested.connect(window.restore)
    tray.settings_requested.connect(window.open_settings)
    tray.run_requested.connect(window.request_sync)

    state_path = directory / "widget_state.json"
    state = load_widget_state(state_path) or default_state()
    widget = CompactWidget(controller, state_path)
    widget.apply_state(state)
    widget.open_requested.connect(window.restore)
    widget.settings_requested.connect(window.open_settings)
    widget.history_requested.connect(window.open_history)
    widget.logs_requested.connect(window.open_logs)
    widget.visibility_changed.connect(tray.set_widget_visible)
    tray.widget_toggled.connect(widget.setVisible)
    tray.widget_restore_requested.connect(widget.restore)
    tray.set_widget_visible(state.visible)

    profiles.attach_confirmations(
        [*widget.confirmation_sources(), *window.confirmation_sources()]
    )
    # A profile switch flushes local widget state before shutdown begins.
    controller.profile_switch_requested.connect(widget.flush_state)

    if tray.isSystemTrayAvailable():
        tray.show()
        window.hide_on_close = True
    app.on_quit = controller.request_quit
    # A fresh launch shows the widget only; the full window stays hidden
    # until explicitly opened (tray action, widget's "Expand full app", or
    # a deep link), and `hide_on_close` keeps it available via the tray
    # once shown.
    if state.visible:
        widget.show()

    # Ready-state boundary for DEV-022's startup acknowledgement:
    # destination lock already held (by virtue of reaching this point at
    # all - see `launch()`), every service and presentation surface
    # constructed, and persistence initialisation + configuration loading
    # both actually *completed* (not merely dispatched - unlike the UI's
    # own fire-and-forget `load_configuration()` reload action). Until
    # this await resolves, `can_select`/`can_run` are already false (they
    # require `self.config` to be set), so no execution-capable action
    # (sync, remote mutation, launch) is reachable regardless of whether
    # any other process has yet learned this instance exists.
    succeeded, reason = await controller.load_configuration_and_wait()
    is_relaunch_destination = bool(os.environ.get(ACK_TOKEN_ENV))
    if is_relaunch_destination and not succeeded:
        # Configuration or persistence initialisation genuinely failed for
        # a profile-switch destination: report this back as a definite
        # failure (not a silent success, and not a slow timeout the
        # parent would have to guess at) and shut down cleanly rather
        # than sit alongside the parent's own recovery offer. An ordinary
        # cold start (no ack env vars) never takes this path - it keeps
        # today's existing behaviour of showing the in-app error banner
        # and staying open.
        write_relaunch_ack(directory, status="failed", reason=reason)
        controller.request_quit()
    else:
        write_relaunch_ack(directory, status="ok")

    try:
        await controller.stopped.wait()
    finally:
        app.on_quit = None
        tray.hide()
        widget.hide()
        window.hide()
    return controller.relaunch_target
