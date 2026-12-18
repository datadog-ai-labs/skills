"""Tests for the --preflight mode of the GitHub Costs setup script.

One read-only call replaces the shell calls the host agent used to run one
approval at a time (pup auth status, pup --version, gh auth status, a
current_user read, and --list-targets): these tests pin its contract —
the decisions it names, the targets it folds in, and its blocked mapping.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import setup as costs  # noqa: E402


def test_preflight_ok_names_the_org_question_and_carries_targets(monkeypatch):
    monkeypatch.setattr(costs, "_validate_pup", lambda: {
        "site": "datadoghq.com", "org": None, "token_type": "bearer",
        "org_names": ["acme-org"],
    })
    monkeypatch.setattr(costs, "list_targets", lambda gh="gh": {
        "status": "ok", "gh_login": "octocat",
        "organizations": ["acme"], "enterprises": None,
        "enterprises_note": "Listing enterprises needs the gh read:enterprise scope",
    })
    result = costs.preflight()
    assert result["status"] == "needs-input"
    assert result["site"] == "datadoghq.com"
    assert result["org_name"] == "acme-org"
    decision, = result["decisions"]
    assert decision["kind"] == "confirm_org"
    assert "acme-org" in decision["question"]
    assert result["gh"] == {
        "gh_login": "octocat", "organizations": ["acme"], "enterprises": None,
        "enterprises_note": "Listing enterprises needs the gh read:enterprise scope",
    }


def test_preflight_gh_unavailable_asks_for_the_target(monkeypatch):
    monkeypatch.setattr(costs, "_validate_pup", lambda: {
        "site": "datadoghq.com", "org": None, "token_type": "bearer",
        "org_names": ["acme-org"],
    })
    monkeypatch.setattr(costs, "list_targets", lambda gh="gh": {
        "status": "gh_unavailable",
        "message": "The GitHub CLI is missing or not signed in; ask for the name instead.",
    })
    result = costs.preflight()
    assert result["status"] == "needs-input"
    kinds = [d["kind"] for d in result["decisions"]]
    assert kinds == ["confirm_org", "type_target"]
    assert "gh" not in result


def test_preflight_maps_blockers_to_decision_kinds(monkeypatch):
    def outdated():
        raise costs.SetupError(
            "pup_cli_outdated",
            "Pup 2 or later is required; the installed Pup is too old.",
            recoverable=True,
            details={"installed_version": "1.9.0",
                     "remediation": "Upgrade Pup from https://github.com/DataDog/pup/releases"},
        )
    monkeypatch.setattr(costs, "_validate_pup", outdated)
    result = costs.preflight()
    assert result["status"] == "blocked"
    decision, = result["decisions"]
    assert decision["kind"] == "upgrade_pup"
    assert decision["reason"] == "pup_cli_outdated"
    assert decision["details"]["remediation"]


def test_preflight_blocked_for_government_sites(monkeypatch):
    def gov():
        raise costs.SetupError(
            "datadog_gov_unsupported",
            "This onboarding skill does not support Datadog for Government.",
        )
    monkeypatch.setattr(costs, "_validate_pup", gov)
    result = costs.preflight()
    assert result["status"] == "blocked"
    assert result["decisions"][0]["kind"] == "unsupported_site"


def test_validate_pup_returns_org_names(monkeypatch):
    """The org names come from current_user's include, captured by the call
    _validate_pup already makes — no extra request."""
    def fake_pup_api(method, path, **kwargs):
        assert (method, path) == ("GET", "/api/v2/current_user")
        return {"included": [
            {"type": "orgs", "attributes": {"name": "acme-org"}},
            {"type": "permissions", "attributes": {"name": "manage_integrations"}},
        ]}
    monkeypatch.setattr(costs, "_pup_api", fake_pup_api)
    monkeypatch.setattr(costs, "shutil", type("S", (), {"which": staticmethod(lambda n: "/usr/local/bin/pup")}))
    monkeypatch.setattr(costs, "_pup_version", lambda: (2, 4, 3))
    monkeypatch.setattr(costs, "_run_pup", lambda command, **kwargs: {
        "authenticated": True, "site": "datadoghq.com", "token_type": "bearer",
        "scopes": ["integrations_read", "manage_integrations"],
    })
    identity = costs._validate_pup()
    assert identity["org_names"] == ["acme-org"]
    assert identity["site"] == "datadoghq.com"
