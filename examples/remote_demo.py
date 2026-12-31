"""Disposable local SSH server with an in-memory Compose fixture. Runs no shell commands."""

import asyncio
import json
import os
import shlex
import shutil
import sys
import tempfile
from pathlib import Path

import asyncssh
import yaml

SERVICES = ("api", "worker")
FIXTURE_DAEMON = "fixture-daemon"
DAEMON_PROBE = "docker info --format '{{.ID}}'"


class DemoCompose:
    def __init__(self) -> None:
        self.states = {"api": "running", "worker": "exited"}
        self.channels = 0

    async def handle(self, process: asyncssh.SSHServerProcess[str]) -> None:
        self.channels += 1
        try:
            command = process.command or ""
            if command == f"cd /fixture && {DAEMON_PROBE}":
                process.stdout.write(f"{FIXTURE_DAEMON}\n")
                process.exit(0)
                return
            if command.startswith("docker ps --filter status=running"):
                # Single-running-client pre-check: an idle daemon with no
                # foreign running containers.
                process.exit(0)
                return
            if command.startswith("docker network ls -q"):
                # No existing networks to report either way.
                process.exit(0)
                return
            guarded = (
                f"cd /fixture && ( daemon_id=$({DAEMON_PROBE}) && "
                f'[ "$daemon_id" = {FIXTURE_DAEMON} ] || exit 75; exec '
            )
            if command.startswith(guarded) and command.endswith(" )"):
                command = f"cd /fixture && {command[len(guarded) : -2]}"
            tokens = shlex.split(command)
            prefix = [
                "cd",
                "/fixture",
                "&&",
                "docker",
                "compose",
                "--project-name",
                "demo",
                "--file",
                "/fixture/compose.yaml",
            ]
            if tokens[: len(prefix)] != prefix:
                process.exit(2)
                return
            args = tokens[len(prefix) :]
            if args == ["config", "--services"]:
                process.stdout.write("\n".join(SERVICES) + "\n")
            elif args == ["config"]:
                # No declared network/subnet - the single-running-client
                # network-conflict check short-circuits as "nothing to
                # check" rather than needing a fake `docker network ls`
                # response too.
                process.stdout.write(
                    "services:\n"
                    + "".join(
                        f"  {name}:\n    image: demo/{name}\n" for name in SERVICES
                    )
                )
            elif args == ["ps", "--help"]:
                process.stdout.write(
                    "Options:\n  -a, --all       Show all containers\n"
                    "      --format string   Format output\n  -q, --quiet     Show IDs\n"
                )
            elif args == ["ps", "--all", "--format", "json"]:
                rows = [
                    {
                        "ID": f"{service_index:02x}{index:02x}".ljust(64, "0"),
                        "Service": service,
                        "Name": f"demo-{service}-{index}",
                        "State": state,
                        "Health": "healthy"
                        if service == "api" and state == "running"
                        else "",
                    }
                    for service_index, (service, state) in enumerate(
                        self.states.items(), 1
                    )
                    for index in range(1, 3 if service == "api" else 2)
                ]
                process.stdout.write("\n".join(map(json.dumps, rows)) + "\n")
            elif args == ["logs", "--help"]:
                process.stdout.write(
                    "Options:\n  -f, --follow       Follow log output\n"
                    "  -t, --timestamps   Show timestamps\n"
                    "      --no-color     Monochrome output\n"
                    "      --tail string  Lines to show\n"
                )
            elif (
                len(args) in (6, 7)
                and args[:5]
                == ["logs", "--follow", "--timestamps", "--no-color", "--tail"]
                and args[5].isdigit()
                and all(name in SERVICES for name in args[6:])
            ):
                await self.logs(process, args[6] if len(args) == 7 else None)
            elif args and args[0] in ("up", "stop", "restart"):
                remaining = (
                    args[4:]
                    if args[:4] == ["up", "--detach", "--no-recreate", "--no-build"]
                    else args[1:]
                )
                if len(remaining) > 1 or any(
                    item not in SERVICES for item in remaining
                ):
                    process.exit(2)
                    return
                await asyncio.sleep(0.2)
                for name in remaining or SERVICES:
                    self.states[name] = "exited" if args[0] == "stop" else "running"
            else:
                process.exit(2)
                return
            process.exit(0)
        except (BrokenPipeError, OSError):
            pass
        finally:
            self.channels -= 1

    @staticmethod
    async def logs(
        process: asyncssh.SSHServerProcess[str], service: str | None
    ) -> None:
        source = f"demo-{service or 'api'}-1"
        prefix = f"{source} | 2026-01-10T09:00:00Z "
        second = "demo-api-2 | 2026-01-10T09:00:00Z "
        process.stdout.write(
            prefix + "INFO Starting synthetic worker\n" + prefix + "Trace"
        )
        await asyncio.sleep(0.06)
        body = (
            "back (most recent call last):\n"
            + prefix
            + '  File "/fixture/worker.py", line 14, in process\n'
        )
        if service is None:
            body += (
                second
                + "INFO Loading sample request\n"
                + second
                + "Traceback (most recent call last):\n"
                + second
                + '  File "/fixture/api.py", line 28, in handle\n'
                + "Compose fixture attached to project streams\n"
            )
        body += (
            prefix
            + "    load_fixture()\n"
            + prefix
            + "ValueError: sample record has no identifier\n"
        )
        if service is None:
            body += second + "TimeoutError: sample request timed out\n"
            body += second + "WARN Synthetic retry scheduled\n"
        body += prefix + "INFO Synthetic worker recovered\n"
        body += prefix + "token=synthetic-fixture-token\n"
        process.stdout.write(body)
        while not process.channel.is_closing():
            await asyncio.sleep(0.1)


class DemoSSH(asyncssh.SSHServer):
    def __init__(self, client: asyncssh.SSHKey) -> None:
        self.client = client.convert_to_public()

    def begin_auth(self, username: str) -> bool:
        return True

    def public_key_auth_supported(self) -> bool:
        return True

    def validate_public_key(self, username: str, key: asyncssh.SSHKey) -> bool:
        return username == "demo" and key == self.client


async def start_server(
    directory: Path,
) -> tuple[asyncssh.SSHAcceptor, DemoCompose, Path]:
    host = asyncssh.generate_private_key("ssh-ed25519")
    client = asyncssh.generate_private_key("ssh-ed25519")
    key_path = directory / "demo-client"
    key_path.write_bytes(client.export_private_key())
    key_path.chmod(0o600)
    compose = DemoCompose()
    server = await asyncssh.listen(
        "127.0.0.1",
        0,
        server_host_keys=[host],
        server_factory=lambda: DemoSSH(client),
        process_factory=compose.handle,
        config=None,
        encoding="utf-8",
    )
    (directory / "known_hosts").write_bytes(
        f"[127.0.0.1]:{server.get_port()} ".encode() + host.export_public_key()
    )
    return server, compose, key_path


async def management_server(on_request: asyncio.Event) -> asyncio.Server:
    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(2):
                await reader.readuntil(b"\r\n\r\n")
                body = b"<title>DevFlow fixture</title><h1>Synthetic container management</h1>"
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nConnection: close\r\n"
                    + f"Content-Length: {len(body)}\r\n\r\n".encode()
                    + body
                )
                await writer.drain()
                on_request.set()
        except (
            TimeoutError,
            OSError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
        ):
            pass
        finally:
            writer.close()

    return await asyncio.start_server(serve, "127.0.0.1", 0, limit=8192)


def write_config(directory: Path, port: int, key_path: Path, browser_port: int) -> None:
    examples = Path(__file__).parent
    example = yaml.safe_load((examples / "config.example.yaml").read_text())
    project = example["projects"][0]
    project.pop("git_directory", None)
    (directory / "sample-project").mkdir(exist_ok=True)
    env = project["environments"][0]
    env["name"] = "Remote sandbox"
    env["ssh"] = {
        "hostname": "127.0.0.1",
        "port": port,
        "username": "demo",
        "auth": "key_file",
        "key_file": key_path.name,
        "known_hosts": "known_hosts",
    }
    env["compose"] = {
        "directory": "/fixture",
        "project_name": "demo",
        "files": ["compose.yaml"],
    }
    env["logs"] = {"tail": 50}
    env["management_url"] = f"http://127.0.0.1:{browser_port}/"
    (directory / "config.yaml").write_text(yaml.safe_dump(example, sort_keys=False))
    shutil.copyfile(examples / "sync_fixture.sh", directory / "sync_fixture.sh")


async def demo() -> int:
    with tempfile.TemporaryDirectory(prefix="devflow-remote-demo-") as temporary:
        directory = Path(temporary)
        server, _, key_path = await start_server(directory)
        browser = await management_server(asyncio.Event())
        async with server, browser:
            write_config(
                directory,
                server.get_port(),
                key_path,
                browser.sockets[0].getsockname()[1],
            )
            app = await asyncio.create_subprocess_exec(
                sys.executable,
                "-m",
                "devflow",
                env={**os.environ, "DEVFLOW_DATA_DIR": str(directory)},
            )
            try:
                return await app.wait()
            finally:
                if app.returncode is None:
                    app.terminate()
                    await app.wait()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(demo()))
