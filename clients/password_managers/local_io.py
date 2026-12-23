"""Secret-safe local I/O on macOS: native dialogs, clipboard, and password generation."""
from __future__ import annotations

import secrets
import string
import subprocess
import time
from typing import Callable, List, Optional

from clients.arc_browser import quote_applescript as _q

from .base import PasswordManagerError, Secret

_CANCELLED, _TIMED_OUT = "-128", "5000"


class Cancelled(PasswordManagerError):
    """The user explicitly declined."""


class DialogTimeout(PasswordManagerError):
    """The user did not answer."""


def _dialog(script: str, timeout: int) -> str:
    """Run a dialog script. The script holds only prompts; a typed secret comes back on stdout."""
    script = (
        f"tell current application to activate\nset r to {script} giving up after {int(timeout)}\n"
        f'if gave up of r then error "timeout" number {_TIMED_OUT}\n'
    ) + ("return text returned of r" if "hidden answer" in script else "return button returned of r")
    try:
        proc = subprocess.run(["osascript", "-e", script], capture_output=True, text=True)
    except OSError:
        raise PasswordManagerError("Native dialogs need macOS (osascript)") from None
    if proc.returncode == 0:
        return proc.stdout[:-1] if proc.stdout.endswith("\n") else proc.stdout
    if f"({_CANCELLED})" in proc.stderr:
        raise Cancelled("Cancelled by the user")
    if f"({_TIMED_OUT})" in proc.stderr:
        raise DialogTimeout("No answer to the dialog")
    raise PasswordManagerError("Could not show a dialog")


def confirm(message: str, action: str, timeout: int) -> None:
    """Return only if the user clicks `action`; Cancel is the default button."""
    _dialog(
        f'display dialog {_q(message)} buttons {{"Cancel", {_q(action)}}} '
        'default button "Cancel" cancel button "Cancel" with icon caution',
        timeout,
    )


def ask_new_password(message: str, timeout: int) -> Secret:
    """Ask for a password twice, with hidden input."""
    def ask(prompt: str) -> Secret:
        return Secret(_dialog(f'display dialog {_q(prompt)} default answer "" with hidden answer', timeout))

    first = ask(message)
    if ask("Type the new password again to confirm.") != first:
        raise PasswordManagerError("The two passwords did not match; nothing was changed")
    return first


def generate_password(length: int, symbols: str, min_length: int = 12) -> Secret:
    """Random password with at least one character of each class. Pass symbols="" for none."""
    if length < min_length:
        raise PasswordManagerError(f"Use at least {min_length} characters")
    classes = [c for c in (string.ascii_lowercase, string.ascii_uppercase, string.digits, symbols) if c]
    while True:
        value = "".join(secrets.choice("".join(classes)) for _ in range(length))
        if all(any(ch in c for ch in value) for c in classes):
            return Secret(value)


def _run_clipboard(args: List[str], data: Optional[str] = None) -> str:
    try:
        return subprocess.run(args, input=data, capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.SubprocessError):
        raise PasswordManagerError("Clipboard access failed (needs macOS pbcopy/pbpaste)") from None


def copy_to_clipboard(secret: Secret) -> None:
    _run_clipboard(["pbcopy"], secret.reveal())


def clear_clipboard(secret: Secret) -> None:
    """Clear the clipboard, unless the user has since copied something else."""
    if _run_clipboard(["pbpaste"]) == secret.reveal():
        _run_clipboard(["pbcopy"], "")


def clear_clipboard_after(secret: Secret, seconds: float, sleep: Callable[[float], None] = time.sleep) -> None:
    """Block for `seconds`, then clear; also clears if interrupted."""
    try:
        sleep(seconds)
    finally:
        clear_clipboard(secret)
