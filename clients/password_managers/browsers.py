"""Drive the user's default browser (macOS, AppleScript), using whatever it is signed in to.

The default is whichever app handles https links; set PASSWORD_BROWSER (a name from
data/browsers.json) to override. Chromium browsers and Safari need "Allow JavaScript from
Apple Events" turned on. Firefox has no AppleScript support, so it can't be driven.
Windows and Linux are not supported.
"""
from __future__ import annotations

import abc
import json
import plistlib
import subprocess
from pathlib import Path
from typing import Callable, Optional

from clients import arc_browser
from clients.arc_browser import quote_applescript as _q
from clients.common import get_env_credential

from .base import PasswordManagerError

CONFIG_PATH = Path(__file__).resolve().parents[2] / "data" / "browsers.json"
_HANDLERS = ["defaults", "export", "com.apple.LaunchServices/com.apple.launchservices.secure", "-"]


def load_browsers(path: Path = CONFIG_PATH) -> dict:
    with path.open(encoding="utf-8") as f:
        return json.load(f)


def _read_handlers() -> bytes:
    try:
        return subprocess.run(_HANDLERS, capture_output=True, check=True, timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        raise PasswordManagerError("Could not find the default browser (macOS only)") from None


def default_bundle_id(fallback: str, read: Callable[[], bytes] = _read_handlers) -> str:
    """Bundle id of the https handler. macOS records none while Safari is still the default."""
    try:
        handlers = plistlib.loads(read()).get("LSHandlers", [])
    except (plistlib.InvalidFileException, ValueError):
        raise PasswordManagerError("Could not read the default browser setting") from None
    for handler in handlers:
        if handler.get("LSHandlerURLScheme") == "https" and handler.get("LSHandlerRoleAll"):
            return handler["LSHandlerRoleAll"]
    return fallback


class Browser(abc.ABC):
    """open() returns an opaque tab handle that the other methods take."""

    def __init__(self, bundle_id: str, run: arc_browser.Runner = arc_browser.run_applescript_private):
        self.bundle_id = bundle_id

        def safe_run(script: str) -> str:
            try:
                return run(script)
            except (RuntimeError, subprocess.SubprocessError):
                raise PasswordManagerError(
                    "Could not control the browser. Check that 'Allow JavaScript from Apple Events' is on "
                    "and that this app has Automation permission."
                ) from None

        self._run = safe_run

    def _tell(self, body: str) -> str:
        return self._run(f"tell application id {_q(self.bundle_id)}\n{body}\nend tell")

    @abc.abstractmethod
    def open(self, url: str) -> str: ...

    @abc.abstractmethod
    def js(self, tab: str, script: str) -> str:
        """Run script once (never retried: a click or save must not run twice)."""

    @abc.abstractmethod
    def focus(self, tab: str) -> None: ...

    @abc.abstractmethod
    def close(self, tab: str) -> None: ...


class ChromiumBrowser(Browser):
    def open(self, url: str) -> str:
        return self._tell(
            f"set w to make new window\nset URL of active tab of w to {_q(url)}\nreturn (id of active tab of w) as text"
        )

    def _on_tab(self, tab: str, action: str) -> str:
        return self._tell(
            "repeat with w in windows\nset i to 0\nrepeat with t in tabs of w\nset i to i + 1\n"
            f"if ((id of t) as text) is {_q(tab)} then\n{action}\nend if\n"
            'end repeat\nend repeat\nerror "tab not found"'
        )

    def js(self, tab: str, script: str) -> str:
        return self._on_tab(tab, f"return execute t javascript {_q(script)}")

    def focus(self, tab: str) -> None:
        self._on_tab(tab, "set active tab index of w to i\nset index of w to 1\nactivate\nreturn")

    def close(self, tab: str) -> None:
        self._on_tab(tab, "close t\nreturn")


class SafariBrowser(Browser):
    """Safari has no tab ids, so each tab is its own window."""

    def open(self, url: str) -> str:
        return self._tell(f"make new document with properties {{URL:{_q(url)}}}\nreturn (id of front window) as text")

    def js(self, tab: str, script: str) -> str:
        return self._tell(f"return do JavaScript {_q(script)} in current tab of window id {int(tab)}")

    def focus(self, tab: str) -> None:
        self._tell(f"set index of window id {int(tab)} to 1\nactivate")

    def close(self, tab: str) -> None:
        self._tell(f"close window id {int(tab)}")


class ArcBrowser(Browser):
    def open(self, url: str) -> str:
        return arc_browser.open_tab(url, self._run)

    def js(self, tab: str, script: str) -> str:
        return arc_browser.unquote(arc_browser.tab_js(tab, script, self._run, retries=0))

    def focus(self, tab: str) -> None:
        arc_browser.focus_tab(tab, self._run)

    def close(self, tab: str) -> None:
        arc_browser.close_tab(tab, self._run)


_ENGINES = {"chromium": ChromiumBrowser, "safari": SafariBrowser, "arc": ArcBrowser}


def get_browser(name: Optional[str] = None, read: Callable[[], bytes] = _read_handlers, **kwargs) -> Browser:
    """The named browser, else $PASSWORD_BROWSER, else the system default."""
    config = load_browsers()
    supported = config["supported"]
    name = name or get_env_credential(config["env_override"])
    if name:
        if name not in supported:
            raise PasswordManagerError(f"Unsupported browser {name!r}. Supported: {', '.join(supported)}")
        spec = supported[name]
    else:
        bundle = default_bundle_id(config["fallback_bundle_id"], read)
        spec = next((s for s in supported.values() if s["bundle_id"].lower() == bundle.lower()), None)
        if spec is None:
            raise PasswordManagerError(
                f"Your default browser ({bundle}) can't be automated. Set {config['env_override']} to one of: "
                + ", ".join(supported)
            )
    return _ENGINES[spec["engine"]](spec["bundle_id"], **kwargs)
