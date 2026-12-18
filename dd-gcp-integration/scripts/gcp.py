#!/usr/bin/env python3
"""Deterministic helpers for the Datadog GCP integration skill.

Single entry point, Python 3.11+ stdlib only; run as:

    python3 -I -B <skill>/scripts/gcp.py <subcommand> [options]

DD_SITE / DD_API_KEY / DD_APP_KEY are loaded from the environment, then .env.local, then .env
(environment wins; first match per file). Key values are never printed, never passed as process
arguments, and leave this process only as HTTP headers or as environment variables of the
terraform / helper processes this script starts. The heavy lifting stays in the sibling scripts
this file drives: gcp-setup.py (Google credentials / sign-in), discover.py (scope discovery),
tf.py (delegate / precheck / gen), verify.py (registration check).
"""

import argparse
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

SCRIPTS = Path(__file__).resolve().parent
GCP_SETUP = SCRIPTS / "gcp-setup.py"
DISCOVER = SCRIPTS / "discover.py"
TF = SCRIPTS / "tf.py"
VERIFY = SCRIPTS / "verify.py"
LOGS = SCRIPTS / "logs.py"
ENV_KEYS = ("DD_SITE", "DD_API_KEY", "DD_APP_KEY")
KEY_FILES = (".env.local", ".env")
SITE_SUFFIXES = ("datadoghq.com", "datadoghq.eu", "ddog-gov.com")
SITE_CHARS = re.compile(r"^[A-Za-z0-9.-]+$")
PROJECT_RE = re.compile(r"^[a-z][a-z0-9-]{4,28}[a-z0-9]$")
PRINCIPAL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.iam\.gserviceaccount\.com$")
HTTP_TIMEOUT = 20
METRICS_WINDOW = 15 * 60
DEFAULT_TF_DIR = "./dd-gcp-integration"
DEFAULT_METRIC = "gcp.gce.instance.cpu.utilization"
SPARK_LEVELS = "▁▂▃▄▅▆▇█"
EXIT_EXISTS = 3  # precheck: the project is already registered - nothing to do
EXIT_CONSOLE = 4  # the browser sign-in is gated until the user confirms console sign-in
# dd-account-setup owns the browser sign-in; setup-keys never opens one - it creates the pair
# directly through the already-authenticated pup session and dispatches to the skill when the
# session cannot (not logged in, missing key scopes, wrong site, or creation failed).
GOV_SITES = ("ddog-gov.com", "us2.ddog-gov.com")
# the scopes a session needs to create the pair; the same set account-setup.sh signs in with
KEY_SCOPES = ("api_keys_read", "api_keys_write", "org_app_keys_read", "org_app_keys_write", "user_app_keys")
# Quickstart mode pyz artifacts. Same repo and paths the Datadog UI's GCP onboarding
# "run in Cloud Shell" dialogs point at (GcpFirstInstall / GcpLogsFirstInstall
# SETUP_SCRIPT_CONFIG). Each is pinned to the immutable commit that last built its dist and
# verified by SHA-256 before execution, so neither a branch push nor a compromised CDN can
# substitute code. Two pyz, two workflows: the integration one carries log forwarding as a
# step inside the same run (logs_forwarding_configuration in the selections); the logs one
# deploys only the forwarding pipeline against an already-registered account - the resume
# path when the user adds logs to an existing integration.
QUICKSTART_PYZ_REF = "08ce416da5a264b06a5bb95b9e5938815917b259"
QUICKSTART_LOGS_PYZ_REF = "08ce416da5a264b06a5bb95b9e5938815917b259"
QUICKSTART_PYZ_URL = (
    "https://raw.githubusercontent.com/DataDog/integrations-management/"
    "%s/gcp/integration_quickstart/dist/gcp_integration_quickstart.pyz"
)
QUICKSTART_LOGS_PYZ_URL = (
    "https://raw.githubusercontent.com/DataDog/integrations-management/"
    "%s/gcp/log_forwarding_quickstart/dist/gcp_log_forwarding_quickstart.pyz"
)
QUICKSTART_PYZ_SHA256 = {
    "gcp_integration_quickstart.pyz": "6d9439e5cf0ef5063b035e2300bb4fb08feaba504fb7e6926f796f321d2ab1df",
    "gcp_log_forwarding_quickstart.pyz": "e18793bdfcd6d152516bfbc4a963ac29b4463e7a745af90fcd2b6e18fb4f2ec9",
}
QUICKSTART_WORKFLOW_TYPE = "gcp-integration-setup"
QUICKSTART_LOGS_WORKFLOW_TYPE = "gcp-log-forwarding-setup"
# APIs the quickstart pyz calls on the host project before its own workflow has enabled anything.
# A fresh project typically has only cloudresourcemanager + serviceusage on, so the pyz dies with
# a `SERVICE_DISABLED` the first time it reaches for iam, iamcredentials, or compute. Enabling
# this set up front keeps the pyz on the happy path on fresh projects and is a cheap no-op when
# they are already on. The pyz still enables the monitoring APIs on every monitored project
# through its own workflow; this covers only what the pyz itself needs to reach that step.
QUICKSTART_HOST_APIS = (
    "cloudresourcemanager.googleapis.com",
    "serviceusage.googleapis.com",
    "iam.googleapis.com",
    "iamcredentials.googleapis.com",
    "monitoring.googleapis.com",
    "compute.googleapis.com",
)
# APIs the log forwarding pyz needs on the pipeline host (Secret Manager for the pipeline's
# dedicated Datadog API key, Dataflow for the workers, Pub/Sub for the sinks, Cloud Logging for
# the sinks themselves, GCS for the staging bucket). Same rationale as above: enabling before
# the pyz runs avoids the mid-run `SERVICE_DISABLED` the pyz has no graceful recovery for.
QUICKSTART_LOG_FORWARDING_APIS = (
    "secretmanager.googleapis.com",
    "dataflow.googleapis.com",
    "pubsub.googleapis.com",
    "logging.googleapis.com",
    "storage.googleapis.com",
)
# The per-container rights the pyz's own scopes step filters on (gcp_shared/models.py):
# a project the credential cannot configure is never offered by the Datadog UI, so the
# selections builder probes the same rights and stops on anything that would fail mid-run.
QUICKSTART_PROJECT_PERMISSIONS = (
    "resourcemanager.projects.setIamPolicy",
    "resourcemanager.projects.getIamPolicy",
    "serviceusage.services.enable",
)
QUICKSTART_FOLDER_PERMISSIONS = (
    "resourcemanager.folders.setIamPolicy",
    "resourcemanager.folders.getIamPolicy",
)
# The defaults the Datadog UI submits (getDefaultGcpIntegrationConfiguration /
# getDefaultGcpLogsIntegrationConfiguration in web-ui's add-gcp-account/gcp.helpers.ts):
# the prometheus metric namespace is disabled by default, and the pipeline runs with
# parallelism 8 / batches of 10.
QUICKSTART_METRIC_NAMESPACE_CONFIGS = [{"id": "prometheus", "disabled": True, "filters": []}]
QUICKSTART_DATAFLOW_CONFIGURATION = {
    "is_dataflow_prime_enabled": False,
    "is_streaming_engine_enabled": True,
    "machine_type": None,
    "max_workers": 5,
    "num_workers": 1,
    "parallelism": 8,
    "batch_size": 10,
}


def die(message, code=1):
    print(message, file=sys.stderr)
    raise SystemExit(code)


# ---------------------------------------------------------------- credentials and HTTP


def strip_quotes(value):
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        return value[1:-1]
    return value


def validate_site(site):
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

    Dotenv parsing matches the bundled dd-env.sh: the key must sit at column 1, the FIRST line
    per key per file wins (an empty first assignment does not yield to a later one in the same
    file), trailing \\r is dropped, one layer of matching quotes is stripped.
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
            if key not in first_in_file:
                first_in_file[key] = raw
        for key, raw in first_in_file.items():
            if not values.get(key) and raw:
                values[key] = raw
    return values


def load_credentials(explicit_site=None):
    values = raw_env_values()
    if explicit_site:
        values["DD_SITE"] = validate_site(explicit_site)
    elif values["DD_SITE"]:
        values["DD_SITE"] = validate_site(values["DD_SITE"])
    else:
        values["DD_SITE"] = "datadoghq.com"
    return values


def require_keys(creds):
    missing = [key for key in ("DD_API_KEY", "DD_APP_KEY") if not creds.get(key)]
    if missing:
        die(
            ", ".join(missing)
            + " not set - run dd-account-setup (commercial sites) or supply directly (government sites)"
        )


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


OPENER = urllib.request.build_opener(_NoRedirects)


def request(method, url, headers=None, data=None, timeout=HTTP_TIMEOUT):
    req = urllib.request.Request(url, method=method, data=data)
    for key, value in (headers or {}).items():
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


def helper_environment(creds, terraform=False):
    """Environment for child helper processes: the loaded keys, never on a command line."""
    env = dict(os.environ)
    for key in ENV_KEYS:
        env[key] = creds[key]
    env["APP_BASE"] = app_base(creds["DD_SITE"])
    if terraform:
        env["TF_IN_AUTOMATION"] = "1"
    return env


def run_command(command, **kwargs):
    return subprocess.run(command, capture_output=True, text=True, **kwargs)


def run_helper(script, arguments, env, capture_stdout=False):
    """Run a sibling python helper; keys reach it via the environment only."""
    command = [sys.executable, "-I", "-B", str(script)] + arguments
    if capture_stdout:
        result = subprocess.run(command, env=env, stdout=subprocess.PIPE, text=True)
        return result.returncode, result.stdout or ""
    return subprocess.run(command, env=env).returncode, ""


def parse_helper_json(text: str) -> dict:
    """Parse a helper's JSON verdict from captured stdout: the helpers print one JSON document,
    pretty-printed over many lines - so parse the whole text, falling back to the outermost
    {...} span. A per-line scan would stop at the lone opening brace and silently drop the
    verdict (a live run proved exactly that: verify --logs exited 0 without printing one)."""
    text = (text or "").strip()
    try:
        return json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            try:
                return json.loads(text[start:end + 1])
            except ValueError:
                return {}
        return {}


# ---------------------------------------------------------------- key creation through pup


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
    key_name = "dd-gcp-integration-%s" % time.strftime("%Y%m%d-%H%M%S")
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


# ---------------------------------------------------------------- subcommands


def cmd_preflight(args):
    creds = load_credentials(args.site)
    site = creds["DD_SITE"]
    print("DD_SITE=%s   APP_BASE=%s" % (site, app_base(site)))
    print(
        "DD_API_KEY=%s   DD_APP_KEY=%s"
        % ("set" if creds["DD_API_KEY"] else "UNSET", "set" if creds["DD_APP_KEY"] else "UNSET")
    )
    print(
        "terraform: %s" % (shutil.which("terraform") or "MISSING - https://developer.hashicorp.com/terraform/install")
    )
    print("python3:   %s" % (shutil.which("python3") or "MISSING"))
    if not creds["DD_API_KEY"] or not creds["DD_APP_KEY"]:
        missing = [key for key in ("DD_API_KEY", "DD_APP_KEY") if not creds[key]]
        print("verdict: keys_unset - %s not set (site %s)" % (" and ".join(missing), site))
        print(setup_keys_hint(site))
        return 1
    status, _ = request(
        "GET", "https://api.%s/api/v1/validate" % site, headers=datadog_headers(creds, app_key=False)
    )
    print("validate:     HTTP %s" % status)
    if status is None:
        print("verdict: unreachable - resolve network access to api.%s, then re-run" % site)
        return 1
    if status == 403:
        print("verdict: api_key_invalid - the key is invalid or from another region; fix DD_SITE (--site), re-check")
        return 1
    if status != 200:
        print("verdict: unexpected - validate returned HTTP %s; do not draw any conclusion" % status)
        return 1
    status_user, body = request(
        "GET", "https://api.%s/api/v2/current_user" % site, headers=datadog_headers(creds)
    )
    print("current_user: HTTP %s" % status_user)
    if status_user == 200:
        print("verdict: ok - both keys are good for %s" % site)
        return 0
    if status_user == 403:
        print(
            "verdict: app_key_invalid - get one at %s/organization-settings/application-keys" % app_base(site)
        )
        return 1
    print("verdict: unexpected - validate %s, current_user %s; response:" % (status, status_user))
    print(body)
    return 1


def adc_present():
    """Whether application-default credentials can resolve without a browser sign-in -
    gcp-setup.py then uses them as-is. Mirrors google-auth's default chain: an explicit
    credential file, gcloud's ADC file (wherever CLOUDSDK_CONFIG points it), or a
    reachable GCE metadata server, which hands out ADC with no local file at all."""
    explicit = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")
    if explicit and Path(explicit).is_file():
        return True
    config = Path(os.environ.get("CLOUDSDK_CONFIG") or (Path.home() / ".config" / "gcloud"))
    if (config / "application_default_credentials.json").is_file():
        return True
    # A reachable GCE metadata server hands out ADC with no local file at all. Its response
    # must carry the Metadata-Flavor header: DNS wildcard and proxy environments answer any
    # hostname with some 200 page, and a false "present" would drop the console gate for a
    # sign-in that still needs it.
    probe = urllib.request.Request(
        "http://metadata.google.internal/computeMetadata/v1/project/project-id",
        headers={"Metadata-Flavor": "Google"},
    )
    try:
        with urllib.request.urlopen(probe, timeout=3) as response:
            return response.status == 200 and response.headers.get("Metadata-Flavor") == "Google"
    except (urllib.error.URLError, OSError):
        return False


def console_gate(console_ready):
    """The browser sign-in's OAuth consent rides on a Google console session in the same
    browser: a cold one is what makes the exchange fail or time out. Refuse to start it
    until the user has confirmed (via --console-ready) that they are signed in.
    """
    if adc_present() or console_ready:
        return True
    print("Your Google session has expired, please login in the browser.")
    print("Ask the user to login in the browser, then ask Continue or Abandon; on Continue")
    print("re-run with --console-ready")
    return False


def cmd_sign_in(args):
    """gcp-setup.py: establish Google credentials; interactive when ADC is missing. --cli
    signs in the gcloud CLI itself instead - the credential the quickstart pyz runs under."""
    creds = load_credentials()
    require_keys(creds)
    # a verification code continues a sign-in that already started (setup's exit 6), it is
    # not a new one: the credential cannot exist yet by definition, so the console gate
    # must not block the code from reaching the helper. The gate itself is the ADC flow's
    # requirement; a --cli sign-in starts straight away - the browser opening is the point.
    cli = getattr(args, "cli", False)
    if not args.submit_code and not cli and not console_gate(args.console_ready):
        return EXIT_CONSOLE
    arguments = []
    if args.project:
        arguments += ["--project", args.project]
    if args.timeout:
        arguments += ["--timeout", str(args.timeout)]
    if args.submit_code:
        arguments += ["--submit-code", args.submit_code]
    if cli:
        arguments += ["--cli"]
    return subprocess.run([sys.executable, "-I", "-B", str(GCP_SETUP)] + arguments).returncode


GCLOUD_APT_INSTALL = r"""set -euo pipefail
if command -v gcloud >/dev/null 2>&1; then
  echo "gcloud already installed: $(command -v gcloud)"
  exit 0
fi
if ! command -v dpkg >/dev/null 2>&1 || ! command -v apt-get >/dev/null 2>&1; then
  uname_s=$(uname -s 2>/dev/null || echo unknown)
  case "$uname_s" in
    Darwin) url="https://cloud.google.com/sdk/docs/install#mac (or: brew install --cask google-cloud-sdk)" ;;
    Linux)  url="https://cloud.google.com/sdk/docs/install#rpm (RHEL/Fedora: sudo dnf install google-cloud-cli after adding the google-cloud-sdk.repo source)" ;;
    *)      url="https://cloud.google.com/sdk/docs/install" ;;
  esac
  echo "install-gcloud is apt-based; this host is $uname_s, not Debian/Ubuntu." >&2
  echo "Install the Google Cloud CLI from: $url" >&2
  echo "Then re-run: gcp.py sign-in --cli" >&2
  exit 2
fi
for tool in curl gpg; do
  if ! command -v "$tool" >/dev/null 2>&1; then
    echo "install-gcloud requires $tool. Install the curl and gnupg packages, then retry." >&2
    exit 2
  fi
done
if [ "$EUID" -ne 0 ] && ! command -v sudo >/dev/null 2>&1; then
  echo "install-gcloud needs root privileges. Run as root or configure sudo, then retry." >&2
  exit 2
fi
as_root() {
  if [ "$EUID" -eq 0 ]; then
    "$@"
  else
    sudo "$@"
  fi
}
keyring=/usr/share/keyrings/cloud.google.gpg
source_file=/etc/apt/sources.list.d/google-cloud-sdk.list
existing_source=""
for candidate in /etc/apt/sources.list /etc/apt/sources.list.d/*.list /etc/apt/sources.list.d/*.sources; do
  [ -f "$candidate" ] || continue
  if grep -qE '^[[:space:]]*[^#[:space:]].*packages\.cloud\.google\.com/apt' "$candidate"; then
    existing_source="$candidate"
    break
  fi
done
arch=$(dpkg --print-architecture)
ver=$(curl -fsSL "https://packages.cloud.google.com/apt/dists/cloud-sdk/main/binary-${arch}/Packages" | grep '^Version:' | sort -V | tail -1 | cut -d' ' -f2-)
wrote_source=""
if [ -z "$existing_source" ]; then
  curl -fsSL "https://packages.cloud.google.com/apt/doc/apt-key.gpg" | as_root gpg --dearmor --yes -o "$keyring"
  echo "deb [signed-by=$keyring] https://packages.cloud.google.com/apt cloud-sdk main" | as_root tee "$source_file" >/dev/null
  wrote_source="$source_file"
else
  echo "reusing the existing Google Cloud SDK apt source: $existing_source"
fi
if ! as_root apt-get update -qq; then
  if [ -n "$wrote_source" ]; then
    as_root rm -f "$wrote_source"
    echo "apt-get update failed; removed the source entry this run added." >&2
  else
    echo "apt-get update failed; the existing Google Cloud SDK source was left untouched." >&2
  fi
  exit 1
fi
as_root apt-get install -y "google-cloud-cli=${ver}"
"""


def cmd_install_gcloud(args):
    del args
    try:
        return subprocess.run(["bash", "-c", GCLOUD_APT_INSTALL]).returncode
    except FileNotFoundError:
        gcloud = shutil.which("gcloud")
        if gcloud:
            print("gcloud already installed: %s" % gcloud)
            return 0
        print("install-gcloud requires Bash and APT.", file=sys.stderr)
        print("Install the Google Cloud CLI from: https://cloud.google.com/sdk/docs/install", file=sys.stderr)
        print("Then re-run: gcp.py sign-in --cli", file=sys.stderr)
        return 2


def cmd_discover(args):
    creds = load_credentials()
    require_keys(creds)
    arguments = [args.target]
    if args.target == "projects":
        if args.scope:
            arguments += ["--scope", args.scope]
        if args.permissions:
            arguments += ["--permissions", args.permissions]
    if args.target == "expand-folders":
        if not args.folders:
            die("expand-folders needs --folders <id1,id2,...>")
        arguments += ["--folders", args.folders]
    return run_helper(DISCOVER, arguments, helper_environment(creds))[0]


def fetch_delegate(creds):
    """GET /api/v2/integration/gcp/sts_delegate; POST only on 404, so an existing delegate is reused."""
    url = "https://api.%s/api/v2/integration/gcp/sts_delegate" % creds["DD_SITE"]
    status, body = request("GET", url, headers=datadog_headers(creds))
    if status == 404:
        print("no delegate exists yet (HTTP 404) - creating one")
        status, body = request("POST", url, headers=datadog_headers(creds), data=b"{}")
    if status is None:
        print("delegate lookup failed - %s" % body)
        return None
    if status != 200:
        print("sts_delegate returned HTTP %s - not creating anything. Response:" % status)
        print(body)
        print("403 means the app key lacks permission, 429 is rate limiting, 5xx is server-side;")
        print("none of those mean 'no delegate exists'. Resolve the error, then re-run.")
        return None
    try:
        email = json.loads(body).get("data", {}).get("attributes", {}).get("delegate_account_email", "")
    except ValueError:
        email = ""
    if not PRINCIPAL_RE.match(email or ""):
        print("did not get a delegate service-account email; response was: %s" % body[:500])
        return None
    return email


def cmd_delegate(args):
    creds = load_credentials(args.site)
    require_keys(creds)
    email = fetch_delegate(creds)
    if email is None:
        return 1
    print(email)
    return 0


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
    """POST the user's selections into the Datadog workflow the pyz polls for - the same request
    the Datadog UI's submit makes (web-ui useGcpSetupWorkflow: useAddStatus with a `selection`
    step marked `finished`, carrying the selections as metadata; the API client converts the
    camelCase body to snake_case on the wire, which is the casing the pyz reads back). The pyz's
    own WorkflowReporter writes statuses to the same
    `/api/unstable/integration/gcp/workflow/<workflow-type>` route and reads the merged metadata
    from `.../workflow/<workflow-type>/<id>`."""
    url = "https://api.%s/api/unstable/integration/gcp/workflow/%s" % (site, workflow_type)
    headers = datadog_headers(creds)
    payload = {
        "data": {
            "type": "integration_setup_status",
            "attributes": {
                "id": workflow_id,
                "type": workflow_type,
                "status": "finished",
                "step": "selection",
                "metadata": {"selections": selections},
            },
        }
    }
    return request("POST", url, headers=headers, data=json.dumps(payload).encode("utf-8"))


def run_quickstart_pyz(url_template, ref, site, creds, workflow_id):
    """Download the pyz at its pinned commit, require its pinned SHA-256, and run it under the
    user's gcloud CLI session with the four env vars its main() reads. Streams stdout/stderr live."""
    url = url_template % ref
    name = Path(url).name
    expected_sha256 = QUICKSTART_PYZ_SHA256.get(name)
    if not expected_sha256:
        die("no pinned SHA-256 for %s - refusing to download and execute it" % name)
    with tempfile.TemporaryDirectory(prefix="dd-gcp-quickstart-") as tmp:
        pyz = Path(tmp) / name
        print("downloading %s" % url)
        digest = download_pyz(url, pyz, expected_sha256)
        print("sha256=%s" % digest)
        env = dict(os.environ)
        env.update({
            "DD_API_KEY": creds["DD_API_KEY"],
            "DD_APP_KEY": creds["DD_APP_KEY"],
            "DD_SITE": site,
            "WORKFLOW_ID": workflow_id,
        })
        proc = subprocess.run([sys.executable, "-I", str(pyz)], env=env)
        return proc.returncode


def ensure_apis_enabled(project, apis):
    """Enable `apis` on `project` through the signed-in gcloud CLI, before the pyz runs.

    The pyz enables monitoring-side APIs on every selected project through its own workflow,
    but assumes the APIs it itself calls on the host project are already on. On a fresh project
    that is false, and the pyz dies mid-run with a `SERVICE_DISABLED` the agent then had to
    paper over by enabling the API and re-running. `gcloud services enable` is idempotent so a
    second call during a re-run is cheap.
    """
    if not apis:
        return True
    print("enabling APIs on %s: %s" % (project, " ".join(apis)))
    result = run_command(
        ["gcloud", "services", "enable", "--project", project, *apis],
        timeout=600,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip()
        if detail:
            print(detail)
        print("could not enable one or more APIs on %s - the signed-in account needs" % project)
        print("roles/serviceusage.serviceUsageAdmin on the project. Grant it and re-run `setup`")
        return False
    return True


def gcloud_cli_authenticated():
    """The pyz shells out to `gcloud` under the CLI's own credential store (Cloud Shell is always
    signed in; a workstation needs `gcloud auth login`). ADC alone does not authenticate it, so
    quickstart mode checks the CLI before anything else runs."""
    if not shutil.which("gcloud"):
        print("MISSING gcloud - https://cloud.google.com/sdk/docs/install (the quickstart shells out to it)")
        return False
    result = run_command(["gcloud", "auth", "print-access-token"], timeout=60)
    if result.returncode != 0:
        print("the gcloud CLI has no signed-in account (the quickstart runs its gcloud commands")
        print("under the CLI session; application-default credentials alone do not authenticate")
        print("it). Run `sign-in --cli`: it opens the browser with the Google sign-in URL itself,")
        print("waits for the verification code (`sign-in --cli --submit-code <CODE>`), and re-run")
        print("this command afterwards")
        return False
    return True


def pipeline_networks(project):
    """(network names, None) for the pipeline host project, or (None, error) when they cannot be
    read. Without a user-picked network the quickstart pyz passes no --network flag, so gcloud
    attaches the workers to the network literally named `default` of that project - a network
    this skill never creates."""
    result = run_command(
        ["gcloud", "compute", "networks", "list", "--project", project, "--format=value(name)"],
        timeout=60,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        return None, detail[0] if detail else "gcloud compute networks list failed"
    return sorted(line.strip() for line in result.stdout.splitlines() if line.strip()), None


def pipeline_subnets(project):
    """(subnet entries, None) for the pipeline host project - each {name, region, network}, the
    inventory a picked subnet is resolved against - or (None, error) when they cannot be read."""
    result = run_command(
        ["gcloud", "compute", "networks", "subnets", "list", "--project", project,
         "--format=json", "--quiet"],
        timeout=120,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "").strip().splitlines()
        return None, detail[0] if detail else "gcloud compute networks subnets list failed"
    try:
        entries = [
            {
                "name": str(subnet.get("name") or ""),
                "region": str(subnet.get("region") or "").rsplit("/", 1)[-1].lower(),
                "network": str(subnet.get("network") or "").rsplit("/", 1)[-1],
            }
            for subnet in json.loads(result.stdout or "[]")
        ]
    except ValueError:
        return None, "gcloud compute networks subnets list returned invalid JSON"
    return entries, None


def check_pipeline_host(project, region=None, network="", subnetwork=""):
    """Stop before anything is provisioned when the pipeline host project cannot run the
    quickstart's Dataflow job. The pyz passes the user's --logs-network / --logs-subnetwork to
    the Dataflow job, so any of the host project's own networks works; with no pick it passes
    nothing and gcloud attaches the workers to the network literally named `default` - which a
    custom-VPC-only project does not have, and there the user picks a network and subnet instead
    of switching host or mode. A network or subnet is never created."""
    if subnetwork.startswith("http"):
        print("pipeline workers use the Shared VPC subnet %s - its network admin must have" % subnetwork)
        print("granted the Dataflow service agent roles/compute.networkUser on it")
        return True
    names, error = pipeline_networks(project)
    if error is not None:
        print("could not read the networks of %s: %s" % (project, error))
        print("the pipeline host needs the Compute Engine API reachable (its workers are Compute")
        print("Engine VMs) - enable compute.googleapis.com there, or re-run once gcloud can list")
        print("networks (a sign-in refresh is usually enough)")
        return False
    subnets, error = pipeline_subnets(project)
    if error is not None:
        print("could not read the subnets of %s: %s" % (project, error))
        print("the pipeline host needs the Compute Engine API reachable to confirm the workers'")
        print("network and subnet; re-run once gcloud can list them (a sign-in refresh is usually")
        print("enough)")
        return False
    chosen_network = network or "default"
    if network and network not in names:
        print("host project %s has no network named %r (its networks: %s)" % (
            project, network, ", ".join(names) if names else "none"))
        print("pick one of the listed networks - with one of its subnets - and re-run with")
        print("--logs-network/--logs-subnetwork; this skill never creates a network")
        return False
    if subnetwork:
        subnet_name, subnet_region = subnetwork, None
        if subnetwork.startswith("regions/"):
            parts = subnetwork.split("/")
            if len(parts) != 4 or parts[2] != "subnetworks" or not parts[3]:
                print("--logs-subnetwork %r must be a subnet name, regions/<REGION>/subnetworks/<NAME>," % subnetwork)
                print("or a Shared VPC subnet's full URL")
                return False
            subnet_region, subnet_name = parts[1].lower(), parts[3]
        if region and subnet_region and subnet_region != region.lower():
            print("subnet %s is in %s but the pipeline runs in %s - pick a subnet in %s" % (
                subnet_name, subnet_region, region, region))
            return False
        wanted_region = (subnet_region or (region or "").lower())
        matches = [s for s in subnets
                   if s["name"] == subnet_name and (not wanted_region or s["region"] == wanted_region)]
        if not matches:
            in_region = [s for s in subnets if not wanted_region or s["region"] == wanted_region]
            print("subnet %s does not exist in %s%s - pick one of:%s" % (
                subnet_name, project,
                " in %s" % wanted_region if wanted_region else "",
                "".join("\n  %s (%s)" % (s["name"], s["network"]) for s in in_region) or "\n  none"))
            if not in_region:
                print("no subnet exists there at all - this skill never creates one: have the")
                print("user create a subnet outside this skill (or point at a Shared VPC subnet")
                print("URL), or pick a different region or pipeline host")
            return False
        subnet = matches[0]
        if network and subnet["network"] != network:
            print("--logs-network %s does not match subnet %s's network %s - pass the subnet's" % (
                network, subnet_name, subnet["network"]))
            print("own network, or drop --logs-network")
            return False
        print("pipeline host %s runs the workers on network %s, subnet %s (%s)" % (
            project, subnet["network"], subnet["name"], subnet["region"]))
        return True
    network_regions = {name: sorted({s["region"] for s in subnets if s["network"] == name})
                       for name in names}
    if region and region.lower() not in network_regions.get(chosen_network, []):
        in_region = [s for s in subnets if s["region"] == region.lower()]
        network_regions_text = ", ".join(network_regions.get(chosen_network, [])) or "none"
        print("host project %s's %s network has no subnet in %s (its regions: %s)" % (
            project, "`default`" if not network else repr(network), region, network_regions_text))
        if in_region:
            print("ask the user to pick one of the region's subnets and re-run with")
            print("--logs-network <NETWORK> --logs-subnetwork regions/%s/subnetworks/<NAME>:" % region)
            for subnet in in_region:
                print("  %s (%s)" % (subnet["name"], subnet["network"]))
        else:
            elsewhere = sorted({s["region"] for s in subnets})
            print("no subnet exists in %s in %s - this skill never creates networks or subnets:" % (region, project))
            if elsewhere:
                print("pick a --logs-region with one (%s), have the user create a subnet outside" % ", ".join(elsewhere))
                print("this skill (or point at a Shared VPC subnet's full URL), or pick a")
            else:
                print("have the user create a subnet outside this skill (or point at a Shared VPC")
                print("subnet's full URL), or pick a")
            print("different pipeline host, or proceed metrics-only and add logs later")
        return False
    print("pipeline host %s has the %s network the quickstart runs on" % (
        project, "`default`" if not network else network))
    return True


def cmd_suggest_host(args):
    """Read-only, run BEFORE the host-project question: which of the monitored projects can also
    host the log-forwarding pipeline, so the question can suggest them and the user picks one.
    The quickstart's Dataflow workers run on the network named `default` of the host project
    unless the user picks another of its networks (--logs-network / --logs-subnetwork), and
    terraform mode attaches them to a chosen subnet of any network - so a project qualifies in
    either mode when any of its networks carries a subnet. A network is never created."""
    projects = [p for p in (args.projects or "").split(",") if p]
    if not projects:
        die("suggest-host needs --projects p1,p2 - the monitored project ids")
    report = []
    for project in projects:
        if not PROJECT_RE.match(project):
            die("project %r is not a GCP project id" % project)
        networks = run_command(
            ["gcloud", "compute", "networks", "list", "--project", project, "--format=value(name)"],
            timeout=60,
        )
        if networks.returncode != 0:
            detail = (networks.stderr or networks.stdout or "").strip().splitlines()
            report.append({"project": project, "networks": None,
                           "error": detail[0] if detail else "gcloud networks list failed"})
            continue
        names = sorted(line.strip() for line in networks.stdout.splitlines() if line.strip())
        subnets = run_command(
            ["gcloud", "compute", "networks", "subnets", "list", "--project", project,
             "--format=json", "--quiet"],
            timeout=120,
        )
        regions = {}
        subnet_error = None
        if subnets.returncode != 0:
            detail = (subnets.stderr or subnets.stdout or "").strip().splitlines()
            subnet_error = detail[0] if detail else "gcloud compute networks subnets list failed"
        else:
            try:
                for subnet in json.loads(subnets.stdout or "[]"):
                    network = str(subnet.get("network") or "").rsplit("/", 1)[-1]
                    regions.setdefault(network, set()).add(
                        str(subnet.get("region") or "").rsplit("/", 1)[-1])
            except ValueError:
                subnet_error = "gcloud compute networks subnets list returned invalid JSON"
        network_regions = {name: sorted(regions.get(name, [])) for name in names}
        entry = {
            "project": project,
            "networks": network_regions,
            "pipeline": subnet_error is None and any(
                subnet_regions for subnet_regions in network_regions.values()),
        }
        if subnet_error is not None:
            entry["error"] = subnet_error
        report.append(entry)
    verdict = {
        "projects": report,
        "pipeline_hosts": [item["project"] for item in report if item.get("pipeline")],
    }
    print(json.dumps(verdict, indent=2, sort_keys=True))
    return 0


def load_discover():
    """discover.py loaded as a module, with the gcloud CLI's own credential as its token: the
    quickstart pyz provisions under that session, so scope discovery and permission probes must
    check the same identity, never ADC when the two differ."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("discover", DISCOVER)
    discover = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(discover)
    discover._TOKEN = discover._gcloud_cli_token()
    if not discover._TOKEN:
        die("the gcloud CLI has no usable access token; run `gcloud auth login` and re-run")
    return discover


def datadog_monitored_projects(creds):
    """The union of every registered account's accessible projects - the same source the pyz's
    scopes step reads for is_already_monitored. 404 is an org with no GCP accounts yet."""
    url = "https://api.%s/api/v2/integration/gcp/accounts" % creds["DD_SITE"]
    status, body = request("GET", url, headers=datadog_headers(creds))
    if status == 404:
        return set()
    if status != 200:
        die("GCP accounts listing returned HTTP %s - that is not 'none registered': %s" % (status, (body or "")[:300]))
    monitored = set()
    try:
        for account in json.loads(body).get("data", []):
            monitored.update(account.get("meta", {}).get("accessible_projects", []) or [])
    except ValueError:
        die("GCP accounts listing returned invalid JSON - do not assume 'none registered'")
    return monitored


def _selection_project(project, monitored):
    """One selections-payload project object, in the shape the pyz's Project model reads."""
    parent = project.get("parent", {}) if isinstance(project.get("parent"), dict) else {}
    return {
        "parent_id": parent.get("id", "") if parent.get("type") == "folder" else "",
        "id": project["projectId"],
        "name": project.get("displayName", "") or project["projectId"],
        "is_already_monitored": project["projectId"] in monitored,
        "resource_container_type": "project",
    }


def _selection_folder_tree(folder, children_of, projects_of, monitored, selected_roots):
    """One selections-payload folder object: the folder plus its descendant folders and projects
    nested in child_scopes, recursively - the pyz enables APIs on every descendant project and
    assigns the roles once at each folder level."""
    folder_id = folder["id"]
    child_scopes = [
        _selection_folder_tree(child, children_of, projects_of, monitored, selected_roots)
        for child in children_of.get(folder_id, [])
    ] + [
        _selection_project(project, monitored)
        for project in projects_of.get(folder_id, [])
    ]
    return {
        "parent_id": folder["parent_id"],
        "id": folder_id,
        "name": folder["name"],
        "child_scopes": child_scopes,
        "resource_container_type": "folder",
    }


def probe_selection_permissions(discover, kind, container_id, permissions):
    """One testIamPermissions call at the container - the same probe the pyz's own scopes step
    (and therefore the Datadog UI's filtered options) applies. Returns the missing permission
    names, [] when every one holds."""
    url = "https://cloudresourcemanager.googleapis.com/%s/%s:testIamPermissions" % (
        "v1/projects" if kind == "project" else "v2/folders", container_id
    )
    page = discover._http_json(url, method="POST", payload={"permissions": list(permissions)})
    granted = page.get("permissions") if isinstance(page, dict) else None
    granted = granted if isinstance(granted, list) else []
    return [name for name in permissions if name not in granted]


def build_selection_scopes(project_ids, folder_ids, creds, discover):
    """Build the selections payload's projects and folders from the discovery listing, verifying
    the per-container rights the quickstart needs before anything is POSTed.

    projects carries the standalone selected projects; folders carries the selected folders with
    their full descendant trees (projects inside them are the tree's child_scopes, never repeated
    in projects - the pyz walks descendants for API enablement and grants the roles at the folder).
    Every selected project, every project inside a selected folder, and every selected folder is
    probed with the same testIamPermissions set the pyz's scopes step filters on: the Datadog UI
    only ever offers containers that pass it, and a selection that fails it would die mid-run.
    Returns (projects, folders, all_filter_project_ids): the last is every selected project plus
    every project inside a selected folder, for the account's project_filter_configs.
    """
    monitored = datadog_monitored_projects(creds)
    listing = discover.list_projects()
    folders_listing = [
        {
            "id": str(folder.get("name", "")).rsplit("/", 1)[-1],
            "name": folder.get("displayName", ""),
            "parent_id": str(folder.get("parent", "")).rsplit("/", 1)[-1]
            if str(folder.get("parent", "")).startswith("folders/")
            else "",
        }
        for folder in discover.list_folders()
    ]
    children_of = {}
    for folder in folders_listing:
        if folder["parent_id"]:
            children_of.setdefault(folder["parent_id"], []).append(folder)
    projects_of = {}
    for project in listing:
        parent = project.get("parent", {}) if isinstance(project.get("parent"), dict) else {}
        if parent.get("type") == "folder":
            projects_of.setdefault(parent.get("id", ""), []).append(project)
    known_projects = {project["projectId"] for project in listing}
    unknown = [pid for pid in project_ids if pid not in known_projects]
    if unknown:
        die("project(s) %s not visible to the current credentials - re-run discovery and pick from what it lists" % ", ".join(unknown))
    known_folders = {folder["id"] for folder in folders_listing}
    unknown_folders = [fid for fid in folder_ids if fid not in known_folders]
    if unknown_folders:
        die("folder(s) %s not visible to the current credentials - re-run discovery and pick from what it lists" % ", ".join(unknown_folders))

    trees = [
        _selection_folder_tree(folder, children_of, projects_of, monitored, set(folder_ids))
        for folder in folders_listing
        if folder["id"] in set(folder_ids)
    ]
    inside_folders = set()

    def collect(node):
        for child in node.get("child_scopes", []):
            if child.get("resource_container_type") == "folder":
                collect(child)
            else:
                inside_folders.add(child["id"])

    for tree in trees:
        collect(tree)
    projects = [
        _selection_project(project, monitored)
        for project in listing
        if project["projectId"] in set(project_ids) and project["projectId"] not in inside_folders
    ]
    filter_ids = sorted(set(project_ids) | inside_folders)
    if len(filter_ids) > 15000:
        die("the selection covers %d projects - the account API accepts at most 15,000 project filters; narrow the scope" % len(filter_ids))
    missing = []

    def note(label, absent):
        if absent:
            missing.append("%s: %s" % (label, ", ".join(absent)))

    for project in projects:
        note("project %s" % project["id"],
             probe_selection_permissions(discover, "project", project["id"], QUICKSTART_PROJECT_PERMISSIONS))
    for tree in trees:
        note("folder %s" % tree["id"],
             probe_selection_permissions(discover, "folder", tree["id"], QUICKSTART_FOLDER_PERMISSIONS))
        stack = list(tree.get("child_scopes", []))
        while stack:
            child = stack.pop()
            stack.extend(child.get("child_scopes", []))
            if child.get("resource_container_type") == "project":
                note("project %s (inside folder %s)" % (child["id"], tree["id"]),
                     probe_selection_permissions(discover, "project", child["id"], QUICKSTART_PROJECT_PERMISSIONS))
    if missing:
        die("the credential lacks the setup rights for some of the selection (the Datadog UI's flow only offers containers that pass this probe):\n  " + "\n  ".join(missing))
    return projects, trees, filter_ids


def precheck_step(creds, host_project, tf_dir, sa_id):
    """tf.py precheck: reconcile local state, Datadog's registrations, and the service account.

    Returns the parsed JSON verdict dict, or None on a hard failure (already relayed).
    """
    arguments = ["precheck", "--host-project", host_project, "--dir", tf_dir]
    if sa_id:
        arguments += ["--sa-id", sa_id]
    code, stdout = run_helper(TF, arguments, helper_environment(creds), capture_stdout=True)
    if code != 0:
        return None
    verdict = parse_helper_json(stdout)
    if verdict:
        return verdict
    print("precheck produced no JSON verdict - do not assume 'nothing exists'")
    return None


def run_quickstart(creds, host_project, project_ids, folder_ids, sa_id, logs_config=None):
    """Assemble the selections payload - the same shape the Datadog UI posts when the user picks
    projects and toggles logs/metrics in the onboarding flow (web-ui buildSelectionMetadata, in
    the snake_case the wire carries) - POST it into a fresh Datadog workflow, and run the pyz
    under the user's gcloud session. The pyz creates or adopts the service account, binds
    Datadog's delegate principal, enables the APIs, grants the monitoring roles, registers the
    account, and - when logs_config is set - deploys the log-forwarding pipeline, reporting every
    step to the workflow (and to stdout). The delegate fetch happens inside the pyz; nothing is
    provisioned from this process."""
    discover = load_discover()
    projects, folders, filter_ids = build_selection_scopes(project_ids, folder_ids, creds, discover)
    if host_project not in filter_ids:
        die(
            "the host project %s is not part of the selection - the quickstart creates the service account in a "
            "monitored project (the Datadog UI's 'Default project' is chosen from it, and the service account gets "
            "its roles/browser grant there); monitor it too, or use --mode terraform for a host outside the scope" % host_project
        )
    selections = {
        "default_project_id": host_project,
        "service_account_id": sa_id,
        "projects": projects,
        "folders": folders,
        "integration_configuration": {
            "metric_namespace_configs": QUICKSTART_METRIC_NAMESPACE_CONFIGS,
            "monitored_resource_configs": [],
            "account_tags": [],
            "resource_collection_enabled": True,
            "automute": True,
            "region_filter_configs": [],
            "is_global_location_enabled": True,
            "is_org_folder_resource_collection_enabled": False,
            "project_filter_configs": [{"type": "project_id", "filters": filter_ids}],
        },
        "product_requirements": {"required_roles": [], "required_apis": []},
    }
    if logs_config is not None:
        selections["logs_forwarding_configuration"] = logs_config
    workflow_id = str(uuid.uuid4())
    print("workflow_id=%s" % workflow_id)
    status, body = post_workflow_selections(creds["DD_SITE"], creds, QUICKSTART_WORKFLOW_TYPE, workflow_id, selections)
    if status is None or status >= 300:
        die("workflow POST failed (HTTP %s): %s" % (status, (body or "")[:300]))
    return run_quickstart_pyz(QUICKSTART_PYZ_URL, QUICKSTART_PYZ_REF, creds["DD_SITE"], creds, workflow_id)


def run_quickstart_logs(creds, host_project, project_ids, folder_ids, logs_config):
    """The logs-only quickstart: the same selections POST + pyz run against the
    gcp-log-forwarding-setup workflow, for an account that is already registered (the resume
    path when the user adds log forwarding to an existing integration - the integration pyz
    cannot re-run against a registered account, it would create a duplicate). The pyz creates
    the DEDICATED Dataflow service account (export-logs-to-datadog-sa) in the pipeline host
    project - the integration's own host, or the --logs-host-project the user picked for it -
    and deploys the pipeline, the sinks, and the secret; the existing registration is untouched."""
    discover = load_discover()
    projects, folders, _ = build_selection_scopes(project_ids, folder_ids, creds, discover)
    selections = {
        "default_project_id": host_project,
        "projects": projects,
        "folders": folders,
        "region": logs_config["region"],
        "inclusion_filter": logs_config["inclusion_filter"],
        "exclusion_filters": logs_config["exclusion_filters"],
        "dataflow_configuration": logs_config["dataflow_configuration"],
    }
    workflow_id = str(uuid.uuid4())
    print("logs workflow_id=%s" % workflow_id)
    status, body = post_workflow_selections(creds["DD_SITE"], creds, QUICKSTART_LOGS_WORKFLOW_TYPE, workflow_id, selections)
    if status is None or status >= 300:
        die("logs workflow POST failed (HTTP %s): %s" % (status, (body or "")[:300]))
    return run_quickstart_pyz(QUICKSTART_LOGS_PYZ_URL, QUICKSTART_LOGS_PYZ_REF, creds["DD_SITE"], creds, workflow_id)


def quickstart_setup(args, creds, project_ids, folder_ids):
    """The whole quickstart flow: keys, gcloud CLI session, the duplicate check, then selections
    POST + pyz. No Terraform CLI, no local state, no state backend - the pyz's dedicated logs API
    key goes to Secret Manager straight from the Datadog API, never into any Terraform state."""
    terraform_only = [
        "--" + flag for flag, value in (
            ("logs-ip-configuration", args.logs_ip_configuration),
            ("logs-projects", args.logs_projects),
            ("logs-folders", args.logs_folders),
            ("backend-bucket", args.backend_bucket),
            ("backend-prefix", args.backend_prefix),
        ) if value
    ]
    if terraform_only:
        die("%s only apply to --mode terraform (the quickstart pyz forwards logs from the whole monitored selection, sets no worker IP configuration, and writes no Terraform state)" % ", ".join(terraform_only))
    logs_config = None
    if args.enable_log_forwarding:
        if not args.logs_region:
            die("--logs-region is required with --enable-log-forwarding (the GCP region hosting the Dataflow pipeline, e.g. us-central1)")
        exclusion_filters = []
        for entry in args.logs_exclusion_filter or []:
            if "=" not in entry:
                die("exclusion filter %r must be NAME=FILTER" % entry)
            name, _, filter_text = entry.partition("=")
            exclusion_filters.append({"name": name, "filter": filter_text})
        dataflow_configuration = dict(QUICKSTART_DATAFLOW_CONFIGURATION)
        if args.logs_network:
            dataflow_configuration["network"] = args.logs_network
        if args.logs_subnetwork:
            dataflow_configuration["subnetwork"] = args.logs_subnetwork
        logs_config = {
            "region": args.logs_region,
            "inclusion_filter": args.logs_inclusion_filter or "",
            "exclusion_filters": exclusion_filters,
            "dataflow_configuration": dataflow_configuration,
        }

    print()
    print("== gcloud ==")
    if not gcloud_cli_authenticated():
        return 1

    if logs_config is not None:
        pipeline_host = args.logs_host_project or args.host_project
        print()
        print("== logs network ==")
        if not check_pipeline_host(pipeline_host, logs_config["region"],
                                   args.logs_network, args.logs_subnetwork):
            return 1

    print()
    print("== existing ==")
    verdict = precheck_step(creds, args.host_project, args.dir or DEFAULT_TF_DIR, args.sa_id)
    if verdict is None:
        return 1
    action = verdict.get("action", "")
    print("action: %s" % action)
    print(verdict.get("message", ""))

    already_registered = action in ("import_needed", "update_in_place")

    print()
    print("== enable apis ==")
    if not already_registered:
        if not ensure_apis_enabled(args.host_project, QUICKSTART_HOST_APIS):
            return 1
    if logs_config is not None:
        pipeline_host = args.logs_host_project or args.host_project
        if not ensure_apis_enabled(pipeline_host, QUICKSTART_LOG_FORWARDING_APIS):
            return 1

    if already_registered:
        if not args.enable_log_forwarding:
            print("the host project is already integrated with Datadog - nothing to set up, and running")
            print("the quickstart would create a duplicate registration. Check health with verify")
            return EXIT_EXISTS
        print()
        print("== quickstart log forwarding (the account is already registered - the registration stays untouched) ==")
        rc = run_quickstart_logs(
            creds,
            args.logs_host_project or args.host_project,
            project_ids,
            folder_ids,
            logs_config,
        )
        if rc != 0:
            print("log-forwarding quickstart pyz exited %d - fix the error above and re-run; the registration is left untouched" % rc)
            return rc
        print()
        print("== done ==")
        print("log forwarding deployed. Run `verify --email %s --logs --logs-projects %s --site %s` to confirm." % (
            "%s@%s.iam.gserviceaccount.com" % (args.sa_id or "datadog-integration", args.host_project),
            ",".join(project_ids) if project_ids else args.host_project,
            creds["DD_SITE"],
        ))
        return 0
    if action == "partial_rollback":
        print("a previous Terraform run left integration resources in local state - resolve that")
        print("first (its plan re-creates the registration); the quickstart must not adopt resources")
        print("another tool manages")
        return 1
    if action == "sa_collision":
        print("note: the service account already exists and is NOT registered - the quickstart")
        print("adopts it as-is and registers it with Datadog")

    print()
    print("== quickstart ==")
    if args.logs_host_project:
        die("--logs-host-project is for an already-registered account's log pipeline - a fresh setup hosts it in --host-project %s (which the selection monitors)" % args.host_project)
    rc = run_quickstart(
        creds,
        args.host_project,
        project_ids,
        folder_ids,
        args.sa_id or "datadog-integration",
        logs_config,
    )
    if rc != 0:
        print("quickstart pyz exited %d - fix the error above (gcloud login, missing permission, workflow state) and re-run" % rc)
        return rc
    sa_email = "%s@%s.iam.gserviceaccount.com" % (args.sa_id or "datadog-integration", args.host_project)
    print()
    print("== done ==")
    print("quickstart complete - the integration is registered with Datadog. Run `verify --email %s%s --site %s` to confirm." % (
        sa_email,
        " --logs --logs-projects %s" % ",".join(project_ids) if args.enable_log_forwarding and project_ids else "",
        creds["DD_SITE"],
    ))
    return 0


def cmd_setup(args):
    if not PROJECT_RE.match(args.host_project or ""):
        die("host project %r is not a GCP project id" % args.host_project)
    mode = (getattr(args, "mode", None) or "quickstart").lower()
    if mode != "quickstart" and getattr(args, "logs_network", ""):
        die("--logs-network is quickstart-only - terraform mode derives the network from --logs-subnetwork")
    project_ids = [p for p in (args.projects or "").split(",") if p]
    folder_ids = [f for f in (args.folders or "").split(",") if f]
    tf_dir = args.dir or DEFAULT_TF_DIR

    print("== keys ==")
    creds = load_credentials(args.site)
    if cmd_preflight(argparse.Namespace(site=args.site)) != 0:
        return 1

    if mode == "quickstart":
        return quickstart_setup(args, creds, project_ids, folder_ids)

    print()
    print("== credentials ==")
    if not console_gate(args.console_ready):
        return EXIT_CONSOLE
    code = subprocess.run(
        [sys.executable, "-I", "-B", str(GCP_SETUP), "--project", args.host_project]
    ).returncode
    if code != 0:
        print("credentials step stopped (exit %s) - relay its output above; it says what to do next" % code)
        return code

    print()
    print("== delegate ==")
    email = fetch_delegate(creds)
    if email is None:
        return 1
    print("delegate: %s" % email)

    print()
    print("== existing ==")
    verdict = precheck_step(creds, args.host_project, tf_dir, args.sa_id)
    if verdict is None:
        return 1
    action = verdict.get("action", "")
    print("action: %s" % action)
    print(verdict.get("message", ""))
    if action == "import_needed":
        datadog = verdict.get("datadog", {})
        print("the project is already integrated with Datadog - nothing to set up, and applying would")
        print("duplicate or fight whatever manages it. Check health with verify; the registration's")
        print("config_id is %s" % datadog.get("config_id", "(see the precheck output above)"))
        return EXIT_EXISTS
    if action not in ("clean_install", "update_in_place", "partial_rollback"):
        return 1

    print()
    print("== generate ==")
    arguments = [
        "gen",
        "--site", creds["DD_SITE"],
        "--host-project", args.host_project,
        "--principal", email,
        "--dir", tf_dir,
    ]
    if args.projects:
        arguments += ["--projects", args.projects]
    if args.folders:
        arguments += ["--folders", args.folders]
    if args.sa_id:
        arguments += ["--sa-id", args.sa_id]
    if args.allow_empty_projects:
        arguments += ["--allow-empty-projects"]
    if args.enable_log_forwarding:
        # the privilege gate, before anything is generated: which projects qualify to host the
        # pipeline, whether every forward-from scope can carry its sink, whether a pipeline
        # already exists, and whether the scopes overlap. Missing rights are a stop, not a
        # guess - the agent should have skipped logs at question time and proceeded metrics-only.
        logs_projects = args.logs_projects or args.projects
        logs_folders = args.logs_folders or args.folders
        host_candidates = ",".join(
            dict.fromkeys(filter(None, [args.host_project] + (args.logs_host_project or "").split(",")))
        )
        logs_host = args.logs_host_project or args.host_project
        rights_code, rights_stdout = run_helper(
            LOGS,
            [
                "check-rights",
                "--host-candidates", host_candidates or logs_host,
                "--sink-projects", logs_projects or "",
                "--sink-folders", logs_folders or "",
            ],
            helper_environment(creds),
            capture_stdout=True,
        )
        if rights_code != 0:
            print(rights_stdout)
            print("log-forwarding rights are missing (above) - skip logs: proceed metrics-only, ask")
            print("for the rights, and re-run with --enable-log-forwarding once they are granted")
            return 1
        rights_verdict = parse_helper_json(rights_stdout)
        suggested = rights_verdict.get("suggested_host_project")
        if suggested and suggested != logs_host:
            print("note: %s qualifies to host the pipeline; consider --logs-host-project %s" % (suggested, suggested))
        pipeline_code, pipeline_stdout = run_helper(
            LOGS,
            ["detect-pipeline", "--project", logs_host, "--region", args.logs_region],
            helper_environment(creds),
            capture_stdout=True,
        )
        pipeline_verdict = parse_helper_json(pipeline_stdout)
        if pipeline_verdict.get("verdict") == "existing":
            print(pipeline_stdout)
            print("a log-forwarding pipeline already exists in %s - do not generate a" % logs_host)
            print("second one; keep it, or remove it by hand first, never overwrite silently")
            return 1
        overlap_code, overlap_stdout = run_helper(
            LOGS,
            ["check-overlap", "--projects", logs_projects or "", "--folders", logs_folders or ""],
            helper_environment(creds),
            capture_stdout=True,
        )
        if overlap_code == 0:
            print("log-forwarding scopes checked: no overlap between projects and folders")
        else:
            print(overlap_stdout)
            print("log-forwarding scopes overlap (above) - drop the inner project/folder and re-run")
            return 1
        if not (args.logs_subnetwork or "").startswith("http"):
            net_arguments = ["network-check", "--project", logs_host, "--region", args.logs_region]
            if args.logs_subnetwork:
                net_arguments += ["--subnetwork", args.logs_subnetwork]
            net_code, net_stdout = run_helper(
                LOGS,
                net_arguments,
                helper_environment(creds),
                capture_stdout=True,
            )
            net_verdict = parse_helper_json(net_stdout).get("verdict")
            if net_verdict in ("no_subnets", "subnet_not_found"):
                print(net_stdout)
                if net_verdict == "no_subnets":
                    print("no subnet exists in %s in %s - stop: this skill never creates" % (args.logs_region, logs_host))
                    print("networks; create a subnet outside this skill (or point at a Shared")
                    print("VPC subnet), then re-run, or proceed metrics-only and add logs later")
                else:
                    print("the named subnet does not exist in %s in %s - stop: pick a" % (args.logs_region, logs_host))
                    print("listed subnet (or pass a Shared VPC subnet's full URL), then re-run")
                return 1
        arguments += ["--enable-log-forwarding"]
        for flag, value in (
            ("--logs-region", args.logs_region),
            ("--logs-host-project", args.logs_host_project),
            ("--logs-projects", args.logs_projects),
            ("--logs-folders", args.logs_folders),
            ("--logs-subnetwork", args.logs_subnetwork),
            ("--logs-ip-configuration", args.logs_ip_configuration),
            ("--logs-inclusion-filter", args.logs_inclusion_filter),
            ("--backend-bucket", args.backend_bucket),
            ("--backend-prefix", args.backend_prefix),
        ):
            if value:
                arguments += [flag, value]
        for entry in args.logs_exclusion_filter or []:
            arguments += ["--logs-exclusion-filter", entry]
    if args.force:
        arguments += ["--force"]
    code, _ = run_helper(TF, arguments, helper_environment(creds))
    if code == 2:
        print("%s/main.tf already exists - re-run with --force only after reviewing what it replaces" % tf_dir)
        return 2
    if code != 0:
        return code

    print()
    print("== init ==")
    if not shutil.which("terraform"):
        die("MISSING terraform - https://developer.hashicorp.com/terraform/install")
    init = subprocess.run(
        ["terraform", "-chdir=%s" % tf_dir, "init", "-input=false"],
        env=helper_environment(creds, terraform=True),
    )
    if init.returncode != 0:
        print("terraform init failed - resolve the error above, then re-run")
        return 1

    print()
    print("== plan ==")
    return cmd_plan(argparse.Namespace(site=creds["DD_SITE"], dir=tf_dir))


def cmd_generate(args):
    creds = load_credentials(args.site)
    require_keys(creds)
    if not PROJECT_RE.match(args.host_project or ""):
        die("host project %r is not a GCP project id" % args.host_project)
    if not PRINCIPAL_RE.match(args.principal or ""):
        die("--principal %r is not a delegate service-account email (fetch one with the delegate subcommand)" % args.principal)
    arguments = [
        "gen",
        "--site", creds["DD_SITE"],
        "--host-project", args.host_project,
        "--principal", args.principal,
        "--dir", args.dir or DEFAULT_TF_DIR,
    ]
    if args.projects:
        arguments += ["--projects", args.projects]
    if args.folders:
        arguments += ["--folders", args.folders]
    if args.sa_id:
        arguments += ["--sa-id", args.sa_id]
    if args.allow_empty_projects:
        arguments += ["--allow-empty-projects"]
    if args.enable_log_forwarding:
        arguments += ["--enable-log-forwarding"]
        for flag, value in (
            ("--logs-region", args.logs_region),
            ("--logs-host-project", args.logs_host_project),
            ("--logs-projects", args.logs_projects),
            ("--logs-folders", args.logs_folders),
            ("--logs-subnetwork", args.logs_subnetwork),
            ("--logs-ip-configuration", args.logs_ip_configuration),
            ("--logs-inclusion-filter", args.logs_inclusion_filter),
            ("--backend-bucket", args.backend_bucket),
            ("--backend-prefix", args.backend_prefix),
        ):
            if value:
                arguments += [flag, value]
        for entry in args.logs_exclusion_filter or []:
            arguments += ["--logs-exclusion-filter", entry]
    if args.force:
        arguments += ["--force"]
    return run_helper(TF, arguments, helper_environment(creds))[0]


def terraform_environment(site):
    creds = load_credentials(site)
    require_keys(creds)
    return creds, helper_environment(creds, terraform=True)


def cmd_plan(args):
    tf_dir = args.dir or DEFAULT_TF_DIR
    Path(tf_dir, "tfplan").unlink(missing_ok=True)  # a stale plan must not survive a new one
    if not shutil.which("terraform"):
        die("MISSING terraform - https://developer.hashicorp.com/terraform/install")
    creds, env = terraform_environment(args.site)
    print("terraform plan -out=tfplan in %s (DD_SITE=%s, keys from the loader, umask 077)" % (tf_dir, creds["DD_SITE"]))
    os.umask(0o077)
    result = subprocess.run(["terraform", "-chdir=%s" % tf_dir, "plan", "-out=tfplan"], env=env)
    if result.returncode != 0:
        die("terraform plan FAILED - do not proceed to apply")
    print("plan saved to %s/tfplan - show it to the user and wait for explicit confirmation before apply" % tf_dir)
    return 0


def cmd_apply(args):
    tf_dir = args.dir or DEFAULT_TF_DIR
    if not Path(tf_dir, "tfplan").is_file():
        die("no %s/tfplan saved plan - run the plan subcommand first; never apply an unreviewed plan" % tf_dir)
    if not shutil.which("terraform"):
        die("MISSING terraform - https://developer.hashicorp.com/terraform/install")
    creds, env = terraform_environment(args.site)
    print("terraform apply tfplan in %s (DD_SITE=%s, keys from the loader)" % (tf_dir, creds["DD_SITE"]))
    try:
        result = subprocess.run(["terraform", "-chdir=%s" % tf_dir, "apply", "tfplan"], env=env)
    finally:
        Path(tf_dir, "tfplan").unlink(missing_ok=True)  # the plan file goes away on every exit path
    if result.returncode != 0:
        die("terraform apply FAILED - do NOT verify or report success")
    print("apply complete")
    return 0


def cmd_verify(args):
    creds = load_credentials(args.site)
    require_keys(creds)
    arguments = ["account"]
    if args.email:
        arguments += ["--email", args.email]
    else:
        if not PROJECT_RE.match(args.host_project or ""):
            die("pass --email, or --host-project (a GCP project id)")
        arguments += ["--host-project", args.host_project]
        if args.sa_id:
            arguments += ["--sa-id", args.sa_id]
    code = run_helper(VERIFY, arguments, helper_environment(creds))[0]
    if code != 0:
        return code
    if getattr(args, "logs", False):
        logs_projects = args.logs_projects or args.host_project
        if not all(PROJECT_RE.match(p) for p in logs_projects.split(",") if p):
            die("--logs needs --logs-projects (the monitored project ids) after --logs")
        logs_code, stdout = run_helper(
            VERIFY,
            ["logs-events", "--projects", logs_projects, "--since", args.since or "60m"],
            helper_environment(creds),
            capture_stdout=True,
        )
        if logs_code != 0:
            return 1
        verdict = parse_helper_json(stdout)
        state = verdict.get("verdict")
        if state == "flowing":
            print("log forwarding verified: GCP logs are arriving in Datadog -", end="")
            print(" " + "; ".join("%s: %s event(s)" % (r["project"], r["events"]) for r in verdict.get("projects", [])))
        elif state == "not_yet":
            print("no GCP logs from the monitored projects in Datadog yet - the pipeline forwards")
            print("WARNING-and-above by default, so a quiet project forwards nothing; wait for")
            print("log activity or re-run with a wider --since")
        elif not verdict:
            print("the logs check produced no verdict - re-run verify --logs")
            return 1
        else:
            print("the logs check failed (verdict %s)" % state)
            for note in verdict.get("notes", []):
                print("  %s" % note)
            return 1
    return 0


def cmd_check_logs_network(args):
    """Where the Dataflow workers can run, as one read-only verdict (drive-by of
    scripts/logs.py network-check): the chosen subnet - or, without one, the `default`
    network's subnet in the region - named explicitly, the external-IP org policy, and -
    when external IPs are forbidden - Private Google Access and NAT coverage. The verdict
    names the exact --logs-* values."""
    if not PROJECT_RE.match(args.logs_host_project or ""):
        die("--logs-host-project %r is not a GCP project id" % args.logs_host_project)
    if not args.logs_region:
        die("--logs-region is required (the GCP region for the Dataflow job, e.g. us-central1)")
    arguments = ["network-check", "--project", args.logs_host_project, "--region", args.logs_region]
    if args.logs_subnetwork:
        arguments += ["--subnetwork", args.logs_subnetwork]
    return run_helper(LOGS, arguments, os.environ.copy())[0]


def cmd_suggest_logs(args):
    """The read-only answers the log-forwarding questions need, gathered BEFORE they are asked
    (drive-by of scripts/logs.py suggest): which candidate projects qualify to host the
    pipeline - the control-plane role, since one host project forwards logs from many projects
    and folders - whether the forward-from scopes can carry their sinks, whether a pipeline
    already exists, where the workers can run, and whether the scopes overlap. The verdict
    names the skip condition: on missing rights the flow proceeds metrics-only and logs are
    added by re-running with --enable-log-forwarding once the rights are granted."""
    if not PROJECT_RE.match(args.host_project or ""):
        die("--host-project %r is not a GCP project id" % args.host_project)
    if not args.logs_region:
        die("--logs-region is required (it is derived from the chosen subnet - run suggest-logs-subnet first)")
    arguments = [
        "suggest",
        "--host-project", args.host_project,
        "--region", args.logs_region,
        "--projects", args.projects or "",
        "--folders", args.folders or "",
    ]
    if args.logs_subnetwork:
        arguments += ["--subnetwork", args.logs_subnetwork]
    return run_helper(LOGS, arguments, os.environ.copy())[0]


def cmd_suggest_logs_subnet(args):
    """The subnet suggestion, probed read-only BEFORE the subnet question (drive-by of
    scripts/logs.py suggest-subnet). The host project is already settled (Phase 1) and the
    pipeline runs in it, so this probes the host project only: its pipeline-host rights and
    its subnets across all regions - workers can only attach to one of its subnets (or a
    Shared VPC subnet from elsewhere). The forward-from projects feed the instance-count
    tiebreak (where the logs are generated). Missing rights or no subnet on the host is the
    stop with the metrics-only ask; the chosen subnet's region IS the pipeline region,
    derived from the choice rather than asked."""
    if not PROJECT_RE.match(args.host_project or ""):
        die("--host-project %r is not a GCP project id" % args.host_project)
    return run_helper(
        LOGS,
        [
            "suggest-subnet",
            "--host-project", args.host_project,
            "--projects", args.projects or "",
        ],
        os.environ.copy(),
    )[0]


def cmd_setup_backend(args):
    """Create the encrypted GCS bucket for Terraform state and print the flag values for the
    generate step. Required before any apply whose state will hold the log-forwarding
    dedicated API key: a local terraform.tfstate would hold that key as plaintext on disk.
    Enables the storage API in the host project if needed (idempotent), then creates the
    bucket with public access prevented and uniform bucket-level access."""
    if not PROJECT_RE.match(args.host_project or ""):
        die("host project %r is not a GCP project id" % args.host_project)
    import importlib.util

    spec = importlib.util.spec_from_file_location("discover", DISCOVER)
    discover = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(discover)
    try:
        discover._TOKEN = discover.resolve_token()
    except Exception as error:  # noqa: BLE001 - discover's message names the fixes
        print("could not resolve Google credentials:")
        print("  %s" % error)
        return 1
    call = discover._http_json

    project, region = args.host_project, args.region
    print("== storage API ==")
    try:
        operation = call(
            "https://serviceusage.googleapis.com/v1/projects/%s/services/storage.googleapis.com:enable"
            % project,
            method="POST",
            payload={},
        )
    except Exception as error:  # noqa: BLE001
        print("enabling the storage API failed - surface this, do not work around it:")
        print("  %s" % error)
        return 1
    deadline = time.time() + 120
    while not operation.get("done") and time.time() < deadline:
        name = operation.get("name", "")
        if not name:
            break
        time.sleep(3)
        try:
            operation = call("https://serviceusage.googleapis.com/v1/%s" % name)
        except Exception:  # noqa: BLE001 - the poll is best-effort; creation will fail loudly
            break
    print("storage API enabled (or already enabled)")

    print()
    print("== state bucket ==")
    bucket_name = args.bucket_name or "dd-tfstate-%s-%s" % (project, "%06d" % (int(time.time()) % 1000000))
    body = {
        "name": bucket_name,
        "location": region,
        "storageClass": "STANDARD",
        "iamConfiguration": {
            "publicAccessPrevention": "enforced",
            "uniformBucketLevelAccess": {"enabled": True},
        },
    }
    try:
        call(
            "https://storage.googleapis.com/storage/v1/b?project=%s" % project,
            method="POST",
            payload=body,
        )
    except Exception as error:  # noqa: BLE001
        text = str(error)
        if "409" in text:
            print("bucket name %s is taken - re-run with --bucket-name <another>" % bucket_name)
        else:
            print("creating the state bucket failed - surface this, do not work around it:")
            print("  %s" % text)
        return 1
    print("created: %s (region %s, public access prevented, uniform bucket-level access)" % (bucket_name, region))
    print()
    print("pass these to the setup/generate step:")
    print("  --backend-bucket %s --backend-prefix dd-gcp-integration" % bucket_name)
    return 0


def series_name(series):
    """Label a series by its grouping tag (instance_name) when one is present - the
    metric's display name is shared by every instance in the response, so returning it
    before looking at the scope makes two instances' sparklines indistinguishable."""
    values = [str(series.get(key, "")) for key in ("display_name", "scope")]
    for value in values:
        match = re.search(r"(?:^|[: ])instance_name:([^, ]+)", value)
        if match:
            return match.group(1)
    for value in values:
        if value:
            return value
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
    query = args.query or "avg:%s{project_id:%s} by {instance_name}" % (DEFAULT_METRIC, args.project)
    now = int(time.time())
    status, body = request(
        "GET",
        "https://api.%s/api/v1/query?from=%d&to=%d&query=%s" % (site, now - METRICS_WINDOW, now, urllib.parse.quote(query)),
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
    if payload.get("status") == "error":
        print("metric query returned an error status - that is NOT 'metrics still propagating':")
        print(payload.get("error") or body)
        return 1
    series = payload.get("series") if isinstance(payload, dict) else None
    if not isinstance(series, list):
        print("metrics response has no series list - that is NOT 'metrics still propagating':")
        print(body[:400])
        return 1
    if not series:
        print("no series yet - metrics are still propagating; GCP metrics typically arrive within 5-10 minutes")
        print("Metrics Explorer: %s/metric/explorer?exp_metric=%s" % (app_base(site), DEFAULT_METRIC))
        return 0
    ranked = []
    for item in series:
        points = [(p[0], p[1]) for p in (item.get("pointlist") or []) if len(p) >= 2]
        values = [v for _, v in points if v is not None]
        if values:
            ranked.append((sum(values) / len(values), series_name(item), points))
    ranked.sort(key=lambda row: (-row[0], row[1]))
    print("query: %s (last 15 minutes)" % query)
    for average, name, points in ranked[:3]:
        values = [v for _, v in points if v is not None]
        print(
            "  %-30s avg %s%%  min %s%%  max %s%%  %s"
            % (name, "%g" % average, "%g" % min(values), "%g" % max(values), sparkline(points))
        )
    return 0


# ---------------------------------------------------------------- entry point


def build_parser():
    parser = argparse.ArgumentParser(prog="gcp.py", description="Datadog GCP integration helpers")
    sub = parser.add_subparsers(dest="command", required=True)

    def add_log_arguments(target):
        target.add_argument("--enable-log-forwarding", action="store_true", dest="enable_log_forwarding",
                            help="deploy the Dataflow log-forwarding pipeline (Google's Cloud_PubSub_to_Datadog "
                                 "template) in the same onboarding - quickstart: the pyz deploys it and its dedicated "
                                 "API key goes to Secret Manager, never into Terraform state; terraform: the dedicated "
                                 "API key it creates IS recorded in state")
        target.add_argument("--logs-region", default="", dest="logs_region",
                            help="GCP region for the Dataflow job and staging bucket (required with --enable-log-forwarding)")
        target.add_argument("--logs-host-project", default="", dest="logs_host_project",
                            help="project hosting the log pipeline when it differs from the integration host - quickstart resume only (pick its network/subnet with --logs-network/--logs-subnetwork when it has no `default` network); terraform mode probes its rights like any candidate")
        target.add_argument("--logs-projects", default="", dest="logs_projects",
                            help="comma-separated projects to forward logs from (terraform mode only; the quickstart forwards from the whole monitored scope)")
        target.add_argument("--logs-folders", default="", dest="logs_folders",
                            help="comma-separated folders to forward logs from (terraform mode only; the quickstart forwards from the whole monitored scope)")
        target.add_argument("--logs-subnetwork", default="", dest="logs_subnetwork",
                            help="worker subnetwork from check-logs-network, e.g. regions/us-central1/subnetworks/default or a Shared VPC subnet's full URL - terraform: required with --enable-log-forwarding; quickstart: the user's pick, passed to the Dataflow job together with --logs-network when the host project has no `default` network")
        target.add_argument("--logs-ip-configuration", default="", dest="logs_ip_configuration",
                            help="WORKER_IP_PRIVATE when the org policy forbids external IPs (terraform mode only; the pyz does not set it)")
        target.add_argument("--logs-inclusion-filter", default="", dest="logs_inclusion_filter",
                            help="Cloud Logging filter applied to every sink (empty forwards everything)")
        target.add_argument("--logs-exclusion-filter", action="append", default=[], dest="logs_exclusion_filter",
                            metavar="NAME=FILTER", help="named exclusion filter (repeatable), e.g. exclude-debug=severity=DEBUG")
        target.add_argument("--backend-bucket", default="", dest="backend_bucket",
                            help="GCS bucket for encrypted remote state (terraform mode only, required with --enable-log-forwarding; setup-backend creates one)")
        target.add_argument("--backend-prefix", default="", dest="backend_prefix",
                            help="state object prefix inside the bucket (terraform mode only; default dd-gcp-integration)")

    pre = sub.add_parser("preflight", help="load and validate both DD keys, resolve APP_BASE, check tools")
    pre.add_argument("--site", help="DD_SITE override (else loaded, default datadoghq.com)")
    pre.set_defaults(func=cmd_preflight)

    setup_keys = sub.add_parser("setup-keys", help="create the DD key pair through the authenticated pup session (no browser)")
    setup_keys.add_argument("--site", help="DD_SITE override (else loaded, default datadoghq.com)")
    setup_keys.set_defaults(func=cmd_setup_keys)

    run = sub.add_parser("setup", help="the whole flow: quickstart mode (default) runs Datadog's gcp_integration_quickstart.pyz under the gcloud session; terraform mode runs keys, credentials, delegate, precheck, generate, init, plan")
    run.add_argument("--mode", choices=["quickstart", "terraform"], default="quickstart",
                     help="setup mode. quickstart (default, recommended): POST the selections to a Datadog workflow and run Datadog's gcp_integration_quickstart.pyz under the user's gcloud CLI session - service account, delegate binding, APIs, roles, registration, and (with --enable-log-forwarding) the Dataflow log pipeline, all in one run; no Terraform files, state, or CLI. terraform: render a Terraform project locally and stop at a saved plan")
    run.add_argument("--host-project", required=True, help="GCP project hosting the Datadog service account")
    run.add_argument("--projects", default="", help="comma-separated monitored project ids")
    run.add_argument("--folders", default="", help="comma-separated monitored folder ids")
    run.add_argument("--sa-id", help="service account id override (default datadog-integration)")
    run.add_argument("--dir", help="Terraform directory (default ./dd-gcp-integration)")
    run.add_argument("--site", help="DD_SITE override (else loaded, default datadoghq.com)")
    add_log_arguments(run)
    run.add_argument("--logs-network", default="", dest="logs_network",
                     help="network the quickstart's Dataflow workers attach to - the user's pick for a host project without a `default` network (passed to the job together with --logs-subnetwork); without it the pyz uses the host project's `default` network. Terraform mode derives the network from --logs-subnetwork, so the flag is refused there")
    run.add_argument("--allow-empty-projects", action="store_true", help="only for folders that genuinely contain no projects")
    run.add_argument("--force", action="store_true", help="overwrite an existing main.tf (review what it replaces first)")
    run.add_argument("--console-ready", action="store_true", help="the user confirmed they are signed in to the Google console - required to start the browser sign-in when no credentials exist")
    run.set_defaults(func=cmd_setup)

    sign = sub.add_parser("sign-in", help="establish Google credentials (gcp-setup.py; interactive when ADC is missing)")
    sign.add_argument("--project", help="expected host project, verified after the credential resolves")
    sign.add_argument("--timeout", type=int, help="seconds to bound the browser sign-in")
    sign.add_argument("--submit-code", help="feed gcloud's verification code to a detached sign-in")
    sign.add_argument("--console-ready", action="store_true", help="the user confirmed they are signed in to the Google console - required to start the browser sign-in")
    sign.add_argument("--cli", action="store_true", help="sign in the gcloud CLI itself (gcloud auth login) - the credential the quickstart pyz runs under; the URL is opened automatically and the code comes back with --submit-code")
    sign.set_defaults(func=cmd_sign_in)

    ig = sub.add_parser("install-gcloud", help="install the gcloud CLI via Google's apt repository (idempotent; sudo required)")
    ig.set_defaults(func=cmd_install_gcloud)

    disc = sub.add_parser("discover", help="list orgs / folders / projects (testIamPermissions-filtered), or expand folders")
    disc.add_argument("target", choices=["orgs", "folders", "projects", "expand-folders"])
    disc.add_argument("--scope", choices=["host", "monitored"], help="projects: host (default) or monitored permission checks")
    disc.add_argument("--permissions", help="projects: comma-separated permissions to require instead of the defaults")
    disc.add_argument("--folders", help="expand-folders: comma-separated folder ids")
    disc.set_defaults(func=cmd_discover)

    dele = sub.add_parser("delegate", help="fetch the org's Datadog delegate service-account email")
    dele.add_argument("--site", help="DD_SITE override")
    dele.set_defaults(func=cmd_delegate)

    gen = sub.add_parser("generate", help="render the Terraform configuration (the generate step alone)")
    gen.add_argument("--host-project", required=True)
    gen.add_argument("--principal", required=True, help="delegate email (fetch with the delegate subcommand)")
    gen.add_argument("--site", help="DD_SITE override")
    gen.add_argument("--projects", default="")
    gen.add_argument("--folders", default="")
    gen.add_argument("--sa-id")
    gen.add_argument("--dir", help="Terraform directory (default ./dd-gcp-integration)")
    add_log_arguments(gen)
    gen.add_argument("--allow-empty-projects", action="store_true")
    gen.add_argument("--force", action="store_true")
    gen.set_defaults(func=cmd_generate)

    plan = sub.add_parser("plan", help="terraform plan -out=tfplan with keys from the loader (umask 077)")
    plan.add_argument("--dir", help="Terraform directory (default ./dd-gcp-integration)")
    plan.add_argument("--site", help="DD_SITE override")
    plan.set_defaults(func=cmd_plan)

    app = sub.add_parser("apply", help="apply the saved plan; the plan file is removed on every exit path")
    app.add_argument("--dir", help="Terraform directory (default ./dd-gcp-integration)")
    app.add_argument("--site", help="DD_SITE override")
    app.set_defaults(func=cmd_apply)

    ver = sub.add_parser("verify", help="confirm the GCP service account is registered with Datadog; --logs also verifies GCP logs are arriving in Datadog")
    ver.add_argument("--host-project", help="host project (email derived as <sa-id>@<project>.iam.gserviceaccount.com)")
    ver.add_argument("--sa-id", help="service account id (default datadog-integration)")
    ver.add_argument("--email", help="the service account's full email")
    ver.add_argument("--logs", action="store_true", help="also search Datadog for pipeline-forwarded GCP logs (the check that matters)")
    ver.add_argument("--logs-projects", default="", dest="logs_projects", help="comma-separated monitored project ids for --logs (default: the host project)")
    ver.add_argument("--since", default="", help="logs search window for --logs, minutes like 30m (default 60m)")
    ver.add_argument("--site", help="DD_SITE override")
    ver.set_defaults(func=cmd_verify)

    net = sub.add_parser("check-logs-network", help="read-only: where the Dataflow workers can run - the chosen subnet (or the default network's), external-IP org policy, NAT (JSON verdict naming the --logs-* values)")
    net.add_argument("--logs-host-project", default="", dest="logs_host_project", help="pipeline host project (default: the host project)")
    net.add_argument("--logs-region", default="", dest="logs_region", help="GCP region for the Dataflow job (e.g. us-central1)")
    net.add_argument("--logs-subnetwork", default="", dest="logs_subnetwork", help="the chosen subnet - its name, the regional path the verdict prints (regions/<REGION>/subnetworks/<NAME>), or a Shared VPC full URL (without it the default network's subnet is used)")
    net.set_defaults(func=cmd_check_logs_network)

    suggest_logs = sub.add_parser("suggest-logs", help="read-only: the answers the log-forwarding questions need, gathered before they are asked - pipeline-host qualification (control plane), sink rights, existing pipeline, network, overlap (JSON)")
    suggest_logs.add_argument("--host-project", required=True, help="the integration host project (first pipeline-host candidate)")
    suggest_logs.add_argument("--logs-region", required=True, dest="logs_region", help="GCP region for the Dataflow job (derived from the chosen subnet)")
    suggest_logs.add_argument("--logs-subnetwork", default="", dest="logs_subnetwork", help="the chosen subnet - its name, the regional path the verdict prints (regions/<REGION>/subnetworks/<NAME>), or a Shared VPC full URL - checked by the network verdict")
    suggest_logs.add_argument("--projects", default="", help="comma-separated forward-from project ids (default candidates)")
    suggest_logs.add_argument("--folders", default="", help="comma-separated forward-from folder ids")
    suggest_logs.set_defaults(func=cmd_suggest_logs)

    suggest_subnet = sub.add_parser("suggest-logs-subnet", help="read-only: the subnet suggestion before the question - the host project's pipeline-host rights and its subnets across all regions (workers attach to one of ITS subnets), forward-from projects used only for the instance-region tiebreak (JSON); the chosen subnet's region is the pipeline region")
    suggest_subnet.add_argument("--host-project", required=True, help="the host project (Phase 1's answer - the pipeline runs in it)")
    suggest_subnet.add_argument("--projects", default="", help="comma-separated forward-from project ids, used only for the instance-region tiebreak")
    suggest_subnet.set_defaults(func=cmd_suggest_logs_subnet)

    suggest_host = sub.add_parser("suggest-host", help="read-only: which monitored projects can also host the log-forwarding pipeline (networks and each network's subnet regions per project; any network with subnets works in either mode - the quickstart runs on `default` unless the user picks another with --logs-network/--logs-subnetwork) - run it before the host-project question so it can suggest them (JSON)")
    suggest_host.add_argument("--projects", required=True, help="comma-separated monitored project ids")
    suggest_host.set_defaults(func=cmd_suggest_host)

    backend = sub.add_parser("setup-backend", help="create the encrypted GCS state bucket (public access prevented) and print the --backend-* flag values; required before state holds the log-forwarding API key")
    backend.add_argument("--host-project", required=True, help="GCP project the bucket lives in")
    backend.add_argument("--region", required=True, help="bucket region (use the pipeline's region)")
    backend.add_argument("--bucket-name", default="", dest="bucket_name", help="bucket name (default dd-tfstate-<project>-<random>)")
    backend.set_defaults(func=cmd_setup_backend)

    met = sub.add_parser("metrics", help="query gcp.gce.instance.cpu.utilization and render sparklines from real data")
    met.add_argument("--project", required=True, help="a project in monitoring scope (not necessarily the host)")
    met.add_argument("--query", help="override the metric query")
    met.add_argument("--site", help="DD_SITE override")
    met.set_defaults(func=cmd_metrics)

    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
