"""Provider-neutral password manager interface, value types and provider registry.

To support another password manager, subclass `PasswordManager` and add a block to
`data/password_managers.json` whose "class" is "module.path:ClassName". The CLI and skills
only use this interface, so they need no changes.
"""
from __future__ import annotations

import abc
import hmac
import importlib
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import List, Optional

CONFIG_PATH = Path(__file__).resolve().parents[2] / "data" / "password_managers.json"


class PasswordManagerError(Exception):
    """Base error. Messages are shown to the user and Claude, so must never contain a secret."""


class AccountNotFound(PasswordManagerError):
    pass


class AmbiguousAccount(PasswordManagerError):
    pass


class Secret:
    """In-memory password that can't be printed, formatted, serialized or pickled by accident."""

    __slots__ = ("_value",)

    def __init__(self, value: str):
        if not value:
            raise PasswordManagerError("Empty password")
        self._value = value

    def reveal(self) -> str:
        """The plaintext. Only call this where it is handed to the clipboard or the provider."""
        return self._value

    def __repr__(self) -> str:
        return "Secret(****)"

    __str__ = __repr__

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Secret):
            return NotImplemented
        return hmac.compare_digest(self._value.encode(), other._value.encode())

    __hash__ = None  # type: ignore[assignment]

    def __reduce__(self):
        raise TypeError("Secret cannot be serialized")


@dataclass(frozen=True)
class Entry:
    """A saved item in the manager's list; it may hold several accounts for one site."""

    id: str
    label: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Account:
    """One username within an entry. username is None when the provider can't determine it."""

    entry_id: str
    site: str
    username: Optional[str]

    def to_dict(self) -> dict:
        return asdict(self)

    def describe(self) -> str:
        return f"{self.site} ({self.username or 'no username'})"


@dataclass(frozen=True)
class Risk:
    """A flagged saved password. category is e.g. compromised, reused or weak."""

    entry_id: str
    label: str
    category: str
    username: Optional[str] = None

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class RiskReport:
    risks: List[Risk] = field(default_factory=list)
    incomplete: List[str] = field(default_factory=list)  # anything that could not be checked

    def to_dict(self) -> dict:
        return {"risks": [r.to_dict() for r in self.risks], "incomplete": self.incomplete}


class PasswordManager(abc.ABC):
    """What every provider implements. Authentication stays with the provider's own session."""

    def __init__(self, config: dict):
        self.config = config

    @abc.abstractmethod
    def list_entries(self) -> List[Entry]:
        """All saved entries, without passwords."""

    @abc.abstractmethod
    def list_accounts(self, entry_id: str) -> List[Account]:
        """Accounts within one entry, without passwords."""

    @abc.abstractmethod
    def get_password(self, account: Account) -> Secret:
        """Fetch one password."""

    @abc.abstractmethod
    def update_password(self, account: Account, new_password: Secret) -> None:
        """Replace the saved password. Return only once the change is verified."""

    @abc.abstractmethod
    def remove_password(self, account: Account) -> None:
        """Delete the saved account. Return only once the removal is verified."""

    def risks(self) -> RiskReport:
        """Risks the provider itself highlights. Providers without this can still be audited."""
        raise PasswordManagerError("This provider has no built-in checkup; use the deep audit")

    def diagnose(self) -> dict:
        """Optional, secret-free health information."""
        return {"entries": len(self.list_entries())}


def search_entries(manager: PasswordManager, query: str = "") -> List[Entry]:
    """Entries whose label contains query, case-insensitively."""
    return [e for e in manager.list_entries() if query.lower() in e.label.lower()]


def select_account(manager: PasswordManager, entry_id: str, username: Optional[str] = None) -> Account:
    """Resolve to exactly one account; never guess between several."""
    accounts = manager.list_accounts(entry_id)
    matches = accounts if username is None else [a for a in accounts if a.username == username]
    if not matches:
        raise AccountNotFound("No matching account in this entry")
    if len(matches) > 1:
        names = ", ".join(repr(a.username) for a in matches)
        raise AmbiguousAccount(f"Several accounts match; specify the username. Found: {names}")
    return matches[0]


def load_config(path: Path = CONFIG_PATH) -> dict:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def get_manager(provider: Optional[str] = None, config: Optional[dict] = None) -> PasswordManager:
    """Instantiate a configured provider (the default one when provider is None)."""
    config = config or load_config()
    name = provider or config["default_provider"]
    if name not in config["providers"]:
        raise PasswordManagerError(f"Unknown provider {name!r}. Available: {', '.join(sorted(config['providers']))}")
    settings = config["providers"][name]
    module, _, cls = settings["class"].partition(":")
    return getattr(importlib.import_module(module), cls)(settings)
