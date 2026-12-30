import asyncio
from collections.abc import Coroutine
from pathlib import Path
from time import monotonic
from typing import Any

from PySide6.QtCore import QObject, QTimer, Signal

from devflow.application.remote import LogSubscription, Mutation, RemoteService
from devflow.domain.configuration import Configuration, Environment, Project
from devflow.domain.remote import (
    Acknowledgement,
    ConnectionState,
    ContainerAction,
    RemoteTarget,
)
from devflow.integrations.remote_contracts import RemoteError


class RemoteController(QObject):
    changed = Signal()

    def __init__(self, service: RemoteService, base: Path) -> None:
        super().__init__()
        self.service = service
        self.base = base
        self.target: RemoteTarget | None = None
        self.management_url: str | None = None
        self.message = ""
        self.log_service: str | None = None
        self.log: LogSubscription | None = None
        self.closing = False
        # Set by ProfileController once a profile switch has begun (and
        # recheck-cleared if it has to back out) - blocks new mutations
        # from this point on, same as `closing` does once shutdown starts.
        self.switching = False
        self._tasks: set[asyncio.Task[None]] = set()
        self._reads: dict[RemoteTarget, asyncio.Task[None]] = {}
        self._monitor: set[RemoteTarget] = set()
        self._attempted: set[RemoteTarget] = set()
        self._next_refresh = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(200)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    def _spawn(self, job: Coroutine[Any, Any, None]) -> asyncio.Task[None]:
        task = asyncio.create_task(job)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def initialize(self) -> None:
        await self.service.initialize()

    def select(
        self,
        config: Configuration | None,
        project: Project | None,
        environment: Environment | None,
    ) -> None:
        if self.closing:
            return
        targets: dict[tuple[str, str], RemoteTarget] = {}
        path_error = ""
        for item in config.projects if config else ():
            for env in item.environments:
                if env.ssh:
                    try:
                        ssh = env.ssh.resolve(self.base)
                    except (OSError, RuntimeError):
                        path_error = "Could not resolve a configured SSH file path."
                        continue
                    targets[item.id, env.id] = RemoteTarget(
                        item.id,
                        env.id,
                        f"{item.name} / {env.name}",
                        ssh,
                        env.compose,
                        env.logs,
                    )
        valid = set(targets.values())
        self._monitor.intersection_update(valid)
        self._attempted.intersection_update(valid)
        for target, task in tuple(self._reads.items()):
            if target not in valid:
                task.cancel()
        for ssh in self.service.configure(valid):
            self._spawn(self.service.transport.disconnect(ssh))
        target = (
            targets.get((project.id, environment.id))
            if project and environment
            else None
        )
        if target != self.target:
            self.stop_logs(clear=True)
            self.log_service = None
            self.message = ""
        self.target = target
        if path_error and target is None:
            self.message = path_error
        self.management_url = environment.management_url if environment else None
        self.changed.emit()

    @property
    def state(self) -> ConnectionState:
        return (
            self.service.state(self.target)
            if self.target
            else ConnectionState.DISCONNECTED
        )

    @property
    def reading(self) -> bool:
        return self.target in self._reads

    def refresh(self) -> None:
        if self.target and not self.closing:
            self._attempted.discard(self.target)
            self._monitor.add(self.target)
            self._read(self.target, reconnect=False)

    def _read(self, target: RemoteTarget, *, reconnect: bool) -> None:
        if target in self._reads or self.closing:
            return

        async def read() -> None:
            try:
                if reconnect:
                    await self.service.restore_monitoring(target)
                else:
                    await self.service.refresh(target)
                self._attempted.discard(target)
                if self.target == target:
                    self.message = ""
            except RemoteError as error:
                if not error.transient:
                    self._monitor.discard(target)
                if self.target == target:
                    self.message = str(error)
            finally:
                self._reads.pop(target, None)
                self._next_refresh = monotonic() + 15
                self.changed.emit()

        self._reads[target] = self._spawn(read())
        self.changed.emit()

    def disconnect(self) -> None:
        target = self.target
        if target is None or self.closing:
            return
        self._monitor = {item for item in self._monitor if item.ssh != target.ssh}
        self.stop_logs()
        pending = []
        for item, task in tuple(self._reads.items()):
            if item.ssh == target.ssh:
                task.cancel()
                pending.append(task)

        async def close() -> None:
            await asyncio.gather(*pending, return_exceptions=True)
            await self.service.disconnect(target)
            self.changed.emit()

        self._spawn(close())

    def _tick(self) -> None:
        target = self.target
        if target in self._monitor and target not in self._reads:
            if (
                self.state is ConnectionState.DISCONNECTED
                and target not in self._attempted
            ):
                self._attempted.add(target)
                self._read(target, reconnect=True)
            elif (
                target.compose
                and self.state is ConnectionState.CONNECTED
                and monotonic() >= self._next_refresh
                and not self.service.is_busy(target)
            ):
                self._read(target, reconnect=False)
        if self.log:
            self.log.buffer.parser.flush()
        self.changed.emit()

    def prepare(self, action: ContainerAction, service: str | None) -> Mutation | None:
        if self.target and not self.closing and not self.switching:
            try:
                return self.service.prepare(self.target, action, service)
            except RemoteError as error:
                self.message = str(error)
                self.changed.emit()
        return None

    def start(self, mutation: Mutation, *, confirmed: bool = False) -> None:
        if self.closing or self.switching or self.target != mutation.target:
            return
        try:
            token = None
            if confirmed:
                token = (
                    self.service.confirm_restart(mutation)
                    if mutation.action is ContainerAction.RESTART_PROJECT
                    else self.service.confirm_removal(mutation)
                )
            self.service.start(mutation, token)
            self.message = ""
        except RemoteError as error:
            self.message = str(error)
        self.changed.emit()

    def cancel_operation(self) -> None:
        if self.service.latest_operation is not None:
            self.service.latest_operation.cancel()
            self.changed.emit()

    def prepare_acknowledgement(self) -> Acknowledgement | None:
        if self.target:
            try:
                return self.service.prepare_acknowledgement(self.target)
            except RemoteError as error:
                self.message = str(error)
                self.changed.emit()
        return None

    def acknowledge(self, receipt: Acknowledgement) -> None:
        if self.closing or self.switching or self.target != receipt.target:
            return

        async def save() -> None:
            try:
                await self.service.acknowledge(receipt)
            except RemoteError as error:
                if self.target == receipt.target:
                    self.message = str(error)
            else:
                if self.target == receipt.target:
                    self.message = (
                        "Acknowledgement saved. The original outcome remains unknown."
                    )
            self.changed.emit()

        self._spawn(save())

    def select_log_service(self, service: str | None) -> None:
        if service != self.log_service:
            self.stop_logs(clear=True)
            self.log_service = service

    def start_logs(self) -> None:
        if self.target and not self.closing and not (self.log and self.log.active):
            try:
                self.log = self.service.stream(self.target, self.log_service)
                self.message = ""
            except RemoteError as error:
                self.message = str(error)
            self.changed.emit()

    def stop_logs(self, *, clear: bool = False) -> None:
        if self.log:
            self.log.cancel()
        if clear:
            self.log = None

    async def shutdown(self) -> None:
        self.closing = True
        self._timer.stop()
        self.stop_logs()
        for task in tuple(self._reads.values()):
            task.cancel()
        await asyncio.gather(*tuple(self._tasks), return_exceptions=True)
        await self.service.shutdown()
