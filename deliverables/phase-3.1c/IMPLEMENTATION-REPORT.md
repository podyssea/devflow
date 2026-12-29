# DevFlow Phase 3.1C implementation report

Phase 3.1C adds capability-based status support for legacy standalone Docker Compose. Synthetic fixtures reproduce the options reported by Compose 1.23.1 in the Phase 3.1B discovery, including plain quiet output containing an exited container. The updated provider was exercised with synthetic data. Verification against the installed Docker 20.10.17 and Compose 1.23.1 binaries remains pending.

## Implementation and acceptance criteria

| Requirement | Result |
| --- | --- |
| Preserve modern JSON status | When both `--all` and `--format` are advertised, DevFlow uses `ps --all --format json`. Tests exercise JSON arrays and line-delimited JSON, including the Docker CLI plugin daemon guard. |
| Select legacy status from advertised capabilities | The provider reads `ps --help` without branching on a version string. The 1.23.1 fixture uses plain `ps -q`. DevFlow requests the all-containers flag on a quiet route only when that flag is advertised. |
| Distinguish option rejection and operational failures | Known option diagnostics invalidate the cached capabilities and recommend a refresh. Permission, authentication, daemon, transport, timeout and other command failures propagate through the normal error path. Raw stderr is excluded from returned errors. |
| Bound inspection to Compose containers | The complete quiet listing is validated before inspection. Only validated IDs are passed to `docker inspect --type container`. Templates request name, state, Compose service and project labels, and optional health. Tests reject invalid IDs, malformed state, missing required data and mismatched project labels. An absent optional project label or health check is supported. |
| Keep services and instances distinct | `config --services` supplies the configured services. Validated container observations supply instance state and health. Tests cover multiple replicas, exited containers, empty listings and configured services with no observed instances. |
| Handle disappearing containers and incomplete observations | When Docker reports that a listed ID has disappeared, DevFlow repeats the complete observation once. An inconsistent diagnostic or a second disappearance fails the observation. A previous snapshot stays stale and a target with no snapshot remains unavailable. |
| Cache capabilities by execution route | The bounded cache holds 32 SSH session and Compose route pairs. Reconnection or a changed configuration route triggers a new help probe. A recognized option mismatch or a guarded daemon mismatch invalidates the entry. |
| Preserve operation safety and target identity | The existing persistence, unresolved-operation guards, immutable targets, destructive-action controls and lifecycle semantics retain their regression coverage. Standalone Compose snapshots carry no Docker daemon identity inferred from a separate Docker CLI. |
| Preserve configuration contracts | YAML schema version 1 and ordered Compose file arguments require no migration. The private environment profile was kept outside this work. |

## Source and regression tests

- [Compose adapter](../../src/devflow/integrations/compose.py), [remote error contract](../../src/devflow/integrations/remote_contracts.py) and [SSH capture adapter](../../src/devflow/integrations/ssh.py).
- [Synthetic remote demo](../../examples/remote_demo.py) now advertises modern Compose status options.
- [New Compose status regressions](../../tests/test_compose_status.py), [updated operation and freshness regressions](../../tests/test_remote_operations.py) and [updated SSH regressions](../../tests/test_remote_ssh.py).
- [Updated README](../../README.md) and [architecture](../../ARCHITECTURE.md).
- [Phase 3.1C-only patch](phase-3.1c.patch), checked against the baseline reconstructed from the Phase 3 source archive and Phase 3.0.1 patch. It contains the source, tests and documentation changes.

## Verification

| Check | Result |
| --- | --- |
| `uv sync` | Passed using the local dependency cache. |
| `uv run pytest` | 117 passed, including the 74 existing tests and 43 new test cases. SSH integrations used disposable loopback fixtures. |
| `uv run ruff check .` | Passed. |
| `uv run ruff format --check .` | Passed. All 85 checked files were formatted. |
| `git diff --check` | Passed. The phase-only patch was also checked for applicability and whitespace against the reconstructed baseline. |

## Known limitations

- Plain quiet status can show only the IDs returned by the installed Compose command. The specific 1.23.1 route observed in Phase 3.1B included an exited container. A quiet listing from another release may omit stopped instances.
- Standalone Compose and a separate Docker CLI can resolve different daemons. Inspection uses the IDs returned by Compose and checks the project label when present. A standalone unknown mutation still requires the existing identity evidence for acknowledgement, which a standalone status refresh cannot provide on its own.
- Capability detection depends on recognizable help output. After an in-place executable or ambient route change that produces no mismatch, reconnect to force a new help probe.
- Combined-service logs and project-wide restart are outside this phase.

## Proposed read-only adoption check

Perform these steps only after separate authorization. Keep the private profile's Compose configuration disabled and use a one-off harness wired only to the status path. Stop if endpoint trust, agent authentication or target identity differs from the approved environment.

1. Open a session to the approved endpoint using the configured agent and existing trusted host record. Confirm the working directory and ordered Compose files through the developer or an approved deployment record. If the file order remains unresolved, stop before invoking the configured provider route. Project or container labels alone do not establish file order.
2. In the approved directory, independently verify `docker version --format '{{.Client.Version}} {{.Server.Version}}'`, `docker-compose --version` and `docker-compose ps --help`. Confirm the observed legacy options before querying status.
3. With the verified project and ordered files, run the provider's `config --services` and `ps -q` through the status harness. Compare its configured services and instance states with independent read-only commands using the same project and ordered files. For every returned ID, use the two field-limited templates from the adapter. If the listing is empty, do not change container state to manufacture test cases.
4. Repeat the status refresh on the same connection, then repeat after reconnecting. Confirm option reuse on the first refresh and a fresh help probe after reconnecting. Confirm that standalone Compose status has no daemon identity attached and that any unavailable observation is reported as such.
5. Record versions, advertised options, whether the ordered files were verified, and sanitised counts and state observations. Keep raw inspection output and logs out of the report. Leave log retrieval and lifecycle controls outside this verification.
