# DevFlow

DevFlow is a local-first macOS desktop app for developer workflows. Phase 1 provides a dashboard that runs a configured local sync fixture, streams its output, and records the outcome in SQLite. The example uses synthetic data and runs entirely on your Mac.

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
export DEVFLOW_DATA_DIR="$devflow_data"
uv run python -m devflow
```

Relaunch from the same terminal to see the same history. To keep the example in the default application data directory, use the commands below. The copy commands preserve any existing files with the same names.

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
- **Runtime files** `history.sqlite3` stores run metadata, exit codes, and redacted diagnostics. `devflow.lock` limits the data directory to one open instance. Live output stays in bounded memory and clears when the next run starts or the app closes.

## Verify the desktop workflow

1. Launch with the temporary example above. In **Dashboard**, **Sample Studio** and **Sandbox** should be selected. Click **Run sync** and watch progress arrive before the status changes to **Succeeded**.
2. Select **Failure demo** and run it. Confirm that the status is **Failed**, the diagnostic shows exit code 7, and the synthetic token prints as `[redacted]`.
3. Select **Timeout demo** and run it. Confirm that **Failed** appears with a timeout diagnostic.
4. Select **Cancellation demo**, run it, then click **Cancel** when the waiting message appears. Confirm **Cancelled**. Start it again and close the window while it is active to exercise shutdown cleanup.
5. Relaunch with the same data directory and open **Run history**. Check the target, workflow, timestamps, status, and exit information. Select a row to see its diagnostic.
6. In the temporary configuration, change `schema_version` to `99` and click **Reload configuration** in **Settings**. Verify that the error names the supported version and **Run sync** is disabled. Restore version `1` and reload.
7. Check the dashboard and history in both macOS appearances. Tab through the selectors and buttons to check focus and keyboard operation.

## Development checks

```sh
uv sync
uv run pytest
uv run ruff check .
uv run ruff format --check .
```

## Phase 1 limits

The dashboard uses one local command per sync workflow. The example simulates progress. History tracks runs rather than individual files. Cancellation cleans up processes in the launched process group. A subprocess that creates its own session can outlive that group. Startup marks active history from an unexpected shutdown as **Interrupted**, since DevFlow cannot verify the prior process's outcome.

Output redaction covers common labeled secrets, authentication headers, URL credentials, and private key blocks. It suppresses the rest of a stream after an oversized line. Arbitrary unlabeled values cannot reliably be identified as secrets. Scripts must handle sensitive output appropriately.

The native app was tested on Apple silicon. Minimum supported macOS version and Intel support remain open. See [ARCHITECTURE.md](ARCHITECTURE.md) and [ROADMAP.md](ROADMAP.md) for later phases.
