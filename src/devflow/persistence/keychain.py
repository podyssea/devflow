import asyncio
import hashlib
import sys
from pathlib import Path

from devflow.integrations.remote_contracts import RemoteError

SERVICE_PREFIX = "DevFlow SSH"


def profile_identity(directory: Path) -> str:
    """A stable, deterministic identifier for one profile's application
    data directory - derived purely from its own resolved canonical path,
    independent of the profile registry, so an unregistered profile
    launched via an explicit `DEVFLOW_DATA_DIR` override gets the same
    isolation as a registered one."""
    return hashlib.sha256(str(directory.resolve()).encode()).hexdigest()[:16]


def keychain_service(directory: Path) -> str:
    """The macOS Keychain service name for one profile, namespaced so two
    profiles that happen to configure the same credential reference string
    never resolve the same secret. This is a new, additional namespace -
    not a rename of the previously shared "DevFlow SSH" service - so an
    existing credential stored under the old shared name is not found
    under this one. See DEV-029 in ROADMAP.md for the migration this
    implies for any profile with a credential already stored."""
    return f"{SERVICE_PREFIX} ({profile_identity(directory)})"


class MacKeychain:
    def __init__(self, service: str) -> None:
        self._service = service

    async def get(self, reference: str) -> str:
        return await asyncio.to_thread(self._get, self._service, reference)

    @staticmethod
    def _get(service: str, reference: str) -> str:
        if sys.platform != "darwin":
            raise RemoteError("macOS Keychain is unavailable on this platform.")
        try:
            from keyring.backends.macOS import Keyring

            secret = Keyring().get_password(service, reference)
        except Exception:
            raise RemoteError(
                "Could not read the DevFlow credential from macOS Keychain."
            ) from None
        if not secret:
            raise RemoteError(
                "The configured DevFlow credential was not found in macOS Keychain."
            )
        return secret
