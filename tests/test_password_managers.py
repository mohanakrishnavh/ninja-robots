import hashlib
import json
import pickle
import plistlib
import subprocess
from types import SimpleNamespace

import pytest

from clients import arc_browser
from clients import password_managers as pm
from clients.password_managers import __main__ as cli
from clients.password_managers import audit, browsers, google, local_io


class MemoryManager(pm.PasswordManager):
    """A second provider: also shows that adding one needs only a class and a config block."""

    data = {}
    fail_update = False

    def list_entries(self):
        return [pm.Entry(k, k) for k in self.data]

    def list_accounts(self, entry_id):
        return [pm.Account(entry_id, entry_id, u) for u in self.data[entry_id]]

    def get_password(self, account):
        return pm.Secret(self.data[account.entry_id][account.username])

    def update_password(self, account, new_password):
        if self.fail_update:
            raise pm.PasswordManagerError("save failed")
        self.data[account.entry_id][account.username] = new_password.reveal()

    def remove_password(self, account):
        del self.data[account.entry_id][account.username]


@pytest.fixture
def env(monkeypatch):
    """CLI wired to the memory provider, a fake clipboard and a scriptable dialog."""
    config = pm.load_config()
    config["providers"]["memory"] = {"class": f"{__name__}:MemoryManager"}
    config["default_provider"] = "memory"
    monkeypatch.setattr(cli, "load_config", lambda: config)
    monkeypatch.setattr(MemoryManager, "data", {"site": {"ann": "fake-secret-1", "bob": "fake-secret-2"}})
    state = SimpleNamespace(clipboard="", dialogs=[], answer=lambda script: "ok")

    def clip(args, data=None):
        if args == ["pbcopy"]:
            state.clipboard = data
        return state.clipboard

    def dialog(script, timeout):
        state.dialogs.append(script)
        return state.answer(script)

    monkeypatch.setattr(local_io, "_run_clipboard", clip)
    monkeypatch.setattr(local_io, "_dialog", dialog)
    return state


def test_secret_does_not_leak():
    s = pm.Secret("fake-hunter2")
    assert "hunter2" not in f"{s} {s!r} {[s]}"
    for leak in (lambda: pickle.dumps(s), lambda: json.dumps(s)):
        with pytest.raises(TypeError):
            leak()
    assert s == pm.Secret("fake-hunter2") and s != pm.Secret("other")


def test_unknown_provider_and_ambiguous_account(env, monkeypatch):
    with pytest.raises(pm.PasswordManagerError, match="Available: google"):
        pm.get_manager("nope")
    manager = MemoryManager({})
    with pytest.raises(pm.AmbiguousAccount):
        pm.select_account(manager, "site")
    with pytest.raises(pm.AccountNotFound):
        pm.select_account(manager, "site", "zed")
    monkeypatch.setattr(google, "get_browser", lambda: object())
    assert isinstance(pm.get_manager("google"), google.GooglePasswordManager)


def test_copy_never_prints_and_clears(env, capsys):
    assert cli.main(["copy", "site", "--username", "ann", "--clear-after", "0"]) == 0
    out = capsys.readouterr()
    assert "fake-secret" not in out.out + out.err
    assert env.clipboard == ""


def test_clear_keeps_newer_clipboard_content(env):
    env.clipboard = "something else"
    local_io.clear_clipboard(pm.Secret("fake"))
    assert env.clipboard == "something else"


def test_update_with_typed_password(env, capsys):
    env.answer = lambda s: "typed-new" if "hidden answer" in s else "Replace"
    assert cli.main(["update", "site", "--username", "ann"]) == 0
    assert MemoryManager.data["site"] == {"ann": "typed-new", "bob": "fake-secret-2"}
    assert "typed-new" not in "".join(capsys.readouterr())


def test_update_mismatch_changes_nothing(env):
    answers = iter(["a", "b"])
    env.answer = lambda s: next(answers)
    assert cli.main(["update", "site", "--username", "ann"]) == 1
    assert MemoryManager.data["site"]["ann"] == "fake-secret-1"


def test_generated_update_saves_what_was_on_the_clipboard(env, capsys):
    seen = []
    env.answer = lambda s: seen.append(env.clipboard)
    assert cli.main(["update", "site", "--username", "ann", "--generate"]) == 0
    assert MemoryManager.data["site"]["ann"] == seen[0] and len(seen[0]) == 20
    assert env.clipboard == "" and seen[0] not in "".join(capsys.readouterr())


@pytest.mark.parametrize("error,kept", [(local_io.Cancelled, False), (local_io.DialogTimeout, True)])
def test_generated_password_kept_unless_cancelled(env, error, kept):
    def answer(script):
        raise error("x")
    env.answer = answer
    assert cli.main(["update", "site", "--username", "ann", "--generate"]) == 1
    assert bool(env.clipboard) is kept
    assert MemoryManager.data["site"]["ann"] == "fake-secret-1"


def test_generated_password_kept_when_save_fails(env, monkeypatch, capsys):
    monkeypatch.setattr(MemoryManager, "fail_update", True)
    assert cli.main(["update", "site", "--username", "ann", "--generate"]) == 1
    assert env.clipboard and "still on the clipboard" in capsys.readouterr().err


def test_remove_needs_the_dialog(env):
    def cancel(script):
        raise local_io.Cancelled("Cancelled by the user")
    env.answer = cancel
    assert cli.main(["remove", "site", "--username", "ann"]) == 1
    assert "ann" in MemoryManager.data["site"]
    env.answer = lambda s: "Remove"
    assert cli.main(["remove", "site", "--username", "ann"]) == 0
    assert list(MemoryManager.data["site"]) == ["bob"]
    assert "site (ann)" in env.dialogs[-1] and 'default button "Cancel"' in env.dialogs[-1]


def test_unexpected_errors_do_not_echo_details(env, monkeypatch, capsys):
    def boom(self, account):
        raise ValueError("fake-secret-1")
    monkeypatch.setattr(MemoryManager, "get_password", boom)
    assert cli.main(["copy", "site", "--username", "ann"]) == 1
    assert "fake-secret" not in "".join(capsys.readouterr())


def test_generator_classes_and_limits():
    value = local_io.generate_password(16, "!#").reveal()
    assert len(value) == 16 and any(c in "!#" for c in value) and any(c.isdigit() for c in value)
    assert local_io.generate_password(16, "").reveal().isalnum()
    with pytest.raises(pm.PasswordManagerError):
        local_io.generate_password(6, "!")


@pytest.mark.parametrize("code,error", [("(-128)", local_io.Cancelled), ("(5000)", local_io.DialogTimeout)])
def test_dialog_outcomes(monkeypatch, code, error):
    monkeypatch.setattr(local_io.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr=f"x {code}\n"))
    with pytest.raises(error):
        local_io.confirm("m", "Go", 5)


def test_typed_password_keeps_surrounding_spaces(monkeypatch):
    monkeypatch.setattr(local_io.subprocess, "run",
                        lambda *a, **k: SimpleNamespace(returncode=0, stdout=" p w \n", stderr=""))
    assert local_io.ask_new_password("m", 5).reveal() == " p w "


# -- risks ------------------------------------------------------------------------------------


def test_breach_check_sends_only_a_hash_prefix():
    digest = hashlib.sha1(b"fake-pass").hexdigest().upper()
    sent = []

    def fetch(prefix):
        sent.append(prefix)
        return f"{'0' * 35}:4\n{digest[5:]}:2"

    assert audit.is_breached(pm.Secret("fake-pass"), fetch)
    assert sent == [digest[:5]]
    assert not audit.is_breached(pm.Secret("fake-pass"), lambda p: f"{digest[5:]}:0")


def test_deep_audit_finds_weak_reused_compromised_without_leaking(env):
    MemoryManager.data = {"a": {"ann": "Str0ng-shared-value"}, "b": {"ann": "Str0ng-shared-value"}, "c": {"bob": "abc"}}
    report = audit.audit(MemoryManager({}), breach_check=lambda s: s.reveal() == "abc")
    assert sorted((r.label, r.category) for r in report.risks) == [
        ("a", "reused"), ("b", "reused"), ("c", "compromised"), ("c", "weak")]
    assert "shared-value" not in json.dumps(report.to_dict())


def test_audit_reports_failed_breach_checks(env):
    def down(secret):
        raise OSError("offline")
    assert len(audit.audit(MemoryManager({}), breach_check=down).incomplete) == 2


def test_provider_without_checkup_points_to_deep_audit(env, capsys):
    assert cli.main(["risks"]) == 1
    assert "deep audit" in capsys.readouterr().err
    assert cli.main(["risks", "--deep", "--no-breach-check"]) == 0


def test_change_password_url():
    assert cli.change_password_url("https://Example.com:8443/login") == "https://example.com/.well-known/change-password"
    for bad in ("My Bank App", "android://x@com.app/", "evil.com@good.com", "localhost"):
        with pytest.raises(pm.PasswordManagerError):
            cli.change_password_url(bad)


# -- browsers ---------------------------------------------------------------------------------


def _handlers(bundle):
    entry = [{"LSHandlerURLScheme": "https", "LSHandlerRoleAll": bundle}] if bundle else []
    return lambda: plistlib.dumps({"LSHandlers": entry})


@pytest.mark.parametrize("bundle,kind", [
    ("com.google.chrome", browsers.ChromiumBrowser),
    ("company.thebrowser.browser", browsers.ArcBrowser),
    (None, browsers.SafariBrowser),
])
def test_uses_the_default_browser(monkeypatch, bundle, kind):
    monkeypatch.delenv("PASSWORD_BROWSER", raising=False)
    assert type(browsers.get_browser(read=_handlers(bundle))) is kind


def test_browser_override_and_unsupported_default(monkeypatch):
    monkeypatch.delenv("PASSWORD_BROWSER", raising=False)
    with pytest.raises(pm.PasswordManagerError, match="firefox"):
        browsers.get_browser(read=_handlers("org.mozilla.firefox"))
    monkeypatch.setenv("PASSWORD_BROWSER", "brave")
    assert browsers.get_browser(read=_handlers(None)).bundle_id == "com.brave.Browser"


@pytest.mark.parametrize("kind", [browsers.ChromiumBrowser, browsers.SafariBrowser, browsers.ArcBrowser])
def test_page_scripts_run_once_and_errors_are_sanitized(kind):
    calls = []

    def run(script):
        calls.append(script)
        raise subprocess.TimeoutExpired("osascript fake-secret", 60)

    with pytest.raises(pm.PasswordManagerError) as e:
        kind("com.example", run=run).js("1", 'say("fake")')
    assert len(calls) == 1 and "fake-secret" not in str(e.value)


def test_private_applescript_uses_stdin_and_hides_errors(monkeypatch):
    calls = []

    def run(args, **kw):
        calls.append((args, kw["input"]))
        return SimpleNamespace(returncode=1, stdout="", stderr="syntax error near fake-secret")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(RuntimeError) as e:
        arc_browser.run_applescript_private("fake-secret")
    assert "fake-secret" not in str(e.value)
    assert calls == [(["osascript", "-"], "fake-secret")]
