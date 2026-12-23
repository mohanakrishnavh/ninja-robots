"""Provider-neutral password audit. Passwords stay in memory; results contain none, nor hashes.

The breach check uses the Have I Been Pwned range API: only the first 5 characters of a
password's SHA-1 hash are sent, and matching happens locally.
"""
from __future__ import annotations

import hashlib
import urllib.request
from typing import Callable, Dict, List, Optional

from .base import PasswordManager, PasswordManagerError, Risk, RiskReport, Secret, search_entries

RANGE_URL = "https://api.pwnedpasswords.com/range/"


def _fetch_range(prefix: str) -> str:
    request = urllib.request.Request(RANGE_URL + prefix, headers={"User-Agent": "password-audit", "Add-Padding": "true"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read().decode("ascii")


def _sha1(secret: Secret) -> str:
    return hashlib.sha1(secret.reveal().encode("utf-8")).hexdigest().upper()


def is_breached(secret: Secret, fetch: Callable[[str], str] = _fetch_range) -> bool:
    digest = _sha1(secret)
    for line in fetch(digest[:5]).splitlines():
        suffix, _, count = line.partition(":")
        if suffix.strip() == digest[5:] and int(count) > 0:  # padding rows have count 0
            return True
    return False


def is_weak(secret: Secret, username: Optional[str], min_length: int) -> bool:
    value = secret.reveal()
    classes = sum(any(map(test, value)) for test in (str.islower, str.isupper, str.isdigit))
    classes += any(not c.isalnum() for c in value)
    name = (username or "").split("@")[0].lower()
    return len(value) < min_length or (len(value) < 16 and classes < 3) or (len(name) > 3 and name in value.lower())


def audit(
    manager: PasswordManager,
    query: str = "",
    breach_check: Optional[Callable[[Secret], bool]] = is_breached,
    min_length: int = 12,
) -> RiskReport:
    """Read each password (slow on browser providers) and report compromised, weak and reused ones."""
    report = RiskReport()
    groups: Dict[str, list] = {}
    for entry in search_entries(manager, query):
        try:
            accounts = manager.list_accounts(entry.id)
        except PasswordManagerError:
            report.incomplete.append(f"could not read {entry.label}")
            continue
        for account in accounts:
            try:
                secret = manager.get_password(account)
            except PasswordManagerError:
                report.incomplete.append(f"could not read {account.describe()}")
                continue

            def add(category: str) -> None:
                report.risks.append(Risk(entry.id, entry.label, category, account.username))

            if is_weak(secret, account.username, min_length):
                add("weak")
            if breach_check:
                try:
                    if breach_check(secret):
                        add("compromised")
                except (OSError, ValueError):
                    report.incomplete.append(f"breach check failed for {account.describe()}")
            groups.setdefault(_sha1(secret), []).append((entry, account))
    for members in groups.values():
        if len(members) > 1:
            report.risks += [Risk(e.id, e.label, "reused", a.username) for e, a in members]
    return report
