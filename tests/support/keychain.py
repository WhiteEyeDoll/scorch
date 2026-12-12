"""An in-memory stand-in for the OS keychain; the suite never touches a real one."""

from collections.abc import Callable

from keyring.errors import PasswordDeleteError

from scorch.application.credentials import KeychainBackend


class FakeKeychain(KeychainBackend):
    """Entries by (service, username), and the failures a test injects.

    It subclasses the protocol the credential store calls, so type checking
    holds its methods to the protocol's signatures.

    ``error`` is raised by every operation, ``write_error`` only by writes.
    ``on_get`` runs before a read answers, as another command could meanwhile.
    """

    def __init__(self) -> None:
        self.entries: dict[tuple[str, str], str] = {}
        self.available = True
        self.error: Exception | None = None
        self.write_error: Exception | None = None
        self.on_get: Callable[[str], None] | None = None

    def _check(self) -> None:
        if self.error is not None:
            raise self.error

    def get_password(self, service: str, username: str) -> str | None:
        self._check()
        if self.on_get is not None:
            self.on_get(username)
        return self.entries.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self._check()
        if self.write_error is not None:
            raise self.write_error
        self.entries[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self._check()
        if (service, username) not in self.entries:
            raise PasswordDeleteError("absent")
        del self.entries[(service, username)]
