# DevFlow architecture

These decisions define module ownership. Phase 1 implements the local sync workflow, SQLite history, and desktop presentation. Later phases add remote capabilities and other integrations.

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

Versioned YAML holds projects, environments, provider settings, and workflow definitions. Load it through Pydantic and surface actionable validation errors at startup or when a configuration is loaded. Validate references and supported step types before execution. Use stable project, environment, workflow, and run identifiers to associate history with the configuration used at launch. Phase 1 loads `config.yaml` from `~/Library/Application Support/DevFlow/` or the directory set by `DEVFLOW_DATA_DIR`. Settings shows the active path and reloads the file after edits. Treat executable definitions as trusted user input.

A lock limits each application data directory to one instance, so startup recovery cannot interrupt another instance's history. SQLite stores run metadata such as target, timestamps, state, exit information, and a redacted diagnostic where appropriate. Phase 1 keeps live output in bounded memory and persists run metadata. A future requirement to retain output needs a size and retention policy. Record a run before launching and store its terminal outcome atomically. On startup, recover previously active entries as interrupted and report any uncertainty about external work. Start with the Python standard library's SQLite support and add schema migrations as the persisted model changes.

Store credentials in macOS Keychain through a credential adapter when a phase first requires them. Use credential references in configuration and resolve only the credentials needed for an operation. Surface credential access failures and avoid plaintext storage fallbacks. Keep application state on the Mac and keep company data off external services.

## Execution and safety

- Use asyncio tasks integrated into Qt via qasync, verified on the initial Apple silicon test Mac. Use asynchronous subprocess I/O and SSH streams. Run blocking calls such as PyMySQL and disk I/O off the Qt thread using bounded workers where applicable. Bound output buffers and batch UI updates so busy streams leave the app responsive.
- Application services validate the target and action before creating a run. Workflow steps have a known type and validated inputs. Use an executable, argument list, and working directory for local script execution. A script that needs a shell can specify its interpreter explicitly. Phase 1 starts each command in its own process group and signals the whole group on timeout and cancellation. Keep remote command construction and quoting within the relevant adapter.
- Track queued, running, succeeded, failed, cancelled, and interrupted states. Give operations explicit timeouts. Cancel a local process with cleanup and record the outcome. Treat remote disconnection or cancellation as an uncertain remote outcome until verified. Multiple entry points share execution state so the UI can report an active run for the same target.
- Redact sensitive information before output reaches UI buffers, history, notifications, or application logs. Keep raw command output out of application diagnostics. Exercise redaction with synthetic credentials and output split across chunks.
- Determine destructive behavior in the application and provider contracts, including the resolved command and options where applicable. Require confirmation tied to the action and target before execution, and prompt again if details change. Apply this to workflows as well as manual actions. Reject volume removal from default restart actions. Treat arbitrary user-supplied scripts as trusted code whose side effects need to be understood before they are configured.
- Verify SSH connections against trusted host keys and reject unknown or changed keys. For MySQL, require a least-privilege read-only database account, disable multi-statement execution, and use parameter binding for values. Validate table and column identifiers against metadata and quote them through the driver or dialect. Bound preview result sizes and timeouts. Keep record editing in TablePlus.

## Decisions and assumptions to validate

| Before | Open decision or assumption | Evidence needed |
| --- | --- | --- |
| Distribution | Minimum macOS version and Intel support | The native PySide6/qasync lifecycle check passed on Apple silicon. Establish supported versions and architectures from target developer Macs and packaging tests. |
| Phase 1 fixture, before real sync adoption | Existing script invocation, output, concurrency, and cancellation | Fixture proves DevFlow's contract. Validate the real script's interpreter, working directory, inputs, exit semantics, and child processes before enabling it. Per-file tracking depends on an output format that supports it. |
| Phase 2 | Menu bar lifecycle and external app launch | Validate close-to-menu-bar and quit behavior, and test opening projects and database profiles with configured app links. |
| Phase 3 | SSH host enrollment and authentication | Choose the trusted host-key source and enrollment flow. Validate SSH agent or configured key reference support and any required Keychain credentials. |
| Phase 3 | Compose variant and remote paths | Validate the configured executable and project directory with synthetic targets. Support deployment-specific choices such as `docker compose` or `docker-compose` where needed. |
| Phase 4 | MySQL connection modes and saved query storage | Determine whether direct TLS, SSH tunnelling, or both are required. Validate read-only grants and choose local storage for saved query definitions. |
| Phase 5 | Packaging, notification delivery, and distribution | Validate PyInstaller on supported Macs. Decide bundle identity, signing, notarization, notification permissions, and distribution based on how the app will be installed. |

See the [roadmap](ROADMAP.md) for phase gates and dependency timing.
