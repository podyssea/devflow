# DevFlow product definition

DevFlow is a local-first macOS desktop and menu bar app for developers who work across an IDE, local scripts, remote services, and databases. It brings operational status and repeatable actions into one place while developers continue to work in PyCharm, use its Git tools, and inspect or edit records in TablePlus.

## Current development workflow

| Activity | Current tool or practice | DevFlow direction |
| --- | --- | --- |
| Python development and Git | PyCharm | Show local Git status and open the project in PyCharm. |
| File synchronisation | Existing `dev_syncer.sh` copies local project files to a remote development server | Invoke the configured script as supplied and track its output and outcome. |
| Remote access and containers | SSH and Docker Compose, including `docker-compose up` and occasional `docker-compose down -v` | Show environment status and offer explicit container actions. A default restart preserves volumes. |
| Container browser interface | Existing service on port 9001 | Open the configured URL. |
| Application logs | Remote terminal sessions | Stream logs and surface Python tracebacks with their surrounding output. |
| MySQL inspection and record edits | TablePlus | Add direct read-only inspection, table previews, and saved queries. Keep record editing in TablePlus for the initial product scope. |

Paths, hostnames, script invocations, commands, URLs, and connection settings vary by project and environment and are configurable. Credentials stay in macOS Keychain. Development and demos use synthetic data and separate test targets.

## First usable workflow

1. Launch the desktop app and select a configured synthetic project and environment.
2. Run its sync action from the dashboard. The action invokes a harmless local fixture script that simulates progress.
3. See progress and the final outcome in the dashboard. Cancel an active run from the same view.
4. Relaunch the app and find the run in local history, including its project, environment, timestamps, and outcome.

The first release slice uses a small fixture workflow to validate the execution path for a configured script. Before adopting the real sync script, verify its invocation and cancellation behavior and obtain approval for any connection to company infrastructure. Success means a developer can tell what ran, see actionable failure information, and distinguish a successful run from a cancelled or interrupted one.

## Interface and scope

The main window uses a macOS-inspired sidebar and a minimal dashboard, with shared typography, spacing, colors, and controls for light and dark themes. Add destinations as they become usable. The intended sidebar covers Dashboard, Projects, Synchronisation, Containers, Logs, Databases, Workflows, and Settings. The menu bar shows the selected environment and offers quick actions through the same application services as the main window.

Phase 2 adds local Git status and launch actions for PyCharm, TablePlus, Finder, and Terminal. Phase 3 adds SSH connections, Docker Compose controls, a management browser link, and live logs with Python traceback detection. Later phases add MySQL previews and saved queries, notifications, multi-step workflows, and configurable dashboard components. Integration providers can be replaced as infrastructure changes. The [roadmap](ROADMAP.md) gives the order and acceptance criteria.
