import asyncio
import sys

from devflow.integrations.remote_contracts import RemoteError

SERVICE = "DevFlow SSH"


class MacKeychain:
    async def get(self, reference: str) -> str:
        return await asyncio.to_thread(self._get, reference)

    @staticmethod
    def _get(reference: str) -> str:
        if sys.platform != "darwin":
            raise RemoteError("macOS Keychain is unavailable on this platform.")
        try:
            from keyring.backends.macOS import Keyring

            secret = Keyring().get_password(SERVICE, reference)
        except Exception:
            raise RemoteError(
                "Could not read the DevFlow credential from macOS Keychain."
            ) from None
        if not secret:
            raise RemoteError(
                "The configured DevFlow credential was not found in macOS Keychain."
            )
        return secret
