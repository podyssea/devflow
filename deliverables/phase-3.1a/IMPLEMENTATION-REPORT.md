# DevFlow Phase 3.1A implementation report

## Local profile

The dedicated profile is under `~/Library/Application Support/DevFlow ExampleClient/`. Its directory mode is 0700, and the YAML and public trust file are mode 0600. The profile is outside the DevFlow repository. The pre-existing 19-client YAML and trust file were verified byte-for-byte, with identical modes, before and after setup. Real project paths and endpoints are kept in the private profile. The companion YAML in this deliverable uses placeholders.

The profile contains one project and one development environment. The recorded launcher requests confirmed that PyCharm, Finder, and Terminal receive the approved project directory, while TablePlus receives an app-only request. A recording browser handler received the configured management URL. These checks opened no external app or URL. No Compose settings were saved.

## Checkout and workflow

The approved directory is the Git checkout root. The read-only status check reported branch `master` and zero modified, staged, or untracked files. The sync script exists as a regular executable file with mode 0755. Its contents were not inspected. The exact real invocation is present as a local workflow with the project working directory. Its 300-second timeout is provisional until the developer can measure a separately approved run.

The environment remains bound to `sync-disabled`. Both Dashboard and menu-bar Run Sync controls were invoked in an offscreen Qt check with a recording executor. Each sent only the placeholder to the workflow service and produced a placeholder run record in temporary history. The controller and application dispatcher rejected an attempt to substitute the real workflow, even with confirmation. The current CLI launches the application and exposes no standalone runner for arbitrary workflow IDs. The real script was never executed, and the profile has no automatic restart action.

## SSH findings

No applicable authentication or routing override was found in the OpenSSH configuration files inspected. In the approved local agent session, one public identity was loaded. Its public fingerprint matched the established RSA public counterpart and the default OpenSSH RSA public companion. This supports two plausible routes for the ordinary Terminal command, since both agent authentication and a default key-file identity can be available. Local metadata cannot determine which route a previous OpenSSH session used. Earlier separately approved onboarding established that DevFlow's agent authentication works. The profile uses that mode and a dedicated copy of the matching trusted public host records. No remote connection, operations, credential lookup, or private-key read occurred during this milestone.

## Compatibility gaps

| Gap | Current behavior and consequence |
| --- | --- |
| Legacy Compose status | Earlier read-only observation reported Compose 1.23.1, project docker, and service second_client. That version did not advertise the all-container option used by DevFlow's fallback. Plain ps -q with field-limited inspect worked during that check. The current version, daemon, project, effective files, and services still need verification. |
| Combined service logs | DevFlow follows a single Compose service. Combined output would need an optional service selection with the omitted-service form of Compose logs. Cancelling log observation must continue to leave containers running. |
| Project-wide restart | The existing restart action addresses one Compose service and its replicas. It does not expose a project-wide restart action. A config edit may require the developer's separately managed restart. Normal code sync stays independent of lifecycle operations. |

No fixes, lifecycle actions, rebuild or recreation features, or audit changes were introduced.

## Verification

- `uv sync` passed using the existing offline package cache.
- `uv run pytest` passed all 74 existing tests. The suite used synthetic local fixtures.
- `uv run ruff check .`, `uv run ruff format --check .`, and `git diff --check` passed.
- Separate local checks validated permissions, schema, approved Git metadata, recorded launch requests, and inactive workflow dispatch protection.

## Proposed Phase 3.1B verification

1. Obtain approval for a narrowly scoped SSH and Compose observation. Connect with agent authentication and the independently trusted public host entry. Stop on an endpoint, key, or authentication mismatch.
2. With the approved working directory, verify `docker-compose version --short`, `config --services`, and the advertised status flags. Start with `ps -q` on older versions and use only field-limited inspect for returned IDs. Confirm the daemon, effective Compose project, and file order using available labels or an approved administrator-provided inventory. Do not fetch a full resolved configuration or environment variables.
3. Check ownership of host TCP port 9001 from running-container status. Treat it as shared and verify the owner before opening the browser interface. Browser navigation is separately approved.
4. With separate log access approval, first confirm supported options and then verify a bounded combined log tail. Stop observation independently of lifecycle. Start, stop, restart, down, volume removal, and the real sync are outside this check.
5. Keep Compose unconfigured in DevFlow while the account lacks an enforced read-only boundary. Report remaining compatibility gaps separately before considering implementation.

No company source files or logs were opened. Nothing was committed or pushed.
