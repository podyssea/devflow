import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from time import monotonic
from typing import Protocol
from uuid import uuid4

from devflow.application.contracts import MutationGuard, NullMutationGuard
from devflow.application.logs import LogBuffer
from devflow.domain.remote import (
    Acknowledgement,
    ConnectionState,
    ContainerAction,
    Instance,
    LogRecord,
    OperationStatus,
    RemoteTarget,
    Snapshot,
    SSHSettings,
    UnresolvedOperation,
)
from devflow.integrations.remote_contracts import (
    ContainerProvider,
    LogProvider,
    RemoteConnection,
    RemoteError,
    RemoteTransport,
)

STATUS_TTL_SECONDS = 45
CONFIRMATION_TTL_SECONDS = 30
RECONNECT_DELAYS = (0.25, 0.75, 1.5)


class RemoteAudit(Protocol):
    async def recover(self) -> list[UnresolvedOperation]: ...

    async def record(
        self,
        values: tuple[str | None, ...],
        *,
        route: str | None = None,
        daemon_id: str | None = None,
        host_key: str | None = None,
    ) -> None: ...

    async def acknowledge(self, receipt: Acknowledgement) -> None: ...


@dataclass(frozen=True)
class RestartInventory:
    services: tuple[str, ...]
    instances: tuple[Instance, ...]


@dataclass(frozen=True)
class Mutation:
    target: RemoteTarget
    identity: str
    action: ContainerAction
    service: str | None
    daemon_id: str | None
    restart_inventory: RestartInventory | None = None
    restart_session: RemoteConnection | None = field(default=None, repr=False)


@dataclass
class Operation:
    mutation: Mutation
    id: str = field(default_factory=lambda: uuid4().hex)
    started: datetime = field(default_factory=lambda: datetime.now(UTC))
    finished: datetime | None = None
    status: OperationStatus = OperationStatus.RUNNING
    diagnostic: str = ""
    cancelling: bool = False
    restart_status_verified: bool | None = None
    command: asyncio.Task[None] | None = field(default=None, repr=False)
    guard_handle: object = field(default=None, repr=False)

    def cancel(self) -> None:
        if self.cancelling or self.status is not OperationStatus.RUNNING:
            return
        self.cancelling = True
        if self.command:
            self.command.cancel()

    def unresolved(self) -> UnresolvedOperation:
        target = self.mutation.target
        assert target.compose is not None
        return UnresolvedOperation(
            self.id,
            target.project_id,
            target.environment_id,
            target.endpoint,
            target.compose.project_name,
            self.mutation.service,
            self.mutation.action.value,
            self.finished,
            target.compose_route,
            self.mutation.daemon_id,
        )

    def audit_row(self) -> tuple[str | None, ...]:
        item = self.mutation
        target = item.target
        return (
            self.id,
            target.project_id,
            target.environment_id,
            target.endpoint,
            target.compose.project_name if target.compose else "",
            item.service,
            item.action.value,
            self.started.isoformat(),
            self.finished.isoformat() if self.finished else None,
            self.status.value,
            self.diagnostic,
        )


@dataclass
class LogSubscription:
    target: RemoteTarget
    service: str | None
    buffer: LogBuffer = field(default_factory=LogBuffer)
    message: str = "Streaming"
    task: asyncio.Task[None] | None = field(default=None, repr=False)
    accepting: bool = field(default=True, init=False)

    @property
    def active(self) -> bool:
        return self.task is not None and not self.task.done()

    def cancel(self) -> None:
        self.accepting = False
        if self.task and not self.task.done():
            self.message = "Log stream stopped."
            self.task.cancel()

    def append(self, record: LogRecord) -> None:
        if self.accepting:
            self.buffer.append(record)


class RemoteService:
    def __init__(
        self,
        transport: RemoteTransport,
        containers: ContainerProvider,
        logs: LogProvider,
        audit: RemoteAudit,
        guard: MutationGuard | None = None,
    ) -> None:
        self.transport = transport
        self._containers = containers
        self._logs = logs
        self._audit = audit
        self._guard: MutationGuard = guard if guard is not None else NullMutationGuard()
        self.audit_error = "Remote operation history has not been recovered."
        self._initialized = False
        self.snapshots: dict[RemoteTarget, Snapshot] = {}
        self._observation_started: dict[RemoteTarget, datetime] = {}
        self._stale: set[RemoteTarget] = set()
        self._connections: dict[RemoteTarget, RemoteConnection] = {}
        self._targets: set[RemoteTarget] = set()
        self._confirmations: dict[str, tuple[Mutation, float]] = {}
        self._active: dict[str, Operation] = {}
        self._unknown: dict[str, UnresolvedOperation] = {}
        self._acknowledging: set[str] = set()
        self._operations: set[asyncio.Task[None]] = set()
        self._subscriptions: dict[asyncio.Task[None], LogSubscription] = {}
        self.latest_operation: Operation | None = None
        self._closing = False

    async def initialize(self) -> None:
        if self._initialized:
            return
        self._initialized = True
        try:
            records = await self._audit.recover()
        except RemoteError as error:
            self.audit_error = str(error)
            return
        self._unknown = {record.id: record for record in records}
        self.audit_error = ""
        # Upgrade safety: a record already unresolved in this profile's own
        # audit before the shared cross-profile guard existed must not
        # silently stay invisible to every other profile. Idempotent - a
        # record already registered (by an earlier run of this same
        # profile) is simply overwritten with itself.
        for record in records:
            try:
                self._guard.register(record)
            except RemoteError as error:
                self.audit_error = (
                    f"{error} A previously-recorded unresolved operation "
                    "could not be registered with the shared cross-profile "
                    "guard. Restart DevFlow to retry."
                )
                return

    def configure(self, targets: set[RemoteTarget]) -> tuple[SSHSettings, ...]:
        removed = self._targets - targets
        self._targets = targets
        self._confirmations = {
            key: receipt
            for key, receipt in self._confirmations.items()
            if receipt[0].target in targets
        }
        active_targets = {
            operation.mutation.target for operation in self._active.values()
        }
        for target in removed:
            self.snapshots.pop(target, None)
            self._observation_started.pop(target, None)
            self._connections.pop(target, None)
            self._stale.discard(target)
        for subscription in self._subscriptions.values():
            if subscription.target in removed:
                subscription.cancel()
        retained = {target.ssh for target in targets | active_targets}
        return tuple({target.ssh for target in removed} - retained)

    def state(self, target: RemoteTarget) -> ConnectionState:
        return self.transport.state(target.ssh)

    def freshness(self, target: RemoteTarget) -> str:
        snapshot = self.snapshots.get(target)
        if snapshot is None:
            return "Unavailable"
        if (
            target in self._stale
            or self.state(target) is not ConnectionState.CONNECTED
            or (datetime.now(UTC) - snapshot.observed_at).total_seconds()
            > STATUS_TTL_SECONDS
        ):
            return "Stale"
        return "Current"

    def _require_target(self, target: RemoteTarget) -> None:
        if self._closing or target not in self._targets:
            raise RemoteError(
                "The remote target is no longer available. Review the current configuration."
            )

    async def connect(self, target: RemoteTarget) -> RemoteConnection:
        self._require_target(target)
        connection = await self.transport.connect(target.ssh)
        self._require_target(target)
        if self._connections.get(target) is not connection:
            self._stale.add(target)
        self._connections[target] = connection
        return connection

    async def disconnect(self, target: RemoteTarget) -> None:
        for subscription in self._subscriptions.values():
            if subscription.target.ssh == target.ssh:
                subscription.cancel()
        self._stale.update(item for item in self.snapshots if item.ssh == target.ssh)
        await self.transport.disconnect(target.ssh)

    async def refresh(self, target: RemoteTarget) -> None:
        connection = await self.connect(target)
        if target.compose is not None:
            await self._observe(target, connection)

    async def _observe(
        self, target: RemoteTarget, connection: RemoteConnection
    ) -> bool:
        started = datetime.now(UTC)
        try:
            snapshot = await self._containers.status(target, connection)
        except RemoteError:
            if target in self._targets:
                self._stale.add(target)
            raise
        except Exception:
            if target in self._targets:
                self._stale.add(target)
            raise RemoteError(
                "Could not complete the container status refresh."
            ) from None
        if (
            target in self._targets
            and self._connections.get(target) is connection
            and started >= self._observation_started.get(target, started)
        ):
            self.snapshots[target] = snapshot
            self._observation_started[target] = started
            self._stale.discard(target)
            return True
        return False

    async def restore_monitoring(self, target: RemoteTarget) -> None:
        self._stale.add(target)
        for index, delay in enumerate(RECONNECT_DELAYS):
            await asyncio.sleep(delay)
            try:
                await self.refresh(target)
                return
            except RemoteError as error:
                if not error.transient or index == len(RECONNECT_DELAYS) - 1:
                    raise

    @property
    def active(self) -> bool:
        return bool(self._active)

    @property
    def acknowledging(self) -> bool:
        return bool(self._acknowledging)

    def is_busy(self, target: RemoteTarget) -> bool:
        return any(
            operation.unresolved().conflicts_with(target)
            for operation in self._active.values()
        )

    def unresolved(self, target: RemoteTarget) -> UnresolvedOperation | None:
        matches = [
            item for item in self._unknown.values() if item.conflicts_with(target)
        ]
        return next(
            (item for item in matches if item.matches_route(target)),
            matches[0] if matches else None,
        )

    def prepare_acknowledgement(self, target: RemoteTarget) -> Acknowledgement:
        self._require_target(target)
        if self.audit_error:
            raise RemoteError(self.audit_error)
        pending = self.unresolved(target)
        if pending is None:
            raise RemoteError("No unresolved operation was found for this target.")
        if pending.id in self._acknowledging:
            raise RemoteError("Acknowledgement is already being saved.")
        if pending.route is None or pending.daemon_id is None:
            raise RemoteError(
                "The audit could not verify the original Docker target. The mutation guard remains active."
            )
        if not pending.matches_route(target):
            raise RemoteError(
                f"Open the original target {pending.endpoint} · {pending.compose_project} to review this outcome."
            )

        snapshot = self.snapshots.get(target)
        connection = self._connections.get(target)
        if (
            snapshot is None
            or pending.finished_at is None
            or connection is None
            or snapshot.observed_at < pending.finished_at
            or self.freshness(target) != "Current"
            or self._observation_started.get(target, snapshot.observed_at)
            < pending.finished_at
        ):
            raise RemoteError(
                "Refresh the original target after the unknown operation before acknowledging it."
            )
        if snapshot.daemon_id != pending.daemon_id:
            raise RemoteError(
                "Could not verify the original Docker daemon from this observation. The mutation guard remains active."
            )
        if self.is_busy(target) or any(
            row.state in {"restarting", "removing"} or row.health == "starting"
            for row in snapshot.instances
            if pending.service is None or row.service == pending.service
        ):
            raise RemoteError(
                "There is evidence of ongoing work on this target. Wait and refresh before acknowledging."
            )
        return Acknowledgement(
            pending.id,
            target,
            pending.daemon_id,
            connection.identity,
            snapshot.observed_at,
        )

    async def acknowledge(self, receipt: Acknowledgement) -> None:
        if self.prepare_acknowledgement(receipt.target) != receipt:
            raise RemoteError(
                "The observation or unresolved operation changed. Review it again before acknowledging."
            )
        self._acknowledging.add(receipt.operation_id)
        try:
            await self._audit.acknowledge(receipt)
        finally:
            self._acknowledging.discard(receipt.operation_id)
        self._unknown.pop(receipt.operation_id, None)
        # The explicit acknowledgement procedure is the one legitimate way
        # to clear the shared cross-profile record without a definite
        # resolved outcome - the operator has deliberately reviewed and
        # accepted the uncertainty, same as it already clears this
        # profile's own local `_unknown` entry above. The acknowledgement
        # itself already durably succeeded (the audit write above) by this
        # point, so a failure here must not be reported as if the
        # acknowledgement had failed - it only means other profiles stay
        # conservatively blocked on this target, which is safe, merely
        # overcautious; it fails future mutations closed instead.
        try:
            self._guard.clear(receipt.operation_id)
        except RemoteError as error:
            self.audit_error = (
                f"{error} The acknowledgement was saved, but the shared "
                "cross-profile record could not be cleared. Restart DevFlow "
                "to retry."
            )

    def prepare(
        self, target: RemoteTarget, action: ContainerAction, service: str | None
    ) -> Mutation:
        self._require_target(target)
        if self.audit_error:
            raise RemoteError(self.audit_error)
        if target.compose is None:
            raise RemoteError("Compose is not configured for this environment.")
        if not target.compose.mutations_active:
            raise RemoteError(
                "Remote mutations are not yet activated for this environment."
            )
        connection = self._connections.get(target)
        if connection is None or self.state(target) is not ConnectionState.CONNECTED:
            raise RemoteError(
                "Connect to SSH and refresh status before running an action."
            )
        if self.is_busy(target):
            raise RemoteError(
                "A remote operation is already active for this Compose project."
            )
        if self.unresolved(target):
            raise RemoteError(
                "Refresh and acknowledge the previous unknown outcome before running another action."
            )
        # Best-effort, unauthoritative here - the real, race-free
        # enforcement is start()'s locked re-check immediately before
        # dispatch. This early check exists only to surface the same
        # message before the user even confirms an action, when another
        # DevFlow profile already has a conflicting unresolved operation.
        if self._guard.find_conflict(target) is not None:
            raise RemoteError(
                "Another DevFlow profile has an unresolved outcome for this "
                "Compose project. Resolve it there before running another action."
            )
        if self.freshness(target) != "Current":
            raise RemoteError(
                "Refresh current Compose status before running an action."
            )
        if service is not None and service not in self.snapshots[target].services:
            raise RemoteError(
                "The selected service is missing from this Compose project."
            )
        if action is ContainerAction.RESTART and service is None:
            raise RemoteError("Select a service to restart.")
        is_project_restart = action is ContainerAction.RESTART_PROJECT
        if is_project_restart and service is not None:
            raise RemoteError("Project restart applies to the whole Compose project.")
        if action is ContainerAction.REMOVE_VOLUMES and (
            service is not None or not target.compose.allow_volume_removal
        ):
            raise RemoteError("Volume removal is disabled for this target.")
        return Mutation(
            target,
            connection.identity,
            action,
            service,
            self.snapshots[target].daemon_id,
            self._restart_inventory(target) if is_project_restart else None,
            connection if is_project_restart else None,
        )

    def _restart_inventory(self, target: RemoteTarget) -> RestartInventory:
        snapshot = self.snapshots[target]
        ids = {item.container_id for item in snapshot.instances}
        if None in ids or "" in ids or len(ids) != len(snapshot.instances):
            raise RemoteError(
                "The observation lacks distinct container IDs needed to confirm a project restart."
            )
        return RestartInventory(
            tuple(sorted(snapshot.services)),
            tuple(
                sorted(snapshot.instances, key=lambda item: (item.service, item.name))
            ),
        )

    def confirm_removal(self, mutation: Mutation) -> str:
        if mutation.action is not ContainerAction.REMOVE_VOLUMES:
            raise RemoteError("This confirmation is only for project volume removal.")
        return self._confirm(mutation)

    def confirm_restart(self, mutation: Mutation) -> str:
        if mutation.action is not ContainerAction.RESTART_PROJECT:
            raise RemoteError("This confirmation is only for a project restart.")
        return self._confirm(mutation)

    def _confirm(self, mutation: Mutation) -> str:
        self._check_mutation(mutation)
        token = uuid4().hex
        now = monotonic()
        self._confirmations = {
            key: value for key, value in self._confirmations.items() if value[1] > now
        }
        self._confirmations[token] = (mutation, now + CONFIRMATION_TTL_SECONDS)
        return token

    def _check_mutation(self, mutation: Mutation) -> None:
        if self.prepare(mutation.target, mutation.action, mutation.service) != mutation:
            if mutation.action is ContainerAction.RESTART_PROJECT:
                raise RemoteError(
                    "The restart target or container inventory changed. Review the current status and confirm again."
                )
            raise RemoteError(
                "The remote target changed. Review the action and confirm again."
            )

    def start(self, mutation: Mutation, confirmation: str | None = None) -> Operation:
        self._check_mutation(mutation)
        deadline = None
        if mutation.action in (
            ContainerAction.REMOVE_VOLUMES,
            ContainerAction.RESTART_PROJECT,
        ):
            receipt = self._confirmations.pop(confirmation or "", None)
            if receipt is None or receipt[0] != mutation or receipt[1] <= monotonic():
                message = (
                    "Confirm the project restart for this exact target and inventory before continuing."
                    if mutation.action is ContainerAction.RESTART_PROJECT
                    else "Confirm permanent volume removal for this exact target before continuing."
                )
                raise RemoteError(message)
            deadline = receipt[1]
        connection = self._connections[mutation.target]
        # Held for this operation's full lifecycle (through _run()'s
        # post-mutation status refresh) - acquired here, synchronously,
        # before any other process could also commit to dispatching one.
        # Raises RemoteError immediately if another DevFlow profile
        # already holds it, exactly like every other prepare()/start()
        # validation failure - no operation is created in that case.
        guard_handle = self._guard.acquire()
        operation = Operation(mutation, guard_handle=guard_handle)
        try:
            # The authoritative, race-free check: prepare()'s own check
            # above is unlocked and best-effort, so re-verify now that the
            # live guard is actually held, immediately before committing to
            # dispatch. The check and the durable registration happen as
            # one atomic transaction (register_if_no_conflict) - a
            # separate check followed by a separate register() call would
            # leave a race window a concurrent sync (which does not take
            # the live guard above, by design) could land in. Fail-closed:
            # if it cannot be durably recorded, the mutation must not be
            # dispatched, since a crash right after dispatch would
            # otherwise leave no cross-profile record of it at all.
            conflict = self._guard.register_if_no_conflict(operation.unresolved())
            if conflict is not None:
                raise RemoteError(
                    "Another DevFlow profile has an unresolved outcome for "
                    "this Compose project. Resolve it there before running "
                    "another action."
                )
        except Exception:
            self._guard.release(guard_handle)
            raise
        self._active[operation.id] = operation
        self.latest_operation = operation
        task = asyncio.create_task(self._run(operation, connection, deadline))
        self._operations.add(task)
        task.add_done_callback(self._operations.discard)
        return operation

    async def _verify_restart(
        self, mutation: Mutation, connection: RemoteConnection, deadline: float | None
    ) -> None:
        target = mutation.target
        self._require_target(target)
        if self._connections.get(target) is not connection:
            raise RemoteError(
                "SSH session changed. Refresh status and confirm the restart again."
            )
        accepted = await self._observe(target, connection)
        self._require_target(target)
        if (
            not accepted
            or self._connections.get(target) is not connection
            or self.freshness(target) != "Current"
            or self.snapshots[target].daemon_id != mutation.daemon_id
            or self._restart_inventory(target) != mutation.restart_inventory
        ):
            raise RemoteError(
                "The restart target or container inventory changed. Review the current status and confirm again."
            )
        if deadline is None or monotonic() >= deadline:
            raise RemoteError(
                "Restart confirmation expired. Review the current status and confirm again."
            )

    async def _run(
        self, operation: Operation, connection: RemoteConnection, deadline: float | None
    ) -> None:
        mutation = operation.mutation
        target = mutation.target
        recorded = False
        try:
            try:
                await self._audit.record(
                    operation.audit_row(),
                    route=target.compose_route,
                    daemon_id=mutation.daemon_id,
                    host_key=mutation.identity,
                )
            except RemoteError as error:
                self.audit_error = (
                    f"{error} Restart DevFlow to recover remote operation history."
                )
                raise
            recorded = True
            project_restart = mutation.action is ContainerAction.RESTART_PROJECT
            if project_restart and not operation.cancelling and not self.audit_error:
                await self._verify_restart(mutation, connection, deadline)
            if operation.cancelling or self.audit_error:
                operation.status = OperationStatus.CANCELLED
                if self.audit_error:
                    operation.diagnostic = self.audit_error
            else:
                if mutation.action in (
                    ContainerAction.START,
                    ContainerAction.RESTART,
                    ContainerAction.RESTART_PROJECT,
                ):
                    # Single-running-client model: every action capable of
                    # starting a stopped container (Start at any level,
                    # and Restart, which starts an already-stopped
                    # container rather than refusing) gets a fresh,
                    # verified observation immediately before dispatch -
                    # not the target's own cached snapshot, which only
                    # ever looks at its own project and so can never see
                    # a DIFFERENT client's deployment still occupying the
                    # shared host. This is a point-in-time check: it
                    # cannot see a container or network a manual Terminal
                    # command creates between this call and the actual
                    # dispatch, and provides no guarantee against external
                    # tools DevFlow does not control.
                    foreign = await self._containers.foreign_running_containers(
                        target, connection
                    )
                    if foreign:
                        raise RemoteError(
                            "Another client appears to be running on this "
                            f"shared infrastructure ({len(foreign)} foreign "
                            "container(s) observed). Stop it before "
                            "starting this one."
                        )
                    conflicting_networks = await self._containers.conflicting_networks(
                        target, connection
                    )
                    if conflicting_networks:
                        raise RemoteError(
                            "A retained network from another client "
                            f"({len(conflicting_networks)} found) uses the "
                            "same subnet this client needs. Resolve it "
                            "before starting this one."
                        )
                pending = operation.unresolved()
                self._stale.update(
                    alias
                    for alias in self._connections
                    if pending.conflicts_with(alias)
                )
                operation.command = asyncio.create_task(
                    self._containers.mutate(
                        target,
                        connection,
                        mutation.action,
                        mutation.service,
                        expected_daemon=mutation.daemon_id,
                    )
                )
                await operation.command
                operation.status = OperationStatus.COMPLETED
                if mutation.action is ContainerAction.REMOVE_VOLUMES:
                    # Verify the resources this dispatched to remove are
                    # actually gone - a zero exit code alone is not
                    # proof. Report remaining conflicts rather than
                    # attempting any further automatic cleanup.
                    remaining = await self._containers.remaining_project_containers(
                        target, connection
                    )
                    if remaining:
                        operation.diagnostic = (
                            f"{len(remaining)} container(s) for this project "
                            "are still present after removal. Resource "
                            "release is incomplete - review manually."
                        )
        except asyncio.CancelledError:
            operation.status = (
                OperationStatus.UNKNOWN
                if operation.command
                else OperationStatus.CANCELLED
            )
            operation.diagnostic = (
                "Stopped local observation before confirming completion."
            )
        except RemoteError as error:
            operation.status = (
                OperationStatus.UNKNOWN
                if error.unknown
                or (
                    mutation.action is ContainerAction.RESTART_PROJECT
                    and operation.command is not None
                )
                else OperationStatus.FAILED
            )
            operation.diagnostic = str(error)
            if (
                mutation.action is ContainerAction.RESTART_PROJECT
                and operation.status is OperationStatus.UNKNOWN
            ):
                operation.diagnostic += " Some containers may have changed state."
        except Exception:
            operation.status = (
                OperationStatus.UNKNOWN if operation.command else OperationStatus.FAILED
            )
            operation.diagnostic = (
                "The remote operation stopped unexpectedly. Refresh before continuing."
            )
        finally:
            dispatched = operation.command is not None
            operation.command = None
            operation.finished = datetime.now(UTC)
            if operation.status is OperationStatus.UNKNOWN:
                self._unknown[operation.id] = operation.unresolved()
            if recorded:
                try:
                    await self._audit.record(operation.audit_row())
                except RemoteError as error:
                    self.audit_error = (
                        f"{error} Restart DevFlow to recover remote operation history."
                    )
                    operation.diagnostic += f" {self.audit_error}"
            try:
                if (
                    not self._closing
                    and target in self._targets
                    and self.state(target) is ConnectionState.CONNECTED
                    and (
                        mutation.action is not ContainerAction.RESTART_PROJECT
                        or dispatched
                    )
                ):
                    accepted = await self._observe(target, connection)
                    if mutation.action is ContainerAction.RESTART_PROJECT:
                        operation.restart_status_verified = accepted
                        if not accepted:
                            operation.diagnostic += (
                                " Post-restart container status is unavailable."
                            )
                elif dispatched and mutation.action is ContainerAction.RESTART_PROJECT:
                    operation.restart_status_verified = False
                    operation.diagnostic += (
                        " Post-restart container status is unavailable."
                    )
            except RemoteError as error:
                if mutation.action is ContainerAction.RESTART_PROJECT:
                    operation.restart_status_verified = False
                operation.diagnostic += f" Status refresh failed. {error}"
            finally:
                self._active.pop(operation.id, None)
                # Only a definite outcome clears the durable cross-profile
                # record here - an OperationStatus.UNKNOWN result must
                # keep blocking every other profile, including after this
                # process exits, until an explicit acknowledge() clears it
                # (see there) or a later run of this same operation
                # resolves definitely. A failure to clear is reported, not
                # swallowed, but must never prevent releasing the live
                # guard below - otherwise it would stay held forever.
                if operation.status is not OperationStatus.UNKNOWN:
                    try:
                        self._guard.clear(operation.id)
                    except RemoteError as error:
                        self.audit_error = (
                            f"{error} A resolved operation's shared "
                            "cross-profile record could not be cleared. "
                            "Restart DevFlow to retry."
                        )
                self._guard.release(operation.guard_handle)
                if (
                    target not in self._targets
                    and not any(item.ssh == target.ssh for item in self._targets)
                    and not any(
                        item.mutation.target.ssh == target.ssh
                        for item in self._active.values()
                    )
                ):
                    await self.transport.disconnect(target.ssh)

    def stream(self, target: RemoteTarget, service: str | None) -> LogSubscription:
        self._require_target(target)
        connection = self._connections.get(target)
        snapshot = self.snapshots.get(target)
        if (
            connection is None
            or snapshot is None
            or (service is not None and service not in snapshot.services)
            or self.state(target) is not ConnectionState.CONNECTED
        ):
            raise RemoteError(
                "Connect and refresh Compose status, then select a log scope."
            )
        subscription = LogSubscription(target, service)
        subscription.task = asyncio.create_task(self._follow(subscription, connection))
        self._subscriptions[subscription.task] = subscription
        subscription.task.add_done_callback(self._subscriptions.pop)
        return subscription

    async def _follow(self, sub: LogSubscription, connection: RemoteConnection) -> None:
        try:
            await self._logs.logs(sub.target, connection, sub.service, sub.append)
            sub.message = (
                "Log stream ended." if sub.accepting else "Log stream stopped."
            )
        except asyncio.CancelledError:
            sub.message = "Log stream stopped."
        except RemoteError as error:
            sub.message = str(error) if sub.accepting else "Log stream stopped."
        finally:
            sub.accepting = False
            sub.buffer.parser.flush(end=True)

    async def shutdown(self) -> None:
        self._closing = True
        for operation in tuple(self._active.values()):
            operation.cancel()
        subscriptions = tuple(self._subscriptions)
        for subscription in self._subscriptions.values():
            subscription.cancel()
        await asyncio.gather(
            *subscriptions, *tuple(self._operations), return_exceptions=True
        )
        await self.transport.shutdown()
