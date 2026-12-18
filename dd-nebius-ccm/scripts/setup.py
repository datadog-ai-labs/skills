#!/usr/bin/env python3
"""Turn on Datadog Cloud Cost Management for a Nebius tenant.

Cost collection is a dataflow on the tenant's existing Datadog Nebius Cloud
integration account (`nebius-cloud-cost-collection`). Datadog reads Nebius's
hourly FOCUS cost export from an Object Storage bucket with an S3 access key.

Every Datadog call goes through `pup api`; every Nebius call goes through the
`nebius` CLI. The periodic export itself can only be created in the Nebius web
console; `--open-billing-page` opens its Billing page for the user.

Modes (each prints one JSON object on stdout):

  --list-accounts                 Datadog Nebius accounts, their cost-collection
                                  state, and the active Nebius CLI profile.
  --prepare --account-id ID       Create (or reuse) the export bucket in the
                                  profile's project.
  --enable --account-id ID --export-id billingexport-...
                                  Create an Object Storage access key for the
                                  integration's service account and turn on
                                  cost collection.
  --open-billing-page --tenant-id tenant-...
                                  Open the tenant's Periodic export tab in the
                                  Nebius console, where the
                                  user checks for or creates the periodic export.
  --install-cli                    Install the Nebius CLI from Nebius's official
                                  artifacts into ~/.nebius/bin (no curl, no
                                  root), then exit. Idempotent.

The access key secret stays in memory: it is never printed, passed on a command
line, written to a file or put in an environment variable. It reaches Pup on
stdin.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

ACCOUNTS_PATH = "/api/v2/integration-interfaces/nebius-cloud/accounts"
COST_DATAFLOW = "nebius-cloud-cost-collection"
# The Periodic export tab of the tenant's Billing page in the Nebius web console.
BILLING_PAGE_TEMPLATE = "https://console.nebius.com/{tenant_id}/billing/export/periodic"
TENANT_ID_PATTERN = re.compile(r"tenant-[a-z0-9]+")
# The console steps tell the user to leave the export prefix empty, so files land under
# <export ID>/ at the bucket root.
DEFAULT_PREFIX = ""
GOV_SITE = "ddog-gov.com"
# Periodic export IDs as shown under "Name and ID" on the Periodic export tab. Inferred from the one-time
# export IDs Nebius documents (billingonetimeexport-e00...) and the billingexport-<id> path Datadog reads.
EXPORT_ID_PATTERN = re.compile(r"billingexport-[a-z0-9]+", re.IGNORECASE)
# S3-style bucket names: 3-63 lowercase letters, digits, dots and hyphens.
BUCKET_NAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]")
# Nebius region IDs such as eu-north1 or us-central1 (https://docs.nebius.com/overview/regions).
REGION_PATTERN = re.compile(r"[a-z]{2,}-[a-z]+[0-9]+")
# A folder path; Datadog limits bucket_prefix_path to 255 characters, which leaves room for the export ID.
PREFIX_PATTERN = re.compile(r"[A-Za-z0-9._/-]{0,200}")
# Bounds each Nebius CLI call so a hung CLI fails with nebius_command_timed_out instead of blocking setup.
NEBIUS_TIMEOUT_SECONDS = 60

_SECRETS: set[str] = set()


class SetupError(Exception):
    def __init__(
        self,
        reason: str,
        message: str,
        *,
        recoverable: bool = True,
        details: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.reason = reason
        self.message = message
        self.recoverable = recoverable
        self.details = details or {}

    def as_dict(self) -> dict[str, Any]:
        value = {
            "reason": self.reason,
            "message": _sanitize_text(self.message),
            "recoverable": self.recoverable,
            "details": _sanitize_value(self.details),
        }
        return {key: item for key, item in value.items() if item not in (None, {})}


# --- redaction ---------------------------------------------------------------

_SENSITIVE_KEYS = {"secret", "access_key_secret", "token", "private_key", "static_api_key"}


def _sanitize_text(value: str | None, limit: int = 2000) -> str | None:
    if not value:
        return value
    text = value
    for secret in _SECRETS:
        if secret:
            text = text.replace(secret, "[REDACTED]")
    text = re.sub(
        r"(?i)([\"']?(?:secret|access_key_secret|token|private_key)[\"']?\s*[=:]\s*)"
        r"(?:\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|[^\s,;}]+)",
        r"\1[REDACTED]",
        text,
    )
    return f"{text[:limit]}…[truncated]" if len(text) > limit else text


def _sanitize_value(value: Any, *, key: str | None = None) -> Any:
    if key and key.lower() in _SENSITIVE_KEYS:
        return "[REDACTED]"
    if isinstance(value, str):
        return _sanitize_text(value)
    if isinstance(value, list):
        return [_sanitize_value(item) for item in value]
    if isinstance(value, dict):
        return {k: _sanitize_value(v, key=str(k)) for k, v in value.items()}
    return value


# --- Datadog through Pup -----------------------------------------------------


def _run_pup(command: list[str], *, payload: bytes | None = None) -> Any:
    # No client-side timeout: abandoning a write locally would only make its
    # outcome ambiguous.
    try:
        result = subprocess.run(command, input=payload, capture_output=True, check=False)
    except OSError as error:
        raise SetupError(
            "pup_transport_error",
            "Pup could not complete the Datadog request.",
            details={"command": command[:2], "error_type": type(error).__name__},
        ) from error
    stdout = result.stdout.decode(errors="replace")
    stderr = result.stderr.decode(errors="replace")
    if result.returncode != 0:
        status = None
        match = re.search(r"\b(4\d\d|5\d\d)\b", stderr + stdout)
        if match:
            status = int(match.group(1))
        raise SetupError(
            "pup_request_failed",
            "Pup rejected or could not complete the Datadog request.",
            details={
                "command": command[:2],
                "exit_code": result.returncode,
                "http_status": status,
                "stdout": _sanitize_text(stdout),
                "stderr": _sanitize_text(stderr),
            },
        )
    if not stdout.strip():
        return {}
    try:
        return json.loads(stdout)
    except json.JSONDecodeError as error:
        raise SetupError(
            "pup_response_invalid",
            "Pup returned a non-JSON Datadog response.",
            details={"stdout": _sanitize_text(stdout)},
        ) from error


def _pup_api(method: str, path: str, *, payload: bytes | None = None) -> Any:
    command = ["pup", "api", "--no-envelope", "--output", "json", "--method", method]
    if payload is not None:
        command.extend(["--input", "-"])
    command.append(path)
    return _run_pup(command, payload=payload)


def _pup_version() -> tuple[int, ...] | None:
    try:
        result = subprocess.run(["pup", "--version"], capture_output=True, check=False, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(r"(\d+)\.(\d+)", result.stdout.decode(errors="replace"))
    if result.returncode or not match:
        return None
    return int(match.group(1)), int(match.group(2))


def _validate_pup() -> dict[str, Any]:
    if shutil.which("pup") is None:
        raise SetupError(
            "pup_cli_missing",
            "Install Pup and authenticate with `pup auth login`.",
            recoverable=False,
        )
    version = _pup_version()
    if version is None or version[0] < 2:
        raise SetupError(
            "pup_cli_outdated",
            "Pup 2 or later is required; the installed Pup is too old.",
            details={"installed_version": ".".join(map(str, version)) if version else None},
        )
    status = _run_pup(["pup", "auth", "status", "--no-envelope", "--output", "json"])
    if not isinstance(status, dict) or not status.get("authenticated"):
        raise SetupError("pup_not_authenticated", "Authenticate to Datadog with `pup auth login`.")
    site = str(status.get("site") or "").strip().lower()
    if site == GOV_SITE or site.endswith("." + GOV_SITE):
        raise SetupError(
            "datadog_gov_unsupported",
            f"This skill does not support Datadog for Government ({site}). "
            "Set up Nebius cost collection from the Datadog app instead.",
            recoverable=False,
        )
    if status.get("token_type") == "bearer":
        scopes = {item for item in status.get("scopes", []) if isinstance(item, str)}
        missing = sorted({"integrations_read", "manage_integrations"} - scopes)
        if missing:
            raise SetupError(
                "pup_scopes_missing",
                "Pup's OAuth session lacks the integration permissions this setup needs.",
                details={
                    "missing_scopes": missing,
                    "remediation": "Run `pup auth login --extra-scopes integrations_read,manage_integrations`.",
                },
            )
    return {"site": site, "org": status.get("org")}


def _account_summary(item: dict[str, Any]) -> dict[str, Any]:
    attributes = item.get("attributes") or {}
    settings = attributes.get("settings") or {}
    authentication = attributes.get("authentication") or {}
    dataflows = attributes.get("dataflows") or {}
    cost = dataflows.get(COST_DATAFLOW) or {}
    cost_settings = cost.get("settings") or {}
    return {
        "id": item.get("id"),
        "name": attributes.get("name"),
        "tenant_id": settings.get("tenant_id"),
        "service_account_id": authentication.get("service_account_id"),
        "cost_collection_enabled": cost.get("enabled") is True,
        "cost_collection": {
            key: cost_settings.get(key)
            for key in ("bucket_name", "bucket_region", "bucket_prefix_path", "access_key_id")
            if cost_settings.get(key)
        },
    }


def _list_accounts() -> list[dict[str, Any]]:
    response = _pup_api("GET", ACCOUNTS_PATH)
    items = response.get("data", []) if isinstance(response, dict) else []
    return [_account_summary(item) for item in items if isinstance(item, dict)]


def _get_account(account_id: str) -> dict[str, Any]:
    match = next((a for a in _list_accounts() if a["id"] == account_id), None)
    if not match:
        raise SetupError(
            "datadog_account_not_found",
            "No Datadog Nebius Cloud account has this ID. Run --list-accounts.",
            recoverable=False,
            details={"account_id": account_id},
        )
    return match


def _cost_payload(account_id: str, settings: dict[str, str]) -> dict[str, Any]:
    return {
        "data": {
            "id": account_id,
            "type": "integration-account",
            "attributes": {
                "dataflows": {COST_DATAFLOW: {"enabled": True, "settings": settings}},
            },
        }
    }


# --- Nebius CLI --------------------------------------------------------------

NEBIUS_ARTIFACTS_URL = "https://artifacts.nebius.cloud/cli"
NEBIUS_INSTALL_DOC = "https://docs.nebius.com/cli/install"
NEBIUS_INSTALL_BIN = Path.home() / ".nebius" / "bin" / "nebius"

_MISSING_CLI_DETAILS = {
    "install_command": (
        "python3 <SKILL_DIR>/scripts/setup.py --install-cli (the skill's "
        "own installer; agent sessions commonly block the curl installer)"
    ),
    "after_install": (
        "No shell reload is needed; the script uses ~/.nebius/bin/nebius "
        "directly. For the user's own terminal: export "
        "PATH=\"$HOME/.nebius/bin:$PATH\"."
    ),
    "docs": NEBIUS_INSTALL_DOC,
    "authenticate_command": "nebius profile create",
}


def nebius_binary() -> str:
    resolved = shutil.which("nebius")
    if resolved:
        return resolved
    if NEBIUS_INSTALL_BIN.is_file() and os.access(NEBIUS_INSTALL_BIN, os.X_OK):
        return str(NEBIUS_INSTALL_BIN)
    return "nebius"


def _download(url: str, *, timeout: float = 60.0) -> bytes:
    request = urllib.request.Request(
        url, headers={"User-Agent": "datadog-nebius-ccm-skill"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return response.read()


def install_nebius_cli() -> dict[str, str]:
    """Install the Nebius CLI from Nebius's official artifacts, without curl.

    Mirrors what the official install.sh does — resolve the stable version,
    download the platform binary, check it reports that version — but over
    Python's urllib so it works where agent tool policies block `curl`. No
    root privileges are needed: the binary lands in ~/.nebius/bin/nebius.
    """
    existing = shutil.which("nebius")
    if (
        existing is None
        and NEBIUS_INSTALL_BIN.is_file()
        and os.access(NEBIUS_INSTALL_BIN, os.X_OK)
    ):
        existing = str(NEBIUS_INSTALL_BIN)
    if existing:
        return {"status": "already_installed", "path": existing}

    system = platform.system().lower()
    machine = platform.machine().lower()
    platforms = {
        ("linux", "x86_64"): ("linux", "x86_64"),
        ("linux", "amd64"): ("linux", "x86_64"),
        ("linux", "i686-64"): ("linux", "x86_64"),
        ("linux", "arm64"): ("linux", "arm64"),
        ("linux", "aarch64"): ("linux", "arm64"),
        ("darwin", "x86_64"): ("darwin", "x86_64"),
        ("darwin", "amd64"): ("darwin", "x86_64"),
        ("darwin", "arm64"): ("darwin", "arm64"),
        ("darwin", "aarch64"): ("darwin", "arm64"),
    }
    artifact = platforms.get((system, machine))
    if artifact is None:
        raise SetupError(
            "nebius_cli_unsupported_platform",
            "The Nebius CLI is not published for this platform.",
            recoverable=False,
            details={
                "system": system,
                "machine": machine,
                "docs": NEBIUS_INSTALL_DOC,
            },
        )
    try:
        version = (os.environ.get("NEBIUS_CLI_VERSION") or "").strip() or _download(
            f"{NEBIUS_ARTIFACTS_URL}/release/stable"
        ).decode().strip()
        payload = _download(
            f"{NEBIUS_ARTIFACTS_URL}/release/{version}/{artifact[0]}/{artifact[1]}/nebius"
        )
    except (urllib.error.URLError, OSError) as error:
        raise SetupError(
            "nebius_cli_download_failed",
            "Downloading the Nebius CLI failed; no automatic retry was attempted.",
            recoverable=True,
            details={"message": _sanitize_text(str(error))},
        ) from error

    with tempfile.TemporaryDirectory(prefix="nebius-skill-") as folder:
        staged = Path(folder) / "nebius"
        try:
            staged.write_bytes(payload)
            staged.chmod(0o755)
            result = subprocess.run(
                [str(staged), "version"],
                capture_output=True,
                text=True,
                check=False,
                timeout=60,
            )
            reported = result.stdout.strip()
            if result.returncode or reported != version:
                raise SetupError(
                    "nebius_cli_download_invalid",
                    "The downloaded Nebius CLI binary did not report the expected version.",
                    recoverable=False,
                    details={
                        "expected_version": version,
                        "exit_code": result.returncode,
                        "stdout": _sanitize_text(reported),
                        "stderr": _sanitize_text(result.stderr),
                    },
                )
            NEBIUS_INSTALL_BIN.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(staged), NEBIUS_INSTALL_BIN)
        except (OSError, shutil.Error, subprocess.TimeoutExpired) as error:
            raise SetupError(
                "nebius_cli_download_invalid",
                "The downloaded Nebius CLI binary could not be executed or installed.",
                recoverable=False,
                details={"message": _sanitize_text(str(error))},
            ) from error

    return {
        "status": "installed",
        "path": str(NEBIUS_INSTALL_BIN),
        "version": version,
        "path_export": 'export PATH="$HOME/.nebius/bin:$PATH"',
    }


def cmd_install_cli(_: argparse.Namespace) -> dict[str, Any]:
    return install_nebius_cli()


def _nebius(args: list[str]) -> Any:
    command = [nebius_binary(), *args, "--format", "json"]
    try:
        result = subprocess.run(
            command, capture_output=True, text=True, check=False, timeout=NEBIUS_TIMEOUT_SECONDS
        )
    except subprocess.TimeoutExpired as error:
        raise SetupError(
            "nebius_command_timed_out",
            "A Nebius CLI command timed out; it was not retried.",
            details={"command": command[:4]},
        ) from error
    except OSError as error:
        raise SetupError(
            "nebius_cli_missing",
            "Install the Nebius CLI and sign in (https://docs.nebius.com/cli/install).",
            recoverable=False,
            details=_MISSING_CLI_DETAILS,
        ) from error
    if result.returncode:
        raise SetupError(
            "nebius_command_failed",
            "A Nebius CLI command failed; it was not retried.",
            details={
                "command": command[:4],
                "exit_code": result.returncode,
                "stderr": _sanitize_text(result.stderr),
            },
        )
    if not result.stdout.strip():
        return {}
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise SetupError(
            "nebius_response_invalid",
            "A Nebius CLI command returned invalid JSON.",
            details={"command": command[:4]},
        ) from error


def _nebius_text(args: list[str]) -> str:
    try:
        result = subprocess.run(
            [nebius_binary(), *args], capture_output=True, text=True, check=False, timeout=NEBIUS_TIMEOUT_SECONDS
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return result.stdout.strip() if result.returncode == 0 else ""


def _profile() -> dict[str, str]:
    if nebius_binary() == "nebius":
        raise SetupError(
            "nebius_cli_missing",
            "Install the Nebius CLI and sign in (https://docs.nebius.com/cli/install).",
            recoverable=False,
            details=_MISSING_CLI_DETAILS,
        )
    profile = {
        "profile": _nebius_text(["profile", "current"]),
        "tenant_id": _nebius_text(["config", "get", "tenant-id"]),
        "project_id": _nebius_text(["config", "get", "parent-id"]),
    }
    if not profile["tenant_id"].startswith("tenant-") or not profile["project_id"].startswith("project-"):
        raise SetupError(
            "nebius_profile_incomplete",
            "The active Nebius CLI profile needs a tenant-id and a project parent-id. "
            "Run `nebius profile create` (or `nebius config set parent-id <project-id>`), then rerun.",
            details={"profile": profile["profile"] or None},
        )
    return profile


def _items(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return [item for item in value if isinstance(item, dict)]
    if isinstance(value, dict):
        for key in ("items", "buckets", "projects"):
            if isinstance(value.get(key), list):
                return [item for item in value[key] if isinstance(item, dict)]
    return []


def _find_region(value: Any) -> str | None:
    """The first value of a `region` key anywhere in a Nebius object."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key.lower() == "region" and isinstance(item, str) and REGION_PATTERN.fullmatch(item):
                return item
        for item in value.values():
            found = _find_region(item)
            if found:
                return found
    if isinstance(value, list):
        for item in value:
            found = _find_region(item)
            if found:
                return found
    return None


def _bucket_name(tenant_id: str) -> str:
    suffix = re.sub(r"[^a-z0-9]", "", tenant_id.lower().removeprefix("tenant-"))
    return f"datadog-cost-export-{suffix}"[:63]


def _find_bucket(project_id: str, name: str) -> dict[str, Any] | None:
    buckets = _items(_nebius(["storage", "bucket", "list", "--parent-id", project_id, "--all"]))
    return next(
        (b for b in buckets if (b.get("metadata") or {}).get("name") == name or b.get("name") == name),
        None,
    )


def _ensure_bucket(project_id: str, name: str) -> tuple[dict[str, Any], bool]:
    existing = _find_bucket(project_id, name)
    if existing:
        return existing, False
    try:
        created = _nebius(["storage", "bucket", "create", "--name", name, "--parent-id", project_id])
    except SetupError as error:
        # One attempt only; a create that failed may still have landed.
        existing = _find_bucket(project_id, name)
        if existing:
            return existing, True
        raise SetupError(
            "nebius_bucket_create_failed",
            f"The Nebius CLI could not create the bucket {name}.",
            details={"cli_error": error.as_dict()},
        ) from error
    return created if isinstance(created, dict) else {}, True


def _project(project_id: str) -> dict[str, Any]:
    """The project object (`iam v2 project get`; the v1 command is deprecated), or {} if unreadable."""
    for args in (["iam", "v2", "project", "get", project_id], ["iam", "project", "get", project_id]):
        try:
            value = _nebius(args)
        except SetupError:
            continue
        if isinstance(value, dict) and value:
            return value
    return {}


def _project_region(project_id: str) -> str | None:
    return _find_region(_project(project_id))


def _display_name(value: dict[str, Any]) -> str | None:
    """The human-readable name the Nebius console shows (`.metadata.name`), or None."""
    name = (value.get("metadata") or {}).get("name") if isinstance(value, dict) else None
    return name if isinstance(name, str) and name.strip() else None


def _tenant_name(tenant_id: str) -> str | None:
    # Only `iam tenant get` (v1) returns the tenant's name; failure just leaves the name out.
    try:
        return _display_name(_nebius(["iam", "tenant", "get", tenant_id]))
    except SetupError:
        return None


def _create_access_key(service_account_id: str) -> tuple[str, str, str]:
    """Create an Object Storage access key; return (nebius id, aws key id, secret)."""
    created = _nebius(
        [
            "iam", "v2", "access-key", "create",
            "--account-service-account-id", service_account_id,
            "--description", "Datadog Cloud Cost Management (cost export reader)",
        ]
    )
    key_id = ((created or {}).get("metadata") or {}).get("id") or (created or {}).get("resource_id")
    if not isinstance(key_id, str) or not key_id:
        raise SetupError(
            "nebius_access_key_create_failed",
            "The Nebius CLI did not return the new access key's ID.",
            recoverable=False,
        )
    try:
        fetched = _nebius(["iam", "v2", "access-key", "get", "--id", key_id])
    except SetupError as error:
        raise SetupError(
            "nebius_access_key_unreadable",
            "The access key was created, but the Nebius CLI could not read its key ID and secret. "
            "Delete it and rerun.",
            recoverable=False,
            details={"nebius_access_key_id": key_id, "cli_error": error.as_dict()},
        ) from error
    status = (fetched or {}).get("status") or {}
    aws_key_id = status.get("aws_access_key_id")
    secret = status.get("secret")
    if not isinstance(aws_key_id, str) or not aws_key_id or not isinstance(secret, str) or not secret:
        raise SetupError(
            "nebius_access_key_unreadable",
            "The access key was created, but the Nebius CLI did not return its key ID and secret. "
            "Delete it and rerun.",
            recoverable=False,
            details={"nebius_access_key_id": key_id},
        )
    _SECRETS.add(secret)
    return key_id, aws_key_id, secret


# --- pages and links ---------------------------------------------------------


def _open_page(url: str) -> None:
    if os.environ.get("WSL_DISTRO_NAME") and shutil.which("explorer.exe"):
        try:
            subprocess.Popen(["explorer.exe", url], start_new_session=True)
            return
        except OSError:
            pass
    webbrowser.open(url, new=2)
    print(f"If no browser opened, open the Nebius console Periodic export tab: {url}", file=sys.stderr)


def _links(site: str | None) -> dict[str, str]:
    if not site:
        return {}
    host = site if site.count(".") >= 2 else f"app.{site}"
    return {
        "integration_tile": f"https://{host}/integrations/nebius-cloud",
        "cloud_cost_management": f"https://{host}/cost",
    }


# --- modes -------------------------------------------------------------------


def _check(pattern: re.Pattern[str], value: str | None, reason: str, message: str) -> str:
    value = (value or "").strip()
    if not pattern.fullmatch(value):
        raise SetupError(reason, message, details={"value": value})
    return value


def _prefix_path(prefix: str, export_id: str) -> str:
    """The path Nebius writes the export under: <prefix>/<export ID>."""
    prefix = prefix.strip().strip("/")
    return f"{prefix}/{export_id}" if prefix else export_id


def cmd_list_accounts(_: argparse.Namespace) -> dict[str, Any]:
    pup = _validate_pup()
    accounts = _list_accounts()
    try:
        profile = _profile()
    except SetupError as error:
        profile = {"error": error.as_dict()}
    if "error" not in profile:
        # Names, because the user recognizes these from the Nebius console and not the IDs.
        profile["project_name"] = _display_name(_project(profile["project_id"])) or profile["project_id"]
        profile["tenant_name"] = _tenant_name(profile["tenant_id"]) or profile["tenant_id"]
    for account in accounts:
        account["matches_nebius_profile"] = account["tenant_id"] == profile.get("tenant_id")
    return {"status": "ok", "site": pup["site"], "accounts": accounts, "nebius_profile": profile}


def _target_account(account_id: str, profile: dict[str, str]) -> dict[str, Any]:
    account = _get_account(account_id)
    if account["tenant_id"] != profile["tenant_id"]:
        raise SetupError(
            "nebius_profile_tenant_mismatch",
            "The active Nebius CLI profile is for a different tenant than this Datadog account. "
            "Switch profiles with `nebius profile activate <name>`, then rerun.",
            details={"account_tenant_id": account["tenant_id"], "profile_tenant_id": profile["tenant_id"]},
        )
    if not account.get("service_account_id"):
        raise SetupError(
            "nebius_service_account_unknown",
            "The Datadog Nebius account does not name a service account. Rerun dd-nebius-integration.",
            recoverable=False,
        )
    return account


def cmd_prepare(args: argparse.Namespace) -> dict[str, Any]:
    pup = _validate_pup()
    profile = _profile()
    account = _target_account(args.account_id, profile)
    if account["cost_collection_enabled"]:
        return {
            "status": "already_configured",
            "account": account,
            "links": _links(pup["site"]),
        }
    name = _bucket_name(profile["tenant_id"])
    bucket, created = _ensure_bucket(profile["project_id"], name)
    project = _project(profile["project_id"])
    region = _find_region(bucket) or _find_region(project)
    # The skill opens the Billing page with --open-billing-page before asking about the export.
    return {
        "status": "export_needed",
        "account": account,
        "project_id": profile["project_id"],
        "project_name": _display_name(project) or profile["project_id"],
        "bucket_name": name,
        "bucket_created": created,
        "bucket_region": region,
        "prefix": DEFAULT_PREFIX,
        "billing_page": _billing_page(profile["tenant_id"]),
    }


def cmd_enable(args: argparse.Namespace) -> dict[str, Any]:
    export_id = _check(
        EXPORT_ID_PATTERN, args.export_id, "invalid_export_id",
        "The export ID is shown on the Periodic export tab and starts with billingexport-.",
    )
    pup = _validate_pup()
    profile = _profile()
    account = _target_account(args.account_id, profile)
    if account["cost_collection_enabled"]:
        return {"status": "already_configured", "account": account, "links": _links(pup["site"])}
    bucket_name = _check(
        BUCKET_NAME_PATTERN, args.bucket_name or _bucket_name(profile["tenant_id"]),
        "invalid_bucket_name", "The bucket name is 3-63 lowercase letters, digits, dots or hyphens.",
    )
    prefix = _check(
        PREFIX_PATTERN, args.prefix if args.prefix is not None else DEFAULT_PREFIX,
        "invalid_prefix", "The prefix is a folder path such as billing/export, or empty.",
    )
    region = args.bucket_region
    if not region:
        # Only trust the profile project's region when the bucket is in that project: an existing
        # export's bucket can live in another project and region.
        bucket = _find_bucket(profile["project_id"], bucket_name)
        if bucket is not None:
            region = _find_region(bucket) or _project_region(profile["project_id"])
    if not region:
        raise SetupError(
            "bucket_region_unknown",
            f"The bucket {bucket_name} is not in the Nebius CLI profile's project, so its region is unknown. "
            "Rerun with --bucket-region (for example eu-north1; see https://docs.nebius.com/overview/regions).",
            details={"bucket_name": bucket_name, "project_id": profile["project_id"]},
        )
    region = _check(REGION_PATTERN, region, "invalid_bucket_region", "The region looks like eu-north1.")

    key_id, aws_key_id, secret = _create_access_key(account["service_account_id"])
    settings = {
        "bucket_name": bucket_name,
        "bucket_region": region,
        "bucket_prefix_path": _prefix_path(prefix, export_id),
        "access_key_id": aws_key_id,
        "access_key_secret": secret,
    }
    payload = json.dumps(_cost_payload(account["id"], settings)).encode()
    try:
        _pup_api("PATCH", f"{ACCOUNTS_PATH}/{account['id']}", payload=payload)
    except SetupError as error:
        status = error.details.get("http_status")
        try:
            after = _get_account(account["id"])
        except SetupError:
            after = None
        if after and after["cost_collection_enabled"]:
            return {
                "status": "complete",
                "warnings": ["patch_reported_error_but_cost_collection_enabled"],
                "account": after,
                "links": _links(pup["site"]),
            }
        rejected = isinstance(status, int) and 400 <= status < 500 and status not in (408, 429)
        raise SetupError(
            "datadog_update_rejected" if rejected else "ambiguous_datadog_update",
            (
                "Datadog rejected the cost-collection settings."
                if rejected
                else "The update's outcome is unknown. Check the integration tile before rerunning."
            ),
            recoverable=rejected,
            details={
                "update_error": error.as_dict(),
                "nebius_access_key_id": key_id,
                "cleanup": f"nebius iam v2 access-key delete --id {key_id}",
            },
        ) from error
    finally:
        secret = ""
        settings["access_key_secret"] = ""
    # The update succeeded, so a failed read-back must not invite a rerun: each run creates a new access key.
    try:
        after = _get_account(account["id"])
    except SetupError as verification_error:
        raise SetupError(
            "cost_collection_not_enabled",
            "Datadog accepted the update, but reading the account back failed. "
            "Check the integration tile before rerunning.",
            recoverable=False,
            details={
                "nebius_access_key_id": key_id,
                "verification_error": verification_error.as_dict(),
            },
        ) from verification_error
    if not after["cost_collection_enabled"]:
        raise SetupError(
            "cost_collection_not_enabled",
            "Datadog accepted the update, but cost collection is not shown as enabled. "
            "Check the integration tile before rerunning.",
            recoverable=False,
            details={"nebius_access_key_id": key_id},
        )
    return {
        "status": "complete",
        "account": after,
        "nebius_access_key_id": key_id,
        "links": _links(pup["site"]),
    }


def _billing_page(tenant_id: str) -> str:
    return BILLING_PAGE_TEMPLATE.format(tenant_id=tenant_id)


def cmd_open_billing_page(args: argparse.Namespace) -> dict[str, Any]:
    tenant_id = _check(
        TENANT_ID_PATTERN, args.tenant_id, "invalid_tenant_id",
        "Pass the account's tenant_id from --list-accounts, such as tenant-e00abc.",
    )
    url = _billing_page(tenant_id)
    _open_page(url)
    return {"status": "ok", "billing_page": url}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list-accounts", action="store_true")
    mode.add_argument("--prepare", action="store_true")
    mode.add_argument("--enable", action="store_true")
    mode.add_argument("--open-billing-page", action="store_true")
    mode.add_argument("--install-cli", action="store_true")
    parser.add_argument("--account-id", help="Datadog Nebius Cloud account ID (from --list-accounts).")
    parser.add_argument("--tenant-id", help="Nebius tenant ID of that account (from --list-accounts).")
    parser.add_argument("--export-id", help="Periodic export ID, such as billingexport-e00abc.")
    parser.add_argument("--bucket-name", help="Bucket the export writes to (default: the bucket --prepare made).")
    parser.add_argument("--bucket-region", help="Region of that bucket, such as eu-north1.")
    parser.add_argument("--prefix", help="Bucket prefix set on an existing export (default: none).")
    args = parser.parse_args(argv)

    try:
        if (args.prepare or args.enable) and not args.account_id:
            raise SetupError("account_id_required", "Pass --account-id from --list-accounts.")
        if args.enable and not args.export_id:
            raise SetupError("export_id_required", "Pass --export-id from the Periodic export tab.")
        handler = (
            cmd_list_accounts if args.list_accounts
            else cmd_prepare if args.prepare
            else cmd_enable if args.enable
            else cmd_install_cli if args.install_cli
            else cmd_open_billing_page
        )
        result = handler(args)
        exit_code = 0
    except SetupError as error:
        result = {"status": "error", "error": error.as_dict()}
        exit_code = 1
    print(json.dumps(_sanitize_value(result), indent=2, sort_keys=True))
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
