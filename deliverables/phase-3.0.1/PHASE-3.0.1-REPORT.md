# DevFlow Phase 3.0.1 safety and reliability report

## Changes

- DevFlow writes the original remote operation record before dispatch. It restores unacknowledged unknown outcomes on startup, including interrupted operations and entries migrated from the Phase 3 schema.
- The application blocks remote mutations when audit recovery or an operation audit write fails. A failed acknowledgement leaves its guard active. Once written, an acknowledgement preserves the original operation and its unknown outcome.
- Acknowledgement binds the operation ID to a fresh observation of the original SSH endpoint, Compose execution route, and Docker daemon. An observation does not establish whether the original command completed or is still running. The operator must independently verify that it ended. DevFlow also checks for active work and observed container transitions.
- Conflicts are conservative across equal Compose project names, matching logical environments, and matching original routes. SSH host-key fingerprints authenticate the transport and do not establish Docker daemon identity.
- The Containers screen labels service counts and confirms the affected service, replicas, and resolved target before dispatch.
- Start remains detached Compose up with no rebuild or recreation. Stop and restart preserve volumes. The README documents when configuration changes may require recreation.

## Verification

| Check | Result |
|---|---|
| uv sync | Passed |
| uv run pytest | 74 passed, including all 67 existing tests |
| uv run ruff check . | Passed |
| uv run ruff format --check . | Passed |
| git diff --check | Passed |
| Native macOS smoke | Passed with actual loopback SSH and synthetic Compose, including the service confirmation and persisted acknowledgement dialog |

Regression coverage includes startup recovery failure, failed initial and final writes, failed acknowledgement persistence, restart after acknowledgement, migration of the old SQLite schema, stale and incorrect observations, ongoing work, configuration changes, and host-key rotation.

## Limits

Matching Compose project names can block unrelated Docker daemons in the same DevFlow data directory. Older audit entries and installations lacking verifiable original daemon identity remain protected. Separate application data directories and external tools are outside this guard. Docker daemon identity and command behavior were tested with synthetic fixtures.

The project README and architecture documentation describe the updated behavior. No company systems or credentials were used, nothing was committed or pushed, and no later phase was started.
