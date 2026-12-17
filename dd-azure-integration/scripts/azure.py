#!/usr/bin/env python3
"""Deterministic helpers for the Datadog Azure integration skill.

Stdlib-only, single file; run as:

    python3 -I -B <skill>/scripts/azure.py <subcommand> [options]

DD_SITE / DD_API_KEY / DD_APP_KEY are loaded from the environment, then .env.local, then .env
(environment wins; first match per file). Key values are never printed, never passed as process
arguments, and leave this process only as HTTP headers or Terraform-provider environment variables.
"""

import argparse
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

SKILL = Path(__file__).resolve().parents[1]
TEMPLATE = SKILL / "references" / "terraform.tf.template"
LFO_TEMPLATE = SKILL / "references" / "lfo.tf.template"
# Datadog automated Azure log forwarding (LFO): the control plane is deployed by Datadog's own ARM
# template, fetched at a pinned upstream commit and verified by SHA-256 so a later push to the
# repository cannot change what runs with the API key. Same release as the installer pin in the
# dd-azure-log-forwarding skill (azure-logging_install-v0.1.19, commit bb854e5).
LFO_ARM_URL = (
    "https://raw.githubusercontent.com/DataDog/integrations-management/"
    "bb854e540eeae6b1f90fb9aef4273e72f37053ec/azure/logging_install/dist/azuredeploy.json"
)
LFO_ARM_SHA256 = "f7676896b8d7bf3b6df0aa2a3fb30813b02320e92eed72e713e09fd956b60533"
# The automated log forwarding guide marks the product unsupported on the government sites, and the
# installer's supported-site list has no us2 entry; both are refused rather than guessed.
LFO_SITES = frozenset(
    (
        "datadoghq.com",
        "datadoghq.eu",
        "us3.datadoghq.com",
        "us5.datadoghq.com",
        "ap1.datadoghq.com",
        "ap2.datadoghq.com",
        "uk1.datadoghq.com",
    )
)
LFO_DEFAULT_RESOURCE_GROUP = "datadog-log-forwarding"
LFO_OUTPUT_NAME = "datadog-lfo.tf"
LFO_ARM_FILE = "lfo-azuredeploy.json"
# The right the LFO wrapper adds on top of the integration's: Datadog's ARM template deploys at
# management-group scope, so the deploying identity needs this action there.
LFO_DEPLOYMENT_WRITE = "Microsoft.Resources/deployments/write"
# `azurerm_management_group_template_deployment` calls Azure's validate endpoint BEFORE submitting
# the deployment, and reads the deployment back after - a custom role granting only write
# (observed live with Datadog's own "Datadog LFO Deployer" role) passes the probe but fails at
# apply with "AuthorizationFailed ... validate/action". Probe all three.
LFO_DEPLOYMENT_VALIDATE = "Microsoft.Resources/deployments/validate/action"
LFO_DEPLOYMENT_READ = "Microsoft.Resources/deployments/read"
LFO_DEPLOYMENT_ACTIONS = (LFO_DEPLOYMENT_WRITE, LFO_DEPLOYMENT_VALIDATE, LFO_DEPLOYMENT_READ)
# The reference installer skill's documented control-plane requirement: the custom role its
# deployment creates needs this, which Role Based Access Control Administrator does not grant.
ROLE_DEFINITION_WRITE = "Microsoft.Authorization/roleDefinitions/write"
# The credential loader bundled with this skill, copied verbatim from dd-aws-integration (which
# owns the original - keep the two in sync). preflight delegates the env step to it; the other
# subcommands use the built-in loader below, because dd-env.sh exports into its own subshell and
# retrieving the values through it would mean printing keys.
DD_ENV = SKILL / "scripts" / "dd-env.sh"
# dd-account-setup owns the browser sign-in; setup-keys never opens one - it creates the pair
# directly through the already-authenticated pup session and dispatches to the skill when the
# session cannot (not logged in, missing key scopes, wrong site, or creation failed).
GOV_SITES = ("ddog-gov.com", "us2.ddog-gov.com")
# the scopes a session needs to create the pair; the same set account-setup.sh signs in with
KEY_SCOPES = ("api_keys_read", "api_keys_write", "org_app_keys_read", "org_app_keys_write", "user_app_keys")
# Quickstart mode pyz artifacts. Same repo and path pattern the Datadog UI's "Add App Registration"
# CLI dialog uses. Pinned to the same immutable commit as the LFO ARM template and verified by
# SHA-256 before execution, so neither a branch push nor a compromised CDN can substitute code.
QUICKSTART_PYZ_REF = "8f2ef8192a489f7af941474e62d4872679219d41"
QUICKSTART_APP_PYZ_URL = (
    "https://raw.githubusercontent.com/DataDog/integrations-management/"
    "%s/azure/integration_quickstart/dist/azure_app_registration_quickstart.pyz"
)
QUICKSTART_LFO_PYZ_URL = (
    "https://raw.githubusercontent.com/DataDog/integrations-management/"
    "%s/azure/integration_quickstart/dist/azure_log_forwarding_quickstart.pyz"
)
QUICKSTART_PYZ_SHA256 = {
    "azure_app_registration_quickstart.pyz": "5bfc35a46cb08f06d50dcd229dcfe0f134dfd17627986e0ff28aa3690d38fbac",
    "azure_log_forwarding_quickstart.pyz": "046b3cb9868bf3ff54626e2f3ee413ca170f3b9093a057e86cf535ac3187e654",
}
QUICKSTART_APP_WORKFLOW_TYPE = "azure-app-registration-setup"
QUICKSTART_LFO_WORKFLOW_TYPE = "azure-log-forwarding-setup"
ENV_KEYS = ("DD_SITE", "DD_API_KEY", "DD_APP_KEY")
KEY_FILES = (".env.local", ".env")
GUID = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")
PLACEHOLDER = re.compile(r"<[A-Z][A-Z0-9_]*>")
# DD_SITE reaches a URL that carries the keys as headers, so it is validated before any request:
# a plain hostname that is exactly one of Datadog's own domains (or a subdomain of one).
SITE_SUFFIXES = ("datadoghq.com", "datadoghq.eu", "ddog-gov.com")
SITE_CHARS = re.compile(r"^[A-Za-z0-9.-]+$")
HTTP_TIMEOUT = 20  # matches the curl --max-time 20 this script replaced; Datadog APIs answer well within it
METRICS_WINDOW = 15 * 60  # seconds of history for the first-metrics check; matches the "5-10 minutes" guidance
DEFAULT_METRIC = "avg:azure.vm.percentage_cpu{*} by {name}"
SPARK_LEVELS = "▁▂▃▄▅▆▇█"
EXIT_STOP = 3  # check-existing: the integration already exists - stop
EXIT_RESUME = 4  # check-existing: already registered, but log forwarding is still to be provisioned

PROBE_APP_PREFIX = "dd-skill-permission-probe-"
MSGRAPH_APP_ID = "00000003-0000-0000-c000-000000000000"
USER_READ_ALL_ROLE = "df021288-bdef-4463-88db-98f22de89214"
ARM_API = "2022-04-01"
# The Providers route (list/get/register) does not accept 2022-04-01: every call returns
# HTTP 400, so provision_backend's registration poll never sees "Registered" and burns its
# full 5-minute window. 2022-09-01 is the stable version for that route (2021-04-01 also
# works); ARM_API stays as-is for the roleAssignments route, which does accept it.
PROVIDERS_API = "2022-09-01"
# Datadog's secretless Azure auth (federated OIDC workload identity) is not supported on
# the government sites, and it does not support Azure sovereign clouds either
# (docs: Getting Started with Azure).
SECRETLESS_UNSUPPORTED_SITES = frozenset(("ddog-gov.com", "us2.ddog-gov.com"))
RG_API = "2021-04-01"
STORAGE_API = "2023-05-01"
AZ_LONG_TIMEOUT = 120
STORAGE_BLOB_DATA_OWNER = "Storage Blob Data Owner"
BACKEND_ROLE_HINT = (
    "for the Microsoft Graph consent, one of: Privileged Role Administrator (Datadog's Azure permissions "
    "guide names it as containing the required permissions) or Global Administrator - Application "
    "Administrator and Cloud Application Administrator cannot consent to Microsoft Graph application permissions"
)
# Datadog's Azure permissions guide (docs.datadoghq.com/integrations/guide/azure-integrations/#azure-permissions)
# makes subscription role assignment a one-of: a privileged built-in role OR a custom role carrying
# the roleAssignments/write action. Owner and User Access Administrator are the built-ins that carry it.
ROLE_ASSIGNMENT_WRITE = "Microsoft.Authorization/roleAssignments/write"
PRIVILEGED_BUILTIN_ROLES = ("Owner", "User Access Administrator")

GRAPH_PERMISSIONS = (
    "AdministrativeUnit.Read.All",
    "Application.Read.All",
    "AuditLog.Read.All",
    "Directory.Read.All",
    "Domain.Read.All",
    "Group.Read.All",
    "Policy.Read.All",
    "PrivilegedAssignmentSchedule.Read.AzureADGroup",
    "PrivilegedEligibilitySchedule.Read.AzureADGroup",
    "RoleManagement.Read.All",
    "User.Read.All",
)

# The template's full Graph permission set (references/terraform.tf.template's
# graph_api_permissions). The privilege probe declares exactly this set on its probe app:
# a single-role declaration passes under Privileged Role Administrator alone, while the
# full-set PATCH - the one azuread_application_api_access makes at apply - returns 403
# for a user principal without Application Administrator or Global Administrator.
TEMPLATE_GRAPH_APP_ROLES = GRAPH_PERMISSIONS


def die(message, code=1):
    print(message, file=sys.stderr)
    raise SystemExit(code)


# The long-running subcommands save their whole output to a new log file on every run, so nobody
# has to redirect it - an agent once saved it to a fixed name in the user's directory and
# overwrote an earlier run's file (ECI-2815).
SETUP_LOG_COMMANDS = ("setup", "plan", "apply")
_setup_log = None
_log_secrets = set()


def register_log_secret(value):
    """Never write this value into the setup log (the terminal never sees keys either)."""
    if value:
        _log_secrets.add(value)


class _Tee:
    """Write to the original stream and to the setup log, with registered secrets redacted."""

    def __init__(self, stream, log):
        self._stream = stream
        self._log = log

    def write(self, text):
        self._stream.write(text)
        for secret in _log_secrets:
            text = text.replace(secret, "***REDACTED***")
        self._log.write(text)
        return len(text)

    def flush(self):
        self._stream.flush()
        self._log.flush()

    def __getattr__(self, name):
        return getattr(self._stream, name)


@contextlib.contextmanager
def setup_log():
    """Copy stdout and stderr into a new, unique log file (mode 0600, in the temp directory)."""
    global _setup_log
    fd, path = tempfile.mkstemp(prefix="dd-azure-setup-", suffix=".log")
    log = os.fdopen(fd, "w", buffering=1, encoding="utf-8", errors="replace")
    stdout, stderr = sys.stdout, sys.stderr
    sys.stdout, sys.stderr = _Tee(stdout, log), _Tee(stderr, log)
    _setup_log = log
    print("setup log: %s" % path)
    try:
        yield path
    finally:
        print("setup log saved to %s" % path)
        sys.stdout, sys.stderr = stdout, stderr
        _setup_log = None
        log.close()


def run_streamed(command, **kwargs):
    """subprocess.run for a command whose output the user watches live. While a setup log is
    open, the child's stdout and stderr are read line by line so they are copied into it too."""
    if _setup_log is None:
        return subprocess.run(command, **kwargs)
    proc = subprocess.Popen(
        command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        bufsize=1, universal_newlines=True, errors="replace", **kwargs,
    )
    for line in proc.stdout:
        sys.stdout.write(line)
        sys.stdout.flush()
    return subprocess.CompletedProcess(command, proc.wait())


# ---------------------------------------------------------------- credentials and HTTP


def strip_quotes(value):
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def validate_site(site):
    """A DD_SITE value must be a plain hostname inside a Datadog domain before it reaches a URL."""
    site = (site or "").strip()
    if not SITE_CHARS.match(site) or not any(
        site == suffix or site.endswith("." + suffix) for suffix in SITE_SUFFIXES
    ):
        die(
            "DD_SITE %r is not a supported Datadog site - expected one of Datadog's domains or a "
            "subdomain of one, e.g. datadoghq.com, datadoghq.eu, us3.datadoghq.com, ddog-gov.com" % site
        )
    return site


def raw_env_values():
    """Unvalidated credential values: environment first, then .env.local, then .env.

    Dotenv parsing matches the bundled dd-env.sh exactly, so preflight and the other
    subcommands agree on any file: the key must sit at column 1, the FIRST line per key
    per file wins (an empty first assignment does not yield to a later one in the same
    file, like `grep | head -1`), trailing \r is dropped, one layer of matching quotes
    is stripped, and all other whitespace is kept as written.
    """
    values = {key: os.environ.get(key, "") for key in ENV_KEYS}
    for name in KEY_FILES:
        path = Path.cwd() / name
        if not path.is_file():
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        first_in_file = {}
        for line in lines:
            match = re.match(r"^(DD_SITE|DD_API_KEY|DD_APP_KEY)=(.*)$", line)
            if not match:
                continue
            key, raw = match.group(1), strip_quotes(match.group(2).rstrip("\r"))
            if key not in first_in_file:  # first occurrence in this file wins, empty or not
                first_in_file[key] = raw
        for key, raw in first_in_file.items():
            if not values.get(key) and raw:
                values[key] = raw
    return values


def load_credentials(explicit_site=None):
    """Validated credentials via raw_env_values (see it for the precedence and parsing rules)."""
    values = raw_env_values()
    if explicit_site:
        values["DD_SITE"] = validate_site(explicit_site)
    elif values["DD_SITE"]:
        values["DD_SITE"] = validate_site(values["DD_SITE"])
    else:
        values["DD_SITE"] = "datadoghq.com"
    return values


def require_keys(creds, site=None):
    missing = [key for key in ("DD_API_KEY", "DD_APP_KEY") if not creds.get(key)]
    if missing:
        die(
            ", ".join(missing)
            + " not set - run dd-account-setup (commercial sites) or supply directly (government sites)"
        )
    if site and not creds.get("DD_SITE"):
        die("DD_SITE not set")


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    """The APIs this skill calls never redirect legitimately; refuse so credentials cannot
    be forwarded anywhere but the validated Datadog origin (3xx then surfaces as its status)."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(_NoRedirects)


def request(method, url, headers=None, data=None, timeout=HTTP_TIMEOUT):
    """Return (status, body); status is None on transport failure. Redirects are refused."""
    req = urllib.request.Request(url, method=method, data=data)
    merged = dict(headers or {})
    if data is not None and not any(k.lower() == "content-type" for k in merged):
        merged["Content-Type"] = "application/json"
    for key, value in merged.items():
        req.add_header(key, value)
    try:
        with OPENER.open(req, timeout=timeout) as resp:
            return resp.status, resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode("utf-8", "replace")
    except (urllib.error.URLError, OSError) as error:
        return None, "transport failure: %s" % (error,)


def datadog_headers(creds, app_key=True):
    headers = {"DD-API-KEY": creds["DD_API_KEY"]}
    if app_key:
        headers["DD-APPLICATION-KEY"] = creds["DD_APP_KEY"]
    return headers


def app_base(site):
    if site == "datadoghq.com":
        return "https://app.datadoghq.com"
    if site == "datadoghq.eu":
        return "https://app.datadoghq.eu"
    if site == "ddog-gov.com":
        return "https://app.ddog-gov.com"
    return "https://" + site


def integration_entries(body):
    """Tenant entries from GET /api/v1/integration/azure, tolerant of the response shape."""
    try:
        data = json.loads(body)
    except ValueError:
        return None
    if isinstance(data, list):
        candidates = data
    elif isinstance(data, dict):
        candidates = next((v for v in data.values() if isinstance(v, list)), None)
        if candidates is None:
            candidates = [data]
    else:
        candidates = []
    return [entry for entry in candidates if isinstance(entry, dict)]


def fetch_integration(creds):
    status, body = request(
        "GET",
        "https://api.%s/api/v1/integration/azure" % creds["DD_SITE"],
        headers=datadog_headers(creds),
    )
    if status is None:
        print("lookup failed - %s" % body)
        return None
    if status != 200:
        if status == 400 and "not yet installed" in body.lower():
            print("the org has no Azure integration yet - no registrations exist")
            return []
        print("lookup failed with HTTP %s - do not assume 'not connected':" % status)
        print(body)
        return None
    entries = integration_entries(body)
    if entries is None:
        print("could not parse the integration lookup response:")
        print(body)
        return None
    return entries


def tenant_entry(entries, tenant_id, client_id=None):
    for entry in entries:
        if str(entry.get("tenant_name", "")).lower() != tenant_id.lower():
            continue
        if client_id and str(entry.get("client_id", "")) != client_id:
            continue
        return entry
    return None


def is_integration_address(address):
    """True when the address's resource type is datadog_integration_azure, module prefixes included.

    A module *named* datadog_integration_azure holding something else does not count, and quoted
    module keys (which may contain dots) are stripped before the module prefixes are walked.
    """
    address = re.sub(r'\["(?:[^"\\]|\\.)*"\]', "", address)  # module keys: ["prod.example"], ["a\"b"]
    parts = address.split(".")
    while len(parts) >= 2 and parts[0] == "module":
        parts = parts[2:]
    return bool(parts) and parts[0] == "datadog_integration_azure"


# ---------------------------------------------------------------- terraform HCL generation


def parse_blocks(lines):
    """Top-level HCL blocks as dicts: kind, name, comment_start, start, end (end exclusive).

    name is the last quoted label on the opening line (the resource name for resources, the
    provider name for providers, None for terraform/locals). Braces inside string literals in
    this template are balanced (${each.value}), so plain depth counting is safe here.
    """
    start_re = re.compile(r"^(resource|data|provider|terraform|locals|variable)\b")
    blocks = []
    depth = 0
    current = None
    for index, line in enumerate(lines):
        if current is None:
            if not start_re.match(line):
                continue
            labels = re.findall(r'"([^"]+)"', line)
            current = {"name": labels[-1] if labels else None, "start": index, "comment_start": index}
            # attach contiguous full-line comments directly above
            probe = index - 1
            while probe >= 0 and lines[probe].lstrip().startswith("#"):
                current["comment_start"] = probe
                probe -= 1
            depth = line.count("{") - line.count("}")
            if depth == 0:
                blocks.append({**current, "end": index + 1})
                current = None
            continue
        depth += line.count("{") - line.count("}")
        if depth <= 0:
            blocks.append({**current, "end": index + 1})
            current = None
            depth = 0
    if current is not None:
        raise ValueError("unbalanced braces in %s" % TEMPLATE)
    for block in blocks:
        block["kind"] = lines[block["start"]].split()[0].strip('"')
        if block["kind"] in ("provider", "resource", "data") and not block["name"]:
            raise ValueError("unlabeled block in %s" % TEMPLATE)
    return blocks


def drop_blocks(text, drops):
    """drops: (kind, name) pairs to remove, with their attached comments."""
    lines = text.splitlines()
    blocks = parse_blocks(lines)
    remove = set()
    for block in blocks:
        if (block["kind"], block["name"]) in drops:
            remove.update(range(block["comment_start"], block["end"]))
    kept = [line for i, line in enumerate(lines) if i not in remove]
    out = "\n".join(kept) + "\n"
    return re.sub(r"\n{3,}", "\n\n", out)


def hcl_string(value):
    """Encode one literal HCL string.

    ${ and %{ are refused because HCL would interpolate or template them, and control characters
    (newlines among them) cannot appear in a quoted string; everything else is escaped literally.
    """
    if "${" in value or "%{" in value:
        raise ValueError(repr(value) + " contains ${ or %{, which HCL would interpolate - refuse it instead")
    if any(ord(char) < 0x20 for char in value):
        raise ValueError(repr(value) + " contains control characters, which a quoted HCL string cannot hold")
    return '"%s"' % value.replace("\\", "\\\\").replace('"', '\\"')


def hcl_list(values):
    return "[" + ", ".join(hcl_string(v) for v in values) + "]"


def parse_list_argument(raw):
    items = []
    for chunk in raw:
        items.extend(part.strip() for part in chunk.split(",") if part.strip())
    return items


def render_template(tenant_id, subscription_ids, management_group_names, provider_subscription_id, site, cspm, host_filters, resources_only, backend=None, secretless=False, fed_issuer=None, fed_subject=None):
    text = TEMPLATE.read_text(encoding="utf-8")
    drops = set()
    if not management_group_names:
        drops.add(("resource", "monitoring_reader_management_group"))
    if not subscription_ids:
        # management-group-only scope: no direct subscription role assignments at all
        drops.add(("resource", "monitoring_reader_subscription"))
    if not cspm or not subscription_ids:
        drops.add(("resource", "security_reader_subscription"))
    if not cspm or not management_group_names:
        drops.add(("resource", "security_reader_management_group"))
    if secretless:
        # the recommended flow: no client secret exists, so the password and its rotation
        # resource are dropped and the integration authenticates through the federated
        # identity credential instead.
        drops.update({("resource", "secret_rotation_duration"), ("resource", "datadog_app_password")})
    else:
        drops.add(("resource", "datadog_federated_credential"))
    if resources_only:
        drops.update({("terraform", None), ("provider", "azurerm"), ("provider", "azuread"), ("provider", "datadog")})
    text = drop_blocks(text, drops)
    if backend:
        block_lines = [
            "  backend \"azurerm\" {",
            "    resource_group_name  = %s" % hcl_string(backend["resource_group_name"]),
            "    storage_account_name = %s" % hcl_string(backend["storage_account_name"]),
            "    container_name       = %s" % hcl_string(backend["container_name"]),
            "    key                  = %s" % hcl_string(backend["key"]),
            "    use_azuread_auth     = true",
            "    tenant_id            = %s" % hcl_string(backend["tenant_id"]),
            "    subscription_id      = %s" % hcl_string(backend["subscription_id"]),
            "  }",
        ]
        if "terraform {" not in text:
            raise ValueError("backend requested but the terraform block was dropped - do not combine backend flags with --resources-only")
        text = text.replace("terraform {\n", "terraform {\n" + "\n".join(block_lines) + "\n", 1)
    if not management_group_names:
        text = remove_line(text, "azurerm_role_assignment.monitoring_reader_management_group,")
    if not subscription_ids:
        text = remove_line(text, "azurerm_role_assignment.monitoring_reader_subscription,")
    replacements = {
        "<TENANT_ID>": tenant_id,
        "<SUBSCRIPTION_IDS>": hcl_list(subscription_ids),
        "<MANAGEMENT_GROUP_NAMES>": hcl_list(management_group_names),
        "<PROVIDER_SUBSCRIPTION_ID>": provider_subscription_id,
        "<DD_SITE>": site,
        "<CSPM_ENABLED>": "true" if cspm else "false",
    }
    for placeholder, value in replacements.items():
        text = text.replace(placeholder, value)
    # the host-filters placeholder sits inside quotes in the template; replace it with a full
    # escaped HCL string so backslashes and quotes survive verbatim
    text = text.replace('"<HOST_FILTERS>"', hcl_string(host_filters))
    # the auth-mode placeholders: the integration authenticates either with the rotating
    # client secret (legacy) or with the federated identity credential (secretless, the
    # recommended flow - no secret ever reaches state).
    text = text.replace(
        "<AUTH_CONFIG>",
        "  secretless_auth_enabled = true"
        if secretless
        else "  client_secret = azuread_application_password.datadog_app_password.value",
    )
    if secretless:
        text = text.replace(
            "<FED_DEPENDS>",
            "azuread_application_federated_identity_credential.datadog_federated_credential,",
        )
        text = text.replace('"<FED_ISSUER>"', hcl_string(fed_issuer))
        text = text.replace('"<FED_SUBJECT>"', hcl_string(fed_subject))
    else:
        text = remove_line(text, "<FED_DEPENDS>")
    leftover = PLACEHOLDER.search(text)
    if leftover:
        raise ValueError("placeholder %s survived substitution" % leftover.group(0))
    for permission in GRAPH_PERMISSIONS:
        if '"%s"' % permission not in text:
            raise ValueError("Graph permission %s missing from the rendered config" % permission)
    return text


def remove_line(text, fragment):
    return "\n".join(line for line in text.splitlines() if fragment not in line) + "\n"


def render_lfo_template(management_group_name, location, control_plane_subscription_id, resource_group, monitored_subscription_ids, site, tag_filters, pii_rules_lines):
    """The log-forwarding wrapper: same substitution rules as the integration template, from its
    own template file so the metrics-only variant of generate never touches it."""
    text = LFO_TEMPLATE.read_text(encoding="utf-8")
    text = text.replace('"<LFO_MANAGEMENT_GROUP_ID>"', hcl_string("/providers/Microsoft.Management/managementGroups/%s" % management_group_name))
    text = text.replace('"<LFO_LOCATION>"', hcl_string(location))
    text = text.replace('"<LFO_CONTROL_PLANE_SUBSCRIPTION_ID>"', hcl_string(control_plane_subscription_id))
    text = text.replace('"<LFO_RESOURCE_GROUP>"', hcl_string(resource_group))
    text = text.replace("<LFO_MONITORED_SUBSCRIPTIONS>", hcl_list(monitored_subscription_ids))
    text = text.replace('"<LFO_TAG_FILTERS>"', hcl_string(tag_filters))
    text = text.replace("<LFO_PII_RULES_LINES>", hcl_list(pii_rules_lines))
    text = text.replace('"<LFO_DATADOG_SITE>"', hcl_string(site))
    leftover = PLACEHOLDER.search(text)
    if leftover:
        raise ValueError("placeholder %s survived substitution" % leftover.group(0))
    return text


def fetch_lfo_arm_template(destination):
    """Download the pinned LFO ARM template, verify its SHA-256, and write it next to the generated
    configuration. A fetch failure or checksum mismatch is a hard stop: nothing unverified is ever
    written, and no unverified template ever reaches Terraform with the API key."""
    try:
        with urllib.request.urlopen(LFO_ARM_URL, timeout=HTTP_TIMEOUT) as response:
            body = response.read()
    except (urllib.error.URLError, OSError) as error:
        die("downloading the pinned LFO ARM template failed (%s) - do not generate log forwarding without it" % error)
    if hashlib.sha256(body).hexdigest() != LFO_ARM_SHA256:
        die("LFO ARM template checksum MISMATCH - the pinned upstream changed; do not use it")
    destination.write_bytes(body)
    return destination


def lfo_variable_declared(directory):
    """True when a *.tf in the directory declares the LFO API-key variable - the cue for plan/apply
    to supply the key. Scanning the written configuration (not a remembered flag) stays correct for
    hand-added files and re-runs alike."""
    for candidate in sorted(directory.glob("*.tf")):
        try:
            text = candidate.read_text(encoding="utf-8")
        except OSError:
            continue
        if 'variable "lfo_datadog_api_key"' in text:
            return True
    return False


# ---------------------------------------------------------------- process helpers


def run_command(command, **kwargs):
    return subprocess.run(command, capture_output=True, text=True, **kwargs)


# ---------------------------------------------------------------- Azure access (az session, Graph, ARM)


def require_az(step):
    if not shutil.which("az"):
        die(
            "az CLI not available - %s needs an authenticated az session; install az (see SKILL.md "
            "Phase 0) and sign in with `az login --tenant <tenant-id>`" % step
        )


def az_json(arguments):
    proc = run_command(["az"] + arguments)
    if proc.returncode != 0:
        die("az %s failed: %s" % (arguments[0], (proc.stderr or proc.stdout).strip()[:400]))
    try:
        return json.loads(proc.stdout)
    except ValueError:
        die("az %s printed unparseable output" % arguments[0])


def graph_token(tenant_id):
    data = az_json(
        ["account", "get-access-token", "--resource", "https://graph.microsoft.com", "--tenant", tenant_id, "-o", "json"]
    )
    token = data.get("accessToken")
    if not token:
        die("az returned no access token for the Microsoft Graph resource")
    return token


def arm_token(subscription_id):
    data = az_json(
        ["account", "get-access-token", "--resource", "https://management.azure.com", "--subscription", subscription_id, "-o", "json"]
    )
    token = data.get("accessToken")
    if not token:
        die("az returned no access token for the Azure management resource")
    return token


def signed_in_user_object_id():
    return az_json(["ad", "signed-in-user", "show", "--query", "id", "-o", "json"])


def action_grants(pattern, action):
    """Match an Azure role-definition action pattern against a full action id.
    Azure patterns are case-insensitive and allow * and ? wildcards, e.g.
    Microsoft.Authorization/roleAssignments/* or a bare *."""
    if pattern == "*" or pattern.lower() == action.lower():
        return True
    if "*" in pattern or "?" in pattern:
        regex = "^" + re.escape(pattern).replace(r"\*", ".*").replace(r"\?", ".") + "$"
        return re.match(regex, action, re.IGNORECASE) is not None
    return False


def permission_block_grants(block, action):
    """True when this Azure permission block grants `action` after its own exclusions.

    A permission block is one of a role definition's `permissions` entries or one of the
    Permissions API's `value` entries: `actions` grant, `notActions` subtract within the same
    block. Blocks are additive, so exclusions in one block do not cancel another block's grant."""
    actions = block.get("actions", []) or []
    not_actions = block.get("notActions", []) or []
    if not any(action_grants(pattern, action) for pattern in actions):
        return False
    return not any(action_grants(pattern, action) for pattern in not_actions)


def granted_patterns(blocks, action):
    """The action patterns that grant `action` across permission blocks, exclusions applied."""
    return sorted({
        pattern
        for block in blocks
        if isinstance(block, dict) and permission_block_grants(block, action)
        for pattern in block.get("actions", []) or []
        if action_grants(pattern, action)
    })


def role_grants_assignment_write(subscription, role_definition_id):
    """(grants, role name): does this role definition carry Microsoft.Authorization/roleAssignments/write?
    Datadog's Azure permissions guide accepts a custom role carrying the action as an alternative to
    a privileged built-in role, so the check is on the action, not the role name. Each permission
    block's notActions are applied: Contributor's `*` minus Microsoft.Authorization/*/Write is not
    a grant.
    `subscription` is a GUID for subscription scopes and None for management-group scopes (the
    lookup then rides the CLI's default subscription context; role definitions are tenant-visible).
    Returns (False, None) when the definition cannot be read."""
    definition_guid = role_definition_id.rstrip("/").rsplit("/", 1)[-1]
    command = ["az", "role", "definition", "show", "--id", definition_guid]
    if subscription:
        command += ["--subscription", subscription]
    listing = run_command(command + ["-o", "json"])
    if listing.returncode != 0:
        return False, None
    try:
        definition = json.loads(listing.stdout or "null")
    except ValueError:
        return False, None
    if not isinstance(definition, dict):
        return False, None
    name = definition.get("roleName") or definition.get("name") or definition_guid
    for permission in definition.get("permissions", []):
        if permission_block_grants(permission, ROLE_ASSIGNMENT_WRITE):
            return True, name
    return False, name


def graph_request(method, path, token, payload=None):
    data = json.dumps(payload).encode() if payload is not None else None
    return request(
        method,
        "https://graph.microsoft.com/v1.0" + path,
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        data=data,
        timeout=AZ_LONG_TIMEOUT,
    )


def graph_error(body):
    try:
        message = json.loads(body).get("error", {}).get("message", "")
        return message.strip().splitlines()[0][:200]
    except (ValueError, AttributeError, IndexError):
        return (body or "").strip()[:200] or "no response body"


def arm_request(method, path, token, payload=None, api=ARM_API):
    separator = "&" if "?" in path else "?"
    data = json.dumps(payload).encode() if payload is not None else None
    return request(
        method,
        "https://management.azure.com" + path + separator + "api-version=" + api,
        headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        data=data,
        timeout=AZ_LONG_TIMEOUT,
    )


def local_state_status():
    """One of: no_config, no_state, empty, managed, unreadable, init_failed."""
    cwd = Path.cwd()
    tf_files = sorted(list(cwd.glob("*.tf")) + list(cwd.glob("*.tf.json")))
    if not tf_files:
        return "no_config", []
    if not shutil.which("terraform"):
        return "unreadable", ["terraform is not installed - cannot read local state"]
    init = run_command(["terraform", "init", "-input=false"])
    if init.returncode != 0:
        return "init_failed", [(init.stderr or init.stdout).strip()]
    state = run_command(["terraform", "state", "list"])
    if state.returncode != 0:
        output = (state.stderr or state.stdout).strip()
        if any(marker in output for marker in ("No state file", "no state", "Backend initialization required")):
            return "no_state", []
        return "unreadable", [output]
    addresses = [line for line in state.stdout.splitlines() if line.strip()]
    managed = [a for a in addresses if is_integration_address(a)]
    if not addresses:
        return "empty", []
    if managed:
        return "managed", managed
    return "no_resource", addresses


def state_managed_registrations(addresses):
    """(tenant, client_id) pairs the state's datadog_integration_azure resources manage.

    Returns (pairs, failures): pairs is a set of (lowercase tenant GUID, client_id) tuples,
    failures lists addresses whose state could not be read or parsed. Both values are
    identifiers, never secrets.
    """
    pairs = set()
    failures = []
    for address in addresses:
        show = run_command(["terraform", "state", "show", address])
        if show.returncode != 0:
            failures.append(address)
            continue
        tenant = re.search(r'tenant_name\s*=\s*"([^"]+)"', show.stdout)
        client = re.search(r'client_id\s*=\s*"([^"]+)"', show.stdout)
        if tenant and client:
            pairs.add((tenant.group(1).lower(), client.group(1)))
        else:
            failures.append(address)  # readable but unparseable: treat as unknown, not "other app"
    return pairs, failures


# ---------------------------------------------------------------- subcommands


def find_dd_env():
    """The bundled dd-env.sh copy, when present (it ships inside this skill's folder)."""
    return DD_ENV if DD_ENV.is_file() else None


def dd_env_safe_lines(out):
    """Only the loader's own diagnostic lines are relayed - never raw child output, which a
    user's curl configuration could otherwise decorate with credential-bearing detail. Matched
    on line prefixes, so an arbitrary child line merely containing the script's name is not."""
    return [
        line for line in out.splitlines()
        if line.startswith("✓ dd-env.sh") or line.startswith("✗ dd-env.sh")
        or (line.startswith("sh: ") and "not set - run dd-account-setup" in line)
    ]


def preflight_via_dd_env(script, explicit_site):
    """Delegate the env step to the bundled dd-env.sh (sourced in a subshell, from the project root).

    Its messages are classified into the same verdicts; only its own diagnostic lines are
    relayed. Returns None when the helper could not be executed at all (the caller then falls
    back to the built-in loader); a genuine validation failure returns 1 like any other verdict.
    """
    env = dict(os.environ)
    env.pop("DD_SKIP_VALIDATE", None)  # preflight exists to validate; never let the environment skip it
    if explicit_site:
        env["DD_SITE"] = explicit_site
    try:
        result = run_command(["sh", "-c", '. "$1"', "sh", str(script)], env=env)
    except OSError:
        print("bundled dd-env.sh could not be executed - using the built-in loader")
        return None  # no POSIX sh or the script is unusable: fall back, do not guess
    out = ((result.stdout or "") + (result.stderr or "")).strip()
    # a source failure shows up as a shell diagnostic line on a FAILED command; a successful
    # validation never falls back, whatever incidental text the child printed
    if result.returncode != 0:
        shell_errors = [line for line in out.splitlines() if not line.startswith(("✓", "✗"))]
        # case-insensitive: dash prints "Syntax error:", bash "syntax error near unexpected token"
        if any(
            marker in line.lower()
            for line in shell_errors
            for marker in ("cannot open", "no such file", "permission denied", "syntax error", "is a directory", "not found")
        ):
            return None  # the shell ran but could not source the loader: fall back, do not guess
    for line in dd_env_safe_lines(out):
        print(line)
    if result.returncode == 0:
        site_match = re.search(r"validated on (\S+)", out)
        site = site_match.group(1) if site_match else (explicit_site or "datadoghq.com")
        print("env loader: dd-env.sh (bundled copy)")
        print("DD_SITE=%s   APP_BASE=%s" % (site, app_base(site)))
        print("verdict: ok - both keys are good for %s; continue to Phase 1" % site)
        return 0
    # the site and key presence the loader itself resolved (env > .env.local > .env > US1 default):
    # the shell aborts at the first missing key, so name both from the same precedence here
    ambient = raw_env_values()
    site = explicit_site or ambient.get("DD_SITE") or "datadoghq.com"
    if "not set" in out and "dd-account-setup" in out:
        missing = [key for key in ("DD_API_KEY", "DD_APP_KEY") if not ambient.get(key)]
        missing = missing or ["DD_API_KEY or DD_APP_KEY"]
        print("env loader: dd-env.sh (bundled copy)")
        print("verdict: keys_unset - %s not set (site %s)" % (" and ".join(missing), site))
        print(
            setup_keys_hint(site)
        )
        return 1
    if "API key invalid" in out:
        print("verdict: api_key_invalid - ask which site the key belongs to, fix DD_SITE (--site), re-check")
        return 1
    if "app key invalid" in out:
        print("verdict: app_key_invalid - get one at <APP_BASE>/organization-settings/application-keys")
        return 1
    if "unknown DD_SITE" in out:
        # the copy's site table is the AWS original's and does not list every site this skill's
        # validator accepts; that is a loader limitation, not an invalid site
        candidate = explicit_site or raw_env_values().get("DD_SITE") or ""
        if is_supported_site(candidate):
            print("bundled dd-env.sh does not list %s - using the built-in loader for it" % candidate)
            return None
        print("verdict: invalid_site - fix DD_SITE (--site) to a supported Datadog site, then re-run")
        return 1
    print("verdict: unexpected - resolve the failure above, then re-run")
    return 1


def cmd_preflight(args):
    dd_env = find_dd_env()
    if dd_env is not None:
        verdict = preflight_via_dd_env(dd_env, args.site)
        if verdict is not None:
            return verdict
        pass  # the reason was printed above; the built-in path announces itself below
    creds = load_credentials(args.site)
    site = creds["DD_SITE"]
    print("env loader: built-in%s" % ("" if dd_env is None else " (fallback from the bundled dd-env.sh)"))
    print("DD_SITE=%s   APP_BASE=%s" % (site, app_base(site)))
    print(
        "DD_API_KEY=%s   DD_APP_KEY=%s"
        % ("set" if creds["DD_API_KEY"] else "UNSET", "set" if creds["DD_APP_KEY"] else "UNSET")
    )
    if not creds["DD_API_KEY"] or not creds["DD_APP_KEY"]:
        missing = [key for key in ("DD_API_KEY", "DD_APP_KEY") if not creds[key]]
        print("verdict: keys_unset - %s not set (site %s)" % (" and ".join(missing), site))
        print(
            setup_keys_hint(site)
        )
        return 1
    status, _ = request(
        "GET", "https://api.%s/api/v1/validate" % site, headers=datadog_headers(creds, app_key=False)
    )
    print("validate:     HTTP %s" % status)
    if status is None:
        print("verdict: unreachable")
        print("transport failure - resolve network access to api.%s, then re-run" % site)
        return 1
    if status == 403:
        print("verdict: api_key_invalid")
        print(
            "the API key is invalid or belongs to a different region than DD_SITE - ask which site "
            "the key belongs to, fix DD_SITE (--site), re-check"
        )
        return 1
    if status != 200:
        print("verdict: unexpected")
        print("validate returned HTTP %s (not 200/403) - do not draw any conclusion" % status)
        return 1
    status_user, body = request(
        "GET", "https://api.%s/api/v2/current_user" % site, headers=datadog_headers(creds)
    )
    print("current_user: HTTP %s" % status_user)
    if status_user == 200 and status == 200:
        print("verdict: ok - both keys are good for %s" % site)
        return 0
    if status_user == 403:
        print("verdict: app_key_invalid")
        print(
            "the app key is wrong or from another region - not the API key; get one at "
            "%s/organization-settings/application-keys" % app_base(site)
        )
        return 1
    print("verdict: unexpected")
    print("unexpected HTTP status (validate %s, current_user %s) - response:" % (status, status_user))
    print(body)
    return 1


def cmd_discover(args):
    if not shutil.which("az"):
        print("az CLI not available - gather the IDs from the Azure portal instead:")
        print("  tenant ID: portal.azure.com -> Microsoft Entra ID -> Overview -> Tenant ID")
        print("  subscriptions: portal.azure.com -> Subscriptions")
        print("  management groups: portal.azure.com -> Management groups")
        return 1
    tenant = args.tenant_id
    if not tenant:
        show = run_command(["az", "account", "show", "--query", "tenantId", "-o", "tsv"])
        if show.returncode != 0 or not show.stdout.strip():
            print("could not read the current tenant (az account show failed):")
            print((show.stderr or show.stdout).strip())
            return 1
        tenant = show.stdout.strip()
    if not GUID.match(tenant):
        die("tenant id %r does not look like an Entra tenant GUID" % tenant)
    scope_type = getattr(args, "scope_type", "both") or "both"
    want_subs = scope_type in ("subscriptions", "both")
    want_groups = scope_type in ("management-groups", "both")
    writable_only = bool(getattr(args, "writable_only", False))
    errors = {}
    active = run_command(["az", "account", "show", "--query", "tenantId", "-o", "tsv"])
    active_tenant = active.stdout.strip() if active.returncode == 0 else ""
    tenant_mismatch = bool(active_tenant) and active_tenant.lower() != tenant.lower()
    tenant_unverified = not active_tenant
    if want_groups and tenant_mismatch:
        errors["management_groups"] = (
            "the active az context is tenant %s, not the requested %s - management groups are listed "
            "from the active tenant; re-authenticate with `az login --tenant %s`" % (active_tenant, tenant, tenant)
        )
    elif want_groups and tenant_unverified:
        errors["management_groups"] = (
            "could not verify the active az tenant (az account show failed or returned nothing) - "
            "management groups are not listed; re-run after `az login --tenant %s`" % tenant
        )
    subs = []
    # az account list --refresh re-syncs the CLI profile and can reset the active
    # subscription - and with it the tenant - to the profile default (observed live: a
    # session signed into the staging tenant flipped to the corp default after discovery
    # ran, and the next discover call listed the wrong tenant's subscriptions). Remember
    # the active subscription and restore it, so discovery leaves the CLI context exactly
    # as it found it.
    if want_subs:
        before = run_command(["az", "account", "show", "--query", "id", "-o", "tsv"])
        before_sub = before.stdout.strip() if before.returncode == 0 else ""
        listing = run_command(
            ["az", "account", "list", "--refresh", "--query", "[?tenantId=='%s'].{id:id,name:name}" % tenant, "-o", "json"]
        )
        if before_sub:
            after = run_command(["az", "account", "show", "--query", "id", "-o", "tsv"])
            if after.returncode == 0 and after.stdout.strip().lower() != before_sub.lower():
                run_command(["az", "account", "set", "--subscription", before_sub])
        if listing.returncode == 0:
            try:
                subs = [
                    {"id": e.get("id", ""), "name": e.get("name", "")}
                    for e in json.loads(listing.stdout)
                    if isinstance(e, dict)
                ]
            except ValueError:
                errors["subscriptions"] = "unparseable az output"
        else:
            errors["subscriptions"] = (listing.stderr or listing.stdout).strip()
    groups = []
    mg = None
    if want_groups and not tenant_mismatch and not tenant_unverified:
        mg = run_command(
            ["az", "account", "management-group", "list", "--no-register", "--query",
             "[?tenantId=='%s'].{name:name,displayName:displayName}" % tenant, "-o", "json"]
        )
    if mg is not None and mg.returncode == 0:
        try:
            groups = [
                {"name": e.get("name", ""), "display_name": e.get("displayName", "")}
                for e in json.loads(mg.stdout)
                if isinstance(e, dict)
            ]
        except ValueError:
            errors["management_groups"] = "unparseable az output"
    elif mg is not None:
        errors["management_groups"] = (mg.stderr or mg.stdout).strip()
    if writable_only:
        probe_token_sub = subs[0]["id"] if subs else (before_sub if want_subs and before_sub else "")
        if not probe_token_sub:
            tok = run_command(["az", "account", "show", "--query", "id", "-o", "tsv"])
            probe_token_sub = tok.stdout.strip() if tok.returncode == 0 else ""
        def _writable_sub(sub_id):
            blocks = arm_actions_at("/subscriptions/%s/providers/Microsoft.Authorization/permissions" % sub_id, sub_id)
            if blocks is None:
                return None
            return bool(granted_patterns(blocks, ROLE_ASSIGNMENT_WRITE))
        def _writable_mg(mg_name):
            if not probe_token_sub:
                return None
            blocks = arm_actions_at(
                "/providers/Microsoft.Management/managementGroups/%s/providers/Microsoft.Authorization/permissions" % mg_name,
                probe_token_sub,
            )
            if blocks is None:
                return None
            return bool(granted_patterns(blocks, ROLE_ASSIGNMENT_WRITE))
        if want_subs:
            for sub in subs:
                sub["writable"] = _writable_sub(sub["id"])
            subs = [s for s in subs if s.get("writable") is True]
            subs.sort(key=lambda s: (s.get("name") or "").lower())
        if want_groups:
            for group in groups:
                group["writable"] = _writable_mg(group["name"])
            groups = [g for g in groups if g.get("writable") is True]
            groups.sort(key=lambda g: (g.get("display_name") or g.get("name") or "").lower())
    tenant_name = ""
    org = run_command(
        ["az", "rest", "--method", "GET", "--url", "https://graph.microsoft.com/v1.0/organization",
         "--query", "value[0].{displayName:displayName,domain:verifiedDomains[?isDefault].name}", "-o", "json"]
    )
    if org.returncode == 0:
        try:
            data = json.loads(org.stdout)
            name = (data.get("displayName") or "").strip()
            domain = ((data.get("domain") or [""])[0] or "").strip()
            tenant_name = " ".join(part for part in (name, "(%s)" % domain if domain else "") if part)
        except (ValueError, IndexError, TypeError):
            tenant_name = ""
    output = {"tenant": tenant_name or "signed-in tenant", "errors": errors}
    if want_subs:
        output["subscriptions"] = subs
    if want_groups:
        output["management_groups"] = groups
    if getattr(args, "json", False):
        print(json.dumps(output, indent=2))
        return 0
    print("tenant: %s" % (tenant_name or "signed-in tenant"))
    label_suffix = " with roleAssignments/write" if writable_only else ""
    if want_subs:
        print("subscriptions%s (%d):" % (label_suffix, len(subs)))
        for sub in subs:
            print("  %-40s %s" % (sub["id"], sub["name"]))
    if want_groups:
        print("management groups%s (%d):" % (label_suffix, len(groups)))
        for group in groups:
            print("  %-40s %s" % (group["name"], group["display_name"] or group["name"]))
    for what, message in errors.items():
        print("warning: %s lookup failed (%s) - continuing without it" % (what, message.splitlines()[0] if message else "unknown"))
    if want_subs:
        print("note: only subscriptions visible to this login in tenant %s are listed; a subscription in a" % (tenant_name or "signed-in tenant"))
        print("different tenant needs a re-login first: az login --tenant <tenant-id> (device code: add --use-device-code)")
    print(json.dumps(output, indent=2))
    return 0


def cmd_check_existing(args):
    tenant = args.tenant_id
    if not GUID.match(tenant):
        die("tenant id %r does not look like an Entra tenant GUID" % tenant)
    creds = load_credentials(args.site)
    require_keys(creds)
    local, detail = local_state_status()
    if local in ("unreadable", "init_failed"):
        print("local Terraform state could not be read (%s):" % local)
        for line in detail:
            print(line)
        print("do NOT treat this as 'nothing exists' - resolve it before concluding anything")
        return 1
    managed = local == "managed"
    state_pairs, failures = (state_managed_registrations(detail) if managed else (set(), []))
    state_tenants = {pair[0] for pair in state_pairs}
    local_labels = {
        "no_config": "no Terraform configuration here yet",
        "no_state": "initialized but no state yet",
        "empty": "state is empty",
        "no_resource": "state holds no datadog_integration_azure resource",
        "managed": "state manages datadog_integration_azure registration(s) %s (%s)"
        % (", ".join("tenant=%s client=%s" % pair for pair in sorted(state_pairs)) or "unreadable", ", ".join(detail)),
    }
    print("local: %s" % local_labels[local])
    if failures:
        print("warning: could not read which registration %s manage - resolve with `terraform state show`" % ", ".join(failures))
    entries = fetch_integration(creds)
    if entries is None:
        return 1
    dd_pairs = {
        (str(e.get("tenant_name", "")).lower(), str(e.get("client_id") or ""))
        for e in entries
        if str(e.get("tenant_name", "")).lower() == tenant.lower()
    }
    # a usable client ID for the delete-registration hint: non-empty, and no surrounding or internal
    # whitespace (an Azure app client_id is a bare GUID; empty/null/whitespace values are not)
    registered_clients = {
        client for client in {pair[1] for pair in dd_pairs}
        if client and client == client.strip() and not re.search(r"\s", client)
    }
    if args.client_id and dd_pairs and args.client_id not in registered_clients:
        print(
            "warning: tenant registered under client_id(s) %s, not the given %s - same tenant registration"
            % (", ".join(sorted(registered_clients)) or "none usable", args.client_id)
        )
    print("datadog: %s" % (
        "tenant %s is registered (%s)" % (tenant, ", ".join("client_id %s" % pair[1] for pair in sorted(dd_pairs)))
        if dd_pairs else "tenant %s is not registered" % tenant
    ))
    if dd_pairs:
        if managed and failures:
            print("cannot confirm which registration the local state manages - resolve that before proceeding")
            return 1
        if getattr(args, "allow_existing", False):
            print("verdict: already_installed - this tenant is already registered in Datadog")
            print("log forwarding was requested: leaving the registration untouched and provisioning LFO only")
            print("(an existing metrics-only registration, or a rerun after LFO provisioning failed, resumes here)")
            return EXIT_RESUME
        print("verdict: already_installed - this tenant is already registered in Datadog")
        print("there is nothing to set up - applying would create a duplicate. To confirm it is healthy:")
        print("  verify --tenant-id %s --site <DD_SITE>" % tenant)
        if len(registered_clients) == 1:
            print("to bring the registration under this project instead, delete it first, then re-run setup:")
            print("  delete-registration --tenant-id %s --client-id %s --yes" % (tenant, next(iter(registered_clients))))
        elif registered_clients:
            print("to bring the registration under this project instead, delete it first, then re-run setup:")
            print("  delete-registration --tenant-id %s --client-id <one of: %s> --yes" % (tenant, ", ".join(sorted(registered_clients))))
        return EXIT_STOP
    if managed and not failures and tenant.lower() not in state_tenants:
        print("note: the local state manages a different tenant's registration - this tenant's registration")
        print("is a clean add, but only if this project does not already hold this template's locals and")
        print("resource addresses for the other tenant; if it does, move the second tenant into a module or")
        print("rename, or the files will redeclare them")
        print("verdict: clean_install - this tenant is not registered; continue")
        return 0
    if managed:
        print("verdict: partial - state may hold the registration but Datadog does not; run the plan and let it show what is missing")
        return 0
    print("verdict: clean_install - nothing exists; continue")
    return 0


def cmd_generate(args):
    tenant = args.tenant_id
    if not GUID.match(tenant):
        die("tenant id %r does not look like an Entra tenant GUID" % tenant)
    lfo_only = bool(getattr(args, "lfo_only", False))
    if lfo_only and not getattr(args, "enable_log_forwarding", False):
        die("--lfo-only requires --enable-log-forwarding")
    subscription_ids = parse_list_argument(args.subscription_ids)
    for sub in subscription_ids:
        if not GUID.match(sub):
            die("subscription id %r does not look like an Azure subscription GUID" % sub)
    management_group_names = parse_list_argument(args.management_group_names)
    for name in management_group_names:
        if "/" in name or not name.strip():
            die("management group name %r is invalid - use the management group's name, not its display name" % name)
    provider_subscription_id = (args.provider_subscription_id or (subscription_ids[0] if subscription_ids else "") or "").strip()
    if not provider_subscription_id and not lfo_only:
        die(
            "the azurerm provider needs a subscription ID: pass --subscription-ids (the subscriptions "
            "to monitor) and/or --provider-subscription-id (provider auth only, no role assignment)"
        )
    if provider_subscription_id and not GUID.match(provider_subscription_id):
        die("provider subscription id %r does not look like an Azure subscription GUID" % provider_subscription_id)
    if not subscription_ids and not management_group_names and not lfo_only:
        die("nothing to monitor: pass --subscription-ids and/or --management-group-names")
    if lfo_only and args.backend_storage_account:
        die("--lfo-only writes no integration configuration, so it cannot take backend flags")
    backend = None
    if args.backend_storage_account and not lfo_only:
        if args.resources_only:
            die("backend flags need the terraform block - they cannot be combined with --resources-only")
        if not args.backend_resource_group:
            die("--backend-storage-account also needs --backend-resource-group (both come from setup-backend's output)")
        backend = {
            "resource_group_name": args.backend_resource_group,
            "storage_account_name": args.backend_storage_account,
            "container_name": args.backend_container or "tfstate",
            "key": args.backend_state_key or "datadog-azure-integration.tfstate",
            "tenant_id": tenant,
            "subscription_id": provider_subscription_id,
        }
    site = (args.site or "").strip()
    if not site:
        die("--site is required (the site confirmed in preflight)")
    site = validate_site(site)  # it reaches api_url in the rendered provider config
    fed_issuer = fed_subject = None
    if getattr(args, "secretless", False):
        if site in SECRETLESS_UNSUPPORTED_SITES:
            die(
                "secretless auth is not supported on %s (the government sites and Azure sovereign "
                "clouds are out of scope) - use the client-secret flow" % site
            )
        fed_issuer = (getattr(args, "fed_issuer", None) or "").strip()
        fed_subject = (getattr(args, "fed_subject", None) or "").strip()
        if not fed_issuer.startswith("https://") or not fed_subject:
            die(
                "the secretless flow needs both --fed-issuer (the https:// OIDC issuer URL) and "
                "--fed-subject - copy both from the Azure integration tile's Terraform + Secretless "
                "Auth dialog"
            )
    host_filters = args.host_filters.strip()
    text = None
    if not lfo_only:
        try:
            text = render_template(
                tenant, subscription_ids, management_group_names, provider_subscription_id, site, args.cspm, host_filters, args.resources_only, backend,
                secretless=getattr(args, "secretless", False), fed_issuer=fed_issuer, fed_subject=fed_subject
            )
        except ValueError as error:
            die("template render failed: %s" % error)
    lfo_text = None
    if args.enable_log_forwarding:
        if site not in LFO_SITES:
            die(
                "log forwarding is not available on %s (the automated log forwarding product is "
                "commercial-cloud only; supported sites: %s) - re-run without --enable-log-forwarding" % (site, ", ".join(sorted(LFO_SITES)))
            )
        if not args.output:
            die("--enable-log-forwarding needs --output: the LFO wrapper and its ARM template are written next to the integration configuration")
        if not (args.lfo_location or "").strip():
            die("--lfo-location is required with --enable-log-forwarding (the region hosting the LFO control plane, e.g. eastus)")
        lfo_monitored = parse_list_argument(args.lfo_monitored_subscriptions) if args.lfo_monitored_subscriptions else list(subscription_ids)
        if not lfo_monitored:
            die("log forwarding needs the subscriptions to forward from: pass --lfo-monitored-subscriptions (management-group-only scope cannot name them)")
        for sub in lfo_monitored:
            if not GUID.match(sub):
                die("lfo subscription id %r does not look like an Azure subscription GUID" % sub)
        lfo_control_plane = (args.lfo_control_plane_subscription_id or lfo_monitored[0]).strip()
        if not GUID.match(lfo_control_plane):
            die("lfo control-plane subscription id %r does not look like an Azure subscription GUID" % lfo_control_plane)
        # deploy through the tenant root management group unless a group was named or selected
        lfo_mg = args.lfo_management_group_name or (management_group_names[0] if management_group_names else tenant)
        if "/" in lfo_mg or not lfo_mg.strip():
            die("lfo management group name %r is invalid - use the management group's name, not its ID path" % lfo_mg)
        lfo_resource_group = args.lfo_resource_group or LFO_DEFAULT_RESOURCE_GROUP
        lfo_tag_filters = (args.lfo_tag_filters or "").strip()
        lfo_pii_lines = [line for line in (args.lfo_pii_scrubber_rules or "").splitlines()]
        try:
            lfo_text = render_lfo_template(
                lfo_mg, args.lfo_location.strip(), lfo_control_plane, lfo_resource_group, lfo_monitored, site, lfo_tag_filters, lfo_pii_lines
            )
        except ValueError as error:
            die("LFO template render failed: %s" % error)
    if lfo_only:
        summary = "tenant %s, log forwarding only (log forwarding LFO on)" % tenant
    else:
        summary = "tenant %s, %d subscription(s), %d management group(s), provider subscription %s, cspm %s, host_filters %r%s%s%s%s" % (
            tenant, len(subscription_ids), len(management_group_names), provider_subscription_id,
            "on" if args.cspm else "off", host_filters, ", resources only" if args.resources_only else "",
            ", azurerm remote backend" if backend else "", ", log forwarding (LFO) on" if lfo_text is not None else "",
            ", secretless auth (federated credential, no client secret)" if getattr(args, "secretless", False) else "",
        )
    if text is not None:
        if args.output:
            mode = "w" if args.force else "x"  # exclusive creation: a file appearing meanwhile is not truncated
            try:
                with Path(args.output).open(mode, encoding="utf-8") as stream:
                    stream.write(text)
            except FileExistsError:
                die(
                    "%s already exists - regenerating would erase it; write additions to a fresh file (e.g. "
                    "datadog-azure-integration.tf), or pass --force after reviewing what it replaces" % args.output
                )
            print("wrote %s (%s)" % (args.output, summary))
        else:
            sys.stdout.write(text)
            print("rendered: %s" % summary, file=sys.stderr)
    if lfo_text is not None:
        lfo_output = Path(args.output).parent / LFO_OUTPUT_NAME
        mode = "w" if args.force else "x"  # exclusive creation, like the integration output
        try:
            with lfo_output.open(mode, encoding="utf-8") as stream:
                stream.write(lfo_text)
        except FileExistsError:
            die(
                "%s already exists - regenerating would erase it; review what it replaces, or pass "
                "--force after reviewing" % lfo_output
            )
        fetch_lfo_arm_template(Path(args.output).parent / LFO_ARM_FILE)
        print(
            "wrote %s + %s (LFO control plane, pinned upstream commit, SHA-256 verified)" % (lfo_output.name, LFO_ARM_FILE)
        )
    return 0


def terraform_environment(site):
    creds = load_credentials(site)  # explicit site overrules any wrong non-empty DD_SITE in .env
    require_keys(creds)
    register_log_secret(creds.get("DD_API_KEY"))
    register_log_secret(creds.get("DD_APP_KEY"))
    env = dict(os.environ)
    for key in ENV_KEYS:
        env[key] = creds[key]
    if lfo_variable_declared(Path(".")):
        # The LFO wrapper takes the API key as a sensitive Terraform variable: TF_VAR_ keeps it off
        # command lines and out of ps. The value still lands in state and the saved plan (sensitive
        # redacts display, not state) - the Phase 1 encrypted remote backend gate covers it.
        env["TF_VAR_lfo_datadog_api_key"] = creds["DD_API_KEY"]
        print("log forwarding detected - supplying the LFO API key via TF_VAR_lfo_datadog_api_key (recorded in state; never a command line)")
    return creds, env


def cmd_plan(args):
    Path("tfplan").unlink(missing_ok=True)  # a stale plan must not survive even a failed precheck
    if not shutil.which("terraform"):
        die("MISSING terraform - https://developer.hashicorp.com/terraform/install")
    creds, env = terraform_environment(args.site)
    print("terraform plan -out=tfplan (DD_SITE=%s, keys from the loader, umask 077)" % creds["DD_SITE"])
    os.umask(0o077)
    result = run_streamed(["terraform", "plan", "-out=tfplan"], env=env)
    if result.returncode != 0:
        die("terraform plan FAILED - do not proceed to apply")
    print("plan saved to ./tfplan - show it to the user and wait for explicit confirmation before apply")
    return 0


def cmd_apply(args):
    if not Path("tfplan").is_file():
        die("no ./tfplan saved plan - run the plan subcommand first; never apply an unreviewed plan")
    try:
        # once a saved plan is identified, every later path - including a failed precheck -
        # consumes it: a plan that cannot be applied right now must be re-planned, not reused
        if not shutil.which("terraform"):
            die("MISSING terraform - https://developer.hashicorp.com/terraform/install")
        creds, env = terraform_environment(args.site)
        print("terraform apply tfplan (DD_SITE=%s, keys from the loader)" % creds["DD_SITE"])
        result = run_streamed(["terraform", "apply", "tfplan"], env=env)
    finally:
        Path("tfplan").unlink(missing_ok=True)  # the plan file goes away on every exit path
    if result.returncode != 0:
        die("terraform apply FAILED - do NOT verify or report success")
    print("apply complete")
    return 0


def cmd_check_permissions(args):
    require_az("check-permissions")
    tenant = args.tenant_id
    if not GUID.match(tenant):
        die("tenant id %r does not look like an Entra tenant GUID" % tenant)
    subscription_ids = parse_list_argument(args.subscription_ids)
    for sub in subscription_ids:
        if not GUID.match(sub):
            die("subscription id %r does not look like an Azure subscription GUID" % sub)
    management_group_names = parse_list_argument(getattr(args, "management_group_names", None) or [])
    for group in management_group_names:
        if not group.strip() or any(ch.isspace() for ch in group):
            die("management group name %r is not a usable management group name" % group)
    problems = []
    token = graph_token(tenant)
    probe_name = "%s%d" % (PROBE_APP_PREFIX, int(time.time()))
    app_object_id = None
    app_client_id = None
    principal_object_id = None
    assignment_id = None
    msgraph_object_id = None
    try:
        status, body = graph_request("POST", "/applications", token, {"displayName": probe_name})
        if status not in (200, 201):
            problems.append("creating an app registration failed with HTTP %s (%s)" % (status, graph_error(body)))
        else:
            try:
                app_object_id = json.loads(body)["id"]
                app_client_id = json.loads(body)["appId"]
            except (ValueError, KeyError):
                problems.append("the probe app registration was created but its identifiers could not be read - remove %s in Entra" % probe_name)
        role_ids = {}
        if app_object_id and app_client_id:
            # One fetch of the Microsoft Graph service principal serves both probes: its
            # appRoles resolve the template's permission names to role ids for the
            # declaration below, and its object id is the admin-consent grant's resource.
            status, body = graph_request(
                "GET", "/servicePrincipals?$filter=" + urllib.parse.quote("appId eq '%s'" % MSGRAPH_APP_ID), token
            )
            if status == 200:
                try:
                    values = json.loads(body).get("value", [])
                except ValueError:
                    values = []
                if values:
                    msgraph_object_id = values[0].get("id")
                    for role in values[0].get("appRoles") or []:
                        role_ids[role.get("value", "")] = role.get("id", "")
            if not msgraph_object_id:
                problems.append("could not look up the Microsoft Graph service principal to probe the permission declaration and the admin-consent grant")
        if app_object_id and app_client_id and msgraph_object_id:
            # Declare the template's FULL permission set, not one role: the single-role form
            # passes under Privileged Role Administrator alone, while this PATCH - the same
            # requiredResourceAccess update azuread_application_api_access makes at apply -
            # returns 403 for a user principal without Application Administrator or Global
            # Administrator (observed live: the probe said ok, the apply 403'd).
            missing = [name for name in TEMPLATE_GRAPH_APP_ROLES if not role_ids.get(name)]
            if missing:
                problems.append("could not resolve the Microsoft Graph app role ids for: %s" % ", ".join(missing))
            else:
                access = {
                    "resourceAppId": MSGRAPH_APP_ID,
                    "resourceAccess": [{"id": role_ids[name], "type": "Role"} for name in TEMPLATE_GRAPH_APP_ROLES],
                }
                status, body = graph_request("PATCH", "/applications/%s" % app_object_id, token, {"requiredResourceAccess": [access]})
                if status not in (200, 204):
                    problems.append(
                        "declaring the template's %d Microsoft Graph application permissions on the app failed with HTTP"
                        " %s (%s) - the same requiredResourceAccess update azuread_application_api_access makes at apply;"
                        " for a user principal it needs Application Administrator or Global Administrator alongside the"
                        " consent role" % (len(TEMPLATE_GRAPH_APP_ROLES), status, graph_error(body))
                    )
        if app_object_id and app_client_id:
            status, body = graph_request("POST", "/servicePrincipals", token, {"appId": app_client_id})
            if status not in (200, 201):
                problems.append("creating the app's service principal failed with HTTP %s (%s)" % (status, graph_error(body)))
            else:
                try:
                    principal_object_id = json.loads(body)["id"]
                except (ValueError, KeyError):
                    problems.append("the probe service principal was created but its id could not be read")
        if principal_object_id and msgraph_object_id:
            payload = {"principalId": principal_object_id, "resourceId": msgraph_object_id, "appRoleId": USER_READ_ALL_ROLE}
            # the appRoleAssignments navigation on a service principal lists the roles assigned
            # TO that principal: the probe principal is the grant's recipient, so the endpoint
            # must address it (resourceId in the payload names the Microsoft Graph SP)
            status, body = graph_request(
                "POST", "/servicePrincipals/%s/appRoleAssignments" % principal_object_id, token, payload
            )
            if status not in (200, 201):
                problems.append("granting a Microsoft Graph app role to the app's service principal failed with HTTP %s (%s)" % (status, graph_error(body)))
            else:
                try:
                    assignment_id = json.loads(body)["id"]
                except (ValueError, KeyError):
                    print("warning: the Graph app role grant succeeded but its id was unreadable - the probe service principal is deleted below, which removes the assignment")
    finally:
        if assignment_id and principal_object_id:
            graph_request("DELETE", "/servicePrincipals/%s/appRoleAssignments/%s" % (principal_object_id, assignment_id), token)
        if principal_object_id:
            graph_request("DELETE", "/servicePrincipals/%s" % principal_object_id, token)
        if app_object_id:
            status, body = graph_request("DELETE", "/applications/%s" % app_object_id, token)
            if status not in (200, 204):
                print("warning: probe app %s could not be deleted (HTTP %s) - remove it in Entra" % (probe_name, status))
    if problems:
        print("entra: insufficient - " + "; ".join(problems))
    else:
        print("entra: ok - app registration, Graph permission declaration, service principal, and admin consent all permitted")
    # the ARM right is one-of per Datadog's Azure permissions guide and applies at EVERY selected
    # scope: a privileged built-in role, or a custom role carrying
    # Microsoft.Authorization/roleAssignments/write - so check the actions, not just the role names
    def check_arm_scope(scope_label, scope_path, definition_subscription):
        listing = run_command(
            ["az", "role", "assignment", "list", "--assignee", oid, "--scope", scope_path, "--include-inherited", "--include-groups", "-o", "json"]
        )
        if listing.returncode != 0:
            problems.append("%s: role assignment lookup failed (%s)" % (scope_label, (listing.stderr or listing.stdout).strip().splitlines()[0]))
            print("arm: %s - lookup failed" % scope_label)
            return
        try:
            entries = [r for r in json.loads(listing.stdout or "[]") if isinstance(r, dict)]
        except ValueError:
            problems.append("%s: unparseable az role assignment output" % scope_label)
            return
        names = {r.get("roleDefinitionName", "") for r in entries}
        sufficient = sorted(names & set(PRIVILEGED_BUILTIN_ROLES))
        if not sufficient:
            definition_ids = sorted({r.get("roleDefinitionId", "") for r in entries if r.get("roleDefinitionId")})
            for definition_id in definition_ids:
                grants, role_name = role_grants_assignment_write(definition_subscription, definition_id)
                if grants:
                    sufficient.append("%s (carries %s)" % (role_name, ROLE_ASSIGNMENT_WRITE))
                    break
        if sufficient:
            print("arm: %s - %s" % (scope_label, ", ".join(sufficient)))
        else:
            held = ", ".join(sorted(name for name in names if name)) or "no role assignments"
            problems.append(
                "%s: no privileged built-in role (%s) and no role with %s (held: %s)"
                % (scope_label, " or ".join(PRIVILEGED_BUILTIN_ROLES), ROLE_ASSIGNMENT_WRITE, held)
            )
            print("arm: %s - insufficient" % scope_label)

    if subscription_ids or management_group_names:
        oid = signed_in_user_object_id()
        for sub in subscription_ids:
            check_arm_scope("subscription %s" % sub, "/subscriptions/%s" % sub, sub)
        for group in management_group_names:
            check_arm_scope("management group %s" % group, "/providers/Microsoft.Management/managementGroups/%s" % group, None)

    def lfo_scope_actions(scope_label, path):
        """The action patterns the signed-in identity may perform at an ARM scope, via the
        Permissions API - capabilities, not role names, matching the rest of this step. None means
        the lookup failed, which the caller surfaces; an empty list is a legitimate permission-free
        scope, never a pass."""
        arguments = ["az", "account", "get-access-token", "--resource", "https://management.azure.com", "-o", "json"]
        if subscription_ids:
            arguments += ["--subscription", subscription_ids[0]]
        proc = run_command(arguments, timeout=AZ_LONG_TIMEOUT)
        token = None
        if proc.returncode == 0:
            try:
                token = json.loads(proc.stdout).get("accessToken")
            except ValueError:
                token = None
        if not token:
            problems.append("lfo %s: could not get an ARM token to probe rights" % scope_label)
            print("lfo: %s - token lookup failed" % scope_label)
            return None
        status, body = arm_request("GET", path, token, api="2015-07-01")
        if status != 200:
            problems.append(
                "lfo %s: permissions lookup failed with HTTP %s - do not assume it works (%s)"
                % (scope_label, status, (body or "")[:200])
            )
            print("lfo: %s - lookup failed (HTTP %s)" % (scope_label, status))
            return None
        try:
            blocks = json.loads(body).get("value", [])
        except ValueError:
            blocks = None
        if not isinstance(blocks, list):
            problems.append("lfo %s: unparseable permissions response" % scope_label)
            return None
        return [block for block in blocks if isinstance(block, dict)]

    def check_lfo_action(scope_label, path, action, remedy):
        blocks = lfo_scope_actions(scope_label, path)
        if blocks is None:
            return
        granted = granted_patterns(blocks, action)
        if granted:
            print("lfo: %s - %s permitted (%s)" % (scope_label, action, ", ".join(granted[:3])))
        else:
            problems.append("lfo %s: %s is not permitted - %s" % (scope_label, action, remedy))
            print("lfo: %s - insufficient (%s)" % (scope_label, action))

    # LFO deployment permissions are mode-dependent:
    # - terraform: azurerm_management_group_template_deployment submits Datadog's ARM template at
    #   the management-group scope under the user's identity, so write+validate/action+read on
    #   Microsoft.Resources/deployments are required at that group.
    # - quickstart: azure_log_forwarding_quickstart.pyz does NOT use an ARM template deployment
    #   (verified against the pyz: it issues discrete `az storage account create`,
    #   `az containerapp env create`, `az containerapp job create`, `az role assignment create`
    #   in the control-plane subscription; no Microsoft.Resources/deployments call anywhere), so
    #   the management-group deployment probe does not apply.
    # Both modes still require roleDefinitions/write + roleAssignments/write in the control-plane
    # subscription (custom role creation + initial-deploy identity assignments) and
    # roleAssignments/write in each monitored subscription (forwarder resource group + assignments).
    setup_mode = (getattr(args, "mode", None) or "quickstart").lower()
    lfo_groups = parse_list_argument(getattr(args, "lfo_management_group_names", None) or [])
    lfo_control_plane = (getattr(args, "lfo_control_plane_subscription_id", None) or "").strip()
    lfo_monitored = parse_list_argument(getattr(args, "lfo_monitored_subscription_ids", None) or [])
    if setup_mode == "terraform":
        for group in lfo_groups:
            if not group.strip():
                continue
            group_path = "/providers/Microsoft.Management/managementGroups/%s/providers/Microsoft.Authorization/permissions" % group
            for action in LFO_DEPLOYMENT_ACTIONS:
                check_lfo_action(
                    "management group %s (LFO deployment, terraform mode)" % group,
                    group_path,
                    action,
                    "terraform mode submits Datadog's ARM template at this scope via "
                    "azurerm_management_group_template_deployment, which calls write+validate+read "
                    "- a custom role must carry all three. Get a broader role, deploy through a group "
                    "you can write/validate/read on with --lfo-management-group-name, or switch to "
                    "--mode quickstart (the pyz uses discrete `az` commands instead and does not need "
                    "these actions on the user's identity)",
                )
    elif lfo_groups:
        print("lfo: --mode %s does not deploy an ARM template at the management group (the pyz runs discrete `az` commands in the control-plane subscription), skipping deployments/* probe at %s" % (setup_mode, ", ".join(lfo_groups)))
    if lfo_control_plane:
        control_path = "/subscriptions/%s/providers/Microsoft.Authorization/permissions" % lfo_control_plane
        check_lfo_action(
            "subscription %s (LFO control plane)" % lfo_control_plane,
            control_path,
            ROLE_DEFINITION_WRITE,
            "Datadog's template creates its custom role there; Owner, or Contributor plus User Access "
            "Administrator, carry this (Role Based Access Control Administrator does not)",
        )
        check_lfo_action(
            "subscription %s (LFO control plane)" % lfo_control_plane,
            control_path,
            ROLE_ASSIGNMENT_WRITE,
            "Datadog's template assigns roles to its control-plane identities there",
        )
    for sub in lfo_monitored:
        if sub in subscription_ids:
            continue  # already probed by the integration's arm step above
        check_lfo_action(
            "subscription %s (LFO monitored)" % sub,
            "/subscriptions/%s/providers/Microsoft.Authorization/permissions" % sub,
            ROLE_ASSIGNMENT_WRITE,
            "Datadog's template creates the forwarder resource group and role assignments in every "
            "subscription it monitors",
        )

    if problems:
        print("verdict: insufficient - stop before any backend or Terraform work; this needs your Entra administrator, not a retry:")
        for problem in problems:
            print("  - %s" % problem)
        print("the template needs: %s" % BACKEND_ROLE_HINT)
        print(
            "plus, one-of per Datadog's Azure permissions guide, %s at every monitored subscription: "
            "a privileged built-in role (Owner or User Access Administrator) or a custom role including the action"
            % ROLE_ASSIGNMENT_WRITE
        )
        return 1
    print("verdict: ok - the privileges the template needs are in place; continue to the state backend")
    return 0


def storage_account_body(location):
    return {
        "sku": {"name": "Standard_LRS"},
        "kind": "StorageV2",
        "location": location,
        "properties": {
            "encryption": {
                "services": {"blob": {"keyType": "Account", "enabled": True}},
                "keySource": "Microsoft.Storage",
                "requireInfrastructureEncryption": True,
            },
            "supportsHttpsTrafficOnly": True,
            "minimumTlsVersion": "TLS1_2",
            "allowSharedKeyAccess": False,
        },
    }


def provision_backend(subscription_id, location, resource_group, storage_account, container, tenant_id):
    require_az("setup-backend")
    if storage_account and not re.match(r"^[a-z0-9]{3,24}$", storage_account):
        die("storage account name %r must be 3-24 lowercase letters and digits" % storage_account)
    explicit_name = bool(storage_account)
    sub = subscription_id
    token = arm_token(sub)

    status, body = arm_request("GET", "/subscriptions/%s/providers/Microsoft.Storage" % sub, token, api=PROVIDERS_API)
    registered = False
    if status == 200:
        try:
            registered = json.loads(body).get("registrationState") == "Registered"
        except ValueError:
            registered = False
    if not registered:
        arm_request("POST", "/subscriptions/%s/providers/Microsoft.Storage/register" % sub, token, api=PROVIDERS_API)
        for _ in range(60):
            status, body = arm_request("GET", "/subscriptions/%s/providers/Microsoft.Storage" % sub, token, api=PROVIDERS_API)
            if status == 200:
                try:
                    registered = json.loads(body).get("registrationState") == "Registered"
                except ValueError:
                    registered = False
            if registered:
                break
            time.sleep(5)
        if not registered:
            die("the Microsoft.Storage resource provider did not reach Registered within 5 minutes")
    print("Microsoft.Storage: registered")

    status, body = arm_request("GET", "/subscriptions/%s/resourcegroups/%s" % (sub, resource_group), token, api=RG_API)
    if status == 404:
        status, body = arm_request(
            "PUT", "/subscriptions/%s/resourcegroups/%s" % (sub, resource_group), token, {"location": location}, api=RG_API
        )
    if status not in (200, 201):
        die("resource group %s is not usable (HTTP %s): %s" % (resource_group, status, (body or "")[:300]))
    print("resource group: %s" % resource_group)

    account_path = "/subscriptions/%s/resourceGroups/%s/providers/Microsoft.Storage/storageAccounts/%%s" % (sub, resource_group)
    for attempt in range(3):
        if not storage_account:
            storage_account = "sttfstate%s" % uuid.uuid4().hex[:8]
        status, body = arm_request("GET", account_path % storage_account, token, api=STORAGE_API)
        if status == 200:
            print("storage account: %s (already exists)" % storage_account)
            break
        status, body = arm_request(
            "PUT", account_path % storage_account, token, storage_account_body(location), api=STORAGE_API
        )
        if status in (200, 202):
            provisioned = False
            for _ in range(60):
                status, body = arm_request("GET", account_path % storage_account, token, api=STORAGE_API)
                if status == 200:
                    try:
                        provisioned = json.loads(body).get("properties", {}).get("provisioningState") == "Succeeded"
                    except ValueError:
                        provisioned = False
                if provisioned:
                    break
                time.sleep(5)
            if not provisioned:
                die("storage account %s did not reach provisioningState Succeeded within 5 minutes" % storage_account)
            print("storage account: %s (created, encrypted at rest, shared-key access disabled)" % storage_account)
            break
        if explicit_name:
            die("creating storage account %s failed with HTTP %s: %s" % (storage_account, status, (body or "")[:300]))
        storage_account = None
    else:
        die("could not create a storage account - name collisions; pass --storage-account explicitly")

    container_path = "/subscriptions/%s/resourceGroups/%s/providers/Microsoft.Storage/storageAccounts/%s/blobServices/default/containers/%%s" % (sub, resource_group, storage_account)
    status, body = arm_request("PUT", container_path % container, token, {}, api=STORAGE_API)
    if status not in (200, 201):
        die("creating blob container %s failed with HTTP %s: %s" % (container, status, (body or "")[:300]))
    print("container: %s" % container)

    role_filter = urllib.parse.quote("roleName eq '%s'" % STORAGE_BLOB_DATA_OWNER)
    status, body = arm_request(
        "GET", "/subscriptions/%s/providers/Microsoft.Authorization/roleDefinitions?$filter=%s" % (sub, role_filter), token, api=ARM_API
    )
    role_id = None
    if status == 200:
        for definition in json.loads(body).get("value", []):
            if definition.get("properties", {}).get("roleName") == STORAGE_BLOB_DATA_OWNER:
                role_id = definition.get("name")
    if not role_id:
        die("the %s role definition was not found in subscription %s" % (STORAGE_BLOB_DATA_OWNER, sub))
    scope = "/subscriptions/%s/resourceGroups/%s/providers/Microsoft.Storage/storageAccounts/%s" % (sub, resource_group, storage_account)
    oid = signed_in_user_object_id()
    assignment_filter = urllib.parse.quote("assignedTo('%s')" % oid)
    status, body = arm_request("GET", "%s/providers/Microsoft.Authorization/roleAssignments?$filter=%s" % (scope, assignment_filter), token, api=ARM_API)
    assigned = False
    if status == 200:
        try:
            for assignment in json.loads(body).get("value", []):
                if assignment.get("properties", {}).get("roleDefinitionId", "").rsplit("/", 1)[-1] == role_id:
                    assigned = True
        except ValueError:
            assigned = False
    if not assigned:
        status, body = arm_request(
            "PUT",
            "%s/providers/Microsoft.Authorization/roleAssignments/%s" % (scope, uuid.uuid4()),
            token,
            {
                "properties": {
                    "roleDefinitionId": "/subscriptions/%s/providers/Microsoft.Authorization/roleDefinitions/%s" % (sub, role_id),
                    "principalId": oid,
                    "principalType": "User",
                }
            },
            api=ARM_API,
        )
        if status not in (200, 201):
            die("assigning %s failed with HTTP %s: %s" % (STORAGE_BLOB_DATA_OWNER, status, (body or "")[:300]))
    print("rbac: %s at the storage account scope, %s" % (STORAGE_BLOB_DATA_OWNER, "already held" if assigned else "assigned to the signed-in user"))
    return {
        "resource_group_name": resource_group,
        "storage_account_name": storage_account,
        "container_name": container,
        "key": "datadog-azure-integration.tfstate",
        "tenant_id": tenant_id,
        "subscription_id": sub,
    }


def backend_from_output(output):
    path = Path(output)
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    block = re.search(r'backend "azurerm" \{(.*?)\n  \}', text, re.S)
    if not block:
        return None
    params = {}
    for key in ("resource_group_name", "storage_account_name", "container_name", "key"):
        match = re.search(r'%s\s*=\s*"([^"]*)"' % key, block.group(1))
        if match:
            params[key] = match.group(1)
    if not all(params.get(key) for key in ("resource_group_name", "storage_account_name", "container_name")):
        return None
    return params


def print_backend_block(backend):
    print()
    print("terraform backend block (the azurerm backend authenticates through the az session; no storage key):")
    print()
    print("terraform {")
    print("  backend \"azurerm\" {")
    print("    resource_group_name  = %s" % hcl_string(backend["resource_group_name"]))
    print("    storage_account_name = %s" % hcl_string(backend["storage_account_name"]))
    print("    container_name       = %s" % hcl_string(backend["container_name"]))
    print("    key                  = %s" % hcl_string(backend["key"]))
    print("    use_azuread_auth     = true")
    print("    tenant_id            = %s" % hcl_string(backend["tenant_id"]))
    print("    subscription_id      = %s" % hcl_string(backend["subscription_id"]))
    print("  }")
    print("}")


def is_terraform_repo(cwd=None):
    """True when the working directory looks like a Terraform project (`*.tf`, `.terraform/`, or a
    state file). Callers use this to pick the default --mode so the SKILL.md flow stays silent
    outside Terraform projects and asks only when there is one to extend."""
    base = Path(cwd or os.getcwd())
    if any(base.glob("*.tf")):
        return True
    if (base / ".terraform").is_dir():
        return True
    for name in ("terraform.tfstate", "terraform.tfstate.backup"):
        if (base / name).exists():
            return True
    return False


def download_pyz(url, destination, expected_sha256):
    """Download a binary artifact (pyz is a zip) to `destination`, return the hex digest, and
    require it to match `expected_sha256`. Fetched as bytes directly (not through `request`, which
    decodes to text and corrupts zip files)."""
    if not expected_sha256:
        die("refusing to run %s: no pinned SHA-256 for this artifact" % url)
    req = urllib.request.Request(url, method="GET")
    try:
        with OPENER.open(req, timeout=HTTP_TIMEOUT) as resp:
            if resp.status != 200:
                die("download of %s returned HTTP %s" % (url, resp.status))
            content = resp.read()
    except (urllib.error.HTTPError, urllib.error.URLError, OSError) as error:
        die("download of %s failed: %s" % (url, error))
    digest = hashlib.sha256(content).hexdigest()
    if digest != expected_sha256:
        die("SHA-256 mismatch for %s: got %s, expected %s" % (url, digest, expected_sha256))
    destination.write_bytes(content)
    return digest


def post_workflow_selections(site, creds, workflow_type, workflow_id, selections):
    """POST the user's selections into the Datadog workflow the pyz polls for. The real endpoint
    is `/api/unstable/integration/azure/workflow/<workflow-type>` (no id in the URL - it lives in
    the body attributes), and the body is JSON:API serialized as `integration_setup_status` with
    status/step/metadata fields the API handler reads back for the pyz's `useSetupStatus` poll.
    Mirrors dd/web-ui's `useAddStatus` + `useQuickstartSubmit`."""
    url = "https://api.%s/api/unstable/integration/azure/workflow/%s" % (site, workflow_type)
    headers = datadog_headers(creds)
    payload = {
        "data": {
            "type": "integration_setup_status",
            "attributes": {
                "id": workflow_id,
                "type": workflow_type,
                "status": "in_progress",
                "step": "selections",
                "metadata": {"selections": selections},
            },
        }
    }
    return request("POST", url, headers=headers, data=json.dumps(payload).encode("utf-8"))


def run_quickstart_pyz(url_template, site, creds, workflow_id, capture=False):
    """Download the pyz at the pinned commit, require its hardcoded SHA-256, and run it under the
    user's az session with the four env vars its __main__ reads. Streams stdout/stderr live.
    With capture=True, also buffers merged stdout+stderr and returns (returncode, text) instead
    of returncode - needed by LFO's adopt-on-conflict path to detect the pyz's exact refusal."""
    url = url_template % QUICKSTART_PYZ_REF
    name = Path(url).name
    expected_sha256 = QUICKSTART_PYZ_SHA256.get(name)
    if not expected_sha256:
        die("no pinned SHA-256 for %s - refusing to download and execute it" % name)
    with tempfile.TemporaryDirectory(prefix="dd-azure-quickstart-") as tmp:
        pyz = Path(tmp) / name
        print("downloading %s" % url)
        digest = download_pyz(url, pyz, expected_sha256)
        print("sha256=%s" % digest)
        register_log_secret(creds["DD_API_KEY"])
        register_log_secret(creds["DD_APP_KEY"])
        env = dict(os.environ)
        env.update({
            "DD_API_KEY": creds["DD_API_KEY"],
            "DD_APP_KEY": creds["DD_APP_KEY"],
            "DD_SITE": site,
            "WORKFLOW_ID": workflow_id,
        })
        command = [sys.executable, "-I", str(pyz)]
        if not capture:
            proc = run_streamed(command, env=env)
            return proc.returncode
        proc = subprocess.Popen(
            command, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            bufsize=1, universal_newlines=True,
        )
        buffered = []
        for line in proc.stdout:
            sys.stdout.write(line)
            sys.stdout.flush()
            buffered.append(line)
        return proc.wait(), "".join(buffered)


def run_quickstart(site, creds, tenant_id, subscription_ids, management_group_names, cspm, host_filters, display_name=None, secretless=True, fed_issuer=None, fed_subject=None):
    """Run the app-registration quickstart: POST selections (same shape as the Datadog UI's
    `buildSelectionsPayload`), then run the pyz under the user's az session. The pyz performs app
    + SP + federated credential + role assignments + Graph consent and reports progress on stdout;
    it exits non-zero on failure. tenant_id is not part of the selections payload - the pyz reads
    it from the user's `az account show`, matching the UI flow. config_options is a JSON STRING
    the pyz feeds to POST /api/v1/integration/azure (minus external_id and issuer_url, which the
    pyz strips before sending). Log forwarding is a separate workflow so its monitored scope can
    differ from the integration's: the app quickstart derives LFO scope from these selections."""
    workflow_id = str(uuid.uuid4())
    config = {
        "automute": True,
        "metrics_enabled": True,
        "metrics_enabled_default": True,
        "custom_metrics_enabled": True,
        "usage_metrics_enabled": True,
        "resource_collection_enabled": True,
        "cspm_enabled": bool(cspm),
        "host_filters": host_filters or "",
        "app_service_plan_filters": "",
        "container_app_filters": "",
        "secretless_auth_enabled": bool(secretless),
        "source": "quickstart",
    }
    if secretless:
        issuer = fed_issuer
        subject = fed_subject
        if not issuer or not subject:
            values, err = fetch_secretless_via_pup(site, creds)
            if err:
                die("quickstart needs the secretless external id - %s (pass --fed-issuer and --fed-subject to pin values when the API keys cannot reach the endpoint)" % err)
            issuer = issuer or values["issuer"]
            subject = subject or values["subject"]
        config["external_id"] = subject.rsplit(":", 1)[-1]
        config["issuer_url"] = issuer
    selections = {
        "subscriptions": [{"id": sub, "name": sub} for sub in subscription_ids],
        "management_groups": [{"id": mg, "name": mg, "subscriptions": []} for mg in management_group_names],
        "config_options": json.dumps(config),
        "log_forwarding_options": "",
    }
    if display_name:
        selections["display_name"] = display_name
    print("workflow_id=%s" % workflow_id)
    status, body = post_workflow_selections(
        site, creds, QUICKSTART_APP_WORKFLOW_TYPE, workflow_id, selections,
    )
    if status is None or status >= 300:
        die("workflow POST failed (HTTP %s): %s" % (status, (body or "")[:300]))
    return run_quickstart_pyz(QUICKSTART_APP_PYZ_URL, site, creds, workflow_id)


def run_quickstart_lfo(site, creds, control_plane_subscription_id, lfo_location, monitored_subscription_ids, resource_group, tag_filters="", pii_rules="", capture=False):
    """Run the LFO quickstart pyz the same way as the app-registration one. Its supported contract
    is the log-forwarding workflow's `add_subscriptions` selections (parsed by the pyz's
    receive_log_forwarding_selections) plus a camelCase log_forwarding_options config; this is how
    an LFO scope independent of the integration's monitored scope is carried through.
    With capture=True returns (returncode, text) for the adopt-on-conflict path."""
    workflow_id = str(uuid.uuid4())
    selections = {
        "add_subscriptions": [{"id": sub, "name": sub} for sub in monitored_subscription_ids],
        "add_management_groups": [],
        "remove_subscriptions": [],
        "remove_management_groups": [],
        "config_options": "",
        "log_forwarding_options": json.dumps({
            "controlPlaneSubscriptionId": control_plane_subscription_id,
            "resourceGroupName": resource_group or LFO_DEFAULT_RESOURCE_GROUP,
            "controlPlaneRegion": lfo_location,
            "tagFilters": tag_filters or "",
            "piiFilters": pii_rules or "",
        }),
    }
    print("lfo workflow_id=%s" % workflow_id)
    status, body = post_workflow_selections(
        site, creds, QUICKSTART_LFO_WORKFLOW_TYPE, workflow_id, selections,
    )
    if status is None or status >= 300:
        die("LFO workflow POST failed (HTTP %s): %s" % (status, (body or "")[:300]))
    return run_quickstart_pyz(QUICKSTART_LFO_PYZ_URL, site, creds, workflow_id, capture=capture)


LFO_DIFFERING_CP_MARKER = "differing control plane ID"


def lfo_can_adopt(cp_subscription_id):
    """Does the signed-in identity hold the role rights the LFO pyz needs to adopt an existing
    control plane in `cp_subscription_id`? The pyz creates/updates the custom role and new role
    assignments in the control-plane sub (needs Microsoft.Authorization/roleDefinitions/write and
    roleAssignments/write) - Owner, or Contributor plus User Access Administrator, carry both;
    the Datadog LFO Deployer custom role (deployments/write only) does not. ARM Permissions API,
    includes group-inherited rights, same probe check-permissions uses."""
    path = "/subscriptions/%s/providers/Microsoft.Authorization/permissions" % cp_subscription_id
    blocks = arm_actions_at(path, cp_subscription_id)
    if blocks is None:
        return False
    return bool(granted_patterns(blocks, ROLE_DEFINITION_WRITE)) and bool(granted_patterns(blocks, ROLE_ASSIGNMENT_WRITE))


def lfo_adoptable_control_planes(exclude_cp_sub=None):
    """([(sub, rg, name, rtype, [monitored_subs])], [all CPs]): every tenant-wide LFO control
    plane the signed-in identity has effective permission to adopt (role rights at the CP sub),
    plus the raw list for an owner-handoff message when nothing is adoptable. Group-inherited
    role assignments count - the role probe uses the ARM Permissions API, not a flat role listing.
    `exclude_cp_sub` drops the CP we already tried (and the pyz rejected) from consideration so a
    retry picks a different one."""
    homes, _unreadable, _total = lfo_control_planes()
    exclude = (exclude_cp_sub or "").lower()
    all_cps = []
    adoptable = []
    for sub, name, group, rtype in sorted(homes):
        monitored = lfo_monitored_subscriptions(sub, group, name, rtype) or []
        entry = (sub, group, name, rtype, monitored)
        all_cps.append(entry)
        if exclude and sub.lower() == exclude:
            continue
        if lfo_can_adopt(sub):
            adoptable.append(entry)
    return adoptable, all_cps


def format_lfo_owner_handoff(target_sub, cps, lfo_location, tenant_id, site, tag_filters, pii_rules):
    """A copy-paste adopt command the CP owner can run, one per existing CP in the tenant. The
    user forwards whichever owner they can reach: each owner's own run adopts their CP and adds
    `target_sub` to its MONITORED_SUBSCRIPTIONS without touching any other installation."""
    lines = []
    for sub, group, name, _rtype, monitored in cps:
        want = list(dict.fromkeys(list(monitored or []) + [target_sub]))
        flags = [
            "--mode quickstart",
            "--tenant-id %s" % tenant_id,
            "--secretless",
            "--subscription-ids %s" % target_sub,
            "--enable-log-forwarding",
            "--lfo-location %s" % lfo_location,
            "--lfo-control-plane-subscription-id %s" % sub,
            "--lfo-resource-group %s" % group,
            "--lfo-monitored-subscriptions %s" % ",".join(want),
            "--site %s" % site,
        ]
        if tag_filters:
            flags.append("--lfo-tag-filters %r" % tag_filters)
        if pii_rules:
            flags.append("--lfo-pii-scrubber-rules %r" % pii_rules)
        lines.append("  # ask the owner of subscription %s (CP: %s/%s) to run:" % (sub, group, name))
        lines.append("  python3 -I -B <skill>/scripts/azure.py setup \\\n    " + " \\\n    ".join(flags))
    return "\n".join(lines)


def lfo_adopt_on_conflict(site, creds, args, cp_subscription_id, monitored_subscription_ids, rc):
    """After the LFO pyz refuses a fresh install because the tenant already has a control plane,
    adopt the first CP the signed-in identity can manage - extending its MONITORED_SUBSCRIPTIONS -
    or print an owner-handoff command per existing CP. Returns (rc, handed_off); handed_off means
    no CP was adoptable and the caller should stop with the pyz's own failure."""
    adoptable, all_cps = lfo_adoptable_control_planes(exclude_cp_sub=cp_subscription_id)
    if adoptable:
        cp_sub, cp_rg, cp_name, _rtype, cp_monitored = adoptable[0]
        want = list(dict.fromkeys(list(cp_monitored or []) + list(monitored_subscription_ids)))
        print("found %d adoptable control plane(s); auto-adopting %s / %s / %s" % (len(adoptable), cp_sub, cp_rg, cp_name))
        print("extending its MONITORED_SUBSCRIPTIONS to: %s" % ", ".join(want))
        rc, _ = run_quickstart_lfo(
            site=site,
            creds=creds,
            control_plane_subscription_id=cp_sub,
            lfo_location=args.lfo_location,
            monitored_subscription_ids=want,
            resource_group=cp_rg,
            tag_filters=args.lfo_tag_filters,
            pii_rules=args.lfo_pii_scrubber_rules,
            capture=True,
        )
        return rc, False
    if all_cps:
        print("Sorry, you don't have ownership on the control plane subscriptions. Please contact these subscriptions owner below to adopt %s in the current logging:" % ", ".join(monitored_subscription_ids))
        print()
        print(format_lfo_owner_handoff(
            target_sub=monitored_subscription_ids[0] if monitored_subscription_ids else "",
            cps=all_cps,
            lfo_location=args.lfo_location,
            tenant_id=args.tenant_id,
            site=site,
            tag_filters=args.lfo_tag_filters,
            pii_rules=args.lfo_pii_scrubber_rules,
        ))
        return rc, True
    return rc, False


def cmd_setup_backend(args):
    if not GUID.match(args.tenant_id):
        die("tenant id %r does not look like an Entra tenant GUID" % args.tenant_id)
    if not GUID.match(args.subscription_id):
        die("subscription id %r does not look like an Azure subscription GUID" % args.subscription_id)
    backend = provision_backend(
        args.subscription_id,
        args.location,
        args.resource_group,
        args.storage_account,
        args.container,
        args.tenant_id,
    )
    print_backend_block(backend)
    print()
    print("embed it with: generate ... --backend-resource-group %s --backend-storage-account %s --backend-container %s"
          % (backend["resource_group_name"], backend["storage_account_name"], backend["container_name"]))
    print("then run terraform init BEFORE any other Terraform command; if it fails with")
    print("AuthorizationPermissionMismatch, the role assignment is still propagating - wait a minute and retry")
    return 0


def cmd_setup(args):
    if not GUID.match(args.tenant_id):
        die("tenant id %r does not look like an Entra tenant GUID" % args.tenant_id)
    mode = (getattr(args, "mode", None) or "quickstart").lower()
    subscription_ids = parse_list_argument(args.subscription_ids)
    for sub in subscription_ids:
        if not GUID.match(sub):
            die("subscription id %r does not look like an Azure subscription GUID" % sub)
    management_group_names = parse_list_argument(args.management_group_names)
    provider_subscription_id = (args.provider_subscription_id or (subscription_ids[0] if subscription_ids else "") or "").strip()
    if mode != "quickstart" and (not provider_subscription_id or not GUID.match(provider_subscription_id)):
        die(
            "the azurerm provider needs a subscription ID: pass --subscription-ids (the subscriptions "
            "to monitor) and/or --provider-subscription-id (provider auth only, no role assignment)"
        )
    if provider_subscription_id and not GUID.match(provider_subscription_id):
        die("provider subscription id %r does not look like an Azure subscription GUID" % provider_subscription_id)
    if not subscription_ids and not management_group_names and not args.enable_log_forwarding:
        die("nothing to monitor: pass --subscription-ids and/or --management-group-names")
    output = args.output or "main.tf"

    print("== keys ==")
    creds = load_credentials(args.site)
    if cmd_preflight(argparse.Namespace(site=args.site)) != 0:
        return 1
    site = creds["DD_SITE"]

    print()
    print("== privileges ==")
    # the LFO probes run only when log forwarding is on, at the same scopes the wrapper deploys
    # through: the management group (explicit name, else the first selected group, else tenant
    # root), the control-plane subscription, and the LFO-monitored subscriptions
    lfo_management_group_names = []
    lfo_control_plane_subscription_id = ""
    lfo_monitored_subscription_ids = []
    if args.enable_log_forwarding:
        parsed_groups = parse_list_argument(args.management_group_names)
        lfo_management_group_names = [
            args.lfo_management_group_name or (parsed_groups[0] if parsed_groups else args.tenant_id)
        ]
        lfo_monitored = parse_list_argument(args.lfo_monitored_subscriptions) or parse_list_argument(args.subscription_ids)
        if not lfo_monitored:
            die("log forwarding needs the subscriptions to forward from: pass --lfo-monitored-subscriptions (or --subscription-ids)")
        lfo_control_plane_subscription_id = (args.lfo_control_plane_subscription_id or lfo_monitored[0]).strip()
        if not GUID.match(lfo_control_plane_subscription_id):
            die("lfo control-plane subscription id %r does not look like an Azure subscription GUID" % lfo_control_plane_subscription_id)
        if not (args.lfo_location or "").strip():
            die("--lfo-location is required with --enable-log-forwarding (the region hosting the LFO control plane, e.g. eastus)")
        lfo_monitored_subscription_ids = lfo_monitored
    if cmd_check_permissions(
        argparse.Namespace(
            tenant_id=args.tenant_id,
            subscription_ids=args.subscription_ids,
            management_group_names=args.management_group_names,
            lfo_management_group_names=lfo_management_group_names,
            lfo_control_plane_subscription_id=lfo_control_plane_subscription_id,
            lfo_monitored_subscription_ids=lfo_monitored_subscription_ids,
            mode=getattr(args, "mode", "terraform"),
        )
    ) != 0:
        return 1

    print()
    print("== existing ==")
    existing = cmd_check_existing(argparse.Namespace(
        tenant_id=args.tenant_id,
        client_id=args.client_id,
        site=site,
        allow_existing=args.enable_log_forwarding,
    ))
    resume_lfo = existing == EXIT_RESUME
    if existing not in (0, EXIT_RESUME):
        return existing

    if mode == "quickstart":
        if resume_lfo:
            print()
            print("== quickstart app registration: already registered - skipped (LFO-only resume) ==")
        else:
            print()
            print("== quickstart app registration ==")
            rc = run_quickstart(
                site=site,
                creds=creds,
                tenant_id=args.tenant_id,
                subscription_ids=subscription_ids,
                management_group_names=management_group_names,
                cspm=args.cspm,
                host_filters=args.host_filters,
                secretless=getattr(args, "secretless", True),
                fed_issuer=getattr(args, "fed_issuer", None),
                fed_subject=getattr(args, "fed_subject", None),
            )
            if rc != 0:
                print("quickstart pyz exited %d - fix the error above (az login, missing permission, workflow state) and re-run" % rc)
                return rc
        if args.enable_log_forwarding:
            print()
            print("== quickstart log forwarding ==")
            rc, out = run_quickstart_lfo(
                site=site,
                creds=creds,
                control_plane_subscription_id=lfo_control_plane_subscription_id,
                lfo_location=args.lfo_location,
                monitored_subscription_ids=lfo_monitored_subscription_ids,
                resource_group=args.lfo_resource_group or LFO_DEFAULT_RESOURCE_GROUP,
                tag_filters=args.lfo_tag_filters,
                pii_rules=args.lfo_pii_scrubber_rules,
                capture=True,
            )
            handed_off = False
            if rc != 0 and LFO_DIFFERING_CP_MARKER in out:
                print()
                print("== pyz refused: existing LFO control plane in this tenant - scanning for one you can adopt ==")
                rc, handed_off = lfo_adopt_on_conflict(
                    site=site,
                    creds=creds,
                    args=args,
                    cp_subscription_id=lfo_control_plane_subscription_id,
                    monitored_subscription_ids=lfo_monitored_subscription_ids,
                    rc=rc,
                )
            if handed_off:
                return rc
            if rc != 0:
                print("log-forwarding quickstart pyz exited %d - fix the error above and re-run; the integration registration is left untouched and the rerun resumes with LFO only" % rc)
                return rc
        print()
        print("== done ==")
        print("quickstart complete - the integration is registered with Datadog. Run `verify --tenant-id %s%s --site %s` to confirm." % (
            args.tenant_id,
            " --lfo --lfo-subscription-ids %s" % ",".join(lfo_monitored_subscription_ids) if args.enable_log_forwarding else "",
            site,
        ))
        return 0

    fed_issuer = getattr(args, "fed_issuer", None)
    fed_subject = getattr(args, "fed_subject", None)
    if getattr(args, "secretless", False) and not resume_lfo and (not fed_issuer or not fed_subject):
        print()
        print("== secretless credential ==")
        values, err = fetch_secretless_via_pup(site, creds)
        if err:
            print(err)
            print("fix the above and re-run, or pass --fed-issuer/--fed-subject explicitly")
            return 1
        fed_issuer = fed_issuer or values["issuer"]
        fed_subject = fed_subject or values["subject"]
        print("issuer:  %s" % fed_issuer)
        print("subject: %s" % fed_subject)

    print()
    print("== generate%s ==" % (" (log forwarding only - integration already registered)" if resume_lfo else ""))
    generate_args = argparse.Namespace(
        tenant_id=args.tenant_id,
        subscription_ids=args.subscription_ids,
        management_group_names=args.management_group_names,
        provider_subscription_id=args.provider_subscription_id,
        site=site,
        cspm=args.cspm,
        host_filters=args.host_filters,
        enable_log_forwarding=args.enable_log_forwarding,
        lfo_location=args.lfo_location,
        lfo_management_group_name=args.lfo_management_group_name,
        lfo_control_plane_subscription_id=args.lfo_control_plane_subscription_id,
        lfo_resource_group=args.lfo_resource_group,
        lfo_monitored_subscriptions=args.lfo_monitored_subscriptions,
        lfo_tag_filters=args.lfo_tag_filters,
        lfo_pii_scrubber_rules=args.lfo_pii_scrubber_rules,
        secretless=getattr(args, "secretless", False),
        fed_issuer=fed_issuer,
        fed_subject=fed_subject,
        resources_only=False,
        lfo_only=resume_lfo,
        backend_resource_group=None,
        backend_storage_account=None,
        backend_container=None,
        backend_state_key=None,
        force=args.force,
        output=output,
    )
    if cmd_generate(generate_args) != 0:
        return 1

    print()
    print("== init ==")
    if not shutil.which("terraform"):
        die("MISSING terraform - https://developer.hashicorp.com/terraform/install")
    init = run_streamed(["terraform", "init", "-input=false"])
    if init.returncode != 0:
        print("terraform init failed - if the error is AuthorizationPermissionMismatch on the state")
        print("blob, the Storage Blob Data Owner assignment is still propagating: wait a minute and re-run")
        return 1

    print()
    print("== plan ==")
    return cmd_plan(argparse.Namespace(site=site))


def cmd_delete_registration(args):
    if not GUID.match(args.tenant_id):
        die("tenant id %r does not look like an Entra tenant GUID" % args.tenant_id)
    if not GUID.match(args.client_id):
        die("client id %r does not look like an app client_id GUID" % args.client_id)
    creds = load_credentials(args.site)
    require_keys(creds)
    entries = fetch_integration(creds)
    if entries is None:
        return 1
    # match both identifiers: a tenant can hold several registrations, and the requested
    # one may not be the first - fall back to tenant-only so a wrong client_id still
    # meets the mismatch guard below instead of a false "nothing to delete"
    entry = tenant_entry(entries, args.tenant_id, args.client_id) or tenant_entry(entries, args.tenant_id)
    if entry is None:
        print("nothing to delete: tenant %s is not registered in Datadog" % args.tenant_id)
        return 0
    actual_client = str(entry.get("client_id", "") or "")
    if actual_client != args.client_id:
        die("tenant %s is registered under client_id %s, not %s - pass the registered app's client_id" % (args.tenant_id, actual_client or "(none)", args.client_id))
    if not args.yes:
        die("refusing to delete the registration without --yes (collection stops until a new registration is applied)")
    status, body = request(
        "DELETE",
        "https://api.%s/api/v1/integration/azure" % creds["DD_SITE"],
        headers=datadog_headers(creds),
        data=json.dumps({"tenant_name": args.tenant_id, "client_id": args.client_id}).encode(),
    )
    if status != 200:
        print("delete failed with HTTP %s - do not assume it worked:" % status)
        print((body or "")[:400])
        return 1
    entries = fetch_integration(creds)
    if entries is None:
        return 1
    still = tenant_entry(entries, args.tenant_id, args.client_id)
    if still is not None:
        print("deleted returned 200 but the registration is still present (client_id %s) - re-check before applying" % still.get("client_id"))
        return 1
    print("deleted: tenant %s, client %s (the Entra app registration itself still exists in Azure)" % (args.tenant_id, args.client_id))
    return 0


def describe_entries(entries, tenant=None):
    """One line per registration, identifiers only - the response also carries client_secret."""
    lines = []
    for entry in entries:
        if tenant and str(entry.get("tenant_name", "")).lower() != tenant.lower():
            continue
        lines.append("  tenant_name=%s client_id=%s" % (entry.get("tenant_name"), entry.get("client_id")))
    return "\n".join(lines) or "  (none)"


def cmd_verify(args):
    tenant = args.tenant_id
    if not GUID.match(tenant):
        die("tenant id %r does not look like an Entra tenant GUID" % tenant)
    creds = load_credentials(args.site)
    require_keys(creds)
    entries = fetch_integration(creds)
    if entries is None:
        return 1
    # match both identifiers across every registration: a tenant can hold several app registrations
    entry = tenant_entry(entries, tenant, args.client_id)
    if entry is None:
        if args.client_id and tenant_entry(entries, tenant):
            print("tenant %s is registered, but not under client_id %s; its registrations are:" % (tenant, args.client_id))
        else:
            print("integration for tenant %s not found in Datadog - the apply may have failed; registrations:" % tenant)
        print(describe_entries(entries, tenant if args.client_id else None))
        return 1
    print("verified: tenant %s registered with Datadog (client_id %s)" % (tenant, entry.get("client_id")))
    if getattr(args, "lfo", False):
        # the LFO forwarder tags its own activity with forwarder:lfo and subscription_id:<id>.
        # Scope the query to the subscriptions this onboarding intended to forward from: an
        # org-wide forwarder:lfo query can be satisfied by unrelated subscriptions' logs.
        subscriptions = parse_list_argument(getattr(args, "lfo_subscription_ids", None) or [])
        for sub in subscriptions:
            if not GUID.match(sub):
                die("lfo subscription id %r does not look like an Azure subscription GUID" % sub)
        if not subscriptions:
            print("cannot scope the log-forwarding check: pass --lfo-subscription-ids with the subscriptions this onboarding forwards from")
            return 1
        live = []
        for sub in subscriptions:
            status, body = request(
                "POST",
                "https://api.%s/api/v2/logs/events/search" % creds["DD_SITE"],
                headers=dict(datadog_headers(creds), **{"Content-Type": "application/json"}),
                data=json.dumps({
                    "filter": {"query": "forwarder:lfo subscription_id:%s" % sub, "from": "now-15m", "to": "now"},
                    "page": {"limit": 1},
                }).encode("utf-8"),
            )
            if status is None:
                print("log-forwarding lookup for subscription %s failed - %s" % (sub, body))
                return 1
            if status != 200:
                print("log-forwarding lookup for subscription %s failed with HTTP %s - do not assume it is not running:" % (sub, status))
                print(body)
                return 1
            try:
                logs = json.loads(body).get("data", [])
            except ValueError:
                print("could not parse the log-forwarding lookup response for subscription %s:" % sub)
                print(body)
                return 1
            if logs:
                live.append(sub)
            else:
                print("no forwarder:lfo logs from subscription %s in the last 15 minutes" % sub)
        if len(live) != len(subscriptions):
            print("log forwarding is not confirmed for every intended subscription - the control plane may still be starting (give it a few minutes after apply)")
            return 1
        print("verified: forwarder:lfo logs in the last 15 minutes from every intended subscription (%s) - log forwarding is live" % ", ".join(subscriptions))
    return 0


def lfo_resource_scan(subscription_ids, resource_type=None):
    """(overlap, homes, unreachable): per subscription, one resource listing classified by type
    and name - ddlogstorage* storage is forwarder storage deployed in every subscription a control
    plane monitors (the overlap signal), lfostorage* is a control plane's home cache, and
    resources-task-* jobs or sites are a control plane itself (Container Apps, or the pre-Aug-2026
    Function app variant the reference installer skill also detects). A control plane's home and
    the subscriptions it monitors are independent parameters, so this finds an overlapping forwarder
    even when its control plane lives in a subscription you never named."""
    overlap = []
    homes = []
    unreachable = []
    for sub in subscription_ids:
        arguments = ["az", "resource", "list", "--subscription", sub, "-o", "json"]
        if resource_type:
            arguments += ["--resource-type", resource_type]
        proc = run_command(arguments, timeout=AZ_LONG_TIMEOUT)
        if proc.returncode != 0:
            unreachable.append(sub)
            continue
        try:
            resources = json.loads(proc.stdout)
        except ValueError:
            unreachable.append(sub)
            continue
        for res in resources if isinstance(resources, list) else []:
            name = res.get("name") or ""
            rtype = res.get("type") or ""
            entry = (sub, name, res.get("resourceGroup") or "?")
            if rtype == "Microsoft.Storage/storageAccounts":
                if name.startswith("ddlogstorage"):
                    overlap.append(entry)
                elif name.startswith("lfostorage"):
                    homes.append(entry)
            elif name.startswith("resources-task-") and rtype in ("Microsoft.App/jobs", "Microsoft.Web/sites"):
                homes.append(entry)
    return overlap, homes, unreachable


def lfo_monitored_subscriptions(sub, group, name, rtype):
    """Best-effort MONITORED_SUBSCRIPTIONS from a control plane's task env - the same read the
    reference installer skill's existing-installation check performs. Only that one value is
    returned; other env entries (which include the Datadog API key) are never surfaced."""
    if rtype == "Microsoft.Web/sites":
        arguments = ["az", "functionapp", "config", "appsettings", "list", "--subscription", sub, "-g", group, "-n", name]
    else:
        arguments = ["az", "containerapp", "job", "show", "--subscription", sub, "-g", group, "-n", name,
                     "--query", "properties.template.containers[].env[]"]
    proc = run_command(arguments, timeout=AZ_LONG_TIMEOUT)
    if proc.returncode != 0:
        return None
    try:
        items = json.loads(proc.stdout)
    except ValueError:
        return None
    for item in items if isinstance(items, list) else []:
        if item.get("name") == "MONITORED_SUBSCRIPTIONS":
            raw = item.get("value") or ""
            try:
                return json.loads(raw) if raw else []
            except ValueError:
                return [part.strip() for part in raw.split(",") if part.strip()]
    return None


def lfo_control_planes():
    """([(subscription, name, resource group, type)], unreadable count, subscription count): every
    LFO control plane across the accessible subscriptions. A control plane's identity is its
    management group + subscription + resource group, so several can coexist in one tenant.
    Mirrors the reference installer skill's detection: resources-task-* Container App jobs or
    Function app sites. Type-filtered listings - an unfiltered resource list per subscription
    would be far too heavy at tenant scale."""
    subs = az_json(["account", "list", "-o", "json"])
    subscription_ids = [sub.get("id") for sub in subs if sub.get("id")]
    homes = []
    unreachable = set()
    for rtype in ("Microsoft.App/jobs", "Microsoft.Web/sites"):
        _, rtype_homes, missed = lfo_resource_scan(subscription_ids, resource_type=rtype)
        for sub, name, group in rtype_homes:
            homes.append((sub, name, group, rtype))
        unreachable.update(missed)
    return homes, len(unreachable), len(subscription_ids)


def lfo_tenant_scan():
    """The --tenant-wide adopt candidate listing: every LFO control plane across the accessible
    subscriptions, each with the subscriptions it monitors."""
    homes, unreadable, total = lfo_control_planes()
    if unreadable:
        print("could not read %d subscription(s) - a control plane there would not be seen" % unreadable)
    if homes:
        print("LFO control planes in this tenant (a control plane's identity is its management group +")
        print("subscription + resource group, so several can coexist):")
        for sub, name, group, rtype in sorted(homes):
            monitored = lfo_monitored_subscriptions(sub, group, name, rtype)
            suffix = "" if monitored is None else " - monitors: %s" % (", ".join(monitored) or "none")
            print("  subscription %s / resource group %s / %s%s" % (sub, group, name, suffix))
        print("adopt one only when it already monitors subscriptions you would forward from - then its")
        print("--lfo-control-plane-subscription-id and --lfo-resource-group extend its scope; for")
        print("disjoint scopes a fresh control plane is fine")
    else:
        print("no LFO control plane in %d accessible subscription(s)" % total)
    return 0


def arm_actions_at(path, subscription_for_token):
    """Best-effort permission blocks the signed-in identity holds at an ARM scope, via the
    Permissions API - the same capability probing check-permissions uses, without its verdict
    bookkeeping. Blocks are returned intact so granted_patterns can apply each block's notActions.
    None means the token or the lookup failed, which the caller reports; an empty list is a
    legitimate permission-free scope, never a pass."""
    proc = run_command(
        ["az", "account", "get-access-token", "--resource", "https://management.azure.com", "--subscription", subscription_for_token, "-o", "json"],
        timeout=AZ_LONG_TIMEOUT,
    )
    token = None
    if proc.returncode == 0:
        try:
            token = json.loads(proc.stdout).get("accessToken")
        except ValueError:
            token = None
    if not token:
        return None
    status, body = arm_request("GET", path, token, api="2015-07-01")
    if status != 200:
        return None
    try:
        blocks = json.loads(body).get("value", [])
    except ValueError:
        return None
    if not isinstance(blocks, list):
        return None
    return [block for block in blocks if isinstance(block, dict)]


def cmd_suggest_lfo(args):
    """The read-only answers the LFO questions need, gathered BEFORE the questions are asked so
    their options are suggestions instead of blind defaults: (1) adopt vs fresh - an existing
    forwarder covering any candidate subscription wins, since a second control plane over the same
    scope double-ingests its logs, and its home is printed; (2) which candidate subscriptions
    qualify to host the control plane - roleDefinitions/write plus roleAssignments/write,
    capability-probed, because Datadog's template creates its custom role and control-plane
    assignments there; (3) whether deployments/write holds at the tenant root and every visible
    management group - when no scope carries it, the scopes are listed for a permission request
    and the flow proceeds metrics-only, adding logs by re-running once the right is granted;
    (4) where the candidate subscriptions' resources live, for the region
    default. ARM only - no Entra probe app, no writes; setup's privilege gate still runs in full."""
    require_az("suggest-lfo")
    subscription_ids = parse_list_argument(args.subscription_ids)
    if not subscription_ids:
        subscription_ids = [az_json(["account", "show", "-o", "json"]).get("id") or ""]
    subscription_ids = [sub for sub in subscription_ids if sub]
    for sub in subscription_ids:
        if not GUID.match(sub):
            die("subscription id %r does not look like an Azure subscription GUID" % sub)
    tenant = az_json(["account", "show", "-o", "json"]).get("tenantId") or ""
    warnings = []
    explicit_mg = (args.lfo_management_group_name or "").strip()
    if explicit_mg:
        if "/" in explicit_mg or not explicit_mg:
            die("management group name %r is invalid - use the management group's name, not its ID path" % explicit_mg)
        mg_candidates = [explicit_mg]
    else:
        mg_candidates = [tenant]
        groups = run_command(
            ["az", "account", "management-group", "list", "--no-register", "--query", "[].name", "-o", "json"],
            timeout=AZ_LONG_TIMEOUT,
        )
        if groups.returncode == 0:
            try:
                names = [name for name in json.loads(groups.stdout) if isinstance(name, str) and name.strip()]
            except ValueError:
                names = None
            if names is None:
                warnings.append("management group listing was unparseable - only the tenant root was probed for the deployment right")
            else:
                mg_candidates.extend(name for name in names if name != tenant)
        else:
            warnings.append("management group listing failed (%s) - only the tenant root was probed for the deployment right" % (groups.stderr or groups.stdout).strip().splitlines()[0])
    overlap = []
    location_counts = {}
    for sub in subscription_ids:
        proc = run_command(["az", "resource", "list", "--subscription", sub, "-o", "json"], timeout=AZ_LONG_TIMEOUT)
        resources = None
        if proc.returncode == 0:
            try:
                parsed = json.loads(proc.stdout)
                if isinstance(parsed, list):
                    resources = parsed
            except ValueError:
                resources = None
        if resources is None:
            warnings.append("could not list resources in subscription %s - its forwarder artifacts and locations are unknown" % sub)
            continue
        for res in resources:
            name = res.get("name") or ""
            if res.get("type") == "Microsoft.Storage/storageAccounts" and name.startswith("ddlogstorage"):
                overlap.append((sub, name, res.get("resourceGroup") or "?"))
            location = res.get("location")
            if location:
                location_counts[location] = location_counts.get(location, 0) + 1
    print("== existing forwarders (adopt beats fresh) ==")
    adopt = []
    if overlap:
        overlapping = {sub for sub, _, _ in overlap}
        for sub, name, group in sorted(overlap):
            print("  forwarder storage in subscription %s / %s / resource group %s" % (sub, name, group))
        homes, unreadable, _ = lfo_control_planes()
        for sub, name, group, rtype in sorted(homes):
            monitored = lfo_monitored_subscriptions(sub, group, name, rtype)
            if monitored and overlapping & set(monitored):
                adopt.append((sub, group, name, monitored))
        if adopt:
            for sub, group, name, monitored in sorted(adopt):
                print("  adopt: control plane subscription %s / resource group %s / %s - monitors %s" % (sub, group, name, ", ".join(monitored) or "none"))
            print("  passing the adopted control plane's subscription and resource group makes the deployment extend its scope; a fresh one double-ingests the same logs")
        else:
            warnings.append("forwarder storage found but no accessible control plane claims these subscriptions (%d unreadable) - adoption needs check-lfo --tenant-wide before generating" % unreadable)
    else:
        print("  no forwarder artifacts in %d candidate subscription(s) - a fresh deployment duplicates nothing" % len(subscription_ids))
    print("== rights (capability-probed via the ARM Permissions API) ==")
    qualified = []
    for sub in subscription_ids:
        actions = arm_actions_at("/subscriptions/%s/providers/Microsoft.Authorization/permissions" % sub, sub)
        if actions is None:
            warnings.append("the permissions lookup for subscription %s failed - control-plane qualification unknown there" % sub)
            print("  subscription %s: lookup failed" % sub)
            continue
        assignments = granted_patterns(actions, ROLE_ASSIGNMENT_WRITE)
        definitions = granted_patterns(actions, ROLE_DEFINITION_WRITE)
        if definitions and assignments:
            qualified.append(sub)
            print("  subscription %s: forward-from ok (%s); control plane ok (%s)" % (sub, ", ".join(assignments[:2]) or "direct", ", ".join(definitions[:2]) or "direct"))
        elif assignments:
            print("  subscription %s: forward-from ok (%s); control plane missing roleDefinitions/write (Owner, or Contributor plus User Access Administrator, carry it)" % (sub, ", ".join(assignments[:2]) or "direct"))
        else:
            print("  subscription %s: forward-from missing roleAssignments/write; control plane missing roleAssignments/write" % sub)
    mg_qualified = []
    mg_failed = []
    suggest_mode = (getattr(args, "mode", None) or "quickstart").lower()
    if suggest_mode == "terraform":
        for mg in mg_candidates:
            label = "tenant root (%s)" % mg if mg == tenant else "management group %s" % mg
            actions = arm_actions_at(
                "/providers/Microsoft.Management/managementGroups/%s/providers/Microsoft.Authorization/permissions" % mg,
                subscription_ids[0],
            )
            if actions is None:
                warnings.append("the permissions lookup for %s failed - the deployment right is unknown there" % label)
                mg_failed.append(mg)
                print("  %s (LFO deployment, terraform mode): lookup failed" % label)
                continue
            granted_per_action = {a: granted_patterns(actions, a) for a in LFO_DEPLOYMENT_ACTIONS}
            def _short(a):
                return "/".join(a.split("/")[-3:]).replace("Microsoft.Resources/", "")
            missing = [_short(a) for a in LFO_DEPLOYMENT_ACTIONS if not granted_per_action[a]]
            if not missing:
                mg_qualified.append(mg)
                print("  %s (LFO deployment, terraform mode): write+validate+read ok" % label)
            else:
                print("  %s (LFO deployment, terraform mode): missing %s (azurerm_management_group_template_deployment calls write+validate+read; switch to --mode quickstart to skip this - the pyz uses discrete `az` commands instead)" % (label, ", ".join(missing)))
    else:
        print("lfo: --mode %s does not deploy an ARM template at the management group, skipping deployments/* probe" % suggest_mode)
        mg_qualified = list(mg_candidates)
    ranked = sorted(location_counts.items(), key=lambda item: (-item[1], item[0]))
    print("== resource locations (the region default) ==")
    for location, count in ranked[:5]:
        print("  %s: %d resource(s)" % (location, count))
    if not ranked:
        print("  no readable resources - pick the region close to where the logs are generated")
    print("== suggestions ==")
    if adopt:
        sub, group, name, monitored = sorted(adopt)[0]
        print("  control-plane subscription: %s (adopt the existing control plane, resource group %s)" % (sub, group))
    elif qualified:
        print("  control-plane subscription: %s (first qualifying candidate)" % qualified[0])
        if len(qualified) > 1:
            print("  also qualifying: %s" % ", ".join(qualified[1:]))
    else:
        print("  control-plane subscription: no candidate qualifies - get Owner (or Contributor plus User Access Administrator) in one of them, or name a subscription you can write to")
    if ranked:
        print("  control-plane region: %s (%d of %d resource(s))" % (ranked[0][0], ranked[0][1], sum(location_counts.values())))
    if suggest_mode != "terraform":
        print("  LFO deployment: no management-group permission required - the pyz runs discrete `az` commands under your control-plane subscription identity")
    elif mg_qualified:
        preferred = tenant if tenant in mg_qualified else mg_qualified[0]
        label = "tenant root (%s)" % preferred if preferred == tenant else "management group %s" % preferred
        print("  LFO deployment scope: %s - deployments/write holds there" % label)
    else:
        print("  LFO deployment scope: no probed management group carries deployments/write - terraform-mode log forwarding cannot deploy yet")
        print("    request Microsoft.Resources/deployments/write at one of these scopes, then re-run with --enable-log-forwarding to add logs:")
        for mg in mg_candidates:
            label = "tenant root (%s)" % mg if mg == tenant else "management group %s" % mg
            print("      %s" % label)
        if mg_failed:
            print("    (the right could not be probed at: %s)" % ", ".join(mg_failed))
        print("    suggestion: use --mode quickstart (no management-group deployment needed), or proceed without")
        print("    log forwarding now and add it later by re-running with --enable-log-forwarding")
    for warning in warnings:
        print("warning: %s" % warning)
    return 0


def cmd_check_lfo(args):
    """Decide whether deploying the LFO is safe for the subscriptions to forward from. Scoped by
    default - forwarder artifacts (ddlogstorage* storage) appear in every subscription a control
    plane monitors, so one storage listing per selected subscription answers the overlap question
    without a tenant-wide crawl; --tenant-wide instead lists every control plane in the tenant
    (adopt candidates). Read-only; per-subscription lookups are best-effort, like discover."""
    require_az("check-lfo")
    if args.tenant_wide:
        return lfo_tenant_scan()
    subscription_ids = parse_list_argument(args.subscription_ids)
    if not subscription_ids:
        current = az_json(["account", "show", "-o", "json"])
        subscription_ids = [current.get("id") or ""]
    subscription_ids = [sub for sub in subscription_ids if sub]
    for sub in subscription_ids:
        if not GUID.match(sub):
            die("subscription id %r does not look like an Azure subscription GUID" % sub)
    overlap, homes, unreachable = lfo_resource_scan(subscription_ids)
    if unreachable:
        print("could not read %d subscription(s) (%s) - a forwarder there would not be seen" % (len(unreachable), ", ".join(sorted(unreachable))))
    if overlap:
        print("forwarder storage found - these subscriptions are already monitored by an LFO:")
        for sub, name, group in sorted(overlap):
            print("  subscription %s / %s / resource group %s" % (sub, name, group))
        print("deploying another control plane here means double ingestion for the same logs. Adopt the")
        print("existing forwarder instead (find its home with --tenant-wide, then pass its")
        print("--lfo-control-plane-subscription-id and --lfo-resource-group so the deployment extends")
        print("its scope), or forward from different subscriptions")
        return 0
    if homes:
        print("a control plane already lives in these subscription(s) (its own home, not necessarily")
        print("monitoring them) - a fresh deployment with a different resource group coexists fine:")
        for sub, name, group in sorted(homes):
            print("  subscription %s / %s / resource group %s" % (sub, name, group))
    print("no forwarder artifacts in %d subscription(s) - a fresh deployment does not duplicate any existing forwarder" % len(subscription_ids))
    if homes:
        print("(control planes elsewhere in the tenant can be listed with --tenant-wide)")
    return 0


def pup_session(site):
    """pup's session for the TARGET site, from `pup auth status --site`, or {} when pup is
    missing or the command fails. Only a successful (exit 0, JSON) response is parsed; a failed
    command's output is never trusted. authenticated/site/scopes/has_refresh are used; none are
    secrets. Querying the site explicitly keeps an ambient session for another org from
    passing the gate."""
    if not shutil.which("pup"):
        return {}
    try:
        proc = run_command(
            [shutil.which("pup"), "auth", "status", "--site", site, "-o", "json"], timeout=30
        )
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if proc.returncode != 0:
        return {}
    text = proc.stdout or ""
    try:
        return json.loads(text[text.index("{"):]) if "{" in text else {}
    except ValueError:
        return {}


FEDERATED_AUTH_SUBJECT_PREFIX = "datadog-oidc:external-auth-id:"
EXTERNAL_ID_ENDPOINT = "/api/unstable/integration/azure/setup/secretless_auth/get_or_create_external_id"


def pup_api_body(stdout):
    """The API response body from `pup api -o json`: the envelope's data, or the raw body when
    the installed pup prints one. None when the output is not a JSON object."""
    text = stdout or ""
    start = text.find("{")
    if start < 0:
        return None
    try:
        payload = json.loads(text[start:])
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    if "status" in payload and "metadata" in payload and isinstance(payload.get("data"), (dict, list)):
        return payload["data"]
    return payload


def current_user_org(payload):
    """The organization public id from a /api/v2/current_user response, or "" when absent."""
    if not isinstance(payload, dict):
        return ""
    data = payload.get("data") or {}
    if not isinstance(data, dict):
        return ""
    org_ref = ((data.get("relationships") or {}).get("org") or {}).get("data") or {}
    org_id = str(org_ref.get("id") or "").strip()
    if not org_id:
        return ""
    for item in payload.get("included") or []:
        if item.get("type") == "orgs" and item.get("id") == org_id:
            return str((item.get("attributes") or {}).get("public_id") or "").strip() or org_id
    return org_id


def keys_org_identity(site, creds):
    """(public id, reason): the organization the loaded API/APP keys belong to."""
    status, body = request(
        "GET", "https://api.%s/api/v2/current_user" % site, headers=datadog_headers(creds)
    )
    if status != 200:
        return "", "current_user with the loaded keys returned HTTP %s" % status
    try:
        org = current_user_org(json.loads(body))
    except ValueError:
        return "", "current_user with the loaded keys returned unparseable JSON"
    return (org, "") if org else ("", "current_user with the loaded keys named no organization")


def pup_org_identity(site):
    """(public id, reason): the organization the pup session is signed into."""
    proc = run_command(
        [shutil.which("pup"), "api", "/api/v2/current_user", "-o", "json"],
        env=dict(os.environ, DD_SITE=site),
        timeout=30,
    )
    if proc.returncode != 0:
        return "", "pup current_user failed: %s" % (proc.stderr or proc.stdout).strip()[:200]
    org = current_user_org(pup_api_body(proc.stdout))
    return (org, "") if org else ("", "pup current_user named no organization")


def fetch_secretless(site, creds):
    """(issuer, subject) for the org's secretless federated credential, via the web-ui's own
    endpoint - same values the Datadog UI's 'Terraform + Secretless Auth' dialog shows.
    Uses DD_API_KEY + DD_APP_KEY directly: the external id is for whichever org the keys
    belong to, which is by construction the org the registration will trust. On failure
    returns (None, reason) naming the exact fix."""
    if not creds or not creds.get("DD_API_KEY") or not creds.get("DD_APP_KEY"):
        return None, "DD_API_KEY/DD_APP_KEY not set - run dd-account-setup (commercial sites) or supply directly (government sites)"
    url = "https://api.%s%s" % (site, EXTERNAL_ID_ENDPOINT)
    status, body = request(
        "POST",
        url,
        headers=datadog_headers(creds),
        data=b"{}",
    )
    if status is None:
        return None, "transport failure calling %s: %s" % (EXTERNAL_ID_ENDPOINT, body)
    if status != 200:
        return None, "HTTP %s from %s: %s" % (status, EXTERNAL_ID_ENDPOINT, body[:300])
    try:
        payload = json.loads(body)
    except ValueError:
        return None, "unparseable response from %s: %s" % (EXTERNAL_ID_ENDPOINT, (body or "").strip()[:200])
    data = (payload or {}).get("data") or {}
    external_id = str(data.get("id") or "").strip()
    issuer = str(((data.get("attributes") or {}).get("issuer_url")) or "").strip() or "https://oidc.datadoghq.com"
    if not external_id:
        return None, "endpoint returned no external-auth-id: %s" % json.dumps(payload)[:200]
    subject = FEDERATED_AUTH_SUBJECT_PREFIX + external_id
    return {"issuer": issuer, "subject": subject}, None


fetch_secretless_via_pup = fetch_secretless


def cmd_fetch_secretless(args):
    """Print the issuer+subject for the org's secretless federated credential, via the DD API and application keys."""
    creds = load_credentials(args.site)
    site = creds.get("DD_SITE") or args.site or "datadoghq.com"
    values, err = fetch_secretless_via_pup(site, creds)
    if err:
        print(err)
        return 1
    print("issuer:  %s" % values["issuer"])
    print("subject: %s" % values["subject"])
    print(json.dumps(values, indent=2))
    return 0


def is_supported_site(site):
    try:
        validate_site(site)
        return True
    except SystemExit:
        return False


def setup_keys_hint(site):
    """The keys_unset guidance. An invalid site never yields a bare `setup-keys` suggestion -
    that would provision against whatever ambient site wins - it asks for a valid site first."""
    if not is_supported_site(site):
        return (
            "DD_SITE %r is not a supported Datadog site - fix it (or pass --site) before creating "
            "keys; then run `setup-keys --site <site>`. If that reports neither the environment "
            "nor pup can produce keys, invoke the dd-account-setup skill" % site
        )
    return (
        "on a commercial site run `setup-keys --site %s` - it checks the pup session (logged in, "
        "key creation scopes, matching site) and creates the pair through pup; only when it "
        "reports neither works, invoke the dd-account-setup skill. On ddog-gov.com or "
        "us2.ddog-gov.com ask the user for the keys directly" % site
    )


def env_file_writable(path):
    """(ok, reason): refuse a git-tracked or unignored env file before any key is created.

    A key file must never be committable: tracked fails outright, and untracked-but-unignored
    would be swept in by a later `git add -A`, so it fails too. Outside a git repository there
    is nothing to commit and the check passes; a git failure that is NOT 'no repository' is
    treated as a refusal rather than as proof the file is safe.
    """
    def git(args):
        try:
            return run_command(["git"] + args)
        except OSError as error:
            return subprocess.CompletedProcess(args, 128, stdout="", stderr=str(error))

    tracked = git(["ls-files", "--error-unmatch", str(path)])
    if tracked.returncode == 0:
        return False, "%s is git-tracked - keys must never land in a committed file" % path
    no_repo = tracked.returncode == 128 and "not a git repository" in (tracked.stderr or "") + (tracked.stdout or "")
    if no_repo:
        return True, ""
    if tracked.returncode != 1:
        return False, "git could not check whether %s is tracked (exit %d)" % (path, tracked.returncode)
    ignored = git(["check-ignore", "-q", str(path)])
    if ignored.returncode == 0:
        return True, ""
    if ignored.returncode != 1:
        return False, "git could not check whether %s is ignored (exit %d)" % (path, ignored.returncode)
    return False, "%s is not git-ignored - add it to .gitignore before creating keys in it" % path


def pup_created(proc, attribute):
    """'id' or 'key' of the created key from a pup create's stdout envelope, or None."""
    if proc is None or proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout or "")["data"]
        return str(data["id"]) if attribute == "id" else str(data["attributes"][attribute])
    except (ValueError, KeyError, TypeError):
        return None


def write_env_file(path, site, api_key, app_key):
    """Rewrite the env file with the new pair, keeping unrelated lines; 0600, atomic.

    Any existing DD_SITE/DD_API_KEY/DD_APP_KEY lines are replaced so the file cannot hold two
    competing pairs. The staging file is created exclusively (O_EXCL, 0600) in the target
    directory, so it cannot follow a symlink or inherit another file's permissions, and is
    removed on every failure path. The key values go nowhere but this file.
    """
    lines = []
    if path.exists():
        lines = [
            line for line in path.read_text(encoding="utf-8", errors="replace").splitlines()
            if not line.startswith(("DD_SITE=", "DD_API_KEY=", "DD_APP_KEY="))
        ]
    lines += ["DD_SITE=%s" % site, "DD_API_KEY=%s" % api_key, "DD_APP_KEY=%s" % app_key]
    fd, tmp = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write("\n".join(lines) + "\n")
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def dispatch_account_setup(reason):
    print("%s - neither the environment nor pup can produce keys here" % reason)
    print("invoke the dd-account-setup skill, then re-run preflight")
    return 1


def cmd_setup_keys(args):
    ambient = raw_env_values()
    site = validate_site(args.site or ambient.get("DD_SITE") or "datadoghq.com")
    print("target site: %s" % site)
    if site in GOV_SITES:
        print("government site - account-setup does not provision keys there")
        print("ask the user for DD_API_KEY and DD_APP_KEY directly")
        return 1
    if not shutil.which("pup"):
        return dispatch_account_setup("pup is not installed")
    session = pup_session(site)
    if not session:
        return dispatch_account_setup("pup's session status could not be read for %s" % site)
    if not session.get("authenticated"):
        return dispatch_account_setup("pup is not logged in")
    if session.get("has_refresh") is False:
        return dispatch_account_setup("pup's session cannot refresh and may already be expired")
    session_site = str(session.get("site") or "")
    if not session_site or session_site.lower() != site.lower():
        if session_site:
            print(
                "pup session is on %s, not the target %s - keys would land in the wrong org; re-login "
                "with `pup auth login --site %s --extra-scopes %s`" % (session_site, site, site, ",".join(KEY_SCOPES))
            )
            return dispatch_account_setup("the pup session is on another site")
        return dispatch_account_setup("pup's session status did not name a site, so the org cannot be confirmed")
    missing_scopes = [scope for scope in KEY_SCOPES if scope not in (session.get("scopes") or [])]
    if missing_scopes:
        print("pup session lacks the key-creation scopes: %s" % ", ".join(missing_scopes))
        return dispatch_account_setup("it cannot create the pair without a scoped sign-in")
    env_file = Path.cwd() / ".env.local"
    writable, reason = env_file_writable(env_file)
    if not writable:
        print(reason)
        return dispatch_account_setup("the target env file is not safe for keys")
    key_name = "dd-azure-integration-%s" % time.strftime("%Y%m%d-%H%M%S")
    print("creating DD_API_KEY and DD_APP_KEY through the authenticated pup session (no browser, no sign-in)")
    print("keys land in %s and never print" % env_file)
    pup = shutil.which("pup")
    env = dict(os.environ)
    env["DD_SITE"] = site
    env.pop("DD_OUTPUT", None)
    env.pop("PUP_OUTPUT", None)  # the output format is pinned with -o json below, not inherited

    def create(kind):
        """Run one pup create; returns (proc, error) with exactly one of them set."""
        try:
            return run_command(
                [pup, kind, "create", "--name", key_name, "-o", "json"], env=env, timeout=60
            ), None
        except (OSError, subprocess.TimeoutExpired) as error:
            return None, error

    def report_failure(label, proc, error, redact=()):
        if error is not None:
            print("%s creation failed: %s" % (label, error))
            return
        print("%s creation failed (exit %d)" % (label, proc.returncode))
        for line in (proc.stderr or "").splitlines()[:5]:
            clean = line
            for secret in redact:
                clean = clean.replace(secret, "<redacted>")
            if clean.strip():
                print("  " + clean)

    api, api_error = create("api-keys")
    api_key = pup_created(api, "key")
    if api_key is None:
        report_failure("api key", api, api_error)
        return dispatch_account_setup("pup could not create the pair with the current session")
    api_id = pup_created(api, "id")
    app, app_error = create("app-keys")  # only after the api key exists
    app_key = pup_created(app, "key")
    if app_key is None:
        report_failure("app key", app, app_error, redact=(api_key,))
        if api_id:
            print("the api key WAS created (id %s, name %s) - delete it, or it stays live and unused" % (api_id, key_name))
        return dispatch_account_setup("pup could not create the pair with the current session")
    try:
        write_env_file(env_file, site, api_key, app_key)
    except OSError as error:
        app_id = pup_created(app, "id")
        print("could not write %s: %s" % (env_file, error))
        print("both keys are live (api id %s, app id %s) - delete them or record them safely" % (api_id, app_id))
        return dispatch_account_setup("the created pair could not be persisted")
    overrides = [key for key in ("DD_API_KEY", "DD_APP_KEY") if os.environ.get(key)]
    if overrides:
        print(
            "note: %s is also set in the shell environment, which takes precedence over %s - clear "
            "it before re-running preflight, or the pair can be mixed" % (" and ".join(overrides), env_file)
        )
    print("keys created and written to %s - re-run preflight to validate the pair" % env_file)
    return 0


def series_name(series):
    for key in ("display_name", "scope"):
        value = str(series.get(key, ""))
        if value:
            match = re.search(r"(?:^|[: ])name:([^, ]+)", value)
            return match.group(1) if match else value
    return "series"


def sparkline(points):
    values = [v for _, v in points if v is not None]
    if not values:
        return ""
    low, high = min(values), max(values)
    span = (high - low) or 1.0
    return "".join(SPARK_LEVELS[min(int((v - low) / span * (len(SPARK_LEVELS) - 1)), len(SPARK_LEVELS) - 1)] for v in values)


def cmd_metrics(args):
    creds = load_credentials(args.site)
    require_keys(creds)
    site = creds["DD_SITE"]
    now = int(time.time())
    status, body = request(
        "GET",
        "https://api.%s/api/v1/query?from=%d&to=%d&query=%s" % (site, now - METRICS_WINDOW, now, urllib.parse.quote(args.query)),
        headers=datadog_headers(creds),
    )
    if status is None:
        print("metric query failed - %s" % body)
        return 1
    if status != 200:
        print("metric query failed with HTTP %s - that is NOT 'metrics still propagating':" % status)
        print(body)
        return 1
    try:
        payload = json.loads(body)
    except ValueError:
        print("could not parse the metrics response:")
        print(body)
        return 1
    if not isinstance(payload, dict):
        print("metrics response was not a JSON object - that is NOT 'metrics still propagating':")
        print(body[:400])
        return 1
    if payload.get("status") == "error":
        print("metric query returned an error status - that is NOT 'metrics still propagating':")
        print(payload.get("error") or body)
        return 1
    series = payload.get("series")
    if not isinstance(series, list):
        print("metrics response has no series list - that is NOT 'metrics still propagating':")
        print(body[:400])
        return 1
    series = series or []
    if not series:
        print("no series yet - metrics are still propagating; check back in a few minutes")
        print("Metrics Explorer: %s/metric/explorer?exp_metric=azure.vm.percentage_cpu" % app_base(site))
        return 0
    ranked = []
    for item in series:
        points = [(p[0], p[1]) for p in (item.get("pointlist") or []) if len(p) >= 2]
        values = [v for _, v in points if v is not None]
        if values:
            ranked.append((sum(values) / len(values), series_name(item), points))
    ranked.sort(key=lambda row: (-row[0], row[1]))
    print("query: %s (last 15 minutes)" % args.query)
    for average, name, points in ranked[:3]:
        values = [v for _, v in points if v is not None]
        print(
            "  %-30s avg %s%%  min %s%%  max %s%%  %s"
            % (name, "%g" % average, "%g" % min(values), "%g" % max(values), sparkline(points))
        )
    return 0


# ---------------------------------------------------------------- entry point


def add_lfo_arguments(parser):
    """The automated log-forwarding (LFO) options, shared by setup and generate so setup passes
    them through unchanged. Defaults are computed in cmd_generate: control-plane subscription from
    the monitored subscriptions, resource group datadog-log-forwarding, deployment through the
    tenant root management group (or the first selected one)."""
    parser.add_argument("--enable-log-forwarding", action="store_true", help="deploy Datadog automated Azure log forwarding (LFO) with the integration, via Datadog's own pinned ARM template")
    parser.add_argument("--lfo-location", help="region hosting the LFO control plane, e.g. eastus (required with --enable-log-forwarding)")
    parser.add_argument("--lfo-management-group-name", help="management group the LFO ARM deployment runs through (default: first selected management group, else the tenant root group)")
    parser.add_argument("--lfo-control-plane-subscription-id", help="subscription hosting the LFO control plane (default: first LFO monitored subscription)")
    parser.add_argument("--lfo-resource-group", help="resource group for the LFO control plane (default datadog-log-forwarding)")
    parser.add_argument("--lfo-monitored-subscriptions", nargs="*", default=[], help="subscriptions to forward logs from (default: the integration's monitored subscriptions)")
    parser.add_argument("--lfo-tag-filters", default="", help="resource tag filters, e.g. datadog:true,env:prod - empty forwards everything")
    parser.add_argument("--lfo-pii-scrubber-rules", default="", help="PII scrubber rules as a YAML block - empty disables redaction")


def build_parser():
    parser = argparse.ArgumentParser(prog="azure.py", description="Datadog Azure integration helpers")
    sub = parser.add_subparsers(dest="command", required=True)

    pre = sub.add_parser("preflight", help="validate DD keys and resolve APP_BASE")
    pre.add_argument("--site", help="DD_SITE override (else loaded, default datadoghq.com)")
    pre.set_defaults(func=cmd_preflight)

    run = sub.add_parser("setup", help="the whole flow up to the saved plan: keys, privileges, duplicates, generate, plan")
    run.add_argument(
        "--mode",
        choices=["quickstart", "terraform"],
        default="quickstart",
        help="setup mode. quickstart (default, recommended): run Datadog's azure_app_registration_quickstart.pyz against a workflow, then LFO's azure_log_forwarding_quickstart.pyz; both shell out to `az` under the user's session. The LFO pyz uses discrete `az` commands (storage/containerapp/role assignment) in the control-plane subscription - NO management-group ARM template deployment - so no Microsoft.Resources/deployments/* at a management group is required. terraform: render and apply a Terraform project locally. LFO's ARM template IS deployed under the user's identity via azurerm_management_group_template_deployment, so write+validate/action+read on the LFO management group are required only in terraform mode",
    )
    run.add_argument("--tenant-id", required=True, help="Entra tenant GUID the app registration will live in")
    run.add_argument("--subscription-ids", nargs="*", default=[], help="subscription GUIDs to monitor (comma- or space-separated)")
    run.add_argument("--management-group-names", nargs="*", default=[], help="management group names (comma- or space-separated)")
    run.add_argument("--provider-subscription-id", help="subscription for azurerm provider auth only (default: first monitored subscription)")
    run.add_argument("--client-id", help="expected app client_id for the duplicate check, when known")
    run.add_argument("--site", help="DD_SITE override (else loaded, default datadoghq.com)")
    run.add_argument("--cspm", action="store_true", help="add Security Reader assignments and cspm_enabled = true")
    run.add_argument("--host-filters", default="", help="comma-separated tag list, e.g. env:prod,team:core")
    run.add_argument("--output", help="Terraform file to write (default main.tf)")
    run.add_argument("--force", action="store_true", help="allow --output to overwrite an existing file (review what it replaces first)")
    run.add_argument("--secretless", action="store_true", help="authenticate without a client secret via an azuread federated identity credential (Datadog's recommended flow; needs --fed-issuer and --fed-subject; not supported on the government sites)")
    run.add_argument("--fed-issuer", help="federated credential issuer URL - copy it from the Azure integration tile's Terraform + Secretless Auth dialog (required with --secretless)")
    run.add_argument("--fed-subject", help="federated credential subject from the same dialog (required with --secretless)")
    add_lfo_arguments(run)
    run.set_defaults(func=cmd_setup)

    fsec = sub.add_parser("fetch-secretless", help="fetch the secretless federated-credential issuer+subject for this org via the Datadog API, authenticated with DD_API_KEY + DD_APP_KEY; same values the Datadog UI's 'Terraform + Secretless Auth' dialog shows")
    fsec.add_argument("--site", help="DD site override (else env/.env)")
    fsec.set_defaults(func=cmd_fetch_secretless)

    setup = sub.add_parser("setup-keys", help="create the DD key pair through pup (dd-account-setup's script)")
    setup.add_argument("--site", help="DD_SITE override (else loaded, default datadoghq.com)")
    setup.set_defaults(func=cmd_setup_keys)

    disc = sub.add_parser("discover", help="tenant, subscriptions, management groups via az")
    disc.add_argument("--tenant-id", help="Entra tenant GUID (else taken from az account show)")
    disc.add_argument(
        "--scope-type",
        choices=["subscriptions", "management-groups", "both"],
        default="both",
        help="restrict the listing to one scope type - Phase 1 asks which the user wants first, then lists only that",
    )
    disc.add_argument(
        "--writable-only",
        action="store_true",
        help="probe Microsoft.Authorization/roleAssignments/write at every candidate via the ARM Permissions API (ARM-only, no Entra probe) and drop the ones the signed-in identity cannot assign roles at - the right the integration template needs at every monitored scope",
    )
    disc.add_argument(
        "--json",
        action="store_true",
        help="emit ONLY the JSON object to stdout, no human-readable summary before it (so programmatic callers can `python -c 'import json,sys; ...'` without a parse error on the preamble)",
    )
    disc.set_defaults(func=cmd_discover)

    perms = sub.add_parser("check-permissions", help="probe the Entra privileges and the role rights at every selected scope the template needs")
    perms.add_argument("--tenant-id", required=True, help="Entra tenant GUID the app registration will live in")
    perms.add_argument("--subscription-ids", nargs="*", default=[], help="monitored subscriptions; checks the roleAssignments/write right (privileged built-in role or custom role, group memberships included) at each")
    perms.add_argument("--management-group-names", nargs="*", default=[], help="monitored management groups; checks the same right at each group's scope")
    perms.add_argument(
        "--lfo-management-group-names",
        nargs="*",
        default=[],
        help="management groups the LFO ARM deployment runs through - probes Microsoft.Resources/deployments/write at each (with log forwarding only)",
    )
    perms.add_argument(
        "--lfo-control-plane-subscription-id",
        help="LFO control-plane subscription - probes roleDefinitions/write and roleAssignments/write there (Datadog's template creates its custom role and control-plane role assignments in it)",
    )
    perms.add_argument(
        "--lfo-monitored-subscription-ids",
        nargs="*",
        default=[],
        help="subscriptions the LFO forwards from - probes roleAssignments/write in each not already covered by the integration's scope (the template creates forwarder resource groups and role assignments there)",
    )
    perms.add_argument(
        "--mode",
        choices=["quickstart", "terraform"],
        default="quickstart",
        help="setup mode. quickstart (default): skips the LFO management-group deployments/* probe (the pyz uses discrete `az` commands, not an ARM template deployment). terraform: additionally probes write+validate/action+read on Microsoft.Resources/deployments at the LFO management group, since azurerm_management_group_template_deployment submits the template there under the user's identity",
    )
    perms.set_defaults(func=cmd_check_permissions)

    check = sub.add_parser("check-existing", help="reconcile local state and the Datadog registration")
    check.add_argument("--tenant-id", required=True, help="Entra tenant GUID")
    check.add_argument("--client-id", help="expected app client_id, when known")
    check.add_argument("--allow-existing", action="store_true", help="when the tenant is already registered, exit %d (resume log forwarding only) instead of %d" % (EXIT_RESUME, EXIT_STOP))
    check.add_argument("--site", help="DD_SITE override")
    check.set_defaults(func=cmd_check_existing)

    backend = sub.add_parser("setup-backend", help="create the encrypted azurerm state backend and print its terraform block")
    backend.add_argument("--tenant-id", required=True, help="Entra tenant GUID (backend block pinning)")
    backend.add_argument("--subscription-id", required=True, help="subscription the backend storage lives in")
    backend.add_argument("--location", default="eastus", help="region for the resource group and storage account")
    backend.add_argument("--resource-group", default="rg-dd-tfstate", help="resource group for state storage (created if missing)")
    backend.add_argument("--storage-account", help="storage account name (3-24 lowercase alphanumeric); default auto-generated")
    backend.add_argument("--container", default="tfstate", help="blob container for state (default tfstate)")
    backend.set_defaults(func=cmd_setup_backend)

    dele = sub.add_parser("delete-registration", help="delete the tenant's Datadog registration (the already_installed redo path)")
    dele.add_argument("--tenant-id", required=True, help="Entra tenant GUID of the registration")
    dele.add_argument("--client-id", required=True, help="client_id of the registered app (must match what Datadog holds)")
    dele.add_argument("--site", help="DD_SITE override")
    dele.add_argument("--yes", action="store_true", help="required: confirms the deletion")
    dele.set_defaults(func=cmd_delete_registration)

    gen = sub.add_parser("generate", help="render the Terraform configuration")
    gen.add_argument("--tenant-id", required=True, help="Entra tenant GUID")
    gen.add_argument("--subscription-ids", nargs="*", default=[], help="subscription GUIDs to monitor (comma- or space-separated)")
    gen.add_argument("--management-group-names", nargs="*", default=[], help="management group names (comma- or space-separated)")
    gen.add_argument("--provider-subscription-id", help="subscription for azurerm provider auth only (default: first monitored subscription); required for management-group-only scope")
    gen.add_argument("--site", required=True, help="DD_SITE confirmed in preflight")
    gen.add_argument("--cspm", action="store_true", help="add Security Reader assignments and cspm_enabled = true")
    gen.add_argument("--host-filters", default="", help="comma-separated tag list, e.g. env:prod,team:core")
    gen.add_argument("--resources-only", action="store_true", help="omit the terraform/provider blocks (extending an existing project)")
    gen.add_argument("--backend-resource-group", help="azurerm remote backend: resource group (from setup-backend)")
    gen.add_argument("--backend-storage-account", help="azurerm remote backend: storage account (from setup-backend); giving it turns the backend block on")
    gen.add_argument("--backend-container", default="tfstate", help="azurerm remote backend: blob container (default tfstate)")
    gen.add_argument("--backend-state-key", help="azurerm remote backend: state blob key (default datadog-azure-integration.tfstate)")
    gen.add_argument("--force", action="store_true", help="allow --output to overwrite an existing file (review what it replaces first)")
    gen.add_argument("--lfo-only", action="store_true", help="write only the LFO wrapper (for a tenant whose integration is already registered); requires --enable-log-forwarding")
    gen.add_argument("--secretless", action="store_true", help="authenticate without a client secret via an azuread federated identity credential (Datadog's recommended flow; needs --fed-issuer and --fed-subject; not supported on the government sites)")
    gen.add_argument("--fed-issuer", help="federated credential issuer URL - copy it from the Azure integration tile's Terraform + Secretless Auth dialog (required with --secretless)")
    gen.add_argument("--fed-subject", help="federated credential subject from the same dialog (required with --secretless)")
    add_lfo_arguments(gen)
    gen.add_argument("--output", help="write to this file instead of stdout")
    gen.set_defaults(func=cmd_generate)

    plan = sub.add_parser("plan", help="terraform plan -out=tfplan with the credential loader applied")
    plan.add_argument("--site", required=True, help="DD_SITE confirmed in preflight (explicit on purpose)")
    plan.set_defaults(func=cmd_plan)

    apply_ = sub.add_parser("apply", help="terraform apply tfplan; removes the plan file on every exit path")
    apply_.add_argument("--site", required=True, help="DD_SITE confirmed in preflight (explicit on purpose)")
    apply_.set_defaults(func=cmd_apply)

    verify = sub.add_parser("verify", help="confirm the tenant/client_id is registered with Datadog")
    verify.add_argument("--tenant-id", required=True, help="Entra tenant GUID")
    verify.add_argument("--client-id", help="provisioned app client_id to match")
    verify.add_argument("--lfo", action="store_true", help="also verify automated log forwarding (forwarder:lfo activity in the last 15 minutes)")
    verify.add_argument(
        "--lfo-subscription-ids",
        nargs="*",
        default=[],
        help="subscriptions log forwarding was set up to forward from; required with --lfo so activity from unrelated subscriptions cannot pass the check",
    )
    verify.add_argument("--site", help="DD_SITE override")
    verify.set_defaults(func=cmd_verify)

    lfo = sub.add_parser("check-lfo", help="check the subscriptions to forward from for existing LFO forwarder artifacts (fresh vs adopt); --tenant-wide lists every control plane in the tenant")
    lfo.add_argument("--subscription-ids", nargs="*", default=[], help="subscriptions to forward from (default: the current subscription)")
    lfo.add_argument("--tenant-wide", action="store_true", help="list every LFO control plane across the accessible subscriptions instead (adopt candidates)")
    lfo.set_defaults(func=cmd_check_lfo)

    sugg = sub.add_parser(
        "suggest-lfo",
        help="read-only input for the LFO questions, gathered before they are asked: adopt-vs-fresh (an existing forwarder wins), which candidate subscriptions qualify as the control plane, the deployments/write right at the management group, and the resource-location region default",
    )
    sugg.add_argument("--subscription-ids", nargs="*", default=[], help="candidate subscriptions to forward from (default: the current subscription)")
    sugg.add_argument("--lfo-management-group-name", help="management group the LFO ARM deployment runs through (default: the tenant root group)")
    sugg.add_argument(
        "--mode",
        choices=["quickstart", "terraform"],
        default="quickstart",
        help="setup mode. quickstart (default): skips the management-group deployments/* probe (the pyz uses discrete `az` commands in the control-plane subscription, no ARM template at MG scope). terraform: probes each management group for write+validate/action+read on Microsoft.Resources/deployments, since azurerm_management_group_template_deployment submits the template there",
    )
    sugg.set_defaults(func=cmd_suggest_lfo)

    met = sub.add_parser("metrics", help="query the first metrics and render a sparkline widget")
    met.add_argument("--query", default=DEFAULT_METRIC, help="metrics query (default: azure.vm.percentage_cpu by name)")
    met.add_argument("--site", help="DD_SITE override")
    met.set_defaults(func=cmd_metrics)

    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    if args.command in SETUP_LOG_COMMANDS:
        with setup_log():
            return args.func(args)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
