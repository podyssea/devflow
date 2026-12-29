# DevFlow Phase 3.1D implementation report

Phase 3.1D adds **All services** log observation and an explicit **Restart project** action. Both were verified with synthetic Compose responses, recording adapters and disposable loopback SSH. The approved company host and private profile were outside this implementation and verification.

## Combined-service logs

- The Logs view offers **All services** and each configured service. The provider checks `logs --help` for follow, timestamps, monochrome output and tail options. The all-services command omits the service operand. Synthetic help for modern Compose and standalone 1.23.1 confirms the selected flags.
- Redaction runs before the output enters a subscription buffer. Identifiable replica prefixes are used to keep interleaved tracebacks independent. Unidentified records are displayed, including under search, and excluded from traceback assembly. Timestamp display, record and buffer limits, the discard counter, and local-only clear and copy behavior still apply.
- Changing the target or scope stops the old subscription, closes its output gate synchronously, and leaves subsequent output attached to the new subscription only. Cancelling log observation never calls a lifecycle action. On reconnect, SSH monitoring refreshes status and the user can start a fresh log observation.

## Project-wide restart

- **Restart project…** identifies the environment, SSH endpoint, Compose project, affected services and observed container instances. It explicitly warns that existing stopped containers may start. Large inventories are available under the dialog's details, with a summary shown in the confirmation.
- The application requires an expiring, single-use confirmation bound to the SSH session, route, daemon evidence when available, and observed inventory. It reserves the project, writes the initial audit record, and performs a fresh observation before dispatch. Changes in services, IDs, state, health, session or daemon evidence require another review. Stale or incomplete observations and audit failures block dispatch.
- Dispatch uses native Compose `restart` without a service operand. It shares the same project conflict guard as service operations. A nonzero exit from the dispatched restart may reflect a partial change, so the application persists an unknown outcome and retains the mutation guard. Standalone Compose still requires independently established daemon identity evidence for acknowledgement.
- DevFlow refreshes status after dispatch. The UI distinguishes successful command completion from refreshed, unavailable or failed status verification. An observation after a partial failure supplies container state and leaves the original command outcome unknown.
- Restart reuses existing containers and images and preserves volumes. It may start stopped containers. Some Compose configuration changes require recreation or rebuilt images through a separate workflow.

## Verification

| Check | Result |
| --- | --- |
| `uv sync` | Passed using the existing local dependency cache. |
| `uv run pytest` | **146 passed**, including all 117 existing tests and 29 new test cases. |
| `uv run ruff check .` | Passed. |
| `uv run ruff format --check .` | Passed. All 90 checked files were formatted. |
| `git diff --check` | Passed. The phase-only patch was also checked for applicability and whitespace against the reconstructed Phase 3.1C baseline. |
| Native macOS Qt smoke test | Opened the synthetic target, observed the interleaved stream, switched scope, reviewed the mixed-state restart dialog, and cancelled it. Closed the desktop and verified that the loopback SSH channels were released. |
| Loopback integration | Verified redacted combined output and two independent replica tracebacks, cancelled without changing fixture container state, and completed a confirmed restart against the in-memory Compose fixture. |

## Source and deliverables

- [Phase 3.1D-only source patch](phase-3.1d.patch)
- [New Compose log tests](../../tests/test_compose_logs.py), [updated operation and subscription tests](../../tests/test_remote_operations.py), and [updated loopback SSH tests](../../tests/test_remote_ssh.py)
- [Updated README](../../README.md) and [architecture](../../ARCHITECTURE.md)
- [Combined logs screenshot](screenshots/combined-logs.png) and [project restart confirmation screenshot](screenshots/restart-project-confirmation.png)
- [Proposed Phase 3.1E adoption plan](PHASE-3.1E-ADOPTION-PLAN.md)

## Known limitations

- Combined log following and project restart still need separate real-environment verification. Phase 3.1C's real compatibility check covered legacy read-only status.
- Combined traceback correlation depends on recognizable Compose source prefixes. Unidentified output stays visible and has no inferred replica attribution.
- The restart confirmation covers the observed inventory. A quiet status implementation can omit stopped containers, and external changes can occur between the last inspection and the restart. The stop-state warning applies to the whole project.
- Container IDs are required for an observed inventory to be eligible for project restart. A separate Docker CLI daemon ID remains insufficient to establish the daemon used by standalone Compose. An unknown standalone restart without verified identity evidence keeps its guard.
