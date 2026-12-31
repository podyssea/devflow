# DevFlow

DevFlow is a local-first macOS desktop and menu bar app for developer workflows. It runs configured local syncs, streams output, records history in SQLite, and brings Git status and app launch actions into the dashboard. The example uses synthetic data and runs entirely on your Mac.

## Install and launch

From the repository root, with [uv](https://docs.astral.sh/uv/) installed:

```sh
uv sync
```

Set up the synthetic configuration in a fresh temporary directory and launch the app:

```sh
devflow_data="$(mktemp -d "${TMPDIR:-/tmp}/devflow-demo.XXXXXX")"
cp examples/config.example.yaml "$devflow_data/config.yaml"
cp examples/sync_fixture.sh "$devflow_data/sync_fixture.sh"
mkdir "$devflow_data/sample-project"
git -C "$devflow_data/sample-project" init -b demo
export DEVFLOW_DATA_DIR="$devflow_data"
uv run python -m devflow
```

The example creates a disposable Git repository. The **Git & Tools** section shows an actionable message if Git is unavailable, and the sync fixture still works. Relaunch from the same terminal to see the same history. To keep the example in the default application data directory, use the commands below. The copy commands preserve any existing files with the same names.

```sh
unset DEVFLOW_DATA_DIR
devflow_data="$HOME/Library/Application Support/DevFlow"
mkdir -p "$devflow_data"
cp -n examples/config.example.yaml "$devflow_data/config.yaml"
cp -n examples/sync_fixture.sh "$devflow_data/sync_fixture.sh"
uv run python -m devflow
```

## Configuration and local data

- **Default directory** `~/Library/Application Support/DevFlow/`. Set `DEVFLOW_DATA_DIR` to an absolute path outside the repository to use a separate configuration and history.
- **Configuration** `config.yaml` uses `schema_version: 1`. Each project, environment, and workflow has a stable ID. Environment IDs are unique within each project. An environment's `sync_workflow` points to a workflow ID.
- **Command settings** The `local_command` step accepts `executable`, `args`, `working_directory`, and `timeout_seconds`. Working directories are relative to the YAML directory unless absolute. The executable and arguments run in that directory. Edit the YAML and use **Settings → Reload configuration**. Use trusted, local scripts and keep credentials out of configuration and arguments. Set `destructive: true` on workflows with destructive effects to require confirmation. The included fixture only prints progress and waits.
- **Runtime files** `history.sqlite3` stores run metadata, exit codes, and redacted diagnostics. `devflow.lock` limits the data directory to one open instance. Live output stays in bounded memory and clears when the next run starts or DevFlow quits.

## Profile management

A profile is an application data directory — its own configuration, clients, run history, and local preferences. A client stays a `Project` inside one profile's configuration; profiles and clients are not the same thing, and switching profiles never merges or copies files between them.

- **Registry** A lightweight registry at `~/Library/Application Support/DevFlow Profiles/registry.json` (override with `DEVFLOW_PROFILES_DIR`) tracks only a display name and a directory path per registered profile, plus which one is preferred. It never stores credentials, workflow definitions, or history.
- **Startup order** An explicit `DEVFLOW_DATA_DIR` always wins, exactly as before — even if the registry file itself is unreadable. Otherwise a configured preferred profile is used if it still validates. Otherwise DevFlow falls back to the existing default directory, unchanged. A preferred profile that can no longer be opened (removed, moved, or inaccessible), *or* a registry file that is corrupted, unreadable, or from an unsupported version, never falls through silently — DevFlow shows a recovery choice (another registered profile where one is actually recoverable, the default location, or cancel) before opening anything.
- **Register an existing profile** Open **Settings**, under **Profiles** choose **Register existing directory…**, and pick a folder that already contains a DevFlow profile. A `config.yaml` that passes DevFlow's own configuration schema is required — a stray lock file, an unrelated file that merely shares a generic name, or a configuration with an unsupported schema version is not enough. Registration never scans the filesystem or creates a new profile from an empty folder.
- **Switch profiles** Use **Switch Profile** in the menu bar, or **Switch** next to a profile in Settings. DevFlow shuts down cleanly and relaunches itself against the destination directory as a genuinely new process, waiting for that new process to actually finish starting up (not just acquire its lock) before reporting success — it never switches profiles while keeping the same process running, and never reports success merely because something is holding the destination's lock. Switching is refused, with a specific reason, while a sync or remote operation is active, a confirmation dialog is open, or the destination is already open in another DevFlow window. If the new process doesn't start in time, DevFlow confirms it has actually stopped before offering to reopen the profile you were just using — and that reopened profile is held to the same standard, not just assumed to have worked.
- **Rename or remove a registration** These only ever change the registry entry. The profile's own directory and its contents are never renamed, moved, or deleted.

## Menu bar and lifecycle

The DevFlow menu bar icon shows the selected project and environment and the current sync status. Use it to start or cancel a sync, open DevFlow or Settings, or quit. The menu bar and Dashboard share one sync. You can change selections during a run. The live output and Cancel action stay tied to the original target, which is shown next to the output and in the menu bar while the run is active.

Closing the main window hides it and keeps the menu bar available. An active sync continues. **Quit DevFlow**, including the app's quit shortcut, requests cancellation, waits for local process cleanup and the history write, and then exits. If the menu bar is unavailable, closing the window follows the quit path so DevFlow remains reachable.

## Local Git and launch actions

- Set `directory` on a project for its local folder. `git_directory` optionally selects a separate repository. Both are relative to the YAML directory unless absolute. The Dashboard refreshes Git on project changes, on window activation, and when you click **Refresh**. Git status is read-only and counts working-tree modifications, staged changes, and untracked files separately. A file can count as both modified and staged.
- Under a project's `launchers`, use the optional keys `pycharm`, `tableplus`, `finder`, and `terminal`. Each can specify a `bundle_id` or `application_path`, a local `target_path`, and an `args` list. Finder, Terminal, and PyCharm use the project directory by default. TablePlus is enabled when explicitly configured. A TablePlus action may submit a local document or start the app without a document. Keep credentials and database URLs out of launcher settings.
- Launchers submit an open request to macOS. An accepted request is confirmation from macOS, with the project or profile outcome left to the target app. Check that app for trust, login, or document prompts.
- Configuration remains at schema version 1. Existing Phase 1 files can omit the new fields and continue to run syncs.

## Verify the desktop and menu bar

1. Launch the synthetic example. Check that **Sample Studio / Sandbox** appears in the native menu bar and the Dashboard shows the `demo` branch with a clean working tree.
2. Select **Run Sync** from the menu bar. Close the window while the sync is running, restore it using **Open DevFlow**, and confirm **Succeeded** in the Dashboard and **Run history**.
3. Start **Cancellation demo**, then select **Sandbox**. Confirm that the active run still shows **Cancellation demo** and cancel it from the menu bar. Start a second cancellation fixture and use **Quit DevFlow**. Relaunch and verify both runs are recorded as **Cancelled**.
4. Create an untracked test file in the disposable repository while the window is hidden. Restore DevFlow and check the Git counts. Use **Finder** to open the synthetic project folder. Use a configured local test document for an external editor and check the app after the open request.
5. Run **Failure demo** and **Timeout demo**. Verify that exit code 7, redacted output, and the timeout diagnostic still appear. Set `schema_version` to `99` temporarily and reload in **Settings** to verify the version error. Restore `1` and reload.
6. Check the dashboard and history in both macOS appearances. Tab through the selectors and buttons to check focus and keyboard operation.

## Run the synthetic remote demonstration

```sh
uv sync
uv run python examples/remote_demo.py
```

The example launches DevFlow with a disposable loopback SSH server, ephemeral keys, a local management page, and an in-memory Compose fixture. The fixture runs no Docker or shell commands. Choose **Sample Studio / Remote sandbox**, then open **Containers → Connect & refresh**. The `api` service has two replicas and `worker` starts stopped. Choose **Restart project…** to review the target and mixed-state inventory. In **Logs**, select **All services** to see two interleaved replica tracebacks and redacted output, or select `api` to follow that service. **Open management** opens the loopback fixture in your default browser. Quit DevFlow from its menu to shut down the fixture and remove temporary data.

## Configure an SSH environment

SSH, Compose, logs, and the management link are optional additions to YAML schema version 1. Existing project and environment IDs and their local workflows work as before. Example environment fields:

```yaml
id: remote-demo
name: Remote demo
sync_workflow: sync-demo
ssh:
  hostname: demo.example.invalid
  port: 2222
  username: developer
  known_hosts: ./known_hosts
  auth: agent
  connect_timeout: 10
  command_timeout: 30
compose:
  executable: docker compose
  directory: /srv/isolated-demo
  files: [compose.yaml]
  project_name: devflow-demo
  allow_volume_removal: false
logs:
  tail: 100
management_url: https://demo.example.invalid/containers
```

- **Host enrollment.** Obtain the host public key and its expected SHA-256 fingerprint through an independently trusted source. Check the public key with `ssh-keygen -lf host-public-key.pub -E sha256`. After the fingerprint matches, add the public key to the configured OpenSSH `known_hosts` file for the exact hostname, or `[hostname]:port` for a non-default port. DevFlow rejects unknown, changed, and revoked keys. Follow the same independent verification process for rotation. Local SSH file paths are relative to the YAML directory unless absolute.
- **Authentication.** `auth: agent` uses keys from the local socket pointed to by `SSH_AUTH_SOCK`. For `auth: key_file`, set `key_file` to an existing private key path. For a passphrase-protected key, set `passphrase_ref` to an account name and use `uv run keyring set 'DevFlow SSH' YOUR_REFERENCE` to enter the passphrase interactively. DevFlow reads the macOS Keychain directly and keeps credentials and key contents out of configuration and history.
- **Compose.** Choose `docker compose` or `docker-compose`. Optional `binary` sets an absolute executable path on the remote host. The remote `directory` must be absolute. Relative Compose file paths are resolved in that directory. DevFlow uses the target account's Docker daemon and requires permission to run Compose there. Validate the daemon, executable, project name, file permissions, and CLI capabilities in an isolated environment before adopting a real target.
- **Status compatibility.** DevFlow reads `ps --help` and uses `ps --all --format json` when both options are supported. Standalone Compose installations that advertise only quiet status use `ps -q`. DevFlow validates the returned IDs and requests only the state, name, Compose service and project labels, and optional health of those containers. Configured services remain visible when they have no containers. If a listed container disappears, DevFlow repeats the listing and inspection once. Failed or incomplete observations keep the last successful status stale, or show status as unavailable if no observation has succeeded.
- **Operations.** Start uses `up --detach --no-recreate --no-build`. Stop leaves containers in place. Service restart applies to the selected service and its replicas. **Restart project…** invokes Compose `restart` without a service name and can start existing stopped containers. Its confirmation lists the environment, SSH endpoint, Compose project, services and observed instances. DevFlow refreshes before dispatch and requires a new review if the target or inventory changes. Restart reuses existing containers and images and preserves volumes. Some Compose configuration changes require recreation. Command completion and status refresh are reported separately. A failed project restart can leave some containers changed and is treated as an unknown outcome once dispatched. Volume removal remains a separate opt-in action with an explicit data-loss confirmation.
- **Freshness and cancellation.** The Containers page shows the timestamp of the last successful observation. A disconnect or old observation makes it stale. Read-only monitoring can reconnect with up to three backoff attempts per outage. A dispatched mutation is never automatically retried. Cancelling observation does not confirm the remote process stopped. After an unknown outcome, restart protection remains in effect. Refresh the original target and independently verify the previous command has ended before acknowledging it in Containers. Fresh status shows observed state and cannot establish whether the command completed or is still running. DevFlow blocks acknowledgement when it sees ongoing work or cannot verify the original target. The acknowledgement is stored separately and the audit entry retains its original outcome.
- **Logs.** Follow **All services** or one named service in the selected environment. DevFlow checks that Compose advertises follow, timestamps, plain output and tail options. Tracebacks are assembled separately for each identifiable replica. Unidentified records stay visible and are excluded from traceback assembly. Changing scope or stopping the stream closes local observation and rejects delayed output. After SSH reconnects, start a new stream to resume logs. Clear local, search and copy operate on redacted in-memory records. Older records are discarded at the buffer limit. An oversized line can suppress its stream until it is restarted so partial secrets are not emitted.

### Remote target conflicts and audit recovery

DevFlow conservatively blocks matching Compose project names within the same application data directory. This can temporarily block unrelated Docker daemons that use the same project name. A guard also follows the original project and environment IDs through configuration changes. Sharing an SSH host key is insufficient to identify a Docker target.

Acknowledgement requires the original SSH endpoint and Compose execution route and a fresh observation of the original Docker daemon. For the Docker CLI plugin, DevFlow uses the same executable and working directory to query the Docker daemon ID and check it before a guarded command. Independently verified SSH host-key rotation can be followed by a fresh observation when the execution route and daemon still match. Changes to the Docker context or daemon can prevent acknowledgement. Separate Compose executables and installations without a reliable daemon ID can still report status, but an unknown operation recorded without that ID stays blocked. DevFlow cannot reconcile independent app data directories, external tools, or daemon identity reuse.

Upgrading the audit database keeps existing history and adds a separate acknowledgement table. Old unresolved rows with insufficient target identity remain protected. The UI offers no override for unverifiable rows. If remote audit recovery or an operation audit write fails, restore access to the application data directory and restart DevFlow before retrying remote mutations.

## Development checks

```sh
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

## Current limits

The dashboard and menu bar monitor one sync at a time. Each workflow runs one local command. The example simulates progress. History tracks runs rather than individual files. Cancellation cleans up processes in the launched process group. A subprocess that creates its own session can outlive that group. Startup marks active history from an unexpected shutdown as **Interrupted**, since DevFlow cannot verify the prior process's outcome.

Output redaction covers common labeled secrets, authentication headers, URL credentials, and private key blocks. It suppresses the rest of a stream after an oversized line. Arbitrary unlabeled values cannot reliably be identified as secrets. Scripts must handle sensitive output appropriately.

The native app was tested on Apple silicon. Minimum supported macOS version and Intel support remain open. See [ARCHITECTURE.md](ARCHITECTURE.md) and [ROADMAP.md](ROADMAP.md) for later phases.

### Remote verification limits

Phase 3.1C verified legacy quiet status against standalone Compose 1.23.1 with Docker 20.10.17. Phase 3.1D used synthetic Compose capabilities and disposable loopback SSH for combined logs and project restart. Real adoption of those actions requires separate approval. Quiet status reports the containers returned by the installed command, and some releases may omit stopped instances. Inventory checks and restart are separate remote commands, so external changes between them remain possible. Remote command cancellation and application quit close local SSH channels. A remote process may continue after the channel closes.
