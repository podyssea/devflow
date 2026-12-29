from PySide6.QtCore import QSignalBlocker, Qt, QUrl
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFontDatabase,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
)
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from devflow.application.remote import Mutation
from devflow.domain.remote import ConnectionState, ContainerAction, OperationStatus
from devflow.presentation.components import label, page, panel
from devflow.presentation.remote_controller import RemoteController


def container_action_reason(remote: RemoteController) -> str:
    """Explain why container actions are unavailable, or "" if available."""
    target = remote.target
    if target is None:
        return "No remote environment is configured for this client."
    if remote.closing:
        return "DevFlow is shutting down."
    if remote.service.audit_error:
        return f"Blocked: {remote.service.audit_error}"
    if remote.service.unresolved(target):
        return (
            "Blocked by an unresolved unknown outcome. "
            "Acknowledge it before running another action."
        )
    if remote.service.active:
        return "A remote operation is already in progress for this target."
    if remote.reading:
        return "Refreshing container status…"
    snapshot = remote.service.snapshots.get(target)
    if snapshot is None:
        return "Connect and refresh container status before running an action."
    if remote.service.freshness(target) != "Current":
        return "Container status is stale. Refresh before running an action."
    return ""


def wrap_page(owner: QWidget, title: str) -> QVBoxLayout:
    root, content = page(title)
    outer = QVBoxLayout(owner)
    outer.setContentsMargins(0, 0, 0, 0)
    outer.addWidget(root)
    return content


class ContainersPage(QWidget):
    def __init__(self, remote: RemoteController) -> None:
        super().__init__()
        self.remote = remote
        self._dialog: QMessageBox | None = None
        self._rendered = None
        content = wrap_page(self, "Containers")
        card, body = panel()
        self.target = label("", name="sectionTitle", wrap=True)
        self.summary = label("", role="muted", wrap=True)
        self.message = label("", role="alert", wrap=True)
        self.message.hide()
        for widget in (self.target, self.summary, self.message):
            body.addWidget(widget)

        actions = QHBoxLayout()
        self.connect_button = QPushButton("Connect & refresh")
        self.connect_button.clicked.connect(remote.refresh)
        self.disconnect_button = QPushButton("Disconnect")
        self.disconnect_button.clicked.connect(remote.disconnect)
        self.browser_button = QPushButton("Open management")
        self.browser_button.clicked.connect(self._open_management)
        for button in (
            self.connect_button,
            self.disconnect_button,
            self.browser_button,
        ):
            actions.addWidget(button)
        actions.addStretch()
        body.addLayout(actions)
        content.addWidget(card)

        services, grid = panel()
        grid.addWidget(label("Compose services", name="sectionTitle"))
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(("Service", "Container", "State / Health"))
        for index in range(3):
            self.table.horizontalHeader().setSectionResizeMode(
                index, QHeaderView.ResizeMode.Stretch
            )
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setAccessibleName("Compose services and container instances")
        self.table.itemSelectionChanged.connect(self.update_view)
        grid.addWidget(self.table, 1)
        self.scope = label(
            "Select a container row to choose its Compose service.",
            role="muted",
            wrap=True,
        )
        grid.addWidget(self.scope)
        self.action_reason = label("", role="muted", wrap=True)
        self.action_reason.hide()
        grid.addWidget(self.action_reason)
        service_actions = QHBoxLayout()
        project_actions = QHBoxLayout()
        self._service_buttons: list[QPushButton] = []
        self._project_buttons: list[QPushButton] = []
        for action in (
            ContainerAction.START,
            ContainerAction.STOP,
            ContainerAction.RESTART,
        ):
            button = QPushButton(f"{action.value} service")
            button.clicked.connect(
                lambda _checked=False, action=action: self._request(
                    action, service=True
                )
            )
            self._service_buttons.append(button)
            service_actions.addWidget(button)
        for action in (ContainerAction.START, ContainerAction.STOP):
            button = QPushButton(f"{action.value} project")
            button.clicked.connect(
                lambda _checked=False, action=action: self._request(action)
            )
            self._project_buttons.append(button)
            project_actions.addWidget(button)
        self.restart_project = QPushButton("Restart project…")
        self.restart_project.clicked.connect(
            lambda: self._request(ContainerAction.RESTART_PROJECT)
        )
        self._project_buttons.append(self.restart_project)
        project_actions.addWidget(self.restart_project)
        service_actions.addStretch()
        self.remove = QPushButton("Remove project volumes…")
        self.remove.clicked.connect(
            lambda: self._request(ContainerAction.REMOVE_VOLUMES)
        )
        project_actions.addWidget(self.remove)
        self.ack = QPushButton("Acknowledge unknown outcome…")
        self.ack.clicked.connect(self._acknowledge)
        project_actions.addWidget(self.ack)
        project_actions.addStretch()
        grid.addLayout(service_actions)
        grid.addLayout(project_actions)
        content.addWidget(services, 1)
        remote.changed.connect(self.update_view)
        self.update_view()

    def _selected_service(self) -> str | None:
        item = self.table.item(self.table.currentRow(), 0)
        return item.text() if item is not None and self.table.selectedItems() else None

    def _open_management(self) -> None:
        if self.remote.management_url and not QDesktopServices.openUrl(
            QUrl(self.remote.management_url)
        ):
            self.remote.message = "Could not open the configured management URL."
            self.remote.changed.emit()

    def _request(self, action: ContainerAction, *, service: bool = False) -> None:
        name = self._selected_service() if service else None
        if service and not name:
            return
        mutation = self.remote.prepare(action, name)
        if mutation is None:
            return
        if action is ContainerAction.RESTART_PROJECT:
            self._confirm_project_restart(mutation)
            return
        if name is not None:
            self._confirm(
                f"{action.value} Compose service {name}?",
                f"{mutation.target.description}\n\n"
                f"This action applies to the {name} service and its replicas.",
                lambda: self.remote.start(mutation),
            )
            return
        if action is not ContainerAction.REMOVE_VOLUMES:
            self.remote.start(mutation)
            return
        target = mutation.target
        self._confirm(
            "Remove Compose project volumes?",
            f"{target.description}\n\nThis may permanently erase database and application data.",
            lambda: self.remote.start(mutation, confirmed=True),
        )

    def _confirm_project_restart(self, mutation: Mutation) -> None:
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
        self._confirm(
            "Restart Compose project?",
            f"Environment: {target.label}\n"
            f"SSH endpoint: {target.endpoint}\n"
            f"Compose project: {target.compose.project_name}\n\n"
            f"Affected services: {services}\n"
            f"Observed container instances ({len(rows)}):\n{preview}\n\n"
            "Existing stopped containers may be started. Restart uses the existing "
            "containers and images. Some Compose configuration changes require recreation.",
            lambda: self.remote.start(mutation, confirmed=True),
            details=details if len(rows) > 5 or len(inventory.services) > 6 else "",
            confirm_label="Restart project",
        )

    def _acknowledge(self) -> None:
        receipt = self.remote.prepare_acknowledgement()
        if receipt is not None:
            self._confirm(
                "Acknowledge unknown outcome?",
                f"{receipt.target.description}\nOperation {receipt.operation_id}\n\n"
                "A fresh observation cannot establish whether the original command completed or is still running. "
                "Independently verify that the command has ended before acknowledging. "
                "The operation history will retain the unknown outcome.",
                lambda: self.remote.acknowledge(receipt),
            )

    def _confirm(
        self,
        title: str,
        text: str,
        action,
        *,
        details: str = "",
        confirm_label: str = "",
    ) -> None:
        if self._dialog:
            return
        dialog = QMessageBox(self)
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

        def finished(result: int) -> None:
            self._dialog = None
            if result == QMessageBox.StandardButton.Yes:
                action()
            dialog.deleteLater()

        dialog.finished.connect(finished)
        dialog.open()

    def update_view(self) -> None:
        remote = self.remote
        target = remote.target
        state = remote.state
        snapshot = remote.service.snapshots.get(target)
        freshness = remote.service.freshness(target) if target else "Unavailable"
        self.target.setText(
            target.description if target else "No SSH target configured"
        )
        if snapshot:
            running = {
                item.service for item in snapshot.instances if item.state == "running"
            }
            stopped = set(snapshot.services) - running
            unhealthy = {
                item.service
                for item in snapshot.instances
                if item.health == "unhealthy"
            }
            health = (
                f" · {len(unhealthy)} unhealthy"
                if any(item.health for item in snapshot.instances)
                else ""
            )
            seen = snapshot.observed_at.astimezone().strftime("%H:%M:%S")
            self.summary.setText(
                f"SSH {state.value.lower()} · {freshness} · Last refreshed {seen} · "
                f"Service counts: {len(running)} running · {len(stopped)} with no running replicas{health}"
            )
        else:
            self.summary.setText(f"SSH {state.value.lower()} · Status unavailable")
        message = remote.service.audit_error or remote.message
        self.message.setText(message)
        self.message.setVisible(bool(message))
        self.connect_button.setEnabled(
            bool(target and not remote.reading and not remote.closing)
        )
        self.connect_button.setText(
            "Refresh status"
            if state is ConnectionState.CONNECTED
            else "Connect & refresh"
        )
        self.connect_button.setToolTip(
            "" if target else "No remote environment is configured for this client."
        )
        self.disconnect_button.setEnabled(
            bool(
                target
                and (state is not ConnectionState.DISCONNECTED or remote.reading)
                and not remote.service.active
            )
        )
        self.disconnect_button.setToolTip(
            "A remote operation is active for this target."
            if target and remote.service.active
            else ""
        )
        self.browser_button.setEnabled(bool(remote.management_url))
        self.browser_button.setToolTip(
            "" if remote.management_url else "No management URL is configured."
        )
        if (target, snapshot) != self._rendered:
            selected = (
                self._selected_service()
                if self._rendered and self._rendered[0] == target
                else None
            )
            self._rendered = target, snapshot
            self.table.setSortingEnabled(False)
            rows = []
            if snapshot:
                indexed = {}
                for instance in snapshot.instances:
                    indexed.setdefault(instance.service, []).append(instance)
                for name in snapshot.services:
                    instances = indexed.get(name, ())
                    rows.extend(
                        (name, item.name, f"{item.state} / {item.health or '—'}")
                        for item in instances
                    )
                    if not instances:
                        rows.append((name, "—", "No containers"))
            with QSignalBlocker(self.table):
                self.table.clearSelection()
                self.table.setRowCount(len(rows))
                for row, values in enumerate(rows):
                    for column, value in enumerate(values):
                        self.table.setItem(row, column, QTableWidgetItem(value))
                for row, (name, *_rest) in enumerate(rows):
                    if name == selected:
                        self.table.selectRow(row)
                        break
        unresolved = remote.service.unresolved(target) if target else None
        selected = self._selected_service()
        self.scope.setText(
            f"Service actions affect {selected} and its replicas · {target.description}"
            if selected and target
            else "Select a container row to choose its Compose service."
        )
        enabled = bool(
            target
            and snapshot
            and freshness == "Current"
            and not unresolved
            and not remote.service.audit_error
            and not remote.service.active
            and not remote.closing
            and not remote.reading
        )
        reason = container_action_reason(remote)
        action_tooltip = reason or (
            "" if selected else "Select a container row to choose its Compose service."
        )
        for button in self._project_buttons:
            button.setEnabled(enabled)
            button.setToolTip(reason)
        for button in self._service_buttons:
            button.setEnabled(enabled and bool(selected))
            button.setToolTip(action_tooltip)
        self.action_reason.setText(reason)
        self.action_reason.setVisible(bool(reason))
        volume = bool(target and target.compose and target.compose.allow_volume_removal)
        self.remove.setVisible(volume)
        self.remove.setEnabled(enabled and volume)
        self.ack.setVisible(bool(unresolved))
        self.ack.setEnabled(freshness == "Current" and not remote.service.audit_error)


class LogHighlighter(QSyntaxHighlighter):
    def highlightBlock(self, text: str) -> None:
        for severity, color in (
            ("[ERROR]", "#ed806f"),
            ("[CRITICAL]", "#ed806f"),
            ("[WARN", "#e7bb67"),
        ):
            if severity in text[:95]:
                style = QTextCharFormat()
                style.setForeground(QColor(color))
                self.setFormat(0, len(text), style)
                return


class LogsPage(QWidget):
    def __init__(self, remote: RemoteController) -> None:
        super().__init__()
        self.remote = remote
        self._services: tuple[str, ...] = ()
        self._rendered = None
        self._traces = ()
        content = wrap_page(self, "Logs")
        card, body = panel()
        self.target = label("", name="sectionTitle", wrap=True)
        body.addWidget(self.target)
        tools = QHBoxLayout()
        self.services = QComboBox()
        self.services.setAccessibleName("Compose log scope")
        self.services.currentIndexChanged.connect(self._select_scope)
        self.start = QPushButton("Start stream")
        self.stop = QPushButton("Stop stream")
        self.clear = QPushButton("Clear local")
        self.copy = QPushButton("Copy selection")
        self.follow = QCheckBox("Auto-scroll")
        self.follow.setChecked(True)
        for widget in (
            self.services,
            self.start,
            self.stop,
            self.clear,
            self.copy,
            self.follow,
        ):
            tools.addWidget(widget)
        tools.addStretch()
        body.addLayout(tools)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search buffered output")
        self.search.setAccessibleName("Search buffered logs")
        self.search.textChanged.connect(self.update_view)
        body.addWidget(self.search)
        self.notice = label("", role="muted", wrap=True)
        body.addWidget(self.notice)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setObjectName("console")
        self.output.setFont(
            QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont)
        )
        self.output.setAccessibleName("Redacted remote logs")
        self._highlighter = LogHighlighter(self.output.document())
        body.addWidget(self.output, 1)
        content.addWidget(card, 2)

        errors, detail = panel()
        self.exceptions = QComboBox()
        self.exceptions.setAccessibleName("Detected Python exceptions")
        detail.addWidget(label("Python tracebacks", name="sectionTitle"))
        detail.addWidget(self.exceptions)
        self.trace = QPlainTextEdit()
        self.trace.setReadOnly(True)
        self.trace.setObjectName("console")
        self.trace.setAccessibleName("Python traceback details")
        detail.addWidget(self.trace, 1)
        content.addWidget(errors, 1)
        self.start.clicked.connect(remote.start_logs)
        self.stop.clicked.connect(lambda: remote.stop_logs())
        self.copy.clicked.connect(self.output.copy)
        self.clear.clicked.connect(self._clear)
        self.exceptions.currentIndexChanged.connect(self._show_trace)
        remote.changed.connect(self.update_view)
        self.update_view()

    def _select_scope(self, index: int) -> None:
        self.remote.select_log_service(self.services.itemData(index))
        self.update_view()

    def _clear(self) -> None:
        if self.remote.log:
            self.remote.log.buffer.clear()
        self.update_view()

    def _show_trace(self, index: int) -> None:
        if index < 0 or index >= len(self._traces):
            self.trace.clear()
            return
        item = self._traces[index]
        frames = [
            f"{frame.file}:{frame.line} {frame.function}" for frame in item.frames
        ]
        text = "\n".join([*item.exceptions, "", *frames, "", *item.context])
        self.trace.setPlainText(text)

    def update_view(self) -> None:
        remote = self.remote
        self.target.setText(
            remote.target.description if remote.target else "No SSH target configured"
        )
        snapshot = remote.service.snapshots.get(remote.target)
        services = snapshot.services if snapshot else ()
        if self._services != services or (
            services and self.services.currentData() != remote.log_service
        ):
            self._services = services
            with QSignalBlocker(self.services):
                self.services.clear()
                if services:
                    self.services.addItem("All services", None)
                for service in services:
                    self.services.addItem(service, service)
                index = self.services.findData(remote.log_service)
                if index >= 0:
                    self.services.setCurrentIndex(index)
            remote.select_log_service(self.services.currentData())
        sub = remote.log
        streaming = bool(sub and sub.active)
        self.start.setEnabled(
            bool(
                services and remote.state is ConnectionState.CONNECTED and not streaming
            )
        )
        if streaming:
            start_reason = "A log stream is already active."
        elif not services:
            start_reason = "Connect and refresh Compose status before streaming logs."
        elif remote.state is not ConnectionState.CONNECTED:
            start_reason = "Connect to SSH before streaming logs."
        else:
            start_reason = ""
        self.start.setToolTip(start_reason)
        self.stop.setEnabled(streaming)
        buffer = sub.buffer if sub else None
        search = self.search.text().casefold()
        identity = (buffer, buffer.revision if buffer else -1, search)
        if identity != self._rendered:
            self._rendered = identity
            cursor = self.output.textCursor()
            anchor, position = cursor.anchor(), cursor.position()
            scroll = self.output.verticalScrollBar().value()
            lines = []
            for item in buffer.records if buffer else ():
                severity = f"[{item.severity}]" if item.severity else ""
                line = " ".join(
                    part
                    for part in (item.timestamp, item.source, severity, item.text)
                    if part
                )
                if search in line.casefold():
                    lines.append(line)
            self.output.setPlainText("\n".join(lines))
            if self.follow.isChecked() and anchor == position:
                self.output.moveCursor(QTextCursor.MoveOperation.End)
            elif not (buffer and buffer.discarded):
                cursor = self.output.textCursor()
                last = self.output.document().characterCount() - 1
                cursor.setPosition(min(anchor, last))
                cursor.setPosition(min(position, last), QTextCursor.MoveMode.KeepAnchor)
                self.output.setTextCursor(cursor)
                self.output.verticalScrollBar().setValue(scroll)
        note = (
            sub.message
            if sub
            else remote.message
            or "Choose All services or follow an individual service."
        )
        if buffer and buffer.discarded:
            note += f" · {buffer.discarded:,} older buffered lines discarded"
        self.notice.setText(note)
        traces = tuple(reversed(buffer.parser.detected)) if buffer else ()
        if traces != self._traces:
            index = self.exceptions.currentIndex()
            previous = self._traces[index] if 0 <= index < len(self._traces) else None
            self._traces = traces
            with QSignalBlocker(self.exceptions):
                self.exceptions.clear()
                self.exceptions.addItems(
                    [f"{item.source} · {item.exceptions[-1][:120]}" for item in traces]
                )
                self.exceptions.setCurrentIndex(
                    traces.index(previous) if previous in traces else 0
                )
            self._show_trace(self.exceptions.currentIndex())


def operation_text(remote: RemoteController) -> str:
    operation = remote.service.latest_operation
    if operation is None:
        return ""
    item = operation.mutation
    status = (
        "Cancelling observation…"
        if operation.cancelling and operation.status is OperationStatus.RUNNING
        else operation.status.value
    )
    if (
        item.action is ContainerAction.RESTART_PROJECT
        and operation.status is OperationStatus.COMPLETED
    ):
        status = "Restart command completed"
        if operation.restart_status_verified is True:
            status += " · Container status refreshed"
        elif operation.restart_status_verified is None:
            status += " · Refreshing container status"
        else:
            status += " · Container status unverified"
    service = f" · {item.service}" if item.service else ""
    message = f" · {operation.diagnostic}" if operation.diagnostic else ""
    return (
        f"{item.action.value}{service} · {item.target.description} · {status}{message}"
    )
