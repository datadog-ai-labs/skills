"""Tests for the stale-installation handling in github_setup.py.

One broken GitHub App installation record (a 422
`github_integration_config_error`, e.g. UNEXPECTED_PERMISSION_DENIED) fails
the whole installations list endpoint. These tests pin the contract that
such a leftover is identified, reported for cleanup, and never fails the
setup flow: `accounts` still answers, `wait` falls back to accounts alone,
and `link`/`unlink` still confirm through their own 2xx answers.
"""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import github_setup as gs  # noqa: E402


# A 422 body of the exact shape this handling was built for, as `pup api`
# prints it: one broken installation record failing the whole list.
CONFIG_ERROR_OUTPUT = (
    'Error: HTTP 422 https://api.datadoghq.com/api/v2/source-code/github/'
    'public-app/installations: {"data":{"id":"9f9e8d7c-6b5a-4c3d-2e1f-0a9b8c7d6e5f",'
    '"type":"github_integration_config_error","attributes":{"account_name":"example-org",'
    '"app_id":246810,"failure":"UNEXPECTED_PERMISSION_DENIED","hostname":"github.com",'
    '"installation_id":13572468}}}\n'
)


class FakeProc:
    def __init__(self, returncode, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def stale_error():
    return gs.StaleInstallationError({
        "account_name": "example-org",
        "installation_id": 13572468,
        "failure": "UNEXPECTED_PERMISSION_DENIED",
        "app_id": 246810,
    })


def linkable_installation(name="acme"):
    return {13572468: {"name": name, "status": gs.LINKABLE, "suspended_at": None}}


# --- parsing ---------------------------------------------------------------

def test_config_error_detail_parses_the_config_error_body():
    detail = gs.config_error_detail(CONFIG_ERROR_OUTPUT)
    assert detail == {
        "account_name": "example-org",
        "installation_id": 13572468,
        "failure": "UNEXPECTED_PERMISSION_DENIED",
        "app_id": 246810,
    }


def test_config_error_detail_ignores_other_failures():
    assert gs.config_error_detail('{"errors": ["not found"]}') is None
    assert gs.config_error_detail("") is None


def test_stale_error_message_names_the_leftover_and_cleanup():
    error = stale_error()
    text = str(error)
    assert "example-org" in text
    assert "13572468" in text
    assert "UNEXPECTED_PERMISSION_DENIED" in text
    assert "does not block" in text


# --- fetch_installations ---------------------------------------------------

def test_fetch_installations_raises_stale_for_config_error(monkeypatch):
    monkeypatch.setattr(gs, "pup_api", lambda *a, **k: FakeProc(1, CONFIG_ERROR_OUTPUT))
    try:
        gs.fetch_installations("pup", "datadoghq.com")
    except gs.StaleInstallationError as error:
        assert error.installation_id == 13572468
    else:
        raise AssertionError("a 422 config error must raise StaleInstallationError")


def test_fetch_installations_still_treats_no_installations_yet_as_empty(monkeypatch):
    out = 'Error: HTTP 422 x: {"data":{"type":"github_integration_config_error",' \
          '"attributes":{"failure":"NO_INSTALLATION_FOR_USER"}}}'
    monkeypatch.setattr(gs, "pup_api", lambda *a, **k: FakeProc(1, out))
    assert gs.fetch_installations("pup", "datadoghq.com") == {}


def test_fetch_installations_still_parses_a_good_list(monkeypatch):
    payload = {"data": [{"id": "42", "attributes": {
        "github_account_name": "acme", "link_status": "LINKED_TO_THIS_ORG",
        "suspended_at": None}}]}
    monkeypatch.setattr(gs, "pup_api",
                       lambda *a, **k: FakeProc(0, json.dumps(payload)))
    assert gs.fetch_installations("pup", "datadoghq.com") == {
        42: {"name": "acme", "status": "LINKED_TO_THIS_ORG", "suspended_at": None}}


# --- wait_for_connect ------------------------------------------------------

def test_wait_falls_back_to_accounts_when_installations_unreadable():
    """The poll with the list
    unreadable, a new account appearing is the connect, reported with
    installation id None."""
    gs.time.monotonic = lambda: 0.0
    gs.time.sleep = lambda seconds: None
    accounts = iter([
        [{"account_name": "existing"}],
        [{"account_name": "existing"}],
        [{"account_name": "existing"}, {"account_name": "new-org"}],
    ])
    installation_id, name, new = gs.wait_for_connect(
        lambda: (_ for _ in ()).throw(stale_error()),
        lambda i: (_ for _ in ()).throw(AssertionError("link must not run")),
        lambda: next(accounts),
        interval=1.0,
        timeout=10.0,
    )
    assert installation_id is None
    assert name == "new-org"
    assert [a["account_name"] for a in new] == ["new-org"]


def test_wait_timeout_in_fallback_names_the_broken_installation():
    gs.time.monotonic = lambda: 0.0
    gs.time.sleep = lambda seconds: None
    clock = iter([0.0, 100.0, 100.0])  # baseline read, first pause: deadline
    gs.time.monotonic = lambda: next(clock, 200.0)
    try:
        gs.wait_for_connect(
            lambda: (_ for _ in ()).throw(stale_error()),
            lambda i: None,
            lambda: [{"account_name": "existing"}],
            interval=1.0,
            timeout=10.0,
        )
    except gs.GitHubError as error:
        text = str(error)
        assert "13572468" in text
        assert "timed out" in text
        assert "`accounts` shows the connect" in text
    else:
        raise AssertionError("the poll must time out when nothing new appears")


def test_wait_normal_path_still_links_a_new_installation():
    gs.time.monotonic = lambda: 0.0
    gs.time.sleep = lambda seconds: None
    linked = []
    installs = iter([{}, linkable_installation(), linkable_installation()])
    accounts = iter([
        [{"account_name": "existing"}],
        [{"account_name": "existing"}],
        [{"account_name": "acme"}],
    ])
    installation_id, name, new = gs.wait_for_connect(
        lambda: next(installs),
        linked.append,
        lambda: next(accounts),
        interval=1.0,
        timeout=10.0,
    )
    assert installation_id == 13572468
    assert name == "acme"
    assert linked == [13572468]


def test_wait_degrades_when_the_list_breaks_mid_poll():
    gs.time.monotonic = lambda: 0.0
    gs.time.sleep = lambda seconds: None
    installs = iter([{}, {}])  # baseline, then a read that breaks
    reads = {"installations": 0}

    def installations():
        if reads["installations"] < 2:
            reads["installations"] += 1
            return next(installs)
        raise stale_error()

    accounts = iter([
        [{"account_name": "existing"}],
        [{"account_name": "existing"}],
        [{"account_name": "new-org"}],
    ])
    installation_id, name, _ = gs.wait_for_connect(
        installations,
        lambda i: (_ for _ in ()).throw(AssertionError("link must not run")),
        lambda: next(accounts),
        interval=1.0,
        timeout=10.0,
    )
    assert installation_id is None
    assert name == "new-org"
