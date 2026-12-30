from pathlib import Path

from PySide6.QtWidgets import QComboBox, QDialog, QDialogButtonBox, QLabel, QVBoxLayout

from devflow.persistence.location import StartupResolution, default_data_directory
from devflow.persistence.profiles import ProfileRegistry


def choose_recovery_directory(
    resolution: StartupResolution, registry: ProfileRegistry
) -> Path | None:
    """Either a preferred profile was configured but could not be opened
    as-is, or the registry file itself could not be read at all (in which
    case `registry` is empty - we cannot tell what, if anything, was
    registered). Either way, blocks startup with an explicit choice rather
    than silently falling back to an unrelated client configuration: open
    another registered profile (if any are known), open the plain default
    location, or cancel entirely (quit without opening anything).
    """
    dialog = QDialog(None)
    dialog.setWindowTitle(
        "DevFlow — Profile Registry Unreadable"
        if resolution.tier == "registry-broken"
        else "DevFlow — Preferred Profile Unavailable"
    )
    dialog.setModal(True)
    layout = QVBoxLayout(dialog)

    reason = resolution.broken_reason or "it could not be opened."
    if resolution.tier == "registry-broken":
        message_text = f"DevFlow could not read the profile registry: {reason}"
    else:
        name = (
            resolution.broken_entry.display_name
            if resolution.broken_entry
            else "profile"
        )
        message_text = (
            f"DevFlow could not open your preferred profile ('{name}'): {reason}"
        )
    message = QLabel(f"{message_text}\n\nChoose how to continue.")
    message.setWordWrap(True)
    layout.addWidget(message)

    options = QComboBox()
    options.addItem("Default location (unconfigured)", default_data_directory())
    broken_id = resolution.broken_entry.id if resolution.broken_entry else None
    for entry in registry.profiles:
        if entry.id == broken_id:
            continue
        options.addItem(entry.display_name, entry.data_directory)
    layout.addWidget(options)

    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Open | QDialogButtonBox.StandardButton.Cancel
    )
    buttons.button(QDialogButtonBox.StandardButton.Open).setText(
        "Open selected profile"
    )
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addWidget(buttons)

    if dialog.exec() == QDialog.DialogCode.Accepted:
        return Path(options.currentData())
    return None
