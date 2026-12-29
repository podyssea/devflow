import asyncio

from devflow.integrations.desktop_contracts import LaunchError, LaunchRequest
from devflow.integrations.desktop_process import OutputLimitExceeded, capture


class MacOSLauncher:
    def __init__(self, executable: str = "/usr/bin/open", timeout: float = 5.0) -> None:
        self._executable = executable
        self._timeout = timeout

    async def request_open(self, request: LaunchRequest) -> None:
        argv = [self._executable]
        if request.application_path is not None:
            try:
                exists = await asyncio.to_thread(request.application_path.is_dir)
            except OSError:
                raise LaunchError(
                    "Could not access the application bundle. Check its permissions."
                ) from None
            if not exists:
                raise LaunchError(
                    "The configured application bundle was not found. Check its path."
                )
            argv.extend(("-a", str(request.application_path)))
        elif request.bundle_id:
            argv.extend(("-b", request.bundle_id))
        else:
            raise LaunchError("Configure a macOS application for this action.")

        if request.target is not None:
            try:
                target_exists = await asyncio.to_thread(request.target.exists)
                if target_exists and request.requires_directory:
                    if not await asyncio.to_thread(request.target.is_dir):
                        raise LaunchError("This launcher requires a project directory.")
            except OSError:
                raise LaunchError(
                    "Could not access the launch target. Check its permissions."
                ) from None
            if not target_exists:
                raise LaunchError(
                    "The configured launch target does not exist. Check its path."
                )
            # End option parsing for the target. An absolute path also keeps it distinct from flags.
            argv.append(str(request.target))

        if request.args:
            argv.extend(("--args", *request.args))
        try:
            result = await capture(*argv, timeout=self._timeout)
        except TimeoutError:
            raise LaunchError(
                "macOS did not finish handling the open request in time."
            ) from None
        except (OSError, OutputLimitExceeded):
            raise LaunchError("Could not submit the open request to macOS.") from None
        if result.code:
            raise LaunchError(
                "macOS rejected the open request. Check that the selected app is installed and the target can be opened."
            )
