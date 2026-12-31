from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QMessageBox, QWidget

from devflow.application.remote import Mutation
from devflow.domain.remote import Acknowledgement, Snapshot


def service_action_text(mutation: Mutation, service: str) -> str:
    return (
        f"{mutation.target.description}\n\n"
        f"This action applies to the {service} service and its replicas."
    )


def remove_volumes_text(mutation: Mutation, snapshot: Snapshot | None = None) -> str:
    target = mutation.target
    lines = [
        target.description,
        "",
        "This matches a normal end-of-session `docker-compose down -v`: it "
        "stops and removes this client's containers, its own network, and "
        "any named volumes declared for this Compose project.",
    ]
    if snapshot is not None and snapshot.services:
        containers = (
            ", ".join(item.name for item in snapshot.instances) or "none observed"
        )
        lines.append(
            f"\nAffected services: {', '.join(snapshot.services)}\n"
            f"Observed containers: {containers}"
        )
    lines.append(
        "\nThis may permanently erase database and application data not "
        "already synced elsewhere. Only this client's own resources are "
        "affected - nothing belonging to another client on this host."
    )
    return "\n".join(lines)


def project_restart_text(mutation: Mutation) -> tuple[str, str]:
    target = mutation.target
    inventory = mutation.restart_inventory
    assert target.compose is not None and inventory is not None
    rows = [
        f"{item.name} · {item.service} · {item.state}"
        + (f" · {item.health}" if item.health else "")
        for item in inventory.instances
    ]
    preview = "\n".join(rows[:5]) if rows else "No container instances observed."
    if len(rows) > 5:
        preview += f"\n{len(rows) - 5} more in Show Details."
    services = ", ".join(inventory.services[:6]) or "None observed"
    if len(inventory.services) > 6:
        services += f" + {len(inventory.services) - 6} more in Show Details"
    details = "\n".join(
        [
            "Affected services",
            *inventory.services,
            "",
            "Observed container instances",
            *rows,
        ]
    )
    text = (
        f"Environment: {target.label}\n"
        f"SSH endpoint: {target.endpoint}\n"
        f"Compose project: {target.compose.project_name}\n\n"
        f"Affected services: {services}\n"
        f"Observed container instances ({len(rows)}):\n{preview}\n\n"
        "Existing stopped containers may be started. Restart uses the existing "
        "containers and images. Some Compose configuration changes require recreation."
    )
    return text, (details if len(rows) > 5 or len(inventory.services) > 6 else "")


def acknowledge_text(receipt: Acknowledgement) -> str:
    return (
        f"{receipt.target.description}\nOperation {receipt.operation_id}\n\n"
        "A fresh observation cannot establish whether the original command completed "
        "or is still running. Independently verify that the command has ended before "
        "acknowledging. The operation history will retain the unknown outcome."
    )


class RemoteActionDialogs:
    """Shared confirmation-dialog mechanics for any remote-action surface.

    Any presentation surface that can trigger a remote mutation (the
    Containers page, the compact widget) owns one instance, so the dialog
    construction and single-dialog-at-a-time guard live in exactly one place.
    """

    def __init__(self) -> None:
        self._dialog: QMessageBox | None = None

    @property
    def active(self) -> bool:
        return self._dialog is not None

    def confirm(
        self,
        parent: QWidget,
        title: str,
        text: str,
        action: Callable[[], None],
        *,
        details: str = "",
        confirm_label: str = "",
    ) -> None:
        if self._dialog:
            return
        dialog = QMessageBox(parent)
        self._dialog = dialog
        dialog.setWindowTitle(title)
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        if confirm_label:
            dialog.setText(title)
            dialog.setInformativeText(text)
        else:
            dialog.setText(text)
        dialog.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        if confirm_label:
            dialog.button(QMessageBox.StandardButton.Yes).setText(confirm_label)
            dialog.button(QMessageBox.StandardButton.No).setText("Cancel")
        if details:
            dialog.setDetailedText(details)
        dialog.setDefaultButton(QMessageBox.StandardButton.No)

        def finish(result: int) -> None:
            self._dialog = None
            if result == QMessageBox.StandardButton.Yes:
                action()
            dialog.deleteLater()

        dialog.finished.connect(finish)
        dialog.open()
