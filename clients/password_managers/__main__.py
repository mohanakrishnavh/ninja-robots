"""CLI used by the security plugin's skills: python3 -m clients.password_managers <command>

Passwords are never printed or accepted as arguments. They move only through the clipboard and
native dialogs, and every update or removal needs the user's click in a native dialog.
"""
from __future__ import annotations

import argparse
import json
import re
import signal
import subprocess
import sys
from typing import List, Optional

from . import audit, local_io
from .base import PasswordManager, PasswordManagerError, get_manager, load_config, search_entries, select_account


def _copy(manager: PasswordManager, args: argparse.Namespace, config: dict) -> None:
    account = select_account(manager, args.entry_id, args.username)
    secret = manager.get_password(account)
    seconds = config["clipboard_clear_seconds"] if args.clear_after is None else args.clear_after
    local_io.copy_to_clipboard(secret)
    print(f"Copied the password for {account.describe()}. Clearing the clipboard in {seconds}s.", flush=True)
    local_io.clear_clipboard_after(secret, seconds)
    print("Clipboard cleared.")


def _update(manager: PasswordManager, args: argparse.Namespace, config: dict) -> None:
    account = select_account(manager, args.entry_id, args.username)
    timeout = config["dialog_timeout_seconds"]
    if not args.generate:
        secret = local_io.ask_new_password(
            f"New password to save for {account.describe()}.\n\n"
            "This updates your password manager only, not the website.",
            timeout,
        )
        local_io.confirm(f"Replace the saved password for {account.describe()}? The old one is lost.", "Replace", timeout)
        manager.update_password(account, secret)
        print(f"Updated and verified the saved password for {account.describe()}.")
        return

    gen = config["generator"]
    secret = local_io.generate_password(
        args.length or gen["length"], "" if args.no_symbols else gen["symbols"], gen["min_length"]
    )
    local_io.copy_to_clipboard(secret)
    try:
        local_io.confirm(
            f"A new password for {account.describe()} is on your clipboard.\n\n"
            "1. Change it on the website now.\n2. Once the website accepts it, click Save here.\n\n"
            "Cancel only if you did NOT change it on the website.",
            "Save",
            timeout,
        )
        manager.update_password(account, secret)
    except local_io.Cancelled:
        local_io.clear_clipboard(secret)
        raise
    except BaseException:
        # The website may already use this password, so the clipboard could be its only copy.
        print("The new password is still on the clipboard. If the website already uses it, save it by hand now.",
              file=sys.stderr)
        raise
    local_io.clear_clipboard(secret)
    print(f"Updated and verified the saved password for {account.describe()}. Clipboard cleared.")


def _remove(manager: PasswordManager, args: argparse.Namespace, config: dict) -> None:
    account = select_account(manager, args.entry_id, args.username)
    local_io.confirm(
        f"Permanently remove the saved password for {account.describe()}?\n\nThis can't be undone here.",
        "Remove",
        config["dialog_timeout_seconds"],
    )
    manager.remove_password(account)
    print(f"Removed the saved password for {account.describe()} and verified it is gone.")


_HOST = re.compile(r"(?:https?://)?((?:[a-z0-9-]+\.)+[a-z]{2,})(?::\d+)?(?:/.*)?", re.IGNORECASE)


def change_password_url(site: str) -> str:
    """The site's standard change-password address (/.well-known/change-password), https only."""
    match = _HOST.fullmatch(site.strip())
    if not match:
        raise PasswordManagerError("This entry is not a website address; change the password in its app")
    return f"https://{match.group(1).lower()}/.well-known/change-password"


def _open_site(manager: PasswordManager, entry_id: str) -> None:
    url = change_password_url(manager.list_accounts(entry_id)[0].site)
    try:
        subprocess.run(["open", url], check=True, capture_output=True)  # default browser
    except (OSError, subprocess.SubprocessError):
        raise PasswordManagerError(f"Could not open the browser; visit {url}") from None
    print(f"Opened {url}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python3 -m clients.password_managers")
    parser.add_argument("--provider", help="provider name from data/password_managers.json")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("providers", help="list configured providers")
    sub.add_parser("doctor", help="check the provider works, without reading a password")
    risks = sub.add_parser("risks", help="list flagged passwords (no passwords)")
    risks.add_argument("--deep", action="store_true", help="read every password and audit it locally")
    risks.add_argument("--query", default="", help="with --deep, only entries matching this")
    risks.add_argument("--no-breach-check", action="store_true", help="with --deep, send no hash prefixes")
    sub.add_parser("change-site", help="open a site's change-password page").add_argument("entry_id")
    sub.add_parser("list", help="list entries (no passwords)").add_argument("query", nargs="?", default="")
    sub.add_parser("accounts", help="list the accounts in an entry (no passwords)").add_argument("entry_id")
    commands = {}
    for name, text in (
        ("copy", "copy a password to the clipboard, then clear it"),
        ("update", "replace a saved password"),
        ("remove", "delete a saved password"),
    ):
        commands[name] = sub.add_parser(name, help=text)
        commands[name].add_argument("entry_id")
        commands[name].add_argument("--username", help="required when the entry has several accounts")
    commands["copy"].add_argument("--clear-after", type=int, metavar="SECONDS")
    commands["update"].add_argument("--generate", action="store_true", help="generate instead of asking the user")
    commands["update"].add_argument("--length", type=int)
    commands["update"].add_argument("--no-symbols", action="store_true")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))  # so clipboard cleanup still runs
    try:
        config = load_config()
        if args.command == "providers":
            print(json.dumps({"default": config["default_provider"], "available": sorted(config["providers"])}))
            return 0
        manager = get_manager(args.provider, config)
        if args.command == "doctor":
            print(json.dumps(manager.diagnose(), indent=2))
        elif args.command == "risks":
            if args.deep:
                check = None if args.no_breach_check else audit.is_breached
                report = audit.audit(manager, args.query, check, config["generator"]["min_length"])
            else:
                report = manager.risks()
            print(json.dumps(report.to_dict(), indent=2))
        elif args.command == "change-site":
            _open_site(manager, args.entry_id)
        elif args.command == "list":
            print(json.dumps([e.to_dict() for e in search_entries(manager, args.query)], indent=2))
        elif args.command == "accounts":
            print(json.dumps([a.to_dict() for a in manager.list_accounts(args.entry_id)], indent=2))
        else:
            {"copy": _copy, "update": _update, "remove": _remove}[args.command](manager, args, config)
        return 0
    except PasswordManagerError as e:
        print(f"Error: {e}", file=sys.stderr)
    except Exception as e:  # noqa: BLE001 - a traceback or message could carry page data
        print(f"Error: unexpected {type(e).__name__}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
