# Phase 3.1C real-environment verification report

**Passed for the observed SecondClient development configuration.** DevFlow used the legacy quiet status route against the actual installation. It matched an independent observation of one exited container for the configured `second_client` service. Docker client and server both reported **20.10.17**, and standalone Docker Compose reported **1.23.1**.

## SSH and effective configuration

- SSH authenticated through the existing agent. DevFlow checked the endpoint against the independently trusted public host records. The physical working directory matched the approved SecondClient Compose directory.
- The effective file order was **1. `docker-compose.yml`**. The filename diagnostic from `docker-compose --verbose config --services`, run without explicit files, listed only that file. A file metadata check confirmed that it resolves inside the approved working directory. No override was selected.
- Neither `COMPOSE_FILE` nor `COMPOSE_PATH_SEPARATOR` was set to a nonempty value in the verification session. The targeted `.env` check found neither setting. The helper emitted only the effective filenames and presence flags. Compose's resolved configuration and `.env` contents were excluded from the returned output.
- The default invocation and an explicit invocation with project `docker` and that file returned the same configured service and container ID. The container's scoped labels independently confirmed project `docker` and service `second_client`. This verifies the default invocation in the tested SSH execution context. Changes to an interactive shell's environment may change later file selection.

## Actual provider route

Compose advertised `-q` / `--quiet`, `--services` and `--filter` for `ps`. It did not advertise `-a`, `--all` or `--format`. Each command ran from the approved working directory. The report uses `<working-directory>` and `<validated-container-id>` in place of the private path and container ID.

```text
docker-compose --project-name docker --file <working-directory>/docker-compose.yml ps --help
docker-compose --project-name docker --file <working-directory>/docker-compose.yml config --services
docker-compose --project-name docker --file <working-directory>/docker-compose.yml ps -q
docker inspect --type container --format <state-name-service-and-project-template> <validated-container-id>
docker inspect --type container --format <optional-health-template> <validated-container-id>
```

The two inspect templates requested only the container state and name, the Compose service and project labels, and optional health. The harness rejected inspection of IDs outside the validated quiet listing, any command outside the status allowlist, and mutation requests.

## Status comparison and cache

| Observation | Result |
| --- | --- |
| Independent default and explicit `config --services` and `ps -q` plus field-limited `docker container inspect` | One configured service, `second_client`, with one exited instance. No running instance and no reported health status. |
| Provider refresh 1 | Probed `ps --help` and matched the independent service, instance, state and health observation. |
| Provider refresh 2 on the same connection | Reused the cached capabilities and matched the independent observation again. |
| Provider refresh 3 after reconnecting | Probed `ps --help` again and matched the independent observation. |
| Daemon identity | All three provider snapshots omitted the daemon ID. Standalone Compose identity cannot be inferred safely from a separate Docker CLI. |

Every SSH connection opened for this verification was closed. Compose remained disabled in the private DevFlow profile. The check used no application logs, real sync, lifecycle operation or remote file write. Product code was untouched.

The local regression suite passed all 117 tests. `git diff --check` passed.

## Remaining compatibility limitations

- The live check covered one exited instance. Live running instances, replicas, populated health fields, disappearing containers and failures remain covered by synthetic tests only.
- Plain quiet status can report only the IDs returned by the installed Compose command. The observed legacy route included the exited instance.
- Standalone status does not establish a trusted daemon identity for acknowledging an unknown operation. This verification does not enable mutation controls in the private profile.
- Combined-service logs and project-wide restart are separate work. The [proposed Phase 3.1D plan](PHASE-3.1D-PLAN.md) is pending implementation approval.
