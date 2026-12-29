# Working on DevFlow

Read the [product scope](PRODUCT.md), [architecture](ARCHITECTURE.md), and [roadmap](ROADMAP.md) before changing behavior. Phase 3 is approved. Obtain explicit approval before starting a later phase.

## Implementation conventions

- Keep application code under `src/devflow/` and tests under `tests/`. Use Python 3.12 or later and type hints throughout the codebase.
- Follow the architecture's dependency direction. Presentations call application services. Shell, SSH, database access, and persistence belong behind the appropriate contracts. Wire concrete implementations in the composition root.
- Prefer composition and small, capability-specific protocols. Introduce modules and dependencies as the current phase needs them. Keep changes scoped to the phase and update the documentation when behavior or a decision changes.
- Make project and server paths, commands, scripts, URLs, and connection settings configurable. Keep workflow definitions in configuration and implement supported step types in code.
- Handle failures explicitly. Give asynchronous operations clear timeout, cancellation, and cleanup behavior. Keep the Qt thread free of blocking I/O.

## Security and development boundaries

- Use macOS Keychain for credentials. Configuration may contain credential references, never passwords, database credentials, or SSH private key material. Redact sensitive details from output before displaying or persisting it and keep secrets out of diagnostics and test fixtures.
- Verify SSH host keys and fail closed for unknown or changed keys. Use bound SQL parameters for values and enforce initial read-only access with database grants.
- Require explicit confirmation for destructive operations through any entry point. Keep volume removal and `docker-compose down -v` out of default restart workflows.
- Use synthetic data, mock integrations, or disposable test services during development. Obtain explicit approval before contacting real company infrastructure. Keep company data off external services and avoid modifying existing company scripts or repositories.
- Obtain explicit approval before committing or pushing changes.

## Verification

Use `uv sync` to install dependencies. Run `uv run pytest`, `uv run ruff check .`, and `uv run ruff format --check .` for relevant changes and report the checks actually run. Cover business rules and integration contracts, including failure and cancellation. Smoke-test affected UI flows on macOS and use synthetic targets for integration checks.
