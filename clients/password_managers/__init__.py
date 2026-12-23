"""Password manager clients. No password is ever written to disk, logged, or passed in argv."""
from .base import (
    Account,
    AccountNotFound,
    AmbiguousAccount,
    Entry,
    PasswordManager,
    PasswordManagerError,
    Risk,
    RiskReport,
    Secret,
    get_manager,
    load_config,
    search_entries,
    select_account,
)

__all__ = [
    "Account",
    "AccountNotFound",
    "AmbiguousAccount",
    "Entry",
    "PasswordManager",
    "PasswordManagerError",
    "Risk",
    "RiskReport",
    "Secret",
    "get_manager",
    "load_config",
    "search_entries",
    "select_account",
]
