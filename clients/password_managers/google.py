"""Google Password Manager provider, driven through the user's signed-in default browser.

Google has no public API for saved passwords, so this automates passwords.google.com. No Google
credential is handled: the browser holds the session, and when Google asks to sign in again the tab is
brought forward for the user to do it. Page selectors live in data/password_managers.json.

See browsers.py for which browsers work and what they need.
"""
from __future__ import annotations

import contextlib
import json
import sys
import time
from pathlib import Path
from typing import Callable, List, Optional
from urllib.parse import urlencode, urlsplit

from .base import Account, AccountNotFound, Entry, PasswordManager, PasswordManagerError, Risk, RiskReport, Secret
from .browsers import get_browser

_PAGE_JS = Path(__file__).with_name("google_page.js")


class PageNotReady(PasswordManagerError):
    """The page is loading or on another host; polling may resolve it."""

    def __init__(self, message: str, host: Optional[str] = None):
        super().__init__(message)
        self.host = host


def _notify(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


class GooglePasswordManager(PasswordManager):
    def __init__(
        self,
        config: dict,
        browser=None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        notify: Callable[[str], None] = _notify,
    ):
        super().__init__(config)
        self._browser = browser or get_browser()
        self._sleep, self._clock, self._notify = sleep, clock, notify
        self._page_config = {**config["page"], "origin": config["base_url"]}
        self._source = _PAGE_JS.read_text(encoding="ascii")

    # -- interface ---------------------------------------------------------------------------

    def list_entries(self) -> List[Entry]:
        with self._page("/") as tab:
            # The list can render progressively: wait until its size holds between two polls.
            sizes: List[int] = []

            def settled(result: dict) -> bool:
                sizes.append(len(result["entries"]))
                return len(sizes) > 1 and sizes[-1] == sizes[-2] > 0

            found = self._wait(tab, "entries", settled, "No saved passwords were found on the page")["entries"]
        return [Entry(id=e["id"], label=e["label"]) for e in found]

    def list_accounts(self, entry_id: str) -> List[Account]:
        with self._entry_page(entry_id) as (_, accounts):
            return accounts

    def get_password(self, account: Account) -> Secret:
        with self._entry_page(account.entry_id) as (tab, _):
            args = {"username": account.username}
            self._call(tab, "show", args)
            shown = self._wait(tab, "read", lambda r: r["value"], "The password could not be revealed", args)
            return Secret(shown["value"])

    def update_password(self, account: Account, new_password: Secret) -> None:
        args = {"username": account.username}
        with self._entry_page(account.entry_id) as (tab, _):
            self._call(tab, "open_edit", args)
            self._wait(tab, "edit_ready", lambda r: r["ready"], "The edit form did not open; nothing was changed", args)
            if not self._call(tab, "fill", {**args, "value": new_password.reveal()})["ok"]:
                raise PasswordManagerError("The new password could not be entered; nothing was changed")
            self._wait(tab, "can_save", lambda r: r["ready"], "Google did not allow saving; nothing was changed", args)
            self._call(tab, "save", args)
            self._wait(tab, "editing", lambda r: not r["editing"], "The save did not finish; check the entry manually")
        if self.get_password(account) != new_password:
            raise PasswordManagerError("The saved password does not match the new one; check the entry manually")

    def remove_password(self, account: Account) -> None:
        args = {"username": account.username}
        with self._entry_page(account.entry_id) as (tab, _):
            self._call(tab, "open_delete", args)
            self._wait(tab, "delete_ready", lambda r: r["ready"], "No delete confirmation appeared; check the entry manually")
            self._call(tab, "confirm_delete")
            self._wait(tab, "dialog_open", lambda r: not r["open"], "The delete did not finish; check the entry manually")
        if self._still_saved(account):
            raise PasswordManagerError("The account is still saved after deleting; check the entry manually")

    def risks(self) -> RiskReport:
        """What Google's Password Checkup lists. Anything unreadable is reported, never assumed safe."""
        path = self.config["page"]["checkup_path"]
        with self._page(path) as tab:
            seen: List[dict] = []

            def settled(result: dict) -> bool:
                seen.append(result)
                return not result["missing"] and len(seen) > 1 and seen[-1] == seen[-2]

            found = self._wait(
                tab, "risks", settled,
                "Password Checkup could not be read; open passwords.google.com/checkup, run the check, then retry",
            )
        report = RiskReport([Risk(r["id"], r["label"], r["category"]) for r in found["risks"]])
        for name, counts in found["categories"].items():
            if counts["reported"] is None and not counts["listed"] or (counts["reported"] or 0) > counts["listed"]:
                report.incomplete.append(f"{name}: open Password Checkup to see the full list")
        return report

    def diagnose(self) -> dict:
        """Check that the page still looks as expected, by opening the first entry. No secrets."""
        entries = self.list_entries()
        accounts = self.list_accounts(entries[0].id)
        return {
            "entries": len(entries),
            "accounts_in_first_entry": len(accounts),
            "usernames_detected": all(a.username is not None for a in accounts),
        }

    # -- page plumbing -----------------------------------------------------------------------

    def _still_saved(self, account: Account) -> bool:
        try:
            entries = self.list_entries()
        except PasswordManagerError as e:
            raise PasswordManagerError("Deleted, but the list could not be re-read to verify it; check manually") from e
        if account.entry_id not in {e.id for e in entries}:
            return False
        return account.username in {a.username for a in self.list_accounts(account.entry_id)}

    def _url(self, path: str) -> str:
        return f"{self.config['base_url']}{path}?{urlencode(self.config['url_params'])}"

    @contextlib.contextmanager
    def _page(self, path: str):
        tab = self._browser.open(self._url(path))
        try:
            yield tab
        finally:
            self._browser.close(tab)

    @contextlib.contextmanager
    def _entry_page(self, entry_id: str):
        parts = urlsplit(entry_id)
        prefix = self.config["page"]["entry_path_prefix"]
        if parts.path != entry_id or not entry_id.startswith(prefix) or ".." in entry_id:
            raise AccountNotFound("Invalid entry id; use an id returned by list")
        with self._page(entry_id) as tab:
            found = self._wait(tab, "accounts", lambda r: r["accounts"], "The entry's accounts could not be read")
            yield tab, [Account(entry_id, found["site"], u) for u in found["accounts"]]

    def _call(self, tab: str, op: str, args: Optional[dict] = None) -> dict:
        # json.dumps emits pure ASCII, so nothing depends on osascript's input encoding.
        call = ",".join(json.dumps(v) for v in (op, args or {}, self._page_config))
        raw = self._browser.js(tab, f"{self._source.strip()}({call})")
        try:
            result = json.loads(raw)
        except ValueError:
            # `from None`: the decode error carries the raw page reply.
            raise PageNotReady("The page did not respond (is JavaScript from Apple Events allowed in the browser?)") from None
        if "away" in result:
            raise PageNotReady("The browser is on another site", host=result["away"])
        if "loading" in result:
            raise PageNotReady("The page is still loading")
        if "error" in result:
            raise PasswordManagerError(f"Unexpected page layout during {op}: {result['error']}")
        return result

    def _wait(self, tab: str, op: str, done: Callable[[dict], object], failure: str, args: Optional[dict] = None) -> dict:
        """Poll op until done(result), pausing for the user if Google wants them to sign in."""
        deadline = self._clock() + self.config["page_timeout_seconds"]
        signing_in = False
        last_error = ""
        while True:
            try:
                result = self._call(tab, op, args)
                if signing_in:
                    signing_in = False
                    deadline = self._clock() + self.config["page_timeout_seconds"]
                if done(result):
                    return result
                last_error = ""
            except PageNotReady as e:
                last_error = str(e)
                if e.host in self.config["sign_in_hosts"] and not signing_in:
                    signing_in = True
                    deadline = self._clock() + self.config["sign_in_timeout_seconds"]
                    self._notify("Google wants you to sign in again: complete it in the browser window that was brought forward.")
                    self._browser.focus(tab)
            except PasswordManagerError as e:
                last_error = str(e)
            if self._clock() >= deadline:
                if signing_in:
                    raise PasswordManagerError("Timed out waiting for the Google sign-in")
                raise PasswordManagerError(f"{failure}. {last_error}".strip())
            self._sleep(self.config["poll_seconds"])
