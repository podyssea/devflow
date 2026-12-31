from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox, QWidget

from devflow.application.sync import SyncTarget
from devflow.presentation.controller import DesktopController


def sync_confirmation_text(controller: DesktopController, target: SyncTarget) -> str:
    """The client, local working directory and remote host this
    destructive sync affects - so confirming it is an informed decision,
    not just naming the workflow.

    Deliberately does NOT show `target.compose.directory`: that is the
    separate directory Compose lifecycle operations use, not where this
    sync's own command actually sends anything - DevFlow treats the
    configured command as an opaque script and has no field for its real
    remote destination (e.g. the path rsync targets inside it). The two
    can coincide for one client's layout and still differ for another's;
    showing the Compose directory here would assert a destination
    DevFlow cannot actually verify."""
    command = target.workflow.step.command
    directory = command.directory_relative_to(controller.sync.configuration_path.parent)
    lines = [
        f"Run {target.workflow.name} for {controller.target_label}?",
        f"Working directory: {directory}",
    ]
    if target.ssh is not None:
        lines.append(f"Remote host: {target.ssh.username}@{target.ssh.hostname}")
    return "\n".join(lines)


class SyncConfirmation:
    """Shared destructive-sync confirmation flow.

    Any presentation surface that can trigger a sync (the full window, the
    compact widget) owns one instance and calls `request`, so the
    destructive/non-destructive branching and confirmation wording live in
    exactly one place rather than being re-implemented per surface.
    """

    def __init__(self) -> None:
        self._dialog: QMessageBox | None = None

    @property
    def active(self) -> bool:
        return self._dialog is not None

    def request(self, controller: DesktopController, parent: QWidget) -> None:
        target = controller.sync_target()
        if target is None or self._dialog is not None:
            return
        if not target.workflow.destructive:
            controller.start_sync(target)
            return

        dialog = QMessageBox(parent)
        self._dialog = dialog
        dialog.setWindowTitle("Confirm destructive sync")
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(sync_confirmation_text(controller, target))
        dialog.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        dialog.setDefaultButton(QMessageBox.StandardButton.No)

        def finish(result: int) -> None:
            self._dialog = None
            if result == QMessageBox.StandardButton.Yes:
                controller.start_sync(target, confirmed=True)
            dialog.deleteLater()

        dialog.finished.connect(finish)
        dialog.open()
