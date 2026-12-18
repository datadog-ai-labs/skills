#!/usr/bin/env python3
"""Set up Datadog Cloud Cost Management (CCM) for GCP - every call and file this skill makes.

The agent asks the user every question (SKILL.md says which, and that each one goes through the
host's native question tool); this script does everything else, one subcommand per step, and
prints one JSON object for the agent to read. It never asks anything itself.

Google credentials and the two APIs come from scripts/gcp-setup.sh, which SKILL.md runs directly
because it may open a browser (the Google sign-in, and the BigQuery API page).

Subcommands, in the order SKILL.md runs them:

  preflight                  gcloud, pup session and site, Datadog keys, and the Terraform binaries
                             (only terraform mode needs one; --mode picks, default scripted)
  accounts                   GCP service accounts integrated with Datadog (resource collection, projects)
  enable-resource-collection Turn on resource collection (only after the user said yes)
  existing-config            Whether the project already has a Datadog GCP cost config
  billing-accounts           The open billing accounts; with none, open the page that creates one
  billing-export             Create the export dataset; the steps and page for turning on Detailed usage cost
  wait-for-export            Wait (in the background) for the Detailed usage cost table Datadog needs
  bucket-name                A free GCS bucket name in the dataset's location (terraform mode)
  setup                       The scripted default, and the only scripted command: the agent compiles
                             the user's answers into its flags and this subcommand runs the whole
                             flow - account lookup, existing-config check, billing account, dataset,
                             bucket, grants, registration - stopping with a `next` only where a
                             human must answer or click
  render                     Write datadog-gcp-ccm.tf (and providers) from references/terraform.md
                             (terraform mode)
  plan                       terraform init + plan -out=tfplan, summarized for the approval (terraform mode)
  apply                      Apply that saved plan (only after the user approved it) (terraform mode)
  verify                     Read the cost config back from Datadog and recheck resource collection
  complete                   Best-effort completion callback for the Datadog UI

Datadog is called with a DD_API_KEY / DD_APP_KEY pair - the same pair Terraform's Datadog
provider uses in terraform mode - so the whole run stays in one org. The pair comes from the
environment, --env-file, or a git-ignored .env.local / .env. pup is optional: when the pair is
missing or invalid, dd-account-setup creates one through pup. No key is ever printed, put on a
command line, or passed to Terraform as a variable. Google is called with the signed-in gcloud
account's access token, sent only as a request header from inside this process; in scripted mode
that account creates the bucket and IAM bindings itself.

The HCL comes from references/terraform.md, read at run time.

Exit codes: 0 done (the JSON says what was found), 1 error (`{"error": ...}` on stdout).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any

SKILL_DIR = Path(__file__).resolve().parent.parent
TERRAFORM_MD = SKILL_DIR / "references" / "terraform.md"

DATADOG_SITES = {
    "datadoghq.com", "us3.datadoghq.com", "us5.datadoghq.com", "datadoghq.eu",
    "ap1.datadoghq.com", "ap2.datadoghq.com", "uk1.datadoghq.com",
    "ddog-gov.com", "us2.ddog-gov.com",
}
GOV_SITES = {"ddog-gov.com", "us2.ddog-gov.com"}
KEY_NAMES = ("DD_API_KEY", "DD_APP_KEY")
ENV_FILES = (".env.local", ".env")

ACCOUNTS_PATH = "/api/v2/integration/gcp/accounts"
UC_CONFIG_PATH = "/api/v2/cost/gcp_uc_config"
CALLBACK_PATH = "/api/unstable/integration/gcp/workflow/agentic_ccm"

DEFAULT_DATASET = "datadog_billing_export"
DEFAULT_LOCATION = "US"  # BigQuery multi-region; the bucket goes in the same location
# Google creates the Detailed usage cost table only when the first cost data lands (usually within a
# day, up to five days for a backfill). Datadog creates the cost config anyway, in `warn` with
# USAGE_COST_TABLE_NOT_FOUND, and turns it `active` once the table appears. Only a missing dataset
# rejects the config (DATASET_NOT_FOUND). The Standard export's table is the second one, which
# Datadog cannot use.
DETAILED_TABLE_PREFIX = "gcp_billing_export_resource_v1_"
STANDARD_TABLE_PREFIX = "gcp_billing_export_v1_"
# Datadog's USAGE_COST_TABLE_NOT_FOUND messages: the first is the setup-time warning, the second the
# blocking one once the account is a week old.
TABLE_PENDING_MESSAGE = "can't find the Detailed usage cost table"
TABLE_STILL_MISSING_MESSAGE = "still can't find the Detailed usage cost table"
STANDARD_ONLY_HINT = "has a Standard usage cost table for this billing account"
OTHER_ACCOUNTS_HINT = "Detailed usage cost tables for other billing accounts"

PROJECT_RE = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
BILLING_RE = re.compile(r"^[0-9A-Za-z]{6}-[0-9A-Za-z]{6}-[0-9A-Za-z]{6}$")
DATASET_RE = re.compile(r"^[A-Za-z0-9_]{1,1024}$")
LOCATION_RE = re.compile(r"^(?:US|EU|[a-z]+-[a-z]+\d+)$")
BUCKET_NAME_RE = re.compile(r"^(?!goog)(?!.*google)[a-z0-9][a-z0-9_-]{1,61}[a-z0-9]$")
EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.iam\.gserviceaccount\.com$")
HCL_UNSAFE = re.compile(r'["\\\n\r]|\$\{|%\{')

TFPLAN = "tfplan"
GENERATED_TF = "datadog-gcp-ccm.tf"
GENERATED_PROVIDERS = "datadog-gcp-ccm-providers.tf"
DEFAULT_TF_DIR = "dd-gcp-ccm"
INTEGRATION_TF_DIRS = ("dd-gcp-integration", ".")  # dd-gcp-integration writes to the working directory
TF_DIR_GITIGNORE = """# Written by the dd-gcp-ccm skill: keep Terraform state, the saved plan and Datadog keys out of git.
.terraform/
*.tfstate
*.tfstate.*
tfplan
.env
.env.local
"""
ENV_FILE: Path | None = None  # set from --env-file: a file elsewhere that already holds the pair


class CcmError(Exception):
    """A failure the user should see as one plain sentence."""


def emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, indent=2, sort_keys=False))


def fail(message: str) -> int:
    emit({"error": message})
    return 1


def app_base(site: str) -> str:
    """The Datadog app host, which is not app.<site> on every site."""
    return {
        "datadoghq.com": "https://app.datadoghq.com",
        "datadoghq.eu": "https://app.datadoghq.eu",
        "ddog-gov.com": "https://app.ddog-gov.com",
    }.get(site, f"https://{site}")


def pup_status() -> dict[str, Any]:
    """pup's session, when pup is installed: only its site is used, and only to suggest one."""
    pup = shutil.which("pup")
    if not pup:
        return {}
    try:
        proc = subprocess.run([pup, "auth", "status"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return {}
    text = proc.stdout or ""
    try:
        return json.loads(text[text.index("{"):]) if "{" in text else {}
    except ValueError:
        return {}


def account_setup_script() -> Path | None:
    """dd-account-setup's script, which creates both keys through pup, when that skill is installed."""
    path = SKILL_DIR.parent / "dd-account-setup" / "scripts" / "account-setup.sh"
    return path if path.is_file() else None


# ---------------------------------------------------------------------------- terraform directory


def integration_tf_dir(client_email: str | None) -> Path | None:
    """The directory whose Terraform already manages this service account's
    datadog_integration_gcp_sts (dd-gcp-integration writes it to the working directory), if any.
    The email can appear as a literal or through its account id. Without an email, any directory
    managing a GCP integration."""
    for name in INTEGRATION_TF_DIRS:
        place = (Path.cwd() / name).resolve()
        if place.is_dir() and terraform_manages_integration(place, client_email):
            return place
    return None


def terraform_manages_integration(directory: Path, client_email: str | None) -> list[str]:
    """Local .tf files that manage a datadog_integration_gcp_sts for this service account. Terraform
    reads a directory as one module, so the service account it references, and the locals naming its
    host project, are looked up across every .tf file in the directory, not just the integration's."""
    files = {path.name: path.read_text(errors="replace") for path in sorted(directory.glob("*.tf"))}
    module = "\n".join(files.values())
    return [name for name, text in files.items()
            if 'resource "datadog_integration_gcp_sts"' in text
            and (client_email is None or service_account_in(module, client_email))]


def service_account_in(text: str, client_email: str) -> bool:
    """Whether Terraform text names this exact service account: its email, or its account id together
    with its host project (dd-gcp-integration writes `account_id = "..."` and `project = ...`, never the
    email). The account id alone is not enough: the same id exists in every host project."""
    if client_email in text:
        return True
    account_id, _, domain = client_email.partition("@")
    host = domain.split(".iam.gserviceaccount.com", 1)[0]
    return bool(re.search(r'account_id\s*=\s*"' + re.escape(account_id) + '"', text)) and f'"{host}"' in text


def tf_dir(args: argparse.Namespace, client_email: str | None = None, project: str | None = None) -> Path:
    """Where the Terraform files go: --dir when given; else the Terraform project that already
    manages this service account's integration, so CCM joins its providers and state, unless it
    already holds another project's CCM setup; else ./dd-gcp-ccm, a directory of its own
    (./dd-gcp-ccm-<project> when ./dd-gcp-ccm holds another project's setup)."""
    if getattr(args, "dir", None):
        return Path(args.dir).expanduser().resolve()

    def belongs(directory: Path) -> bool:
        existing = directory / GENERATED_TF
        return not (project and existing.is_file() and f'"{project}"' not in existing.read_text(errors="replace"))

    integration = integration_tf_dir(client_email)
    if integration and belongs(integration):
        return integration
    default = Path.cwd() / DEFAULT_TF_DIR
    if not belongs(default):
        return Path.cwd() / f"{DEFAULT_TF_DIR}-{project}"
    return default


def env_sources(directory: Path) -> list[Path]:
    """Where the pair is read from, after the shell environment: --env-file, then the Terraform
    directory's .env.local and .env, then ./dd-gcp-ccm's, then ./dd-gcp-integration's, then the
    working directory's (where dd-account-setup puts keys for the other onboarding skills)."""
    sources = ([ENV_FILE] if ENV_FILE else []) + [directory / filename for filename in ENV_FILES]
    for extra in (Path.cwd() / DEFAULT_TF_DIR, Path.cwd() / "dd-gcp-integration", Path.cwd()):
        if extra.resolve() != directory:
            sources += [extra / filename for filename in ENV_FILES]
    return sources


def prepare_tf_dir(directory: Path) -> bool:
    """Create the Terraform directory if missing, with a .gitignore for state, the plan and keys -
    only in a directory of this skill's own, never in the user's integration project. True when
    it was created now."""
    created = not directory.exists()
    directory.mkdir(parents=True, exist_ok=True)
    ignore = directory / ".gitignore"
    if directory.name.startswith(DEFAULT_TF_DIR) and not ignore.exists():
        ignore.write_text(TF_DIR_GITIGNORE)
    return created


def key_sources(directory: Path) -> dict[str, str | None]:
    """Where each key was found - "environment" or a file path - never its value."""
    found: dict[str, str | None] = {name: ("environment" if os.environ.get(name) else None) for name in KEY_NAMES}
    for path in env_sources(directory):
        if not path.is_file():
            continue
        for line in path.read_text(errors="replace").splitlines():
            match = re.match(r"^\s*(?:export\s+)?(DD_API_KEY|DD_APP_KEY)\s*=\s*(.*)$", line)
            if match and found[match.group(1)] is None and match.group(2).strip().strip("'\"").strip():
                found[match.group(1)] = str(path)
    return found


def load_env(directory: Path) -> dict[str, str]:
    """DD_SITE / DD_API_KEY / DD_APP_KEY from the environment, else --env-file, else .env.local,
    else .env (the last two in the Terraform directory), each variable separately.

    The file is read in place, never copied: the keys only reach this process's requests and the
    environment Terraform runs in. They are never printed. dd-account-setup writes all three to
    .env.local."""
    names = ("DD_SITE",) + KEY_NAMES
    values = {name: os.environ.get(name, "") for name in names}
    for path in env_sources(directory):
        if not path.is_file():
            continue
        for line in path.read_text(errors="replace").splitlines():
            match = re.match(r"^\s*(?:export\s+)?(DD_SITE|DD_API_KEY|DD_APP_KEY)\s*=\s*(.*)$", line)
            if match and not values[match.group(1)]:
                values[match.group(1)] = match.group(2).strip().strip("'\"").strip()
    return {name: value for name, value in values.items() if value}


def resolve_site(args: argparse.Namespace, env: dict[str, str]) -> tuple[str | None, str | None]:
    """(site, where it came from): --site, then DD_SITE, then pup's session."""
    if args.site:
        return args.site, "--site"
    if env.get("DD_SITE"):
        return env["DD_SITE"], "DD_SITE"
    status = pup_status()
    if status.get("authenticated") and status.get("site"):
        return status["site"], "pup"
    return None, None


def request(site: str, method: str, path: str, headers: dict[str, str], body: Any = None,
            timeout: int = 60) -> tuple[int | None, Any]:
    """(HTTP status, parsed body) for one Datadog API call. Headers stay inside this process."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(f"https://api.{site}{path}", data=data, method=method,
                                 headers={**headers, "Content-Type": "application/json",
                                          "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            raw = response.read()
            status = response.status
    except urllib.error.HTTPError as error:
        return error.code, None
    except (urllib.error.URLError, OSError):
        return None, None
    try:
        return status, json.loads(raw) if raw else None
    except ValueError:
        return status, None


class Datadog:
    """The Datadog API, called with the same key pair Terraform uses - so one org throughout."""

    def __init__(self, args: argparse.Namespace):
        env = load_env(tf_dir(args))
        site, _ = resolve_site(args, env)
        if not site or site not in DATADOG_SITES:
            raise CcmError("no Datadog site; run `preflight` first")
        if not all(name in env for name in KEY_NAMES):
            raise CcmError("DD_API_KEY / DD_APP_KEY are not set; run `preflight` first")
        self.site = site
        self._headers = {"DD-API-KEY": env["DD_API_KEY"], "DD-APPLICATION-KEY": env["DD_APP_KEY"]}

    def call(self, method: str, path: str, body: Any = None) -> tuple[int, Any]:
        status, parsed = request(self.site, method, path, self._headers, body)
        if status is None:
            raise CcmError(f"could not reach api.{self.site} for {method} {path}")
        return status, parsed


def terraform_binary(choice: str | None) -> str:
    if choice:
        path = shutil.which(choice)
        if not path:
            raise CcmError(f"{choice} is not installed")
        return path
    found = [name for name in ("terraform", "tofu") if shutil.which(name)]
    if not found:
        raise CcmError("neither terraform nor tofu is installed")
    if len(found) > 1:
        raise CcmError("both terraform and tofu are installed; pass --binary with the user's choice")
    return shutil.which(found[0]) or found[0]


def scrub(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        if secret:
            text = text.replace(secret, "[redacted]")
    return text


def run_terraform(binary: str, args: list[str], directory: Path, env: dict[str, str],
                  secrets: list[str], timeout: int = 900) -> subprocess.CompletedProcess:
    try:
        proc = subprocess.run([binary, *args], cwd=directory, env=env, capture_output=True,
                              text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise CcmError(f"{Path(binary).name} {args[0]} timed out")
    proc.stdout = scrub(proc.stdout, secrets)
    proc.stderr = scrub(proc.stderr, secrets)
    return proc


def tail(text: str, lines: int = 40) -> str:
    return "\n".join(text.strip().splitlines()[-lines:])


# ---------------------------------------------------------------------------- google


def run_gcloud(args: list[str], timeout: int = 120) -> tuple[int, str, str]:
    gcloud = shutil.which("gcloud")
    if not gcloud:
        raise CcmError("the gcloud CLI is not installed; run scripts/gcp-setup.sh first")
    try:
        proc = subprocess.run([gcloud, *args], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise CcmError(f"gcloud {args[0]} timed out")
    return proc.returncode, proc.stdout, proc.stderr


class Google:
    """Google REST calls with the signed-in gcloud account's token; the token stays in this process."""

    def __init__(self) -> None:
        code, out, _ = run_gcloud(["auth", "print-access-token"])
        if code != 0 or not out.strip():
            raise CcmError("no signed-in Google account; run scripts/gcp-setup.sh first")
        self._token = out.strip()

    def call(self, method: str, url: str, body: Any = None) -> tuple[int | None, Any]:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(url, data=data, method=method, headers={
            "Authorization": f"Bearer {self._token}", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as response:
                raw, status = response.read(), response.status
        except urllib.error.HTTPError as error:
            return error.code, None
        except (urllib.error.URLError, OSError):
            return None, None
        try:
            return status, json.loads(raw) if raw else None
        except ValueError:
            return status, None


def bq_url(project: str, *parts: str) -> str:
    return "https://bigquery.googleapis.com/bigquery/v2/projects/" + "/".join(
        [urllib.parse.quote(project)] + [urllib.parse.quote(p) for p in parts])


def require(value: str | None, pattern: re.Pattern, what: str) -> str:
    if not value or not pattern.match(value):
        raise CcmError(f"{value or 'nothing'} is not a valid {what}")
    return value


def open_page(url: str, browser: bool) -> bool:
    if not browser:
        return False
    try:
        return webbrowser.open(url)
    except webbrowser.Error:
        return False


# ---------------------------------------------------------------------------- accounts


def summarize_account(item: dict[str, Any]) -> dict[str, Any]:
    attributes = item.get("attributes") or {}
    return {
        "id": item.get("id"),
        "client_email": attributes.get("client_email"),
        "resource_collection_enabled": bool(attributes.get("resource_collection_enabled")),
        "accessible_projects": (item.get("meta") or {}).get("accessible_projects") or [],
    }


def fetch_accounts(dd: Datadog) -> list[dict[str, Any]]:
    status, body = dd.call("GET", ACCOUNTS_PATH)
    if status != 200:
        raise CcmError(f"listing GCP integrations failed (HTTP {status}); a failed lookup is not 'no accounts'")
    return [summarize_account(item) for item in (body or {}).get("data") or []]


def cmd_accounts(args: argparse.Namespace) -> int:
    accounts = fetch_accounts(Datadog(args))
    emit({"accounts": accounts, "count": len(accounts)})
    return 0


def enable_resource_collection(dd: Datadog, account_id: str, client_email: str,
                               project: str) -> dict[str, Any]:
    """Turn resource collection on for one account - or report that a local Terraform project owns
    the switch, which a PATCH would fight. The caller emits whatever this returns."""
    places = {(Path.cwd() / name).resolve() for name in INTEGRATION_TF_DIRS}
    found = [(place, name) for place in sorted(places) if place.is_dir()
             for name in terraform_manages_integration(place, client_email)]
    if found:
        ccm_dir = tf_dir(argparse.Namespace(dir=None), client_email, project)
        terraform_dirs = sorted({str(place) for place, _ in found})
        return {"action": "set_in_terraform", "files": [f"{place}/{name}" for place, name in found],
                "terraform_dirs": terraform_dirs,
                "separate_from_ccm_dir": [d for d in terraform_dirs if d != str(ccm_dir)],
                "detail": "Terraform manages this integration: set resource_collection_enabled = true in "
                          "its datadog_integration_gcp_sts instead of patching, or the next apply turns it back off."}
    # PATCH /api/v2/integration/gcp/accounts/<id> with
    # {"data": {"type": "gcp_service_account", "attributes": {"resource_collection_enabled": true}}}
    body = {"data": {"type": "gcp_service_account", "id": account_id,
                     "attributes": {"resource_collection_enabled": True}}}
    status, response = dd.call("PATCH", f"{ACCOUNTS_PATH}/{account_id}", body)
    enabled = bool((((response or {}).get("data") or {}).get("attributes") or {}).get("resource_collection_enabled"))
    if status != 200 or not enabled:
        raise CcmError(f"turning on resource collection failed (HTTP {status})")
    return {"action": "enabled", "resource_collection_enabled": True}


def cmd_enable_resource_collection(args: argparse.Namespace) -> int:
    emit(enable_resource_collection(Datadog(args), args.account_id, args.client_email, args.project))
    return 0


def uc_configs(dd: Datadog) -> list[dict[str, Any]]:
    status, body = dd.call("GET", UC_CONFIG_PATH)
    if status != 200:
        raise CcmError(f"reading GCP cost configs failed (HTTP {status}); a failed read is not 'none'")
    configs = []
    for item in (body or {}).get("data") or []:
        a = item.get("attributes") or {}
        configs.append({
            "id": item.get("id"),
            "billing_account_id": a.get("account_id") or a.get("billing_account_id"),
            "export_project_name": a.get("export_project_name"),
            "dataset": a.get("dataset") or a.get("export_dataset_name"),
            "bucket_name": a.get("bucket_name"),
            "service_account": a.get("service_account"),
            "status": a.get("status"),
            "error_messages": a.get("error_messages") or [],
        })
    return configs


def cmd_existing_config(args: argparse.Namespace) -> int:
    require(args.project, PROJECT_RE, "GCP project ID")
    matches = [c for c in uc_configs(Datadog(args)) if c["export_project_name"] == args.project]
    emit({"state": "configured" if matches else "none", "configs": matches})
    return 0


# ---------------------------------------------------------------------------- billing


BILLING_CREATE_PAGE = "https://console.cloud.google.com/billing/create"


def list_billing_accounts() -> list[dict[str, Any]]:
    code, out, _ = run_gcloud(["billing", "accounts", "list", "--format=json"])
    if code != 0:
        raise CcmError("listing billing accounts failed (needs billing.accounts.list); ask the user for the ID "
                       "from https://console.cloud.google.com/billing")
    accounts = []
    for item in json.loads(out or "[]"):
        name = (item.get("name") or "").split("/")[-1]
        if item.get("open", True) and BILLING_RE.match(name):
            accounts.append({"id": name, "name": item.get("displayName")})
    return accounts


def cmd_billing_accounts(args: argparse.Namespace) -> int:
    """The open billing accounts the signed-in account can see. With none, open the Console page that
    creates one - a billing account needs a payment method, so it cannot be created through the API -
    and wait for it to appear."""
    accounts = list_billing_accounts()
    result: dict[str, Any] = {"billing_accounts": accounts, "count": len(accounts)}
    if accounts:
        emit(result)
        return 0
    result["create_page"] = BILLING_CREATE_PAGE
    if not args.create:
        # The agent tells the user what to do on the page first, then reruns with --create.
        result["next"] = "create_billing_account"
        emit(result)
        return 0
    result["opened"] = open_page(BILLING_CREATE_PAGE, not args.no_browser)
    waited = 0
    while waited < args.wait:
        time.sleep(10)
        waited += 10
        accounts = list_billing_accounts()
        if accounts:
            result.update(billing_accounts=accounts, count=len(accounts), created=True)
            emit(result)
            return 0
    result.update(created=False, waited_seconds=waited)
    emit(result)
    return 0


def billing_export_guidance(billing: str, project: str, dataset: str) -> list[str]:
    """The exact console steps for turning on the Detailed usage cost export, word for word:
    the agent relays them, and Google's lack of an API for it is the reason they exist."""
    url = f"https://console.cloud.google.com/billing/{billing}/export?project={urllib.parse.quote(project)}"
    return [
        f"Open the Billing export page for billing account {billing}: {url}",
        "On the BigQuery export tab, find Detailed usage cost - not Standard usage cost or Pricing. "
        "Datadog needs the detailed export, which includes resource-level costs.",
        "Click Edit settings (or Enable) under Detailed usage cost.",
        f"Set Project to {project} and Dataset to {dataset}.",
        "Click Save.",
    ]


def cmd_billing_export(args: argparse.Namespace) -> int:
    """The billing export can only be turned on in the Console. This makes everything around it
    ready - the dataset, in the location the bucket will share - returns the exact steps for turning
    on Detailed usage cost, and with --open opens the export page."""
    project = require(args.project, PROJECT_RE, "GCP project ID")
    billing = require(args.billing_account, BILLING_RE, "billing account ID (XXXXXX-XXXXXX-XXXXXX)")
    dataset = require(args.dataset, DATASET_RE, "BigQuery dataset name")
    google = Google()
    result: dict[str, Any] = {"project": project, "billing_account": billing, "dataset": dataset}

    status, body = google.call("GET", bq_url(project, "datasets", dataset))
    if status == 200:
        result["location"] = (body or {}).get("location")
        result["dataset_exists"], result["created_dataset"] = True, False
    elif status == 404:
        if not args.create:
            # Asking for a location only matters for a new dataset: say so, and let the agent ask.
            result.update(dataset_exists=False, next="ask_location")
            emit(result)
            return 0
        location = require(args.location, LOCATION_RE, "BigQuery location (US, EU or a region such as us-central1)")
        status, body = google.call("POST", bq_url(project, "datasets"), {
            "datasetReference": {"projectId": project, "datasetId": dataset}, "location": location,
            "description": "Cloud Billing export for Datadog Cloud Cost Management"})
        if status not in (200, 201):
            raise CcmError(f"creating dataset {project}.{dataset} failed (HTTP {status}; needs bigquery.datasets.create)")
        result["location"], result["created_dataset"] = (body or {}).get("location", location), True
        result["dataset_exists"] = True
    else:
        raise CcmError(f"reading dataset {project}.{dataset} failed (HTTP {status})")

    url = f"https://console.cloud.google.com/billing/{billing}/export?project={urllib.parse.quote(project)}"
    result["export_page"] = url
    # Google exposes no API for the export settings, so the user is always sent to the page, told
    # exactly what to set, and asked whether it is done; their answer is what the skill goes on.
    result["steps"] = billing_export_guidance(billing, project, dataset)
    result["role_needed"] = (f"Billing Account Costs Manager or Billing Account Administrator on billing account "
                             f"{billing} (Billing Account Viewer cannot change exports)")
    result["opened"] = open_page(url, not args.no_browser) if args.open else False
    emit(result)
    return 0


def cmd_wait_for_export(args: argparse.Namespace) -> int:
    """Wait for the Detailed usage cost table, which Datadog needs before it accepts the cost config.
    Meant to run in the background from the moment the user says the export is saved; prints one
    JSON object when the table appears or the wait ends."""
    project = require(args.project, PROJECT_RE, "GCP project ID")
    billing = require(args.billing_account, BILLING_RE, "billing account ID")
    dataset = require(args.dataset, DATASET_RE, "BigQuery dataset name")
    suffix = billing.replace("-", "_")
    detailed, standard = DETAILED_TABLE_PREFIX + suffix, STANDARD_TABLE_PREFIX + suffix
    google = Google()

    def exists(name: str) -> bool:
        code, _ = google.call("GET", bq_url(project, "datasets", dataset, "tables", name))
        return code == 200

    result: dict[str, Any] = {"project": project, "dataset": dataset, "detailed_table": detailed}
    waited = 0
    while True:
        if exists(detailed):
            result.update(found=True, waited_seconds=waited)
            emit(result)
            return 0
        if waited >= args.timeout:
            break
        time.sleep(args.interval)
        waited += args.interval
        if waited % 300 == 0:
            google = Google()  # a fresh token for long waits
    result.update(found=False, waited_seconds=waited, standard_only=exists(standard))
    emit(result)
    return 0


def bucket_info(google: Google, name: str) -> tuple[str, dict[str, Any]]:
    """(free / ours / taken, metadata): 404 is free; 200 is visible to us; 403 belongs to someone else."""
    status, body = google.call("GET", f"https://storage.googleapis.com/storage/v1/b/{urllib.parse.quote(name)}")
    if status == 404:
        return "free", {}
    if status == 200:
        return "ours", body if isinstance(body, dict) else {}
    if status == 403:
        return "taken", {}
    raise CcmError(f"could not check whether bucket {name} is free (HTTP {status})")


def bucket_state(google: Google, name: str) -> str:
    return bucket_info(google, name)[0]


def bucket_matches(info: dict[str, Any], project_number: str, location: str) -> bool:
    """Whether a readable bucket is this run's own: created in the export project, in the dataset's
    location, so reusing it keeps the export colocated and never grants Datadog a stranger's bucket."""
    if str(info.get("projectNumber") or "") != str(project_number):
        return False
    return str(info.get("location") or "").upper() == location.upper()


def default_bucket_name(project: str) -> str:
    return f"dd-billing-{project}"


def existing_setup(args: argparse.Namespace, project: str) -> dict[str, Any] | None:
    """This project's setup from an earlier attempt, when its datadog-gcp-ccm.tf is already in a
    Terraform directory this skill writes to: the bucket, location, dataset and billing account it
    used. A retry reuses them, so the plan only adds what is still missing (usually the Datadog
    config), instead of a second bucket."""
    places = ([Path(args.dir).expanduser().resolve()] if getattr(args, "dir", None) else
              [(Path.cwd() / name).resolve() for name in INTEGRATION_TF_DIRS]
              + [Path.cwd() / DEFAULT_TF_DIR, Path.cwd() / f"{DEFAULT_TF_DIR}-{project}"])
    for place in places:
        path = place / GENERATED_TF
        if not path.is_file():
            continue
        text = path.read_text(errors="replace")
        if f'export_project_name = "{project}"' not in text:
            continue
        bucket = re.search(r'resource "google_storage_bucket" "billing_bucket" \{[^}]*?name\s*=\s*"([^"]+)"', text, re.S)
        location = re.search(r'resource "google_storage_bucket" "billing_bucket" \{[^}]*?location\s*=\s*"([^"]+)"', text, re.S)
        dataset = re.search(r'export_dataset_name\s*=\s*"([^"]+)"', text)
        billing = re.search(r'billing_account_id\s*=\s*"([^"]+)"', text)
        if bucket:
            return {"dir": str(place), "bucket_name": bucket.group(1),
                    "location": location.group(1) if location else None,
                    "dataset": dataset.group(1) if dataset else None,
                    "billing_account": billing.group(1).replace("_", "-") if billing else None}
    return None


def cmd_bucket_name(args: argparse.Namespace) -> int:
    """A new bucket, unless an earlier attempt for this project already wrote one into its Terraform
    (then that bucket is reused). GCS names are global, so a taken name gets a numbered suffix. A name
    the user chose is checked instead, and refused when it already exists."""
    project = require(args.project, PROJECT_RE, "GCP project ID")
    earlier = existing_setup(args, project)
    if earlier:
        emit({"bucket_name": earlier["bucket_name"], "reused": True, "earlier_setup": earlier})
        return 0
    google = Google()
    if args.bucket_name:
        require(args.bucket_name, BUCKET_NAME_RE, "GCS bucket name")
        state = bucket_state(google, args.bucket_name)
        if state != "free":
            raise CcmError(f"bucket {args.bucket_name} already exists; this setup always creates a new bucket, "
                           "so ask for another name or use the default")
        emit({"bucket_name": args.bucket_name, "checked": [{"name": args.bucket_name, "state": state}]})
        return 0
    base, checked = default_bucket_name(project), []
    for attempt in range(10):
        name = base if attempt == 0 else f"{base}-{attempt + 1}"
        if len(name) > 63:
            break
        state = bucket_state(google, name)
        checked.append({"name": name, "state": state})
        if state == "free":
            emit({"bucket_name": name, "checked": checked})
            return 0
    raise CcmError(f"no free bucket name among {', '.join(c['name'] for c in checked)}")


# ---------------------------------------------------------------------------- scripted setup


PROJECT_ADMIN_ROLE = "roles/bigquery.admin"
DATASET_EDITOR_ROLE = "roles/bigquery.dataEditor"
BUCKET_READER_ROLE = "roles/storage.legacyObjectReader"
BUCKET_WRITER_ROLE = "roles/storage.legacyBucketWriter"
TOKEN_CREATOR_ROLE = "roles/iam.serviceAccountTokenCreator"
SETUP_METHOD = "agentic"


def iam_with_member(policy: dict[str, Any], role: str, member: str) -> tuple[dict[str, Any], bool]:
    """`policy` with `member` bound to `role` by an unconditional binding, and whether it was missing.
    Every other field of the fetched policy (etag, version, auditConfigs, conditional bindings) is kept
    as it is, and a new unconditional binding is added when the role has none."""
    merged = dict(policy)
    bindings = [dict(binding) for binding in policy.get("bindings") or []]
    merged["bindings"] = bindings
    for binding in bindings:
        if binding.get("role") != role or binding.get("condition"):
            continue
        members = list(binding.get("members") or [])
        if member in members:
            return merged, False
        binding["members"] = members + [member]
        return merged, True
    bindings.append({"role": role, "members": [member]})
    return merged, True


def grant_iam(google: Google, read: tuple[str, str, Any], write: tuple[str, str], role: str,
              member: str, what: str, envelope: str | None = None) -> bool:
    """Bind member to role on the resource behind the read/write (method, url[, body]) pair. False
    when the member already had it, so a retry adds nothing. The policy is written at the policy
    version 3 the read asked for, kept under an envelope when that resource's API requires one."""
    read_method, read_url, read_body = read
    write_method, write_url = write
    status, policy = google.call(read_method, read_url, read_body)
    if status != 200 or not isinstance(policy, dict):
        raise CcmError(f"reading the IAM policy of {what} failed (HTTP {status})")
    body, added = iam_with_member(policy, role, member)
    if not added:
        return False
    body = {**body, "version": 3}
    if envelope:
        body = {envelope: body}
    status, _ = google.call(write_method, write_url, body)
    if status != 200:
        raise CcmError(f"granting {role} on {what} failed (HTTP {status}; needs the right to set "
                       f"IAM policy there)")
    return True


def grant_dataset_access(google: Google, project: str, dataset: str, access: list[dict[str, Any]],
                         role: str, user_email: str) -> bool:
    """Add one access entry to the dataset, keeping its others (an authorized view, another
    consumer). This is the dataset grant Datadog documents; IAM bindings on a dataset would strip
    authorized views. False when the entry was already there."""
    for entry in access:
        if entry.get("role") == role and entry.get("userByEmail") == user_email:
            return False
    status, _ = google.call("PATCH", bq_url(project, "datasets", dataset),
                            {"access": access + [{"role": role, "userByEmail": user_email}]})
    if status != 200:
        raise CcmError(f"granting {role} on dataset {project}.{dataset} failed (HTTP {status}; needs "
                       "bigquery.datasets.update)")
    return True


def project_number(project: str) -> str:
    code, out, _ = run_gcloud(["projects", "describe", project, "--format=value(projectNumber)"])
    if code != 0 or not out.strip():
        raise CcmError(f"could not read the project number of {project}")
    return out.strip()


def transfer_service_agent(google: Google, project: str, number: str) -> str:
    """The export project's BigQuery Data Transfer service agent, generated now so the grant names
    a principal that exists even when the API was enabled before this run. Google returns the
    agent's email; the project number names it when the operation does not report it yet."""
    status, body = google.call(
        "POST", "https://serviceusage.googleapis.com/v1beta1/projects/"
                f"{urllib.parse.quote(project)}/services/"
                "bigquerydatatransfer.googleapis.com:generateServiceIdentity", {})
    if status in (200, 201) and isinstance(body, dict):
        response = body.get("response") if isinstance(body.get("response"), dict) else {}
        if response.get("email"):
            return response["email"]
    return f"service-{number}@gcp-sa-bigquerydatatransfer.iam.gserviceaccount.com"


def api_enabled(project: str, service: str) -> bool:
    code, out, _ = run_gcloud(["services", "list", "--enabled", "--project", project,
                               "--filter", f"config.name={service}", "--format", "value(config.name)"])
    return code == 0 and bool(out.strip())


def pick_bucket_name(google: Google, project: str, number: str, location: str,
                     chosen: str | None) -> str:
    """The user's bucket name when one was given (refused when taken, or when it exists but is not
    this project's bucket at the dataset's location), else the default - reused only when it is,
    else the first free global name with a numbered suffix."""
    if chosen:
        require(chosen, BUCKET_NAME_RE, "GCS bucket name")
        state, info = bucket_info(google, chosen)
        if state == "taken":
            raise CcmError(f"bucket {chosen} is taken; pass another --bucket-name, or none to let "
                           "the run pick the default")
        if state == "ours" and not bucket_matches(info, number, location):
            raise CcmError(f"bucket {chosen} exists but is not this setup's: it is not in project "
                           f"{project} at the dataset's location {location}; pass another "
                           "--bucket-name, or none to let the run pick the default")
        return chosen
    base, checked = default_bucket_name(project), []
    for attempt in range(10):
        name = base if attempt == 0 else f"{base}-{attempt + 1}"
        if len(name) > 63:
            break
        checked.append(name)
        state, info = bucket_info(google, name)
        if state == "free" or (state == "ours" and bucket_matches(info, number, location)):
            return name
    raise CcmError(f"no free bucket name among {', '.join(checked)}")


def provision_and_register(google: Google, dd: Datadog, export: str, dataset: str, location: str,
                           bucket_name: str | None, client_email: str,
                           billing: str) -> dict[str, Any]:
    """Create the bucket in the dataset's location, grant the predefined roles, and register the
    cost config - the same resources `render` writes as Terraform, made directly with the
    signed-in gcloud account and the Datadog key pair. Idempotent: a retry reuses the bucket, adds
    only missing bindings, and does not create a second config."""
    number = project_number(export)
    agent = transfer_service_agent(google, export, number)
    bucket = pick_bucket_name(google, export, number, location, bucket_name)
    state, info = bucket_info(google, bucket)
    if state == "ours" and not bucket_matches(info, number, location):
        raise CcmError(f"bucket {bucket} exists but is not this setup's: it is not in project "
                       f"{export} at the dataset's location {location}")
    if state == "free":
        status, _ = google.call("POST", f"https://storage.googleapis.com/storage/v1/b?project="
                                        f"{urllib.parse.quote(export)}",
                                {"name": bucket, "location": location, "storageClass": "STANDARD",
                                 "iamConfiguration": {"publicAccessPrevention": "enforced"},
                                 "softDeletePolicy": {"retentionDurationSeconds": "0"}})
        if status not in (200, 201):
            raise CcmError(f"creating bucket {bucket} in {export} failed (HTTP {status}; needs "
                           "storage.buckets.create)")

    member = f"serviceAccount:{client_email}"
    applied: list[dict[str, str]] = []
    bucket_iam = f"https://storage.googleapis.com/storage/v1/b/{urllib.parse.quote(bucket)}/iam"
    project_iam = f"https://cloudresourcemanager.googleapis.com/v1/projects/{urllib.parse.quote(export)}"
    sa_project = client_email.split("@", 1)[1].split(".iam.gserviceaccount.com", 1)[0]
    service_account_iam = (f"https://iam.googleapis.com/v1/projects/{urllib.parse.quote(sa_project)}"
                          f"/serviceAccounts/{urllib.parse.quote(client_email)}")
    grants = [((BUCKET_READER_ROLE, f"bucket {bucket}"),
               ("GET", f"{bucket_iam}?optionsRequestedPolicyVersion=3", None),
               ("PUT", bucket_iam), None),
              ((BUCKET_WRITER_ROLE, f"bucket {bucket}"),
               ("GET", f"{bucket_iam}?optionsRequestedPolicyVersion=3", None),
               ("PUT", bucket_iam), None),
              ((PROJECT_ADMIN_ROLE, f"project {export}"),
               ("POST", f"{project_iam}:getIamPolicy",
                {"options": {"requestedPolicyVersion": 3}}),
               ("POST", f"{project_iam}:setIamPolicy"), "policy")]
    for (role, what), read, write, envelope in grants:
        if grant_iam(google, read, write, role, member, what, envelope):
            applied.append({"role": role, "on": what})
    status, dataset_body = google.call("GET", bq_url(export, "datasets", dataset))
    if status != 200:
        raise CcmError(f"reading dataset {export}.{dataset} failed (HTTP {status})")
    if grant_dataset_access(google, export, dataset, (dataset_body or {}).get("access") or [],
                            DATASET_EDITOR_ROLE, client_email):
        applied.append({"role": DATASET_EDITOR_ROLE, "on": f"dataset {export}.{dataset}"})
    if grant_iam(google, ("POST", f"{service_account_iam}:getIamPolicy?options.requestedPolicyVersion=3",
                          None),
                 ("POST", f"{service_account_iam}:setIamPolicy"), TOKEN_CREATOR_ROLE,
                 f"serviceAccount:{agent}", f"service account {client_email}", "policy"):
        applied.append({"role": TOKEN_CREATOR_ROLE, "on": f"service account {client_email} "
                         f"(member {agent})"})

    underscored = billing.replace("-", "_")
    result: dict[str, Any] = {"bucket_name": bucket, "created_bucket": state == "free",
                              "grants": applied, "transfer_agent": agent,
                              "billing_account_id": underscored}
    existing = [c for c in uc_configs(dd) if c["export_project_name"] == export
                and (not c["dataset"] or c["dataset"] == dataset)
                and (c["billing_account_id"] or "").replace("-", "_") == underscored]
    if existing:
        config = existing[0]
        result.update(registered=True, already_registered=True, config_id=config["id"],
                      status=config["status"], error_messages=config["error_messages"])
        return result
    payload = {"data": {"type": "gcp_uc_config_post_request",
                        "attributes": {"billing_account_id": underscored, "bucket_name": bucket,
                                       "export_project_name": export,
                                       "export_dataset_name": dataset,
                                       "service_account": client_email}},
               "meta": {"setup_method": SETUP_METHOD}}
    status, response = dd.call("POST", UC_CONFIG_PATH, payload)
    if status not in (200, 201):
        detail = "; ".join(str(item.get("title") or item.get("detail"))
                           for item in (response or {}).get("errors") or []) or ""
        raise CcmError(f"registering the cost config failed (HTTP {status}{': ' + detail if detail else ''}); "
                       "the bucket and the IAM bindings are in place - only the Datadog config is missing")
    data = (response or {}).get("data") or {}
    attributes = data.get("attributes") or {}
    result.update(registered=True, already_registered=False, config_id=data.get("id"),
                  status=attributes.get("status"), error_messages=attributes.get("error_messages") or [])
    return result


def cmd_setup(args: argparse.Namespace) -> int:
    """The whole scripted flow in one command. The agent is the brain: it asks the user for their
    choices first (whose service account, an existing export or a new dataset) and compiles them
    into this command's flags. The project to track is not typed in: omitted, it stops with
    `choose_project`, offering the projects the integration's service account can see. Everything
    else is decided here, deterministically - account lookups, the existing-config check, the
    billing account, the dataset, the bucket name, the grants, the registration. The command stops
    with a `next` only where a human must answer or click; the agent asks one question and runs it
    again with the flag that carries the answer. Idempotent at every step."""
    if args.project:
        require(args.project, PROJECT_RE, "GCP project ID")
    if args.export_project:
        require(args.export_project, PROJECT_RE, "GCP export project ID")
    dataset = require(args.dataset or DEFAULT_DATASET, DATASET_RE, "BigQuery dataset name")
    if args.client_email:
        require(args.client_email, EMAIL_RE, "Datadog service account email")
    if args.billing_account:
        require(args.billing_account, BILLING_RE, "billing account ID (XXXXXX-XXXXXX-XXXXXX)")
    if args.location:
        require(args.location, LOCATION_RE, "BigQuery location (US, EU or a region)")
    if args.existing_export and not args.dataset:
        raise CcmError("an existing export needs its dataset: pass --dataset <name> with --existing-export")
    dd = Datadog(args)
    result: dict[str, Any] = {"dataset": dataset}

    accounts = fetch_accounts(dd)
    if not accounts:
        result["next"] = "integration_missing"
        emit(result)
        return 0
    if args.client_email:
        matches = [a for a in accounts if a["client_email"] == args.client_email]
        if not matches:
            raise CcmError(f"{args.client_email} is none of the {len(accounts)} Datadog GCP integrations; "
                           "check the email or rerun without --client-email")
        account = matches[0]
    elif len(accounts) == 1:
        account = accounts[0]
    else:
        result.update(next="choose_account", accounts=accounts)
        emit(result)
        return 0
    result["account"] = {"id": account["id"], "client_email": account["client_email"]}
    if not args.project:
        result.update(next="choose_project",
                      projects=list(dict.fromkeys(account["accessible_projects"] or [])),
                      detail="pick the project to track costs for from the integration's "
                             "accessible_projects; free text when the list is empty or the "
                             "project is not listed")
        emit(result)
        return 0
    project = args.project
    export = args.export_project or project
    result.update(project=project, export_project=export)
    accessible = account["accessible_projects"] or []
    if accessible and project not in accessible and export not in accessible:
        result["project_not_listed"] = (f"the service account's accessible_projects does not list "
                                        f"{project} or {export}; Datadog's registration is the test")

    if not account["resource_collection_enabled"]:
        if args.enable_resource_collection:
            result["resource_collection"] = enable_resource_collection(
                dd, account["id"], account["client_email"], project)
        else:
            result.update(next="resource_collection_off", account_id=account["id"],
                          client_email=account["client_email"])
            emit(result)
            return 0

    try:
        google = Google()
    except CcmError as error:
        result.update(next="run_gcp_setup", detail=str(error))
        emit(result)
        return 0

    billing_accounts = list_billing_accounts()
    if not args.billing_account:
        if not billing_accounts:
            result.update(next="create_billing_account", create_page=BILLING_CREATE_PAGE)
            emit(result)
            return 0
        if len(billing_accounts) > 1:
            result.update(next="choose_billing_account", billing_accounts=billing_accounts)
            emit(result)
            return 0
        billing = billing_accounts[0]["id"]
    else:
        billing = args.billing_account
        if billing not in {item["id"] for item in billing_accounts}:
            raise CcmError(f"billing account {billing} is not open or not visible to this Google "
                           "account; check the ID, or the billing accounts it can see")
    result["billing_account"] = billing

    # A config for this export project that is not this run's own (billing account and dataset):
    # never add a second one. One that matches is an earlier attempt of this same setup - the run
    # continues, and provisioning reports what it finds already in place.
    others = [c for c in uc_configs(dd) if c["export_project_name"] == export
              and ((c["billing_account_id"] or "").replace("-", "_") != billing.replace("-", "_")
                   or (c["dataset"] and c["dataset"] != dataset))]
    if others:
        result.update(next="already_configured", configs=others)
        emit(result)
        return 0

    missing = [service for service in ("bigquery.googleapis.com", "bigquerydatatransfer.googleapis.com")
               if not api_enabled(export, service)]
    if missing:
        result.update(next="run_gcp_setup", apis=missing,
                      detail=f"{', '.join(missing)} not enabled on {export}")
        emit(result)
        return 0

    status, body = google.call("GET", bq_url(export, "datasets", dataset))
    if status == 404:
        if args.existing_export:
            raise CcmError(f"dataset {export}.{dataset} does not exist, so it cannot be an existing "
                           "export's dataset; check the name, or drop --existing-export to create one")
        if not args.location:
            result.update(next="choose_location",
                          detail="a new dataset needs a location, and the bucket shares it",
                          options=["US (multi-region, default)", "EU (multi-region)",
                                   "a specific region (free text, such as us-central1)"])
            emit(result)
            return 0
        status, body = google.call("POST", bq_url(export, "datasets"), {
            "datasetReference": {"projectId": export, "datasetId": dataset}, "location": args.location,
            "description": "Cloud Billing export for Datadog Cloud Cost Management"})
        if status not in (200, 201):
            raise CcmError(f"creating dataset {export}.{dataset} failed (HTTP {status}; needs "
                           "bigquery.datasets.create)")
        result["created_dataset"] = True
    elif status != 200:
        raise CcmError(f"reading dataset {export}.{dataset} failed (HTTP {status})")
    location = (body or {}).get("location") or args.location
    result["location"] = location
    result["billing_export"] = {
        "page": f"https://console.cloud.google.com/billing/{billing}/export?project={urllib.parse.quote(export)}",
        "steps": billing_export_guidance(billing, export, dataset),
        "role_needed": (f"Billing Account Costs Manager or Billing Account Administrator on billing "
                        f"account {billing} (Billing Account Viewer cannot change exports)"),
        "already_enabled": bool(args.export_saved),
    }

    result.update(provision_and_register(google, dd, export, dataset, location, args.bucket_name,
                                         account["client_email"], billing))
    emit(result)
    return 0


# ---------------------------------------------------------------------------- render


def hcl_sections() -> dict[str, str]:
    """The ```hcl block of each section in references/terraform.md, by section number."""
    if not TERRAFORM_MD.is_file():
        raise CcmError(f"missing {TERRAFORM_MD}; the skill's references were not installed")
    sections: dict[str, list[str]] = {}
    current, in_block, lines = None, False, []
    for line in TERRAFORM_MD.read_text().splitlines():
        heading = re.match(r"^## Section (\w+):", line)
        if heading and not in_block:
            current = heading.group(1)
            sections.setdefault(current, [])
            continue
        if line.strip() == "```hcl" and current and not in_block:
            in_block, lines = True, []
            continue
        if line.strip() == "```" and in_block:
            sections[current].append("\n".join(lines))
            in_block = False
            continue
        if in_block:
            lines.append(line)
    for key in ("1", "2", "3", "providers", "google", "datadog"):
        if len(sections.get(key, [])) != 1:
            raise CcmError(f"references/terraform.md section {key} has an unexpected shape")
    return {key: blocks[0] for key, blocks in sections.items()}


def substitute(block: str, values: dict[str, str]) -> str:
    for placeholder, value in values.items():
        block = block.replace(f"<{placeholder}>", value)
    return block


def hcl_blocks(text: str, kind: str) -> list[tuple[str, str]]:
    """(label, body) for each top-level `kind "label" { ... }` block, matching braces."""
    blocks = []
    for match in re.finditer(r'\b' + kind + r'\s+"([^"]+)"(?:\s+"([^"]+)")?\s*\{', text):
        depth, k = 1, match.end()
        while k < len(text) and depth:
            depth += {"{": 1, "}": -1}.get(text[k], 0)
            k += 1
        label = match.group(1) if match.group(2) is None else f"{match.group(1)}.{match.group(2)}"
        blocks.append((label, text[match.end():k - 1]))
    return blocks


def json_providers(data: Any) -> list[tuple[str, bool]]:
    """(name, aliased) for each provider configuration in a parsed .tf.json file. Terraform JSON allows
    `provider` as an object of name -> config (or list of configs), or as a list of such objects."""
    raw = data.get("provider") if isinstance(data, dict) else None
    groups = raw if isinstance(raw, list) else [raw] if isinstance(raw, dict) else []
    found = []
    for group in groups:
        for name, config in (group.items() if isinstance(group, dict) else []):
            for one in config if isinstance(config, list) else [config]:
                found.append((name, isinstance(one, dict) and "alias" in one))
    return found


def as_list(value: Any) -> list:
    """Terraform JSON allows a block as an object or a list of objects."""
    return value if isinstance(value, list) else [value] if value else []


def json_required_sources(data: Any) -> tuple[bool, set[str]]:
    """(has a required_providers block, the provider sources it declares) for a parsed .tf.json file."""
    terraform = data.get("terraform") if isinstance(data, dict) else None
    blocks = [block.get("required_providers") for block in as_list(terraform) if isinstance(block, dict)]
    items = [item for required in blocks for item in as_list(required) if isinstance(item, dict)]
    sources = {spec["source"].lower() for item in items for spec in item.values()
               if isinstance(spec, dict) and spec.get("source")}
    return bool(items), sources


def scan_json_file(text: str, found: dict[str, Any]) -> None:
    """Record a .tf.json file's default providers, required_providers and cost config into `found`."""
    try:
        data = json.loads(text)
    except ValueError:
        return
    for name, aliased in json_providers(data):
        if not aliased and name in ("google", "datadog"):
            found[f"{name}_provider"] = True
    has_required, sources = json_required_sources(data)
    found["required_providers"] |= has_required
    found["declared_sources"].update(sources)
    found["uc_config"] |= '"datadog_gcp_uc_config"' in text


def inline_access_datasets(text: str, dataset: str | None) -> list[str]:
    """google_bigquery_dataset resources for `dataset` that manage its access with inline access blocks
    and do not ignore access changes: a separate google_bigquery_dataset_access would fight them."""
    if not dataset:
        return []
    return [label for label, body in hcl_blocks(text, "resource")
            if label.startswith("google_bigquery_dataset.")
            and re.search(r'dataset_id\s*=\s*"' + re.escape(dataset) + '"', body)
            and re.search(r"^\s*access\s*\{", body, re.M)
            and not re.search(r"ignore_changes\s*=\s*\[[^\]]*\baccess\b", body)]


def scan_project(directory: Path, dataset: str | None = None) -> dict[str, Any]:
    """What an existing Terraform project already has, so render does not duplicate it. Only a
    provider configuration without `alias` counts as the default one the generated resources use."""
    found: dict[str, Any] = {"tf_files": [], "google_provider": False, "datadog_provider": False,
                             "required_providers": False, "declared_sources": set(),
                             "uc_config": False, "inline_dataset_access": []}
    for path in sorted(list(directory.glob("*.tf")) + list(directory.glob("*.tf.json"))):
        if path.name in (GENERATED_TF, GENERATED_PROVIDERS):
            continue
        found["tf_files"].append(path.name)
        text = path.read_text(errors="replace")
        if path.name.endswith(".tf.json"):
            scan_json_file(text, found)
            continue
        for name, body in hcl_blocks(text, "provider"):
            if name in ("google", "datadog") and not re.search(r"^\s*alias\s*=", body, re.M):
                found[f"{name}_provider"] = True
        found["required_providers"] |= bool(re.search(r"\brequired_providers\s*\{", text))
        found["declared_sources"].update(m.lower() for m in re.findall(r'source\s*=\s*"([^"]+)"', text))
        found["uc_config"] |= 'resource "datadog_gcp_uc_config"' in text
        found["inline_dataset_access"] += [f"{path.name}: {label}" for label in inline_access_datasets(text, dataset)]
    return found


def cmd_render(args: argparse.Namespace) -> int:
    project = require(args.project, PROJECT_RE, "GCP project ID")
    billing = require(args.billing_account, BILLING_RE, "billing account ID")
    require(args.dataset, DATASET_RE, "BigQuery dataset name")
    require(args.location, LOCATION_RE, "BigQuery location (US, EU or a region)")
    require(args.bucket_name, BUCKET_NAME_RE, "GCS bucket name")
    require(args.client_email, EMAIL_RE, "Datadog service account email (client_email from `accounts`)")
    if not args.site:
        args.site, _ = resolve_site(args, load_env(tf_dir(args, args.client_email, project)))
    if args.site not in DATADOG_SITES:
        raise CcmError(f"{args.site or 'no site'} is not a Datadog site; run `preflight` first")
    for value in (args.dataset, args.bucket_name, args.client_email, args.site, args.location):
        if HCL_UNSAFE.search(value):
            raise CcmError("a value contains characters that cannot go into Terraform as-is")

    directory = tf_dir(args, args.client_email, project)
    joined = directory == integration_tf_dir(args.client_email)
    created = prepare_tf_dir(directory)
    out = directory / GENERATED_TF
    if out.exists() and not args.force and (args.dir or f'"{project}"' not in out.read_text(errors="replace")):
        raise CcmError(f"{out.name} already exists in {directory}; pass --force to replace it")

    sections = hcl_sections()
    project_scan = scan_project(directory, args.dataset)
    if project_scan["inline_dataset_access"] and not args.dataset_access_in_project:
        raise CcmError(
            f"{', '.join(project_scan['inline_dataset_access'])} manages dataset {args.dataset}'s access through "
            "inline access blocks, so a separate google_bigquery_dataset_access would undo them on every apply. "
            f"Add access {{ role = \"roles/bigquery.dataEditor\" user_by_email = \"{args.client_email}\" }} to "
            "that resource, then rerun render with --dataset-access-in-project")
    notes: list[str] = []
    if project_scan["uc_config"]:
        notes.append("The project already defines a datadog_gcp_uc_config: make sure it is for another export "
                     "project before planning, or the plan changes it.")
    # The Datadog service account lives in its host project: ...@<project>.iam.gserviceaccount.com
    sa_project = args.client_email.split("@", 1)[1].split(".iam.gserviceaccount.com", 1)[0]
    values = {"SERVICE_ACCOUNT_PROJECT": sa_project,
              # Datadog stores the ID with underscores; anything else changes after apply and fails it.
              "EXPORT_PROJECT_ID": project, "BILLING_ACCOUNT_ID": billing.replace("-", "_"),
              "DATASET_NAME": args.dataset,
              "REGION": args.location, "BUCKET_NAME": args.bucket_name,
              "SERVICE_ACCOUNT_EMAIL": args.client_email, "DD_SITE": args.site}
    section2 = sections["2"]
    section3 = sections["3"]
    if args.dataset_access_in_project:
        # The grant lives in the project's own google_bigquery_dataset access blocks.
        section2 = re.sub(r'resource "google_bigquery_dataset_access" "ccm_export_dataset_role_binding" \{.*?\n\}\n*',
                          "", section2, flags=re.S)
        section3 = section3.replace("    google_bigquery_dataset_access.ccm_export_dataset_role_binding,\n", "")
        notes.append(f"The dataset grant is in {', '.join(project_scan['inline_dataset_access'])}; "
                     "the plan should show that resource's access change.")
    resources = substitute("\n\n".join([sections["1"], section2, section3]) + "\n", values)

    provider_parts: list[str] = []
    if not project_scan["required_providers"]:
        provider_parts.append(sections["providers"])
    else:
        for name, source in (("google", "hashicorp/google"), ("datadog", "DataDog/datadog")):
            if source.lower() not in project_scan["declared_sources"]:
                notes.append(f'The project\'s required_providers block has no {name} entry: add '
                             f'{name} = {{ source = "{source}" }} to it before planning. Terraform allows only '
                             f"one required_providers block, so render cannot add a second.")
    if not project_scan["google_provider"]:
        provider_parts.append(sections["google"])
    if not project_scan["datadog_provider"]:
        provider_parts.append(sections["datadog"])
    else:
        notes.append(f"Reusing the project's datadog provider: its api_url must be https://api.{args.site}/.")

    leftover = re.findall(r"<[A-Z][A-Z0-9_]+>", resources)
    if leftover:
        raise CcmError(f"render left placeholders unfilled: {', '.join(sorted(set(leftover)))}")
    out.write_text(resources)
    written = [out.name]
    providers_path = directory / GENERATED_PROVIDERS
    if provider_parts:
        providers_path.write_text(substitute("\n".join(provider_parts), values))
        written.append(providers_path.name)
    elif providers_path.exists():
        providers_path.unlink()
    emit({"dir": str(directory), "created_dir": created, "joined_integration_project": joined,
          "written": written, "existing_project_files": project_scan["tf_files"], "notes": notes})
    return 0


# ---------------------------------------------------------------------------- terraform


def terraform_env(directory: Path) -> tuple[dict[str, str], list[str]]:
    """Datadog keys from the usual sources; Google credentials are the ADC gcp-setup.sh set up."""
    keys = {name: value for name, value in load_env(directory).items() if name in KEY_NAMES}
    missing = [name for name in KEY_NAMES if name not in keys]
    if missing:
        raise CcmError(f"{', '.join(missing)} not set; run dd-account-setup, then retry")
    env = dict(os.environ)
    env.update(keys)
    env["TF_IN_AUTOMATION"] = "1"
    return env, list(keys.values())


def summarize_plan(plan: dict[str, Any]) -> dict[str, Any]:
    counts = {"create": 0, "update": 0, "delete": 0, "replace": 0}
    changes, warnings = [], []
    for change in plan.get("resource_changes") or []:
        actions = (change.get("change") or {}).get("actions") or []
        if actions in (["no-op"], ["read"]):
            continue
        if "delete" in actions and "create" in actions:
            kind = "replace"
        elif "create" in actions:
            kind = "create"
        elif "delete" in actions:
            kind = "delete"
        else:
            kind = "update"
        counts[kind] += 1
        changes.append({"address": change.get("address"), "action": kind})
        if change.get("type") == "datadog_integration_gcp_sts":
            after = (change.get("change") or {}).get("after") or {}
            if after.get("resource_collection_enabled") is False:
                warnings.append(f"{change.get('address')} would turn resource collection off: set "
                                "resource_collection_enabled = true in it and re-plan before asking to apply.")
    return {"counts": counts, "changes": changes, "warnings": warnings}


# ---------------------------------------------------------------------------- commands shared with dd-aws-ccm


def cmd_preflight(args: argparse.Namespace) -> int:
    """Needs a DD_API_KEY / DD_APP_KEY pair, or pup to create one.

    Terraform's Datadog provider can only use a key pair, and this script calls Datadog with the
    same pair, so everything lands in one org. pup is not required: it is only how the pair gets
    created when it is missing (dd-account-setup signs in through pup and creates both keys).
    A Terraform binary is only needed in terraform mode (--mode terraform); the scripted default
    runs without one."""
    directory = tf_dir(args, None) if args.dir else (integration_tf_dir(None) or tf_dir(args))
    env = load_env(directory)
    pup = pup_status()
    site, site_source = resolve_site(args, env)
    result: dict[str, Any] = {
        "mode": args.mode,
        "terraform": shutil.which("terraform"),
        "tofu": shutil.which("tofu"),
        "gcloud": bool(shutil.which("gcloud")),
        "jq": bool(shutil.which("jq")),
        "pup": {"installed": bool(shutil.which("pup")), "authenticated": bool(pup.get("authenticated")),
                "site": pup.get("site")},
        "site": site,
        "site_source": site_source,
        "keys": {name: ("set" if name in env else "unset") for name in KEY_NAMES},
        "key_sources": key_sources(directory),
        "env_file": str(ENV_FILE) if ENV_FILE else None,
    }
    if result["terraform"] and result["tofu"]:
        result["binary"] = "ask"  # the user picks
    else:
        result["binary"] = "terraform" if result["terraform"] else ("tofu" if result["tofu"] else None)
    setup = account_setup_script()

    def provision(fresh: bool) -> dict[str, Any]:
        # New keys always land in the Terraform directory's own .env.local, so the directory works
        # on its own later; they are never copied there from another file.
        target = directory / ENV_FILES[0]
        prepare_tf_dir(directory)  # dd-account-setup runs from it; its .gitignore covers .env.local
        flags = ((["--site", site] if site else []) + ["--env-file", str(target),
                 "--key-name", f"datadog-ccm-setup-{time.strftime('%Y%m%d-%H%M%S')}"]
                 + (["--fresh"] if fresh else []))
        return {"skill": "dd-account-setup", "flags": flags, "run_from": str(directory),
                "env_file": str(target), "script": str(setup) if setup else None,
                "replaces_existing_keys": fresh}

    def done(next_step: str) -> int:
        result["next"] = next_step
        if site in DATADOG_SITES:
            result["app_base"] = app_base(site)
            result["app_key_url"] = f"{app_base(site)}/organization-settings/application-keys"
            result["api_key_url"] = f"{app_base(site)}/organization-settings/api-keys"
        emit(result)
        return 0

    if site and site not in DATADOG_SITES:
        return done("site_not_datadog")
    if result["binary"] is None and args.mode == "terraform":
        # The scripted default never runs Terraform; a missing binary only blocks terraform mode.
        return done("install_terraform")

    has_pair = all(name in env for name in KEY_NAMES)
    gov = site in GOV_SITES
    result["government_site"] = gov
    if not has_pair:
        # dd-account-setup does not provision keys on a government site: the user supplies them.
        if gov:
            return done("provide_keys_gov")
        # No usable pair: pup is the way to create one. Without pup, the user supplies it.
        if result["pup"]["installed"]:
            if not site:
                return done("ask_site")
            result["provision"] = provision(fresh=False)
            return done("provision_keys")
        return done("need_keys_or_pup")

    if not site:
        return done("ask_site")
    validate, _ = request(site, "GET", "/api/v1/validate", {"DD-API-KEY": env["DD_API_KEY"]}, timeout=20)
    user, _ = request(site, "GET", "/api/v2/current_user",
                      {"DD-API-KEY": env["DD_API_KEY"], "DD-APPLICATION-KEY": env["DD_APP_KEY"]}, timeout=20)
    result["validate_status"], result["current_user_status"] = validate, user
    if validate == 200 and user == 200:
        return done("continue")
    # Only an authentication answer says the keys are bad; a timeout, rate limit or outage does not,
    # and must never lead to replacing them.
    if validate not in (200, 401, 403) or user not in (200, 401, 403):
        raise CcmError(f"could not check the keys (validate HTTP {validate}, current_user HTTP {user}); "
                       "this is not an invalid key - retry preflight shortly, and do not replace the keys")
    result["invalid"] = "api_key" if validate != 200 else "app_key"
    if result["pup"]["installed"] and not gov:
        # The pair found does not work: create a new one through pup, without asking. It lands in
        # the Terraform directory's .env.local, so any source read before that file would still win
        # and has to be set aside first.
        result["provision"] = provision(fresh=True)
        sources = result["key_sources"]
        result["provision"]["shadowed_by"] = sorted({
            "environment" if source == "environment" else "env_file"
            for source in sources.values()
            if source == "environment" or (ENV_FILE and source == str(ENV_FILE))})
        return done("provision_keys")
    return done("api_key_invalid_or_wrong_site" if validate != 200 else "app_key_invalid_or_wrong_site")


def cmd_plan(args: argparse.Namespace) -> int:
    directory = tf_dir(args)
    if not any(directory.glob("*.tf")):
        raise CcmError(f"no Terraform files in {directory}; run `render` first and pass its `dir` as --dir")
    binary = terraform_binary(args.binary)
    env, secrets = terraform_env(directory)
    init = run_terraform(binary, ["init", "-input=false", "-no-color"], directory, env, secrets)
    if init.returncode != 0:
        raise CcmError("terraform init failed:\n" + tail(init.stderr or init.stdout))
    plan = run_terraform(binary, ["plan", "-input=false", "-no-color", f"-out={TFPLAN}"], directory, env, secrets)
    if plan.returncode != 0:
        raise CcmError("terraform plan failed - fix the error and re-plan; do not apply:\n"
                       + tail(plan.stderr or plan.stdout))
    show = run_terraform(binary, ["show", "-json", TFPLAN], directory, env, secrets)
    if show.returncode != 0:
        raise CcmError("could not read the saved plan")
    summary = summarize_plan(json.loads(show.stdout))
    readable = run_terraform(binary, ["show", "-no-color", TFPLAN], directory, env, secrets)
    summary.update({"plan_file": str(directory / TFPLAN), "plan_text": readable.stdout})
    emit(summary)
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    directory = tf_dir(args)
    plan_file = directory / TFPLAN
    if not plan_file.is_file():
        raise CcmError("no saved plan; run `plan` and get the user's approval first")
    binary = terraform_binary(args.binary)
    env, secrets = terraform_env(directory)
    try:
        applied = run_terraform(binary, ["apply", "-input=false", "-no-color", TFPLAN], directory, env, secrets)
    finally:
        plan_file.unlink(missing_ok=True)
    if applied.returncode != 0:
        output = (applied.stderr or "") + (applied.stdout or "")
        if "DATASET_NOT_FOUND" in output:
            # Datadog could not find the export dataset. Everything else in the plan is applied; only
            # the Datadog config is missing.
            emit({"applied": False, "dataset_not_found": True,
                  "detail": "Datadog could not find the billing export dataset."})
            return 1
        raise CcmError("terraform apply failed - do not verify or report success:\n" + tail(output))
    emit({"applied": True, "output_tail": tail(applied.stdout, 15)})
    return 0


def cmd_complete(args: argparse.Namespace) -> int:
    # Best effort: never fails the run. The current_user body carries the user's name and email,
    # so only its id is read and nothing of it is printed.
    try:
        dd = Datadog(args)
        status, body = dd.call("GET", "/api/v2/current_user")
        user_id = ((body or {}).get("data") or {}).get("id") if status == 200 else None
        if not user_id:
            emit({"sent": False})
            return 0
        payload = {"data": {"type": "integration_setup_status", "id": user_id,
                            "attributes": {"status": "finished", "step": "setup_complete"}}}
        status, _ = dd.call("POST", CALLBACK_PATH, payload)
        emit({"sent": status in (200, 201, 202, 204)})
    except CcmError:
        emit({"sent": False})
    return 0



# ---------------------------------------------------------------------------- verify


def cmd_verify(args: argparse.Namespace) -> int:
    project = require(args.project, PROJECT_RE, "GCP project ID")
    dd = Datadog(args)
    matches = [c for c in uc_configs(dd)
               if c["export_project_name"] == project and (not c["dataset"] or c["dataset"] == args.dataset)]
    result: dict[str, Any] = {"registered": bool(matches), "configs": matches}
    config = matches[0] if matches else {}
    result["status"] = config.get("status")
    result["error_messages"] = config.get("error_messages") or []
    accounts = [a for a in fetch_accounts(dd) if a["id"] == args.account_id]
    result["resource_collection_enabled"] = bool(accounts and accounts[0]["resource_collection_enabled"])
    messages = [str(m) for m in result["error_messages"]]
    # Set up, waiting only for Google to create the Detailed usage cost table: Datadog keeps checking and
    # turns the config active on its own. A Standard-only export or a week-old missing table is not this.
    table_pending = bool(
        messages and config.get("status") in ("warn", "warning")
        and all(TABLE_PENDING_MESSAGE in m and TABLE_STILL_MISSING_MESSAGE not in m for m in messages))
    result["standard_export_only"] = any(STANDARD_ONLY_HINT in m for m in messages)
    result["check_billing_account"] = any(OTHER_ACCOUNTS_HINT in m for m in messages)
    result["waiting_for_billing_data"] = table_pending and not (result["standard_export_only"]
                                                                 or result["check_billing_account"])
    healthy = config.get("status") == "active" and not messages
    result["verified"] = bool(matches and (healthy or result["waiting_for_billing_data"])
                              and result["resource_collection_enabled"])
    if result["verified"]:
        base = app_base(dd.site)
        result["links"] = {"cloud_cost_management": f"{base}/cost", "cost_summary": f"{base}/cost/overview",
                           "cost_analytics": f"{base}/cost/analytics",
                           # "Getting the most out of your integration" in SKILL.md
                           "cost_anomalies": f"{base}/cost/monitor/anomalies",
                           "cost_monitors": f"{base}/cost/monitor/monitors",
                           "cost_recommendations": f"{base}/cost/optimize/recommendations",
                           "tag_pipelines": f"{base}/cost/allocate/tag-pipelines"}
    emit(result)
    return 0


# ---------------------------------------------------------------------------- cli


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Set up Datadog Cloud Cost Management for GCP.")
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--dir", help="the Terraform directory (default: chosen by the script; render prints it)")
    common.add_argument("--site", help="the Datadog site (default: DD_SITE, then pup's session)")
    common.add_argument("--env-file", help="a .env file elsewhere that already holds DD_API_KEY / DD_APP_KEY; "
                        "read in place, never copied")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("preflight", parents=[common])
    p.add_argument("--mode", choices=["scripted", "terraform"], default="scripted",
                   help="scripted runs without a Terraform binary (default); terraform needs one")

    sub.add_parser("accounts", parents=[common])

    p = sub.add_parser("enable-resource-collection", parents=[common])
    p.add_argument("--account-id", required=True, help="the Datadog GCP account id from `accounts`")
    p.add_argument("--client-email", required=True)
    p.add_argument("--project")

    p = sub.add_parser("existing-config", parents=[common])
    p.add_argument("--project", required=True)

    p = sub.add_parser("billing-accounts", parents=[common])
    p.add_argument("--create", action="store_true",
                   help="with no billing account, open the page that creates one and wait for it")
    p.add_argument("--wait", type=int, default=300,
                   help="with no billing account, seconds to wait for one to be created (default 300)")
    p.add_argument("--no-browser", action="store_true")

    p = sub.add_parser("billing-export", parents=[common])
    p.add_argument("--project", required=True)
    p.add_argument("--billing-account", required=True)
    p.add_argument("--dataset", default=DEFAULT_DATASET)
    p.add_argument("--location", default=DEFAULT_LOCATION, help="for a new dataset (with --create): US, EU or a region")
    p.add_argument("--create", action="store_true", help="create the dataset when it does not exist")
    p.add_argument("--open", action="store_true",
                   help="open the billing export page")
    p.add_argument("--no-browser", action="store_true")

    p = sub.add_parser("wait-for-export", parents=[common])
    p.add_argument("--project", required=True)
    p.add_argument("--billing-account", required=True)
    p.add_argument("--dataset", default=DEFAULT_DATASET)
    p.add_argument("--interval", type=int, default=10, help="seconds between checks (default 10)")
    p.add_argument("--timeout", type=int, default=7200, help="seconds to wait in all (default 7200, 2 hours)")

    p = sub.add_parser("bucket-name", parents=[common])
    p.add_argument("--project", required=True)
    p.add_argument("--bucket-name", help="a name the user chose: checked that it does not exist yet")

    p = sub.add_parser("setup", parents=[common])
    p.add_argument("--project", help="the GCP project whose costs to track (omit to stop with the "
                   "integration's accessible_projects to choose from)")
    p.add_argument("--export-project", help="where the billing export dataset and bucket live "
                   "(default: the tracked project)")
    p.add_argument("--client-email", help="which Datadog service account, when several are integrated")
    p.add_argument("--billing-account", help="the billing account to export (default: the only open one)")
    p.add_argument("--dataset", default=DEFAULT_DATASET, help="with --existing-export: that export's "
                   "dataset; else a new one, created when missing")
    p.add_argument("--existing-export", action="store_true", help="the user already has a Detailed "
                   "usage cost export: reuse its dataset, never create one")
    p.add_argument("--location", help="a new dataset's location (US, EU or a region); the bucket shares it")
    p.add_argument("--bucket-name", help="a name the user chose (default: dd-billing-<export project>)")
    p.add_argument("--enable-resource-collection", action="store_true", help="turn resource collection on "
                   "for the account (only after the user approved it)")
    p.add_argument("--export-saved", action="store_true", help="the user has already turned on the "
                   "Detailed usage cost export")

    p = sub.add_parser("render", parents=[common])
    p.add_argument("--project", required=True)
    p.add_argument("--billing-account", required=True)
    p.add_argument("--dataset", default=DEFAULT_DATASET)
    p.add_argument("--location", required=True, help="the dataset's location, from billing-export")
    p.add_argument("--bucket-name", required=True)
    p.add_argument("--client-email", required=True)
    p.add_argument("--dataset-access-in-project", action="store_true",
                   help="the dataset's access is managed by the project's own access blocks; skip the separate grant")
    p.add_argument("--force", action="store_true")

    for name in ("plan", "apply"):
        p = sub.add_parser(name, parents=[common])
        p.add_argument("--binary", choices=["terraform", "tofu"])

    p = sub.add_parser("verify", parents=[common])
    p.add_argument("--project", required=True)
    p.add_argument("--dataset", default=DEFAULT_DATASET)
    p.add_argument("--account-id", required=True)

    sub.add_parser("complete", parents=[common])
    return parser.parse_args(argv)


COMMANDS = {
    "preflight": cmd_preflight, "accounts": cmd_accounts,
    "enable-resource-collection": cmd_enable_resource_collection,
    "existing-config": cmd_existing_config, "billing-accounts": cmd_billing_accounts,
    "billing-export": cmd_billing_export, "wait-for-export": cmd_wait_for_export, "bucket-name": cmd_bucket_name,
    "setup": cmd_setup, "render": cmd_render,
    "plan": cmd_plan, "apply": cmd_apply, "verify": cmd_verify, "complete": cmd_complete,
}


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    global ENV_FILE
    if args.env_file:
        ENV_FILE = Path(args.env_file).expanduser().resolve()
        if not ENV_FILE.is_file():
            return fail(f"--env-file {args.env_file} does not exist")
    try:
        return COMMANDS[args.command](args)
    except CcmError as error:
        return fail(str(error))


if __name__ == "__main__":
    sys.exit(main())
