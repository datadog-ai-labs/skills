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


# --- preflight --------------------------------------------------------------

import argparse


def preflight_args():
    return argparse.Namespace(site=None, pup="pup", org=None)


def run_preflight(monkeypatch, *, site_from_pup=None, current_org=None,
                  accounts=None, installations=None, stale=None):
    if site_from_pup is not None:
        monkeypatch.setattr(gs, "site_from_pup", lambda *a, **k: site_from_pup)
    if current_org is not None:
        monkeypatch.setattr(gs, "current_org", lambda *a, **k: current_org)
    if accounts is not None:
        monkeypatch.setattr(gs, "fetch_accounts", lambda *a, **k: accounts)
    if installations is not None:
        def fetch(pup, site, org=None):
            if stale is not None:
                raise stale
            return installations
        monkeypatch.setattr(gs, "fetch_installations", fetch)
    import io, contextlib
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = gs.cmd_preflight(preflight_args())
    return code, json.loads(out.getvalue())


def test_preflight_green_run_asks_only_the_org_question(monkeypatch):
    code, payload = run_preflight(
        monkeypatch,
        site_from_pup="datadoghq.com",
        current_org=(["acme-org"], True),
        accounts=[],
        installations={})
    assert code == 0
    assert payload["status"] == "needs-input"
    assert payload["site"] == "datadoghq.com"
    assert payload["org_name"] == "acme-org"
    assert payload["permission"] == "granted"
    assert [d["kind"] for d in payload["decisions"]] == ["confirm_org"]


def test_preflight_existing_accounts_ask_stop_or_continue(monkeypatch):
    code, payload = run_preflight(
        monkeypatch,
        site_from_pup="datadoghq.com",
        current_org=(["acme-org"], True),
        accounts=[{"id": "1", "account_name": "acme", "repository_count": 3}],
        installations={13572468: {"name": "acme", "status": "LINKED_TO_THIS_ORG",
                                  "suspended_at": None}})
    assert code == 0
    decision, = payload["decisions"]
    assert decision["kind"] == "existing_accounts"
    assert "acme (3 repos)" in decision["question"]
    assert "stop" in decision["question"]


def test_preflight_blocked_without_integrations_manage(monkeypatch):
    code, payload = run_preflight(
        monkeypatch,
        site_from_pup="datadoghq.com",
        current_org=(["acme-org"], False),
        accounts=[],
        installations={})
    assert code == 2
    assert payload["status"] == "blocked"
    assert payload["decisions"][0]["kind"] == "permission"


def test_preflight_blocked_when_unauthenticated(monkeypatch):
    def raise_unauthenticated(*a, **k):
        raise gs.GitHubError("pup is not authenticated — run `pup auth login`, then retry")
    monkeypatch.setattr(gs, "site_from_pup", raise_unauthenticated)
    import io, contextlib
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = gs.cmd_preflight(preflight_args())
    payload = json.loads(out.getvalue())
    assert code == 2
    assert payload["status"] == "blocked"
    assert payload["decisions"][0]["kind"] == "authenticate"


def test_preflight_blocked_when_pup_missing(monkeypatch):
    def raise_missing(*a, **k):
        raise gs.GitHubError("pup not found ('pup') — install the Datadog pup CLI")
    monkeypatch.setattr(gs, "site_from_pup", raise_missing)
    import io, contextlib
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = gs.cmd_preflight(preflight_args())
    payload = json.loads(out.getvalue())
    assert code == 2
    assert payload["decisions"][0]["kind"] == "install_pup"


def test_preflight_blocked_for_government_sites(monkeypatch):
    def raise_gov(*a, **k):
        raise gs.GitHubError(
            "this onboarding skill does not support Datadog for Government"
            " (ddog-gov.com); set up the integration from the Datadog app instead")
    monkeypatch.setattr(gs, "site_from_pup", raise_gov)
    import io, contextlib
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = gs.cmd_preflight(preflight_args())
    payload = json.loads(out.getvalue())
    assert code == 2
    assert payload["decisions"][0]["kind"] == "unsupported_site"


def test_preflight_reports_a_broken_installation_without_blocking(monkeypatch):
    code, payload = run_preflight(
        monkeypatch,
        site_from_pup="datadoghq.com",
        current_org=(["acme-org"], True),
        accounts=[],
        installations={},
        stale=stale_error())
    assert code == 0
    assert payload["status"] == "needs-input"
    assert payload["broken_installation"]["installation_id"] == 13572468


# --- connect ----------------------------------------------------------------

def connect_args(**overrides):
    base = dict(site="datadoghq.com", pup="pup", org=None, open=False,
                app_slug=None, continue_setup=False, interval=1.0,
                timeout=10.0, verify_timeout=10.0)
    base.update(overrides)
    return argparse.Namespace(**base)


def parse_json_stream(text):
    """The consecutive indented JSON objects one command printed."""
    decoder, objects, i, n = json.JSONDecoder(), [], 0, len(text)
    while i < n:
        while i < n and text[i] in " \t\r\n":
            i += 1
        if i >= n:
            break
        obj, i = decoder.raw_decode(text, i)
        objects.append(obj)
    return objects


def run_connect(monkeypatch, *, existing=None, installs=None, accounts=None,
                stale=None, verify=None, args=None):
    monkeypatch.setattr(gs, "fetch_accounts", lambda *a, **k: next(accounts))
    reads = {"n": 0}

    def installations(*a, **k):
        if stale is not None and reads["n"] >= 1:
            raise stale
        if installs is not None:
            value = installs[min(reads["n"], len(installs) - 1)]
            reads["n"] += 1
            return value
        return {}
    monkeypatch.setattr(gs, "fetch_installations", installations)
    monkeypatch.setattr(gs, "minted_install_url",
                        lambda *a, **k: "https://github.com/apps/datadog-official/installations/new")
    monkeypatch.setattr(gs, "link_installation",
                        lambda *a, **k: None)
    monkeypatch.setattr(gs, "webbrowser",
                        type("Browser", (), {"open": staticmethod(lambda url: True)}))
    if verify is not None:
        monkeypatch.setattr(gs, "verify_account", lambda *a, **k: verify)
    gs.time.monotonic = lambda: 0.0
    gs.time.sleep = lambda seconds: None
    import io, contextlib
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = gs.cmd_connect(args or connect_args())
    return code, parse_json_stream(out.getvalue())


def test_connect_happy_path_is_one_command(monkeypatch):
    code, lines = run_connect(
        monkeypatch,
        accounts=iter([[], [], [{"id": "7", "account_name": "acme",
                                "repository_count": 1}]]),
        installs=[{}, {13572468: {"name": "acme", "status": gs.LINKABLE,
                                  "suspended_at": None}}],
        verify={"sync_status": "done", "source_code_integration": True,
                "code_repositories": ["repo"], "code_repository_count": 1,
                "pr_comment_repositories": ["repo"], "pr_comment_repository_count": 1,
                "verified": True})
    assert code == 0
    assert lines[0]["phase"] == "authorize" and lines[0]["minted"] is True
    final = lines[-1]
    assert final["ok"] is True
    assert final["github_account_name"] == "acme"
    assert final["installation_id"] == 13572468


def test_connect_guard_refuses_without_continue(monkeypatch):
    code, lines = run_connect(
        monkeypatch,
        accounts=iter([[{"id": "7", "account_name": "acme",
                         "repository_count": 1}]]),
        args=connect_args(continue_setup=False))
    assert code == 2
    final = lines[-1]
    assert final["ok"] is False
    assert final["phase"] == "authorize"
    assert final["code"] == "existing_accounts"


def test_connect_survives_an_unreadable_installations_list(monkeypatch):
    code, lines = run_connect(
        monkeypatch,
        accounts=iter([[], [], [{"id": "7", "account_name": "acme",
                                "repository_count": 1}]]),
        installs=[{}],
        stale=stale_error(),
        verify={"sync_status": "done", "source_code_integration": True,
                "code_repositories": ["repo"], "code_repository_count": 1,
                "pr_comment_repositories": ["repo"], "pr_comment_repository_count": 1,
                "verified": True})
    assert code == 0
    final = lines[-1]
    assert final["ok"] is True
    assert final["installation_id"] is None
    assert final["broken_installation"]["installation_id"] == 13572468


def test_connect_reports_an_unverified_result_with_the_detail(monkeypatch):
    code, lines = run_connect(
        monkeypatch,
        accounts=iter([[], [], [{"id": "7", "account_name": "acme",
                                "repository_count": 1}]]),
        installs=[{}, {13572468: {"name": "acme", "status": gs.LINKABLE,
                                  "suspended_at": None}}],
        verify={"sync_status": "done", "source_code_integration": False,
                "code_repositories": [], "code_repository_count": 0,
                "pr_comment_repositories": [], "pr_comment_repository_count": 0,
                "verified": False})
    assert code == 2
    final = lines[-1]
    assert final["ok"] is False
    assert final["connected"] is True
    assert final["phase"] == "verify"
    assert final["code"] == "unverified"
    assert final["code_repositories"] == []


# --- connect resolves the installation id; status combines the re-check -----

def test_connect_resolves_installation_id_after_the_fallback(monkeypatch):
    """The accounts-only fallback polls blind; after verify, connect looks
    the installation id up itself when the list has become readable, so its
    final object needs no follow-up command."""
    gs.time.monotonic = lambda: 0.0
    gs.time.sleep = lambda seconds: None
    reads = {"installations": 0, "resolve": 0}

    def installations(*a, **k):
        reads["installations"] += 1
        if reads["installations"] == 1:  # the baseline read, still poisoned
            raise stale_error()
        # The resolve read after verify: readable again.
        reads["resolve"] += 1
        return {13572468: {"name": "acme", "status": "LINKED_TO_THIS_ORG",
                           "suspended_at": None}}

    accounts = iter([[], [], [{"id": "7", "account_name": "acme",
                                "repository_count": 1}]]),
    monkeypatch.setattr(gs, "fetch_accounts", lambda *a, **k: next(accounts[0]))
    monkeypatch.setattr(gs, "fetch_installations", installations)
    monkeypatch.setattr(gs, "minted_install_url",
                        lambda *a, **k: "https://github.com/apps/x/installations/new")
    monkeypatch.setattr(gs, "link_installation", lambda *a, **k: None)
    monkeypatch.setattr(gs, "webbrowser",
                        type("B", (), {"open": staticmethod(lambda url: True)}))
    monkeypatch.setattr(gs, "verify_account", lambda *a, **k: {
        "sync_status": "done", "source_code_integration": True,
        "code_repositories": ["repo"], "code_repository_count": 1,
        "pr_comment_repositories": ["repo"], "pr_comment_repository_count": 1,
        "verified": True})
    import io, contextlib
    out = io.StringIO()
    args = argparse.Namespace(site="datadoghq.com", pup="pup", org=None,
                              open=False, app_slug=None, continue_setup=True,
                              interval=1.0, timeout=10.0, verify_timeout=10.0)
    with contextlib.redirect_stdout(out):
        code = gs.cmd_connect(args)
    assert code == 0
    final = parse_json_stream(out.getvalue())[-1]
    assert final["ok"] is True
    assert final["installation_id"] == 13572468
    assert reads["resolve"] == 1


def status_args(**overrides):
    base = dict(site="datadoghq.com", pup="pup", org=None, account=None,
                interval=1.0, verify_timeout=10.0)
    base.update(overrides)
    return argparse.Namespace(**base)


def test_status_combines_accounts_installations_and_verify(monkeypatch):
    gs.time.monotonic = lambda: 0.0
    gs.time.sleep = lambda seconds: None
    monkeypatch.setattr(gs, "fetch_accounts", lambda *a, **k: [
        {"id": "7", "account_name": "acme", "repository_count": 1}])
    monkeypatch.setattr(gs, "fetch_installations", lambda *a, **k: (
        _ for _ in ()).throw(stale_error()))
    monkeypatch.setattr(gs, "verify_account", lambda *a, **k: {
        "sync_status": "done", "source_code_integration": True,
        "code_repositories": ["repo"], "code_repository_count": 1,
        "pr_comment_repositories": ["repo"], "pr_comment_repository_count": 1,
        "verified": True})
    import io, contextlib
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = gs.cmd_status(status_args())
    payload = json.loads(out.getvalue())
    assert code == 0
    assert payload["accounts"][0]["account_name"] == "acme"
    assert payload["broken_installation"]["installation_id"] == 13572468
    assert payload["account"] == "acme"
    assert payload["verified"] is True


def test_status_with_several_accounts_lists_without_verifying(monkeypatch):
    monkeypatch.setattr(gs, "fetch_accounts", lambda *a, **k: [
        {"id": "1", "account_name": "acme", "repository_count": 1},
        {"id": "2", "account_name": "other", "repository_count": 2}])
    monkeypatch.setattr(gs, "fetch_installations", lambda *a, **k: {})
    import io, contextlib
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = gs.cmd_status(status_args())
    payload = json.loads(out.getvalue())
    assert code == 0
    assert "account" not in payload
    assert "verified" not in payload
    assert len(payload["accounts"]) == 2


def test_status_with_no_accounts_reports_it(monkeypatch):
    monkeypatch.setattr(gs, "fetch_accounts", lambda *a, **k: [])
    monkeypatch.setattr(gs, "fetch_installations", lambda *a, **k: {})
    import io, contextlib
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = gs.cmd_status(status_args())
    payload = json.loads(out.getvalue())
    assert code == 2
    assert "no GitHub account is connected" in payload["error"]


def test_connect_healthy_with_zero_repos_is_a_success(monkeypatch):
    """The health gate is the integration's own signals (sync done, code
    readable); an org with nothing to read is a data note, not a failure —
    the recap must be able to go green."""
    code, lines = run_connect(
        monkeypatch,
        accounts=iter([[], [], [{"id": "7", "account_name": "acme",
                                "repository_count": 0}]]),
        installs=[{}],
        stale=stale_error(),
        verify={"sync_status": "done", "source_code_integration": True,
                "code_repositories": [], "code_repository_count": 0,
                "pr_comment_repositories": [], "pr_comment_repository_count": 0,
                "verified": False})
    assert code == 0
    final = lines[-1]
    assert final["ok"] is True
    assert final["connected"] is True
    assert final["verified"] is False
    assert "no repositories are readable yet" in final["note"]
    assert "phase" not in final


def test_status_healthy_with_zero_repos_exits_zero(monkeypatch):
    gs.time.monotonic = lambda: 0.0
    gs.time.sleep = lambda seconds: None
    monkeypatch.setattr(gs, "fetch_accounts", lambda *a, **k: [
        {"id": "7", "account_name": "acme", "repository_count": 0}])
    monkeypatch.setattr(gs, "fetch_installations", lambda *a, **k: {})
    monkeypatch.setattr(gs, "verify_account", lambda *a, **k: {
        "sync_status": "done", "source_code_integration": True,
        "code_repositories": [], "code_repository_count": 0,
        "pr_comment_repositories": [], "pr_comment_repository_count": 0,
        "verified": False})
    import io, contextlib
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = gs.cmd_status(status_args())
    payload = json.loads(out.getvalue())
    assert code == 0
    assert "note" in payload
