# DevFlow Phase 3.1.1 environment discovery

## Confirmed and pending

The developer uses PyCharm and Git, an existing dev_syncer.sh for transfer, SSH and Terminal, remote Docker Compose, a browser-based management interface, and TablePlus for MySQL. The repository confirms that DevFlow supports local Git status and app launchers, direct SSH with pinned host keys, Compose status and service logs, and a management link. The actual environment values and the details below remain unverified. Keep real values in a local configuration directory outside the repository.

| Area | Information needed from the developer |
|---|---|
| Local workspace and PyCharm | Absolute project directory and Git root if different. PyCharm edition, bundle ID or app path, the project target, and any required non-secret launch arguments. |
| SSH authentication and trust | Hostname or literal IP, port, username, agent or key-file reference, and whether VPN, an SSH alias, a jump host, or interactive authentication is involved. Identify the trust file and the independent source for the expected SHA-256 host fingerprint. Share references only. |
| Compose | Absolute remote working directory, exact executable and version, project name, file paths in order, and any Docker context, daemon override, profiles, environment setup, privilege elevation, or shell initialization. Identify the approved server-side read-only account or command policy. |
| Synchronisation | Script location, interpreter or invocation, arguments, working directory, direction and scope of transfer, deletion or overwrite behavior, prompts, exit codes, and retries. Clarify whether the normal follow-up is no action, restart, recreation, or rebuild. Developer description is enough for discovery. A script review would need separate approval. |
| Logs | Current monitoring command and whether it reads Compose stdout/stderr, files, journald, or another source. Specify the first eligible service and whether replicas, filters, or tail limits matter. Share no real log excerpts. |
| Browser and TablePlus | Approved management URL without credentials and any access route it requires. TablePlus bundle ID or app path, app-only launch or an approved local profile document, and whether startup restores a live database connection. No connection strings or passwords. |

## Compatibility gaps and adoption gates

- DevFlow has no read-only configuration switch for remote Compose. The controls still offer ordinary mutations when Compose is configured. Disabling volume removal only disables that separate action. A server-enforced restriction that permits the required reads and denies mutations is needed for enforceable read-only adoption. Unrestricted membership in the Docker group does not meet that requirement. Until a suitable account, intermediary, or policy is confirmed, leave Compose unconfigured in DevFlow.
- SSH supports a local agent or a referenced private key file with an optional Keychain passphrase reference. DevFlow uses the explicit endpoint and known_hosts file. OpenSSH aliases, ProxyJump, and password or keyboard-interactive authentication are not carried over automatically. An already authorized VPN providing direct reachability may work. A different access path needs separate review and approval.
- Compose accepts the executable form, optional binary path, working directory, ordered files, and project name. YAML does not expose arbitrary flags for Docker contexts, Compose profiles, or environment files. A login-shell alias, required setup command, or alternate daemon may produce a different result in DevFlow's non-interactive SSH session. Verify the daemon and the effective invocation with the administrator. The legacy fallback was verified with synthetic output and still needs verification on a real installation.
- The local command runner can represent an executable, argument list, working directory, and timeout. It has no interactive stdin, inherits a restricted environment, and may differ from PyCharm or Terminal. It cannot safely infer what follows a sync. Keep the placeholder workflow in place. Start uses up with no rebuild or recreation, restart uses existing images and containers, and recreation and rebuild are outside current controls.
- The Logs page follows Docker Compose service logs and offers an initial tail. It does not read remote files or journald or open a remote shell. A service can include multiple replicas. Redaction recognizes common patterns, so select a log source approved for unredacted input and keep the first sample small.
- The management link opens the browser and does not create tunnels or operate the management service. A launcher submits a macOS open request. TablePlus remains an external app and DevFlow does not verify its profile opening or enforce database read-only privileges.

## Staged onboarding and exact verification

The steps below are for a later approved onboarding session. Separate approvals are required before inspecting external files, opening the real environment, or viewing company logs. Leave sync, Compose mutations, and database access outside this plan.

1. **Validate locally with placeholders.** After approval to create the private working location, copy config.placeholder.yaml to a dedicated directory outside the repository and name it config.yaml. Set DEVFLOW_DATA_DIR to that directory. Launch from the DevFlow repository with the command below. Check that the selected environment is Development, Containers reports no SSH target, no management link is enabled, and Run sync still points to the intentionally failing harmless placeholder. Keep runtime SQLite files in the private directory.

   ```sh
   DEVFLOW_DATA_DIR="/ABSOLUTE/PATH/OUTSIDE/THE/REPOSITORY" uv run python -m devflow
   ```

2. **Verify local roots and launchers.** After the developer authorizes the named external locations, use the commands below to confirm that the Git root and working-tree status match the expected project. Keep the output on the Mac. Add the approved directory values to the private YAML and use Settings → Reload configuration. Refresh Git in Dashboard and compare the branch and counts with PyCharm. After separate launcher approval, open PyCharm and verify the intended project title without accepting unsolicited project tasks. For TablePlus, verify app-only launch only after confirming startup will not reconnect. Leave profile opening and queries outside this stage.

   ```sh
   git -C "$approved_git_directory" rev-parse --show-toplevel
   LC_ALL=C GIT_NO_LAZY_FETCH=1 GIT_TERMINAL_PROMPT=0 git --no-optional-locks -c core.fsmonitor=false -C "$approved_git_directory" status --porcelain=v2 --branch --untracked-files=all --ignore-submodules=none
   ```

3. **Verify SSH only.** After the route and connection are approved, have the developer verify the candidate public key using the command below and compare with the fingerprint received independently. Enroll the matching key for the exact hostname or [hostname]:port in a dedicated local known_hosts file. Add only the SSH section to the private configuration. In Containers, select Connect & refresh once, confirm the displayed endpoint and Connected state, then select Disconnect. Stop on any mismatch or trust error and have the expected key independently reverified.

   ```sh
   ssh-keygen -lf "$approved_host_public_key_file" -E sha256
   ```

4. **Verify Compose observation.** First obtain written confirmation that the account or command boundary denies remote mutations. Confirm it covers the actual read-side invocation, including the verified shell preflight and optional Docker daemon ID probe. After the approved read-only target is configured, select Containers → Connect & refresh. Compare the configured Compose project, service names, replica counts, state, and observation timestamp with the developer's read-only baseline. The provider reads with config --services and ps --all --format json. The Docker CLI plugin can also use info --format for daemon identity. A compatible legacy installation may use Compose-scoped IDs and field-limited inspect. Disconnect and confirm the last observation is marked Stale. Stop if aliases, context, daemon, services, or permissions differ. Verify the restriction through the administrator or a disposable fixture, without attempting a mutation on the real target.

5. **Verify approved log access and browser launch.** After separate approval for one named service and its log data, set tail: 10, select that service in Logs, start the stream, and confirm the source and timestamps. Stop immediately after verifying the sample. Confirm the stream stopped and use Clear local. Keep log content on the developer's Mac. After separate URL approval, click Open management and check the expected origin and landing page. Stop if an unexpected redirect, tunnel, or access prompt appears. Finish by disconnecting SSH and quitting DevFlow.

## Remaining risks and assumptions

Exact paths, non-interactive authentication, the Docker daemon and command policy, applicable Compose capabilities, log handling permissions, launcher behavior, and post-sync lifecycle are all pending. Read-only actions can still reveal branch metadata, container names, and sensitive log content. Current Compose conflict guards only coordinate within one DevFlow data directory and may conservatively block the same project name on unrelated daemons.

This milestone does not configure or connect to a real target. It makes no application or test changes. The accepted version previously passed 74 tests. A follow-up approval is required before any actual onboarding.
