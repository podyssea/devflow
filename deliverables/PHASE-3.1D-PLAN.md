# Proposed Phase 3.1D plan

## Combined-service log observation

- Add an **All services** choice alongside the existing individual services. Omit the service argument for combined observation. Retain the configured initial tail, timestamps, redaction, bounded buffering, local-only clear and existing stream cancellation.
- Verify available logging flags against captured modern and legacy help fixtures. Show a clear capability error if required options are absent. When a stable prefix exists, preserve the container or replica as the source for traceback assembly. Display unidentifiable records without joining them into another source's trace.
- Keep the subscription bound to the selected target and log scope. Changing the selection closes the previous subscription. Test interleaved replica output, cancellation, backpressure, permission failures and redaction. Include a regression for the existing single-service command.

## Project-wide restart

- Add an explicit **Restart project** action distinct from **Restart service**. Present the project, environment and impact on the existing project containers before dispatch. Use standalone `docker-compose restart` or plugin `docker compose restart` without a service operand and with the established project and ordered files. Document that restart preserves volumes and uses existing containers and images.
- Route the action through the existing application-layer target checks, conflict checks, audit-before-dispatch and persistent unknown-outcome protections. Bind confirmation to the resolved action and target. Refresh observed status after completion. Preserve the existing standalone daemon-identity requirements for acknowledging unknown outcomes.
- Test exact command construction, confirmation expiry and target changes, conflicting operations, audit-write failures, uncertain outcomes and post-action status. Keep rebuild, recreation and volume removal outside this change.

## Verification and release

- Preserve the existing 117 tests and run the complete local suite and lint checks. Verify both features using synthetic data, recording adapters and disposable loopback targets.
- A real combined-log check needs separate approval and a running project to verify live cancellation. A real project restart needs separate explicit mutation approval on a verified target. Use read-only status comparison for any later adoption check.
