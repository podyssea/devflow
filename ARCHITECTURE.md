# DevFlow architecture

These decisions define module ownership. Phase 1 implements the local sync workflow, SQLite history, and desktop presentation. Phase 2 adds a native menu bar, read-only Git status, and macOS launch requests. Phase 3 adds environment-scoped SSH, a replaceable Compose provider, and bounded remote log streaming.

## Module boundaries

| Area under `src/devflow/` | Responsibility |
| --- | --- |
| `domain/` | Typed project, environment, workflow, and run models and their invariants. |
| `application/` | Use cases and authorization checks, including destructive-action confirmation. Owns the contracts for loading configuration and recording run history. |
| `integrations/` | Capability-specific protocols and concrete adapters for external tools or services. Tests can supply fake implementations through the same protocols. |
| `workflows/` | Resolves configured step types, executes steps, and reports output and terminal outcomes. |
| `persistence/` | YAML loading and validation, SQLite storage, and the Keychain credential adapter. |
| `presentation/` | Qt desktop views, menu bar actions, view state, and shared UI components. |
| Composition root | Starts the Qt event loop, creates adapters and application services, and injects dependencies. |

Presentation calls application services. The application orchestrates workflow execution using domain models and narrow integration and persistence contracts. Concrete adapters implement those contracts and are wired at startup. Lower layers have no Qt dependency. For example, the container contract can express status, start, stop, and restart without exposing the Compose executable or SSH command syntax. Introduce the contract with its first real use case and defer other providers until needed.

A modular monolith allows desktop and menu bar actions to share one process and the same run state. Capability-specific protocols keep provider changes local without requiring a plugin discovery system or separate services.

## Configuration and local state

Versioned YAML holds projects, environments, provider settings, and workflow definitions. Load it through Pydantic and surface actionable validation errors at startup or when a configuration is loaded. Validate references and supported step types before execution. Use stable project, environment, workflow, and run identifiers to associate history with the configuration used at launch. Phase 1 loads `config.yaml` from `~/Library/Application Support/DevFlow/` or the directory set by `DEVFLOW_DATA_DIR`. Settings shows the active path and reloads the file after edits. Phase 2 adds optional project and Git directories and launcher mappings without changing the schema version. Treat executable definitions as trusted user input.

A lock limits each application data directory to one instance, so startup recovery cannot interrupt another instance's history. SQLite stores run metadata such as target, timestamps, state, exit information, and a redacted diagnostic where appropriate. Phase 1 keeps live output in bounded memory and persists run metadata. A future requirement to retain output needs a size and retention policy. Record a run before launching and store its terminal outcome atomically. On startup, recover previously active entries as interrupted and report any uncertainty about external work. Start with the Python standard library's SQLite support and add schema migrations as the persisted model changes.

Store credentials in macOS Keychain through a credential adapter when a phase first requires them. Use credential references in configuration and resolve only the credentials needed for an operation. Surface credential access failures and avoid plaintext storage fallbacks. Keep application state on the Mac and keep company data off external services.

## Client model

A `Project` entry is the client. Each client is an independent, top-level entry in `projects:` with its own identifier, local repository path, launcher configuration, and one or more `Environment` entries. An `Environment` is a remote target that belongs to exactly one client: its own remote working directory, Compose project and service names, log settings, and management URL. Nothing in the schema nests one client's environment under another client's project, and nothing associates two clients by name.

Multiple independent clients can share one remote SSH host. Each client's `Environment.ssh` can point at the same hostname while its `Environment.compose.directory` and `project_name` point at that client's own remote working directory (for example `/opt/development/Nullpoint_Demo/docker` and `/opt/development/Tiomarkets/docker` on the same host). `RemoteTarget` identity and every conflict, audit, and acknowledgement check are keyed on `(project_id, environment_id)` together with the Compose project name and execution route, not on the SSH endpoint alone, so sharing a host does not let one client's operations, cached status, or log streams affect another client's. See `tests/test_remote_operations.py::test_two_clients_sharing_one_ssh_host_stay_fully_isolated` and `tests/test_remote_controller.py` for the regression coverage.

A prior private profile incorrectly filed one client's (Tiomarkets) remote environment under another client's (Nullpoint Demo) `Project` entry, which read as if Tiomarkets were an environment of Nullpoint Demo rather than an independent client. That was a private configuration mistake, not a schema limitation: the fix is to add Tiomarkets as its own sibling `Project` with its own `Environment`, and give Nullpoint Demo its own correctly-scoped `Environment` on the same host once its remote working directory, Compose project and service names, and management URL are confirmed. This correction is deferred to Phase 3.1E.3 pending that confirmation; no private profile has been modified.

Application launchers (`ProjectLaunchers`) are configured per client, not inferred across clients. `ApplicationLaunch.enabled` (default `true`) lets a client explicitly turn off a launcher regardless of the kind's default availability. `LaunchKind.TABLEPLUS` is always available by default — like Finder and Terminal, it only ever opens the application unless a client-specific `target_path` (a saved connection document) is configured, in which case that connection opens instead. `DeveloperTools.launch_reason()` reports which of the two modes applies, or why the launcher is unavailable, so the UI never disables TablePlus solely for lacking a database connection. Connection-specific launching via a URL scheme or a dedicated TablePlus integration remains deferred to Phase 4.

## Execution and safety

- Use asyncio tasks integrated into Qt via qasync, verified on the initial Apple silicon test Mac. Use asynchronous subprocess I/O and SSH streams. Run blocking calls such as PyMySQL and disk I/O off the Qt thread using bounded workers where applicable. Bound output buffers and batch UI updates so busy streams leave the app responsive.
- Application services validate the target and action before creating a run. Workflow steps have a known type and validated inputs. Use an executable, argument list, and working directory for local script execution. A script that needs a shell can specify its interpreter explicitly. Phase 1 starts each command in its own process group and signals the whole group on timeout and cancellation. Keep remote command construction and quoting within the relevant adapter.
- Track queued, running, succeeded, failed, cancelled, and interrupted states. Give operations explicit timeouts. Cancel a local process with cleanup and record the outcome. Treat remote disconnection or cancellation as an uncertain remote outcome until verified. Multiple entry points share execution state so the UI can report an active run for the same target.
- Redact sensitive information before output reaches UI buffers, history, notifications, or application logs. Keep raw command output out of application diagnostics. Exercise redaction with synthetic credentials and output split across chunks.
- Determine destructive behavior in the application and provider contracts, including the resolved command and options where applicable. Require confirmation tied to the action and target before execution, and prompt again if details change. Apply this to workflows as well as manual actions. Reject volume removal from default restart actions. Treat arbitrary user-supplied scripts as trusted code whose side effects need to be understood before they are configured.
- Verify SSH connections against trusted host keys and reject unknown or changed keys. For MySQL, require a least-privilege read-only database account, disable multi-statement execution, and use parameter binding for values. Validate table and column identifiers against metadata and quote them through the driver or dialect. Bound preview result sizes and timeouts. Keep record editing in TablePlus.

## Desktop lifecycle and developer tools

The desktop controller owns the active selection and gives the main window and native menu bar the same reference to the current run. A run captures its target at launch. Selection changes update the dashboard and menu bar while cancellation still acts on the captured run. The UI presents one run at a time. The sync service keeps its per-target duplicate guard and the SQLite history remains the source of completed outcomes.

Closing the main window hides it when the menu bar is available. The tray uses a monochrome Qt mask icon and a native menu. Explicit quit and close without a tray both wait for sync cancellation and history persistence before the Qt loop exits and the data-directory lock is released.

The Git adapter reads porcelain v2 status with optional locks and filesystem monitor hooks disabled. The controller debounces focus and selection refreshes and discards results from older requests. The macOS launcher passes an application identifier or bundle path and optional local target via an argument list. A successful response means macOS accepted the request. Opening a document or profile is owned by the target application.

## Remote environments

Optional SSH, Compose, log, and management URL settings extend YAML version 1. The SSH adapter accepts an explicit agent or key file and a configured OpenSSH trust file. It requires an enrolled public key for the exact endpoint and does not inherit ambient SSH client configuration. A key-file passphrase may be resolved through the native macOS Keychain adapter. The credential reference is an account name under the DevFlow SSH service.

The remote service binds mutations to a resolved target and a verified SSH session and persists the operation before dispatch. Active and unresolved operations conservatively block the same Compose project name across all endpoints and Docker daemons in one DevFlow data directory. The original logical environment and execution route also help catch configuration changes. Shared SSH host keys establish transport trust and do not establish daemon equivalence. Name matching can create false-positive conflicts across unrelated daemons.

SQLite recovers interrupted entries as unknown and restores the application guard on startup. Acknowledgement binds a specific audit ID to a fresh observation of the original endpoint, Compose execution route, and daemon ID. The Docker CLI plugin queries and checks that ID using the same executable and working directory. Legacy records without sufficient evidence remain blocked. An independently verified host-key rotation can be followed by a fresh observation of the same route and daemon. A receipt records the observation and the current verified SSH key separately, leaving the original unknown outcome and target evidence intact. The UI requires independent operator verification and the application rejects acknowledgement on evidence of ongoing work. A fresh container observation does not confirm the remote command outcome or establish that a remote command has stopped.

Audit recovery and operation write failures put remote mutations in a failed-closed state while leaving read-only monitoring available. A failed acknowledgement leaves its original guard active. DevFlow does not coordinate operations from other data directories or external tools. A reported daemon ID and an execution route are evidence from the verified remote host, with limits when host configuration or daemon identity changes.

Opt-in volume removal requires a short-lived single-use confirmation tied to that action and target. Start uses `up --detach --no-recreate --no-build`. Stop and restart leave volumes in place, and restart does not rebuild images. Configuration changes may require recreation outside these lifecycle actions.

Project restart is a separate application action that uses Compose `restart` without a service operand. Its single-use confirmation expires after 30 seconds and binds the SSH session, route, daemon evidence when available, configured service list, and observed container IDs and states. DevFlow reserves the Compose project and persists the operation before refreshing the inventory on the original connection. A stale, incomplete or changed observation prevents dispatch. The existing project guard also applies to service operations. A failed dispatched project restart is audited as unknown because it may have changed a subset of containers. The post-command refresh reports observed status independently of the command outcome.

Container observations carry their last refresh time. A disconnected target, failed refresh, or expired observation is stale. Monitoring can reconnect with three backoff attempts per outage. A successful reconnect refreshes the selected environment and never replays a dispatched mutation. The Qt lifecycle waits for local and remote shutdown before releasing the application lock.

The Compose adapter separates service discovery from individual container status and only exposes typed lifecycle actions. A log subscription binds one target to a named service or all services. The adapter checks `logs --help` for the required switches and omits the service argument for combined observation. The SSH layer redacts raw lines before parsing. Each subscription owns its bounded buffer and traceback parser, which tracks identifiable replica prefixes separately. Records without an identifiable prefix are retained for display and excluded from traceback assembly. Cancellation closes the subscription's output gate before the SSH channel is cancelled. Switching scope attaches a new buffer, and delayed callbacks cannot enter either the closed buffer or its replacement. The browser link opens a validated HTTP(S) URL.

The adapter selects a status command from the options advertised by `ps --help`. It caches capabilities for up to 32 SSH session and Compose route pairs, including the configured executable, working directory, ordered files and project. A different session or route probes again. A recognized rejection of an advertised option or a guarded Docker daemon mismatch invalidates the entry. The current refresh fails and the next refresh probes again. Other command failures follow the ordinary error path. The SSH adapter exposes typed hints for recognized errors without returning raw stderr.

The structured path uses JSON when Compose advertises both `--all` and `--format`. Quiet status validates the complete list before issuing container-scoped inspections. Inspections collect only fields needed to identify the project and service and display state and health. A missing-container response naming a listed ID triggers one complete retry. A failed retry or malformed response leaves any prior successful snapshot stale. Standalone Compose status carries no daemon identity because a separate Docker CLI may resolve a different daemon. This keeps acknowledgement of unknown operations subject to the existing identity requirements.

## Decisions and assumptions to validate

| Before | Open decision or assumption | Evidence needed |
| --- | --- | --- |
| Distribution | Minimum macOS version and Intel support | The native PySide6/qasync lifecycle check passed on Apple silicon. Establish supported versions and architectures from target developer Macs and packaging tests. |
| Phase 1 fixture, before real sync adoption | Existing script invocation, output, concurrency, and cancellation | Fixture proves DevFlow's contract. Validate the real script's interpreter, working directory, inputs, exit semantics, and child processes before enabling it. Per-file tracking depends on an output format that supports it. |
| Tool adoption | Installed PyCharm edition and TablePlus profile format | Use configurable bundle identifiers or application paths. Verify any real profile locally before offering it as a team example. |
| Real infrastructure adoption | SSH deployment and Compose compatibility | Independently enroll the host key. Verify the approved credential, remote path, Docker daemon, Compose version and machine-readable capabilities, and required host permissions in a disposable environment. |
| Phase 4 | MySQL connection modes and saved query storage | Determine whether direct TLS, SSH tunnelling, or both are required. Validate read-only grants and choose local storage for saved query definitions. |
| Phase 5 | Packaging, notification delivery, and distribution | Validate PyInstaller on supported Macs. Decide bundle identity, signing, notarization, notification permissions, and distribution based on how the app will be installed. |

See the [roadmap](ROADMAP.md) for phase gates and dependency timing.
