# DevFlow implementation roadmap

The first delivery is a working desktop app with one local workflow. Each phase builds on the previous phase's verified behavior. Use synthetic data and disposable targets throughout development. Connecting to real company infrastructure requires explicit approval.

## Phase 0 · Architecture and scope

Document the product, contributor rules, design, phases, assumptions, and unresolved decisions in the four requested files.

Acceptance criteria

- The proposed document structure and architecture have been reviewed before writing.
- The four documents agree on the initial workflow, ownership boundaries, security requirements, and implementation gates.
- The deliverables consist of documentation changes. Phase 1 begins only after explicit approval.

## Phase 1 · Desktop foundation and local sync

Build the PySide6 desktop shell, project and environment selection, configuration loading, local script adapter, single-step workflow execution, and SQLite run history. Use a fixture script to simulate synchronisation. Introduce PySide6, qasync, Pydantic, and a YAML parser. Use uv with pytest and Ruff for development checks.

Acceptance criteria

- On the initial target Mac, the app opens from its normal entry point, shows the configured synthetic project and environment, and supports readable light and dark themes. Invalid YAML or unresolved references produce a clear error.
- The dashboard launches the configured fixture, streams progress while the UI remains responsive, and reports successful completion or a nonzero exit with a redacted diagnostic.
- Cancelling the fixture cleans up its local process. A timed-out run reports a timeout. History distinguishes success, failure, cancellation, and an interrupted run recovered after relaunch.
- History survives relaunch and identifies the workflow, environment, timestamps, and outcome. Test coverage exercises configuration validation, run state transitions, and the local execution contract. Pytest and Ruff pass.

## Phase 2 · Menu bar and developer tools

Expose project and environment status, quick sync and cancellation, local Git status, and configurable launch actions for PyCharm, TablePlus, Finder, and Terminal. Reuse Qt and the application services. Use the installed Git executable for status when available.

Acceptance criteria

- The menu bar reflects the selected environment and active run state. Starting a sync there uses the same service and history as starting it from the dashboard.
- The main window can be hidden and restored from the menu bar while a run continues. Explicit quit cancels and waits for cleanup. Changing selection preserves the original run target and cancellation action.
- For synthetic repositories, the app reports clean, dirty, and unavailable Git status. Configured launch actions submit local open requests on a test Mac and give actionable feedback when an app or launch configuration is unavailable. The UI distinguishes request acceptance from the result in the target application.

## Phase 3 · SSH, containers, and logs

Add SSH connection management, remote Compose actions, the configured container-management URL, and live log streaming with Python traceback parsing. Introduce AsyncSSH and keyring when needed for SSH and credential access.

Acceptance criteria

- A trusted synthetic SSH target connects and can be disconnected. Unknown and changed host keys fail closed. Credential references resolve through Keychain when credentials are required, and test secrets stay out of app output and diagnostics.
- The container view shows timestamped, current or stale Compose status and separates configured services from replicas. Start, stop, and restart preserve volumes. The separate opt-in removal action requires target-bound application authorization. A disconnected mutation retains an unknown outcome after reconnection.
- The browser opens the configured management URL. Logs stream without blocking the UI, cancellation releases the stream, and a synthetic multiline Python traceback is identified with its surrounding output.
- Provider contract tests exercise success, failures, disconnects, and destructive-action gating against synthetic fixtures or disposable services. Verification reports distinguish loopback SSH, native Keychain, Cocoa, synthetic Compose responses, and any tests against a real Docker daemon.

## Phase 3.1E · Acceptance corrections, compact widget, and real activation

Phases 3.0.1 and 3.1A–3.1D (safety hardening, private configuration, real-environment discovery, legacy Compose compatibility, combined logs and project-wide restart) are tracked in `deliverables/`. Manual acceptance testing against the 19-client profile and a private development profile surfaced a corrected client model and several presentation defects, addressed in stages:

- **3.1E.1 · Acceptance corrections and client model (complete).** Documented the client model (a `Project` is an independent client; see [Client model](ARCHITECTURE.md#client-model)), changed `LaunchKind.TABLEPLUS` to launch the application by default while clearly distinguishing an application-only open from a configured client connection, added always-visible reasons for unavailable sync, launch, and remote container actions, fixed the dashboard's resizing-induced layout, exposed the selected client's repository path and environment summary, and added Finder and other launcher actions to the menu bar. Added regression coverage for cross-client isolation on a shared SSH host. Deferred the private-profile data correction itself pending confirmation of Nullpoint Demo's own remote working directory, Compose project, and management URL.
- **3.1E.2 · Compact widget and visual redesign.** Introduce a compact floating window sharing the existing `DesktopController` and `RemoteController` state, and simplify the full application's visual hierarchy.
  - **Stage A (complete).** Manual acceptance testing surfaced DEV-012: a real client's sync workflow could be dispatched even though real sync activation had not been authorized, because no part of the schema or dispatcher expressed "configured but not yet authorized to run." Added `Workflow.active` (default `false`, independent of `destructive`), enforced at the `SyncService` layer (every dispatch path, not just the UI) and surfaced as an explicit reason in the desktop controller. A configuration written before this field existed loads the same way, with every workflow defaulting to inactive; only reviewed synthetic fixtures are marked `active: true`. No private profile was modified or activated.
- **3.1E.3 · Real environment activation.** Correct the private Nullpoint Demo / Tiomarkets profile once their respective remote configuration is confirmed, then verify read-only status, combined logs, the real sync workflow, and explicitly authorized lifecycle operations in controlled stages. Resolve the standalone Compose (1.23.1) target-identity limitation that currently blocks acknowledging an unknown outcome on a legacy daemon.
- **3.1E.4 · Multi-client adoption.** Make the existing 19-client configuration conveniently accessible without per-profile launch commands, reusing the same workflow implementations.

## Phase 3.1F · Daily workflow testing

Use DevFlow during normal development for about a week and collect feedback on convenience, reliability, responsiveness, widget usefulness, time saved, missing functionality, and unnecessary complexity before expanding the product.

## Phase 4 · Read-only MySQL inspection

Add configured connectivity, a connection check, bounded table previews, and saved parameterized queries. Introduce PyMySQL, and SQLAlchemy if the selected database implementation needs it.

Acceptance criteria

- A synthetic MySQL profile connects over the approved connection mode and retrieves credentials by Keychain reference. Connection errors and timeouts surface without leaking credentials.
- Developers can browse allowed tables, preview a bounded number of rows, and save and rerun a query with bound values. Identifier handling is tested using unusual or invalid names.
- A write attempt against the synthetic read-only account fails under database grants. TablePlus remains available for explicitly launched external inspection or editing.

## Phase 5 · Multi-step workflows and distribution

Extend the workflow runner to sequence registered actions and add configurable dashboard components, native notifications, and a PyInstaller build. Introduce filesystem watching only if a validated requirement needs it.

Acceptance criteria

- A configuration-defined multi-step workflow runs in order, records per-step outcomes, and stops on failure or cancellation according to its defined policy. Destructive action confirmation applies within the workflow.
- A developer can configure the set and order of supported dashboard components. Completion and failure notifications use platform permissions and omit secrets.
- The packaged app launches on the agreed macOS targets, opens the desktop and menu bar, runs the fixture workflow, and saves history in the user's local application data.
- The release smoke test and relevant pytest and Ruff checks pass. Packaging notes record supported operating systems and architectures and any signing or notarization requirements.
