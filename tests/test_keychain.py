import asyncio
from pathlib import Path

import pytest

from devflow.integrations.remote_contracts import RemoteError
from devflow.persistence.keychain import (
    SERVICE_PREFIX,
    MacKeychain,
    keychain_service,
    profile_identity,
)


def test_profile_identity_is_stable_and_directory_specific(tmp_path: Path) -> None:
    a = tmp_path / "profile-a"
    b = tmp_path / "profile-b"
    a.mkdir()
    b.mkdir()

    assert profile_identity(a) == profile_identity(a)  # stable across calls
    assert profile_identity(a) != profile_identity(b)  # distinct per directory

    # Equivalent spellings of the same directory resolve to the same identity.
    assert profile_identity(a) == profile_identity(Path(str(a) + "/."))


def test_keychain_service_is_namespaced_per_profile(tmp_path: Path) -> None:
    a = tmp_path / "profile-a"
    b = tmp_path / "profile-b"
    a.mkdir()
    b.mkdir()

    service_a = keychain_service(a)
    service_b = keychain_service(b)
    assert service_a != service_b
    assert service_a.startswith(SERVICE_PREFIX)
    assert service_b.startswith(SERVICE_PREFIX)
    # Not a rename of the old shared name - an existing credential stored
    # under the bare prefix is not found under either namespaced service.
    assert service_a != SERVICE_PREFIX


class FakeKeyring:
    """A synthetic, in-memory stand-in for `keyring.backends.macOS.Keyring`
    - never touches the real system Keychain. Mirrors two independent
    profiles' credential stores by service name, the way two real,
    isolated Keychain namespaces would behave."""

    store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, reference: str) -> str | None:
        return self.store.get((service, reference))


@pytest.fixture
def fake_keyring(monkeypatch: pytest.MonkeyPatch) -> type[FakeKeyring]:
    FakeKeyring.store = {}
    monkeypatch.setattr("keyring.backends.macOS.Keyring", FakeKeyring)
    monkeypatch.setattr("sys.platform", "darwin")
    return FakeKeyring


def test_two_profiles_with_the_same_reference_resolve_different_secrets(
    tmp_path: Path, fake_keyring: type[FakeKeyring]
) -> None:
    profile_a = tmp_path / "profile-a"
    profile_b = tmp_path / "profile-b"
    profile_a.mkdir()
    profile_b.mkdir()
    service_a = keychain_service(profile_a)
    service_b = keychain_service(profile_b)

    # Both profiles happen to use the identical reference string, but each
    # profile's own Keychain namespace holds its own, different secret.
    fake_keyring.store[(service_a, "ssh-key")] = "secret-for-profile-a"
    fake_keyring.store[(service_b, "ssh-key")] = "secret-for-profile-b"

    secret_a = asyncio.run(MacKeychain(service_a).get("ssh-key"))
    secret_b = asyncio.run(MacKeychain(service_b).get("ssh-key"))
    assert secret_a == "secret-for-profile-a"
    assert secret_b == "secret-for-profile-b"


def test_credential_under_the_old_shared_service_name_is_not_found_namespaced(
    tmp_path: Path, fake_keyring: type[FakeKeyring]
) -> None:
    """Proves the migration note is accurate: a credential stored before
    this change, under the old bare `SERVICE_PREFIX`, is genuinely absent
    from a profile's new namespaced service - nothing silently reuses it."""
    profile = tmp_path / "profile"
    profile.mkdir()
    fake_keyring.store[(SERVICE_PREFIX, "ssh-key")] = "pre-migration-secret"

    with pytest.raises(RemoteError, match="was not found in macOS Keychain"):
        asyncio.run(MacKeychain(keychain_service(profile)).get("ssh-key"))


def test_missing_credential_raises_actionable_error(
    tmp_path: Path, fake_keyring: type[FakeKeyring]
) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    with pytest.raises(RemoteError, match="was not found in macOS Keychain"):
        asyncio.run(MacKeychain(keychain_service(profile)).get("missing-ref"))
