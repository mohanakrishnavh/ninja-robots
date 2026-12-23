"""Runs the real page script in headless Chromium against a local stand-in page (no network).

Skipped where Node + Playwright are unavailable. The stand-in shows the logic works; it can't
show that Google's live markup still matches (use the `doctor` command for that).
"""
import json
import subprocess
from pathlib import Path

import pytest

from clients.password_managers import AccountNotFound, PasswordManagerError, Secret, load_config, select_account
from clients.password_managers import google as g

BRIDGE = Path(__file__).parent / "fixtures" / "browser_bridge.js"


class BridgeBrowser:
    def __init__(self, proc):
        self.proc, self.focused = proc, 0

    def send(self, op, **kw):
        self.proc.stdin.write(json.dumps({"op": op, **kw}) + "\n")
        self.proc.stdin.flush()
        return json.loads(self.proc.stdout.readline())

    def open(self, url):
        return self.send("open", url=url)

    def js(self, tab, script):
        return self.send("js", tab=tab, script=script)

    def focus(self, tab):
        self.focused += 1
        self.send("focus", tab=tab)

    def close(self, tab):
        self.send("close", tab=tab)


@pytest.fixture(scope="module")
def process():
    try:
        proc = subprocess.Popen(["node", str(BRIDGE)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True)
    except OSError:
        pytest.skip("node is not installed")
    if not proc.stdout.readline():
        pytest.skip("Playwright or Chromium is not installed")
    yield proc
    proc.stdin.close()
    proc.wait(timeout=20)


@pytest.fixture
def make(process):
    def _make(**mode):
        browser = BridgeBrowser(process)
        browser.send("reset", mode=mode, store={
            "one": {"site": "example.com", "accounts": [{"username": "ann", "password": "fake-1"}]},
            "two": {"site": "shop.test", "accounts": [{"username": "ann", "password": "fake-a"},
                                                      {"username": "bob", "password": "fake-b"}]},
        })
        config = {**load_config()["providers"]["google"], "poll_seconds": 0.05,
                  "page_timeout_seconds": 1.5, "sign_in_timeout_seconds": 1.5}
        return g.GooglePasswordManager(config, browser=browser, notify=lambda m: None), browser
    return _make


def saved(browser):
    state = browser.send("inspect")
    assert state["open"] == 0, "every tab must be closed"
    return state["store"]


def test_list_waits_for_render_and_ignores_offsite_links(make):
    manager, browser = make()
    assert [(e.id, e.label) for e in manager.list_entries()] == [
        ("/password/one", "example.com"), ("/password/two", "shop.test")]
    assert manager.diagnose() == {"entries": 2, "accounts_in_first_entry": 1, "usernames_detected": True}
    saved(browser)


def test_reads_the_right_account_of_several(make):
    manager, browser = make()
    account = select_account(manager, "/password/two", "bob")
    assert account.site == "shop.test"
    assert manager.get_password(account).reveal() == "fake-b"
    saved(browser)


@pytest.mark.parametrize("new", ["n3w-pass", "q\"'\\ </script> $& \u00e9\u2022\U0001f600"])
def test_update_changes_only_the_target(make, new):
    manager, browser = make()
    manager.update_password(select_account(manager, "/password/two", "bob"), Secret(new))
    store = saved(browser)
    assert [a["password"] for a in store["two"]["accounts"]] == ["fake-a", new]
    assert store["one"]["accounts"][0]["password"] == "fake-1"


def test_remove_one_account_then_a_whole_entry(make):
    manager, browser = make()
    manager.remove_password(select_account(manager, "/password/two", "ann"))
    assert [a["username"] for a in saved(browser)["two"]["accounts"]] == ["bob"]
    manager.remove_password(select_account(manager, "/password/one"))
    assert list(saved(browser)) == ["two"]


def test_unpersisted_changes_are_reported_as_failures(make):
    manager, browser = make(ignoreWrites=True)
    account = select_account(manager, "/password/one")
    with pytest.raises(PasswordManagerError, match="does not match"):
        manager.update_password(account, Secret("n3w"))
    with pytest.raises(PasswordManagerError, match="still saved"):
        manager.remove_password(account)
    saved(browser)


def test_checkup_lists_risks_by_category(make):
    manager, browser = make(checkup=[["1 compromised password", ["one"]], ["2 reused passwords", ["one", "two"]],
                                     ["No weak passwords", []]])
    report = manager.risks()
    assert [(r.category, r.entry_id) for r in report.risks] == [
        ("compromised", "/password/one"), ("reused", "/password/one"), ("reused", "/password/two")]
    assert report.incomplete == []
    saved(browser)


def test_checkup_flags_hidden_items(make):
    manager, _ = make(checkup=[["3 compromised passwords", ["one"]], ["No reused passwords", []], ["Weak passwords", []]])
    assert [note.split(":")[0] for note in manager.risks().incomplete] == ["compromised", "weak"]


def test_unreadable_checkup_is_an_error_not_all_clear(make):
    manager, browser = make(checkup=[])
    with pytest.raises(PasswordManagerError, match="could not be read"):
        manager.risks()
    saved(browser)


def test_waits_for_user_to_sign_in_again(make):
    manager, browser = make(signIn=True)
    assert manager.get_password(select_account(manager, "/password/one")).reveal() == "fake-1"
    assert browser.focused == 1


def test_sign_in_timeout_never_touches_the_sign_in_page(make):
    manager, browser = make(signIn=True, neverSignIn=True)
    with pytest.raises(PasswordManagerError, match="sign-in"):
        manager.list_accounts("/password/one")
    saved(browser)


@pytest.mark.parametrize("bad", ["https://evil.example/password/x", "//evil.example/password/x", "/other",
                                 "/password/../x", "/password/a?x=1"])
def test_rejects_ids_that_leave_the_password_pages(make, bad):
    with pytest.raises(AccountNotFound):
        make()[0].list_accounts(bad)
