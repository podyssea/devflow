from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontMetrics, QResizeEvent
from PySide6.QtWidgets import (
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from devflow.persistence.profiles import ProfileEntry
from devflow.presentation.components import label, panel
from devflow.presentation.profile_controller import ProfileController

_PROFILE_ID_ROLE = Qt.ItemDataRole.UserRole

#: Beyond this many registered profiles, the list stops growing and
#: scrolls internally instead - keeps the panel from dominating the
#: Settings page for a developer who has registered many profiles, while
#: still never hiding any of them.
MAX_VISIBLE_ROWS = 6
_PATH_ELIDE_MARGIN = 20


def _elide_path(target: QLabel, text: str, width: int) -> None:
    metrics = QFontMetrics(target.font())
    target.setText(metrics.elidedText(text, Qt.TextElideMode.ElideMiddle, width))
    target.setToolTip(text)


class ProfilePanel(QWidget):
    """Profile registry management, kept deliberately separate from client
    selection: this panel never touches which client/environment is
    active within a profile, only which profile's own data directory the
    running process is pointed at."""

    def __init__(self, profiles: ProfileController) -> None:
        super().__init__()
        self._profiles = profiles
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        card, layout = panel()
        outer.addWidget(card)
        layout.addWidget(label("Profiles", name="sectionTitle"))

        self.current_label = label("", wrap=True)
        self.current_label.setObjectName("currentProfile")
        layout.addWidget(self.current_label)
        self.registry_notice = label("", role="warning", wrap=True)
        self.registry_notice.hide()
        layout.addWidget(self.registry_notice)

        self.list = QListWidget()
        self.list.setAccessibleName("Registered profiles")
        self.list.itemSelectionChanged.connect(self._refresh_buttons)
        layout.addWidget(self.list)
        self.empty_state = label(
            "No profiles registered yet. Use “Register existing "
            "directory…” below to add one.",
            role="muted",
            wrap=True,
        )
        self.empty_state.hide()
        layout.addWidget(self.empty_state)

        self._path_labels: list[tuple[QLabel, str]] = []

        # Two rows, grouped by what they act on, rather than one row of five
        # buttons - five side by side overflow the Settings page's content
        # width at the supported minimum window size, which is what forced
        # the horizontal scrollbar; grouping also reads as a clearer
        # hierarchy (manage the registry entry, then its startup
        # preference) ahead of the single full-width primary action below.
        registry_actions = QHBoxLayout()
        registry_actions.setSpacing(8)
        self.register_button = QPushButton("Register existing directory…")
        self.register_button.clicked.connect(self._register)
        self.rename_button = QPushButton("Rename…")
        self.rename_button.clicked.connect(self._rename)
        self.remove_button = QPushButton("Remove registration…")
        self.remove_button.clicked.connect(self._remove)
        for button in (self.register_button, self.rename_button, self.remove_button):
            registry_actions.addWidget(button)
        registry_actions.addStretch()
        layout.addLayout(registry_actions)

        preference_actions = QHBoxLayout()
        preference_actions.setSpacing(8)
        self.prefer_button = QPushButton("Set preferred")
        self.prefer_button.clicked.connect(self._set_preferred)
        self.clear_prefer_button = QPushButton("Clear preferred")
        self.clear_prefer_button.clicked.connect(self._clear_preferred)
        for button in (self.prefer_button, self.clear_prefer_button):
            preference_actions.addWidget(button)
        preference_actions.addStretch()
        layout.addLayout(preference_actions)

        self.switch_button = QPushButton("Switch to this profile…")
        self.switch_button.setObjectName("primary")
        self.switch_button.clicked.connect(self._switch)
        layout.addWidget(self.switch_button)

        profiles.changed.connect(self.refresh)
        self.refresh()

    # ---- rendering -------------------------------------------------------

    def refresh(self) -> None:
        profiles = self._profiles
        current = profiles.current_entry
        if current is not None:
            current_text = f"Current profile: {current.display_name}"
        else:
            current_text = "Current profile: not registered"
        current_text += f"\n{profiles.current_directory}"
        self.current_label.setText(current_text)

        self.registry_notice.setText(profiles.registry_message)
        self.registry_notice.setVisible(bool(profiles.registry_message))

        selected_id = self._selected_id()
        self.list.clear()
        self._path_labels = []
        preferred_id = profiles.registry.preferred_profile_id
        for entry in profiles.registry.profiles:
            is_current = entry.data_directory == profiles.current_directory
            is_preferred = entry.id == preferred_id
            is_missing = not entry.data_directory.is_dir()
            item = QListWidgetItem()
            item.setData(_PROFILE_ID_ROLE, entry.id)
            item.setToolTip(str(entry.data_directory))
            self.list.addItem(item)
            row = self._build_row(
                entry,
                is_current=is_current,
                is_preferred=is_preferred,
                is_missing=is_missing,
            )
            item.setSizeHint(row.sizeHint())
            self.list.setItemWidget(item, row)
            if entry.id == selected_id:
                item.setSelected(True)
        self._update_list_sizing()
        self._refresh_buttons()

    def _build_row(
        self,
        entry: ProfileEntry,
        *,
        is_current: bool,
        is_preferred: bool,
        is_missing: bool,
    ) -> QWidget:
        row = QWidget()
        row_layout = QVBoxLayout(row)
        row_layout.setContentsMargins(6, 4, 6, 4)
        row_layout.setSpacing(2)

        name_row = QHBoxLayout()
        name_row.setSpacing(6)
        name_row.addWidget(label(entry.display_name))
        # Current/preferred/missing are always spelled out in text, not
        # just a tag color - color is an accelerator for a sighted user
        # scanning the list, never the only signal.
        if is_current:
            name_row.addWidget(label("CURRENT", role="success", name="profileTag"))
        if is_preferred:
            name_row.addWidget(label("PREFERRED", role="active", name="profileTag"))
        if is_missing:
            name_row.addWidget(label("MISSING", role="alert", name="profileTag"))
        name_row.addStretch()
        row_layout.addLayout(name_row)

        path_text = str(entry.data_directory)
        path_label = label(path_text, role="muted")
        path_label.setToolTip(path_text)
        # The path is elided to the list's current width in
        # `_update_elided_paths` - its own, possibly very long, unwrapped
        # text must never inflate the row's (and so the list's) preferred
        # width, which is exactly what causes an unwanted horizontal
        # scrollbar when a path has no convenient wrap/break points.
        path_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        path_label.setMinimumWidth(0)
        row_layout.addWidget(path_label)
        self._path_labels.append((path_label, path_text))
        return row

    def _update_list_sizing(self) -> None:
        count = self.list.count()
        self.list.setVisible(count > 0)
        self.empty_state.setVisible(count == 0)
        if count:
            row_height = self.list.sizeHintForRow(0)
            frame = 2 * self.list.frameWidth()
            visible_rows = min(count, MAX_VISIBLE_ROWS)
            self.list.setFixedHeight(row_height * visible_rows + frame + 2)
        self._update_elided_paths()

    def _update_elided_paths(self) -> None:
        width = max(self.list.viewport().width() - _PATH_ELIDE_MARGIN, 60)
        for path_label, full_text in self._path_labels:
            _elide_path(path_label, full_text, width)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self._update_elided_paths()

    def _selected_id(self) -> str | None:
        items = self.list.selectedItems()
        return items[0].data(_PROFILE_ID_ROLE) if items else None

    def _refresh_buttons(self) -> None:
        profiles = self._profiles
        selected_id = self._selected_id()
        entry = profiles.registry.find(selected_id) if selected_id else None
        has_selection = entry is not None
        self.rename_button.setEnabled(has_selection)
        self.remove_button.setEnabled(has_selection)
        is_current = bool(entry and entry.data_directory == profiles.current_directory)
        is_preferred = bool(
            entry and entry.id == profiles.registry.preferred_profile_id
        )
        self.prefer_button.setEnabled(has_selection and not is_preferred)
        self.clear_prefer_button.setEnabled(
            profiles.registry.preferred_profile_id is not None
        )
        blockers = profiles.switch_blockers() if has_selection else []
        can_switch = has_selection and not is_current and not blockers
        self.switch_button.setEnabled(can_switch)
        if is_current:
            self.switch_button.setToolTip("This is already the active profile.")
        elif blockers:
            self.switch_button.setToolTip(blockers[0])
        else:
            self.switch_button.setToolTip("")

    # ---- actions -----------------------------------------------------------

    def _register(self) -> None:
        directory = QFileDialog.getExistingDirectory(
            self, "Register an existing DevFlow profile directory"
        )
        if not directory:
            return
        name, ok = QInputDialog.getText(
            self, "Register profile", "Display name for this profile:"
        )
        if not ok or not name.strip():
            return
        error = self._profiles.register(Path(directory), name.strip())
        if error:
            QMessageBox.warning(self, "Could not register profile", error)

    def _rename(self) -> None:
        selected_id = self._selected_id()
        if selected_id is None:
            return
        entry = self._profiles.registry.find(selected_id)
        if entry is None:
            return
        name, ok = QInputDialog.getText(
            self, "Rename profile", "New display name:", text=entry.display_name
        )
        if not ok or not name.strip():
            return
        error = self._profiles.rename(selected_id, name.strip())
        if error:
            QMessageBox.warning(self, "Could not rename profile", error)

    def _remove(self) -> None:
        selected_id = self._selected_id()
        if selected_id is None:
            return
        entry = self._profiles.registry.find(selected_id)
        if entry is None:
            return
        was_preferred = selected_id == self._profiles.registry.preferred_profile_id
        warning = (
            "\n\nThis is currently your preferred profile - after removing "
            "it, DevFlow will start at its original default location "
            "until you choose another."
            if was_preferred
            else ""
        )
        choice = QMessageBox.question(
            self,
            "Remove profile registration?",
            f"Remove '{entry.display_name}' from the registry?\n\n"
            f"Its data directory ({entry.data_directory}) and contents "
            f"are not affected.{warning}",
        )
        if choice != QMessageBox.StandardButton.Yes:
            return
        error = self._profiles.remove(selected_id)
        if error:
            QMessageBox.warning(self, "Could not remove profile", error)

    def _set_preferred(self) -> None:
        selected_id = self._selected_id()
        if selected_id is None:
            return
        error = self._profiles.set_preferred(selected_id)
        if error:
            QMessageBox.warning(self, "Could not set preferred profile", error)

    def _clear_preferred(self) -> None:
        error = self._profiles.set_preferred(None)
        if error:
            QMessageBox.warning(self, "Could not clear preferred profile", error)

    def _switch(self) -> None:
        selected_id = self._selected_id()
        if selected_id is None:
            return
        entry = self._profiles.registry.find(selected_id)
        if entry is None:
            return
        confirm_and_switch(self, self._profiles, entry)


def confirm_and_switch(
    parent: QWidget | None, profiles: ProfileController, entry: ProfileEntry
) -> None:
    """Shared confirm-then-switch flow for every surface that can trigger
    a profile switch (Settings panel, menu bar submenu) - so the wording
    and error handling live in exactly one place."""
    choice = QMessageBox.question(
        parent,
        "Switch profile?",
        f"DevFlow will shut down and relaunch using '{entry.display_name}'.\n\n"
        "Any active sync or remote operation must finish first.",
    )
    if choice != QMessageBox.StandardButton.Yes:
        return
    error = profiles.request_switch(entry.id)
    if error:
        QMessageBox.warning(parent, "Could not switch profile", error)
