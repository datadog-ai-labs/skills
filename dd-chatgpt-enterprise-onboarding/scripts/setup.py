#!/usr/bin/env python3
"""Interactive Datadog ChatGPT Enterprise integration setup.

Opens the OpenAI pages, takes the ChatGPT Enterprise workspace Admin key in a hidden terminal prompt the
agent never sees, and registers the Datadog ChatGPT Enterprise account through `pup api` on
/api/v2/integration-interfaces/chatgpt-enterprise/accounts. The key stays in memory only: it is never
printed, put on a command line, stored in a file, or returned in output.
"""

from __future__ import annotations

import argparse
import getpass
import hmac
import http.client
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import warnings
import webbrowser
from pathlib import Path
from typing import Any, TextIO

# The API Platform organization settings page shows the org-... ID the Costs API uses. Unverified for
# every ChatGPT Enterprise tenant: the integration's README says to confirm the ID with the workspace owner.
ORG_PAGE_URL = "https://platform.openai.com/settings/organization/general"
# The workspace Admin keys page in the OpenAI Admin Console (the integration's own setup link). The user picks
# the ChatGPT Enterprise workspace there. If OpenAI moves it, change it here.
KEY_PAGE_URL = "https://admin.openai.com/credentials?tab=admin-keys"
ACCOUNTS_PATH = "/api/v2/integration-interfaces/chatgpt-enterprise/accounts"
# OpenAI secret keys start with sk- (Admin keys sk-admin-...). The workspace Admin key format is not
# documented; this is the same check the Codex skill uses for workspace Admin keys.
TOKEN_PATTERN = re.compile(r"^sk-\S+$")
# The schema's own pattern for settings.openai_org_id (a mismatch is a 422).
ORG_ID_PATTERN = re.compile(r"^org-[A-Za-z0-9]+$")
DEFAULT_ACCOUNT_NAME_PREFIX = "ChatGPT Enterprise"
# Dataflows (chatgpt_enterprise/assets/account_config.json). Both have toggles: Agent Console usage (schema
# default on) and Cloud Cost Management costs (schema default off). Both are on by default here: the CCM
# costs are excluded from CCM spend-monitored billing, so they cost the user nothing extra.
DATAFLOW_AGENT_CONSOLE = "chatgpt-enterprise-agent-console"
DATAFLOW_CLOUD_COST = "chatgpt-enterprise-cloud-cost-data"
# The one Admin key permission the integration uses (Admin Console UI names).
REQUIRED_PERMISSIONS = ("Costs: Read",)
# The integration reads COSTS records from OpenAI's Compliance Logs Platform
# (chatgpt.com/public/admin/api-reference/openapi.json, scope
# chatgpt.enterprise.compliance_logs_platform.costs.read). This read-only freshness call checks, before
# anything is registered, that the key can read COSTS for this organization ID.
CHATGPT_API_BASE = "https://api.chatgpt.com/v1"
COSTS_FRESHNESS_TEMPLATE = CHATGPT_API_BASE + "/compliance/organizations/{org_id}/max_event_time?event_type=COSTS"
CHATGPT_CHECK_TIMEOUT = 30
WINDOWS_CREATE_NEW_CONSOLE = 0x00000010
HELPER_MESSAGE_LIMIT = 16384
HELPER_CHALLENGE_PATTERN = re.compile(r"^[A-Za-z0-9_-]{32,128}$")
HELPER_CONNECT_TIMEOUT = 60


# Datadog for Government is out of scope for the agentic onboarding skills.
GOV_SITE = "ddog-gov.com"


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

    def as_dict(self, *, token: str | None = None) -> dict[str, Any]:
        value = {
            "reason": self.reason,
            "message": _sanitize_text(self.message, token=token),
            "recoverable": self.recoverable,
            "details": _sanitize_value(self.details, token=token),
        }
        return {key: item for key, item in value.items() if item not in (None, {})}


def _sanitize_text(value: str | None, *, token: str | None = None) -> str | None:
    if not value:
        return None
    sanitized = value
    for secret in [token]:
        if secret:
            sanitized = sanitized.replace(secret, "[REDACTED]")
    sanitized = re.sub(r"sk-[A-Za-z0-9_-]{8,}\S*", "[REDACTED_OPENAI_KEY]", sanitized)
    sanitized = re.sub(
        r"(?i)([\"']?(?:api[_-]?token|api[_-]?key|app[_-]?key|token|secret)"
        r"[\"']?\s*[=:]\s*)"
        r"(?:\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|[^\s,;}]+)",
        r"\1[REDACTED]",
        sanitized,
    )
    return (
        f"{sanitized[:2000]}…[truncated]"
        if len(sanitized) > 2000
        else sanitized
    )


def _sanitize_value(
    value: Any,
    *,
    field: str | None = None,
    token: str | None = None,
) -> Any:
    normalized = re.sub(r"[^a-z0-9]+", "_", (field or "").lower()).strip("_")
    if normalized in {"api_token", "api_key", "app_key", "token", "secret"}:
        return "[REDACTED]"
    if isinstance(value, str):
        return _sanitize_text(value, token=token)
    if isinstance(value, list):
        return [_sanitize_value(item, token=token) for item in value]
    if isinstance(value, dict):
        return {
            key: _sanitize_value(item, field=str(key), token=token)
            for key, item in value.items()
        }
    return value


def _pup_base(command: str) -> list[str]:
    return ["pup", command, "--no-envelope", "--output", "json"]


def _run_pup(
    command: list[str],
    *,
    payload: bytes | None = None,
    token: str | None = None,
) -> Any:
    # No client-side timeout: wait for Datadog to answer (or time out on the
    # server) or for the caller to kill the command. Abandoning a POST locally
    # would only make its outcome ambiguous.
    try:
        result = subprocess.run(
            command,
            input=payload,
            capture_output=True,
            check=False,
        )
    except OSError as error:
        raise SetupError(
            "pup_transport_error",
            "Pup could not complete the authenticated Datadog request.",
            details={
                "command": command[:2],
                "error_type": type(error).__name__,
                "message": _sanitize_text(str(error), token=token),
            },
        ) from error
    stdout = result.stdout.decode(errors="replace")
    stderr = result.stderr.decode(errors="replace")
    if result.returncode != 0:
        # Pup reports API errors on stderr as "Error: HTTP <status> <url>: ...".
        status = re.search(r"\bHTTP (\d{3})\b", stderr)
        raise SetupError(
            "pup_request_failed",
            "Pup rejected or could not complete the Datadog request.",
            details={
                "command": command[:2],
                "exit_code": result.returncode,
                "http_status": int(status.group(1)) if status else None,
                "stdout": _sanitize_text(stdout, token=token),
                "stderr": _sanitize_text(stderr, token=token),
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
            details={"stdout": _sanitize_text(stdout, token=token)},
        ) from error


def _pup_api(
    method: str,
    path: str,
    *,
    payload: bytes | None = None,
    token: str | None = None,
) -> Any:
    command = _pup_base("api")
    command.extend(["--method", method])
    if payload is not None:
        command.extend(["--input", "-"])
    command.append(path)
    return _run_pup(
        command,
        payload=payload,
        token=token,
    )


def _account_summary(value: Any) -> list[dict[str, Any]]:
    items = value.get("data", []) if isinstance(value, dict) else []
    result = []
    for item in items if isinstance(items, list) else []:
        if not isinstance(item, dict):
            continue
        attributes = item.get("attributes", {})
        settings = attributes.get("settings", {}) if isinstance(attributes, dict) else {}
        if not isinstance(settings, dict):
            settings = {}
        dataflows = attributes.get("dataflows", {}) if isinstance(attributes, dict) else {}
        if not isinstance(dataflows, dict):
            dataflows = {}

        def flow(dataflow_id: str) -> dict[str, Any]:
            value = dataflows.get(dataflow_id, {})
            return value if isinstance(value, dict) else {}

        result.append(
            {
                "id": item.get("id"),
                "name": attributes.get("name"),
                "org_id": settings.get("openai_org_id"),
                # Unset values follow the schema defaults: Agent Console on, Cloud Cost Management off.
                "agent_console_enabled": flow(DATAFLOW_AGENT_CONSOLE).get("enabled") is not False,
                "cloud_cost_enabled": flow(DATAFLOW_CLOUD_COST).get("enabled") is True,
            }
        )
    return result


def _list_accounts() -> list[dict[str, Any]]:
    return _account_summary(_pup_api("GET", ACCOUNTS_PATH))


def _pup_version() -> tuple[int, int, int] | None:
    """Parse `pup --version` output such as "pup 2.4.3"; None when unreadable."""
    try:
        result = subprocess.run(
            ["pup", "--version"],
            capture_output=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    stdout = result.stdout.decode(errors="replace") if result.stdout else ""
    if result.returncode:
        return None
    match = re.search(r"(\d+)\.(\d+)(?:\.(\d+))?", stdout)
    if not match:
        return None
    return (
        int(match.group(1)),
        int(match.group(2)),
        int(match.group(3)) if match.group(3) else 0,
    )


def _refuse_gov_site(site: str) -> None:
    """Raise when the Datadog site is Datadog for Government, which is out of scope."""
    site = site.strip().lower()
    if site == GOV_SITE or site.endswith("." + GOV_SITE):
        raise SetupError(
            "datadog_gov_unsupported",
            f"This onboarding skill does not support Datadog for Government ({site}). "
            "Set up the integration from the Datadog app instead.",
            details={"site": site},
        )


def _validate_pup() -> dict[str, Any]:
    if shutil.which("pup") is None:
        raise SetupError(
            "pup_cli_missing",
            "Install Pup and authenticate with `pup auth login`.",
            recoverable=False,
        )
    version = _pup_version()
    if version is None or version[0] < 2:
        # The scripts rely on v2-only CLI flags such as --no-envelope; older
        # Pup versions fail on the first request with an opaque error.
        raise SetupError(
            "pup_cli_outdated",
            "Pup 2 or later is required; the installed Pup is too old.",
            recoverable=True,
            details={
                "installed_version": ".".join(str(part) for part in version)
                if version
                else None,
                "remediation": (
                    "Upgrade Pup from https://github.com/DataDog/pup/releases "
                    "(download the release archive, verify its checksum, and "
                    "install it, for example "
                    "`sudo install -m 0755 ./pup /usr/local/bin/pup`), then "
                    "rerun setup."
                ),
            },
        )
    status_command = [
        "pup",
        "auth",
        "status",
        "--no-envelope",
        "--output",
        "json",
    ]
    status = _run_pup(status_command)
    if not isinstance(status, dict) or not status.get("authenticated"):
        raise SetupError(
            "pup_not_authenticated",
            "Authenticate to Datadog with `pup auth login`.",
        )
    _refuse_gov_site(str(status.get("site") or ""))
    if status.get("token_type") == "bearer":
        scopes = {
            item for item in status.get("scopes", [])
            if isinstance(item, str)
        }
        required = {"integrations_read", "manage_integrations"}
        missing = sorted(required - scopes)
        if missing:
            raise SetupError(
                "pup_scopes_missing",
                "Pup's OAuth session lacks required integration permissions.",
                details={
                    "missing_scopes": missing,
                    "remediation": (
                        "Run `pup auth login --extra-scopes "
                        "integrations_read,manage_integrations`."
                    ),
                },
            )
    try:
        _pup_api("GET", "/api/v2/current_user")
    except SetupError as error:
        raise SetupError(
            "pup_authentication_failed",
            (
                "Pup could not authenticate to Datadog. Run `pup auth refresh`; "
                "if that fails, run `pup auth login`."
            ),
            details={"pup_error": error.as_dict()},
        ) from error
    return {
        "site": status.get("site"),
        "org": status.get("org"),
        "token_type": status.get("token_type"),
    }


def _existing_account(
    accounts: list[dict[str, Any]],
    *,
    org_id: str,
    account_name: str | None = None,
) -> dict[str, Any] | None:
    """The account for this OpenAI organization ID (or, failing that, with this display name).

    The organization ID is what the Costs API collects, so a second account with the same ID would
    count the same costs twice.
    """
    matches = [account for account in accounts if account.get("org_id") == org_id]
    if not matches and account_name:
        matches = [account for account in accounts if account.get("name") == account_name]
        # A name match is only the same account when it is not tied to another organization;
        # otherwise the skill would report this organization as connected when it never was.
        if any(
            account.get("org_id") and account["org_id"] != org_id
            for account in matches
        ):
            raise SetupError(
                "datadog_account_name_conflict",
                (
                    f"The account name {account_name!r} is already used by a different OpenAI "
                    "organization. Rerun with a different --account-name, or without it."
                ),
                details={"account_ids": [item.get("id") for item in matches]},
            )
    if len(matches) > 1:
        raise SetupError(
            "duplicate_datadog_accounts",
            f"Several Datadog ChatGPT Enterprise accounts already use organization {org_id} or this name.",
            recoverable=False,
            details={"account_ids": [item.get("id") for item in matches]},
        )
    if not matches:
        return None
    return matches[0]


def _open_tty() -> TextIO:
    device = "CONOUT$" if sys.platform == "win32" else "/dev/tty"
    try:
        tty = open(device, "w", encoding="utf-8", buffering=1)
    except OSError as error:
        raise SetupError(
            "interactive_tty_required",
            (
                "Run this script in a user-visible interactive terminal; "
                "credential entry cannot use redirected or captured input."
            ),
            recoverable=False,
        ) from error
    if not os.isatty(tty.fileno()):
        tty.close()
        raise SetupError(
            "interactive_tty_required",
            "The credential prompt requires a controlling TTY.",
            recoverable=False,
        )
    return tty


def _read_token_from_tty(tty: TextIO) -> str:
    tty.write(
        "\nThis is a local terminal session. No AI agent is running here, and the token you paste is not visible to the agent.\n"
        "\nCreate a ChatGPT Enterprise Admin key in the OpenAI Admin Console page that just opened in your\n"
        "browser (admin.openai.com -> your ChatGPT Enterprise workspace -> Credentials -> Admin keys ->\n"
        "Create new admin key; not the API Platform admin-key console).\n"
        f"If no browser opened, open this page yourself:\n  {KEY_PAGE_URL}\n"
        "\nWhen creating the key:\n"
        "  - Workspace owners: choose Custom permissions.\n"
        "  - Set Costs to Read and leave every other category at None.\n"
        "OpenAI shows the secret only once: copy it before closing the dialog.\n"
    )
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            token = getpass.getpass(
                "Paste the ChatGPT Enterprise Admin key: ",
                stream=tty,
            )
            token = token.strip()
    except getpass.GetPassWarning as error:
        raise SetupError(
            "secure_credential_input_unavailable",
            (
                "Terminal echo could not be disabled; credential entry was "
                "aborted before reading input."
            ),
            recoverable=False,
        ) from error
    except (EOFError, KeyboardInterrupt) as error:
        raise SetupError(
            "credential_entry_cancelled",
            "ChatGPT Enterprise Admin key entry was cancelled.",
        ) from error
    if not TOKEN_PATTERN.fullmatch(token):
        raise SetupError(
            "invalid_chatgpt_admin_key",
            "The Admin key must start with sk- and contain no whitespace.",
        )
    return token


def _launch_terminal(command: list[str]) -> None:
    if sys.platform == "win32":
        try:
            subprocess.Popen(
                command,
                creationflags=WINDOWS_CREATE_NEW_CONSOLE,
                close_fds=True,
            )
        except OSError as error:
            raise SetupError(
                "terminal_launch_failed",
                "Windows could not open a console for secure credential entry.",
                details={"error_type": type(error).__name__},
            ) from error
        return

    if sys.platform == "darwin":
        command_text = "exec " + shlex.join(command)
        apple_script = (
            'tell application "Terminal"\n'
            # AppleScript does not understand JSON's \uXXXX escapes.
            f"  do script {json.dumps(command_text, ensure_ascii=False)}\n"
            "  activate\n"
            "end tell"
        )
        result = subprocess.run(
            ["osascript", "-e", apple_script],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if result.returncode != 0:
            raise SetupError(
                "terminal_launch_failed",
                "macOS Terminal could not be opened for secure credential entry.",
                details={
                    "exit_code": result.returncode,
                    "stderr": _sanitize_text(result.stderr),
                },
            )
        return

    if sys.platform.startswith("linux"):
        distro = os.environ.get("WSL_DISTRO_NAME")
        if distro:
            wsl_command = ["wsl.exe", "-d", distro, "--exec", *command]
            for windows_command in [
                ["wt.exe", *wsl_command],
                # No title argument: start only treats a quoted first argument
                # as a title, and an unquoted one would be run as the program.
                ["cmd.exe", "/c", "start", *wsl_command],
            ]:
                if shutil.which(windows_command[0]):
                    try:
                        subprocess.Popen(windows_command, start_new_session=True)
                    except OSError:
                        continue
                    return
        if os.environ.get("TMUX") and shutil.which("tmux"):
            # Inside a tmux session, a new tmux window is a user-visible
            # terminal even on headless hosts with no DISPLAY, and it beats a
            # graphical emulator that may open where the user cannot see it.
            try:
                result = subprocess.run(
                    [
                        "tmux",
                        "new-window",
                        "-n",
                        "chatgpt-admin-key",
                        "exec " + shlex.join(command),
                    ],
                    start_new_session=True,
                    capture_output=True,
                    timeout=15,
                    check=False,
                )
                if result.returncode == 0:
                    return
            except (OSError, subprocess.TimeoutExpired):
                pass  # Fall through to the graphical candidates below.
        if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
            raise SetupError(
                "terminal_launch_failed",
                "No graphical display and no tmux session are available to "
                "open a credential terminal.",
            )
        # x-terminal-emulator goes last: it can resolve to an emulator whose
        # -e takes a single command string, which would mangle the helper.
        candidates = [
            (["gnome-terminal"], ["--"]),
            (["konsole"], ["-e"]),
            (["xterm"], ["-e"]),
            (["x-terminal-emulator"], ["-e"]),
        ]
        for executable, separator in candidates:
            if shutil.which(executable[0]):
                try:
                    subprocess.Popen(
                        [*executable, *separator, *command],
                        start_new_session=True,
                    )
                except OSError:
                    continue
                return
        raise SetupError(
            "terminal_launch_failed",
            "No supported graphical Linux terminal emulator was found.",
            details={
                "supported": [
                    "gnome-terminal",
                    "konsole",
                    "xterm",
                    "x-terminal-emulator",
                ]
            },
        )

    raise SetupError(
        "terminal_launch_unsupported",
        f"Opening a credential terminal is unsupported on {sys.platform}.",
        recoverable=False,
    )


def _receive_helper_result(
    server: socket.socket,
    *,
    endpoint: str,
    nonce: str,
    timeout: int,
    connect_timeout: int,
) -> str:
    server.listen(1)
    server.settimeout(connect_timeout)
    _launch_terminal(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "--credential-helper",
            endpoint,
            nonce,
        ]
    )
    try:
        connection, _ = server.accept()
    # Before Python 3.10, socket.timeout is not a TimeoutError; from 3.10 it is
    # a deprecated alias. Catch both so timeouts are classified on any version.
    except (socket.timeout, TimeoutError) as error:
        raise SetupError(
            "terminal_helper_not_connected",
            "The credential terminal did not start or could not connect back.",
        ) from error
    with connection:
        connection.settimeout(timeout)
        try:
            hello = _receive_helper_message(connection)
            challenge = hello.get("challenge")
            if (
                not isinstance(challenge, str)
                or not HELPER_CHALLENGE_PATTERN.fullmatch(challenge)
            ):
                raise SetupError(
                    "credential_helper_invalid",
                    "The credential helper response could not be authenticated.",
                    recoverable=False,
                )
            _send_helper_message(
                connection,
                {"proof": _helper_proof(nonce, "parent", challenge)},
            )
            helper_auth = _receive_helper_message(connection)
            if not hmac.compare_digest(
                str(helper_auth.get("proof", "")),
                _helper_proof(nonce, "helper", challenge),
            ):
                raise SetupError(
                    "credential_helper_invalid",
                    "The credential helper response could not be authenticated.",
                    recoverable=False,
                )
            _send_helper_message(connection, {"ready": True})
            result = _receive_helper_message(connection)
        except (socket.timeout, TimeoutError) as error:
            raise SetupError(
                "credential_entry_timeout",
                "Timed out waiting for credential entry in the new terminal.",
            ) from error
        except OSError as error:
            raise SetupError(
                "credential_helper_invalid",
                "The credential helper connection failed.",
                recoverable=False,
            ) from error
    if isinstance(result.get("error"), dict):
        error = result["error"]
        raise SetupError(
            str(error.get("reason", "credential_entry_failed")),
            str(error.get("message", "Credential entry failed.")),
            recoverable=bool(error.get("recoverable", True)),
        )
    token = result.get("token")
    if not isinstance(token, str) or not TOKEN_PATTERN.fullmatch(token):
        raise SetupError(
            "credential_helper_invalid",
            "The credential helper did not return a valid OpenAI Admin key.",
            recoverable=False,
        )
    return token


def _receive_helper_message(connection: socket.socket) -> dict[str, Any]:
    payload = bytearray()
    while len(payload) <= HELPER_MESSAGE_LIMIT:
        chunk = connection.recv(min(4096, HELPER_MESSAGE_LIMIT + 1 - len(payload)))
        if not chunk:
            raise SetupError(
                "credential_helper_invalid",
                "The credential helper disconnected before returning a response.",
                recoverable=False,
            )
        payload.extend(chunk)
        if b"\n" in payload:
            encoded, separator, extra = payload.partition(b"\n")
            if separator and not extra:
                break
            raise SetupError(
                "credential_helper_invalid",
                "The credential helper returned an invalid response.",
                recoverable=False,
            )
    else:
        encoded = b""
    if len(payload) > HELPER_MESSAGE_LIMIT:
        raise SetupError(
            "credential_helper_invalid",
            "The credential helper returned an oversized response.",
            recoverable=False,
        )
    try:
        result = json.loads(encoded)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise SetupError(
            "credential_helper_invalid",
            "The credential helper returned an invalid response.",
            recoverable=False,
        ) from error
    if not isinstance(result, dict):
        raise SetupError(
            "credential_helper_invalid",
            "The credential helper returned an invalid response.",
            recoverable=False,
        )
    return result


def _receive_terminal_token(
    *,
    timeout: int = 300,
    connect_timeout: int = HELPER_CONNECT_TIMEOUT,
) -> str:
    nonce = secrets.token_urlsafe(32)
    if sys.platform == "win32":
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as server:
            server.bind(("127.0.0.1", 0))
            endpoint = str(server.getsockname()[1])
            return _receive_helper_result(
                server,
                endpoint=endpoint,
                nonce=nonce,
                timeout=timeout,
                connect_timeout=connect_timeout,
            )

    # Unix socket paths are limited to ~104 bytes, which a deep TMPDIR (common
    # in agent sandboxes) can exceed, so keep the private directory under /tmp.
    with tempfile.TemporaryDirectory(
        prefix="dd-chatgpt-prompt-",
        dir="/tmp",
    ) as directory:
        os.chmod(directory, 0o700)
        socket_path = str(Path(directory) / "credential.sock")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
            server.bind(socket_path)
            os.chmod(socket_path, 0o600)
            return _receive_helper_result(
                server,
                endpoint=socket_path,
                nonce=nonce,
                timeout=timeout,
                connect_timeout=connect_timeout,
            )


def _send_helper_message(
    connection: socket.socket,
    value: dict[str, Any],
) -> None:
    encoded = json.dumps(value, separators=(",", ":")).encode() + b"\n"
    connection.sendall(encoded)


def _helper_proof(nonce: str, role: str, challenge: str) -> str:
    message = f"{role}:{challenge}".encode()
    return hmac.new(nonce.encode(), message, "sha256").hexdigest()


def _connect_helper(endpoint: str, nonce: str) -> socket.socket:
    family = socket.AF_INET if sys.platform == "win32" else socket.AF_UNIX
    address: tuple[str, int] | str
    if family == socket.AF_INET:
        address = ("127.0.0.1", int(endpoint))
    else:
        address = endpoint
    client = socket.socket(family, socket.SOCK_STREAM)
    try:
        client.settimeout(10)
        client.connect(address)
        challenge = secrets.token_urlsafe(32)
        _send_helper_message(client, {"challenge": challenge})
        parent_auth = _receive_helper_message(client)
        if not hmac.compare_digest(
            str(parent_auth.get("proof", "")),
            _helper_proof(nonce, "parent", challenge),
        ):
            raise SetupError(
                "credential_helper_invalid",
                "The credential setup process could not be authenticated.",
                recoverable=False,
            )
        _send_helper_message(
            client,
            {"proof": _helper_proof(nonce, "helper", challenge)},
        )
        ready = _receive_helper_message(client)
        if ready != {"ready": True}:
            raise SetupError(
                "credential_helper_invalid",
                "The credential setup process could not be authenticated.",
                recoverable=False,
            )
        client.settimeout(None)
        return client
    except (OSError, TimeoutError, SetupError):
        client.close()
        raise


def _watch_parent(
    connection: socket.socket,
    prompt_complete: threading.Event,
) -> None:
    try:
        while connection.recv(1):
            pass
    except (OSError, TimeoutError):
        # Not ignored: a socket error means the parent went away, the same
        # signal as EOF, and is handled below. Raising here would only end this
        # daemon thread and leave the main thread blocked in getpass.
        pass
    if not prompt_complete.is_set():
        os._exit(1)


def _credential_helper(endpoint: str, nonce: str) -> int:
    try:
        connection = _connect_helper(endpoint, nonce)
    except (OSError, TimeoutError, SetupError) as error:
        print(
            "Could not connect securely to the setup process: "
            f"{type(error).__name__}.",
            file=sys.stderr,
        )
        return 1
    prompt_complete = threading.Event()
    watchdog = threading.Thread(
        target=_watch_parent,
        args=(connection, prompt_complete),
        daemon=True,
    )
    watchdog.start()
    try:
        try:
            with _open_tty() as tty:
                token = _read_token_from_tty(tty)
                tty.write("\nCredential received. You may close this terminal.\n")
            result: dict[str, Any] = {"token": token}
            exit_code = 0
        except SetupError as error:
            result = {"error": error.as_dict()}
            exit_code = 1
        prompt_complete.set()
        try:
            _send_helper_message(connection, result)
        except (OSError, TimeoutError) as error:
            print(
                "Could not return the credential to the setup process: "
                f"{type(error).__name__}.",
                file=sys.stderr,
            )
            return 1
        return exit_code
    finally:
        prompt_complete.set()
        connection.close()


def _open_page(url: str, what: str) -> None:
    if os.environ.get("WSL_DISTRO_NAME") and shutil.which("explorer.exe"):
        try:
            subprocess.Popen(["explorer.exe", url], start_new_session=True)
            return
        except OSError:
            pass  # Non-fatal: the URL is printed below as well.
    webbrowser.open(url, new=2)
    # Headless and remote hosts often have no visible browser; stderr keeps
    # the JSON contract on stdout while still surfacing the URL.
    print(f"If no browser opened, open {what}: {url}", file=sys.stderr)


def _check_org_id(value: str) -> str:
    org_id = (value or "").strip()
    if not ORG_ID_PATTERN.fullmatch(org_id):
        raise SetupError(
            "invalid_org_id",
            "The OpenAI organization ID starts with org- followed by letters and digits "
            "(for example org-AbC123dEf456). A ChatGPT workspace UUID does not work here.",
            recoverable=False,
        )
    return org_id


def _prompt_for_token() -> str:
    # The Admin keys page opens only here, inside the approved setup run, right before the hidden prompt.
    _open_page(KEY_PAGE_URL, "the Admin keys page")
    return _receive_terminal_token()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Refuse redirects: the Admin API never needs one, and following one could send the key elsewhere."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[override]
        return None


def _costs_freshness_request(org_id: str, token: str) -> tuple[int | None, bytes]:
    """GET the COSTS freshness for org_id. Returns (HTTP status, body); status None when no response."""
    request = urllib.request.Request(
        COSTS_FRESHNESS_TEMPLATE.format(org_id=urllib.parse.quote(org_id, safe="")),
        headers={
            "Accept": "application/json",
            "User-Agent": "datadog-onboarding-skill",
        },
        method="GET",
    )
    # Never copied into a redirected request, even if a redirect were followed.
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=CHATGPT_CHECK_TIMEOUT) as response:
            return response.status, response.read(65536)
    except urllib.error.HTTPError as error:
        # Includes refused redirects (3xx), which _check_costs_access reports as an unavailable check.
        try:
            body = error.read(4096)
        except (OSError, http.client.HTTPException):
            body = b""
        return error.code, body
    except (urllib.error.URLError, OSError, TimeoutError, http.client.HTTPException):
        # HTTPException covers protocol failures such as a truncated response (IncompleteRead).
        return None, b""


def _check_costs_access(org_id: str, token: str) -> dict[str, Any]:
    """Check with OpenAI that the key can read COSTS for org_id, before registering anything.

    A rejected key or an unknown organization stops setup (nothing is created in Datadog). Anything else
    that prevents the check (network, 429, 5xx, an unexpected answer) only adds a warning: Datadog's own
    collection is the final word, and a flaky check must not block a correct setup.
    """
    status, body = _costs_freshness_request(org_id, token)
    if status == 200:
        try:
            value = json.loads(body).get("max_event_time", {}).get("COSTS")
        except (json.JSONDecodeError, UnicodeDecodeError, AttributeError):
            return {"status": "unavailable", "http_status": status}
        if value is None:
            return {"status": "no_data_yet"}
        return {"status": "verified", "latest_event_time": str(value)[:64]}
    if status in (401, 403):
        raise SetupError(
            "chatgpt_key_rejected",
            (
                "OpenAI rejected the Admin key for reading costs. Use a workspace Admin key created in the "
                "OpenAI Admin Console (not the API Platform admin-key console) with Costs set to Read. "
                "Nothing was created in Datadog."
            ),
            details={"http_status": status, "response": _sanitize_text(body.decode(errors="replace"), token=token)},
        )
    if status == 404:
        raise SetupError(
            "chatgpt_org_not_found",
            (
                f"OpenAI did not find costs for organization {org_id} with this key. Check the org-... "
                "organization ID (not the workspace UUID) with the workspace owner. Nothing was created "
                "in Datadog."
            ),
            details={"http_status": status, "response": _sanitize_text(body.decode(errors="replace"), token=token)},
        )
    return {"status": "unavailable", "http_status": status}


def _build_payload(
    account_name: str,
    org_id: str,
    token: str,
    *,
    agent_console_enabled: bool = True,
    cloud_cost_enabled: bool = True,
) -> bytes:
    return json.dumps(
        {
            "data": {
                "type": "integration-account",
                "attributes": {
                    "name": account_name,
                    "authentication": {
                        "auth_type": "bearer_token",
                        "token": token,
                    },
                    "settings": {
                        "openai_org_id": org_id,
                    },
                    "dataflows": {
                        DATAFLOW_AGENT_CONSOLE: {"enabled": agent_console_enabled},
                        DATAFLOW_CLOUD_COST: {"enabled": cloud_cost_enabled},
                    },
                },
            }
        },
        separators=(",", ":"),
    ).encode()


def _register_account(
    *,
    account_name: str,
    org_id: str,
    token: str,
    agent_console_enabled: bool = True,
    cloud_cost_enabled: bool = True,
) -> tuple[dict[str, Any], list[str]]:
    payload = _build_payload(
        account_name,
        org_id,
        token,
        agent_console_enabled=agent_console_enabled,
        cloud_cost_enabled=cloud_cost_enabled,
    )
    try:
        _pup_api(
            "POST",
            ACCOUNTS_PATH,
            payload=payload,
            token=token,
        )
    except SetupError as error:
        try:
            match = _existing_account(
                _list_accounts(),
                org_id=org_id,
                account_name=account_name,
            )
        except SetupError as reconciliation_error:
            raise SetupError(
                "ambiguous_datadog_post",
                (
                    "Pup's POST result is ambiguous and account reconciliation "
                    "also failed. No second POST was attempted."
                ),
                recoverable=False,
                details={
                    "post_error": error.as_dict(token=token),
                    "reconciliation_error": reconciliation_error.as_dict(),
                },
            ) from error
        if match:
            return match, ["post_reported_error_but_account_exists"]
        # Only an explicit client-error response proves nothing was written.
        # A transport failure, 5xx, 408, or 429 may still have been committed,
        # and the account may not be listed yet, so a rerun could duplicate it.
        status = error.details.get("http_status")
        if isinstance(status, int) and 400 <= status < 500 and status not in {408, 429}:
            raise SetupError(
                "datadog_create_failed",
                (
                    "Datadog rejected the ChatGPT Enterprise account request, and no "
                    "matching account exists. No retry was attempted."
                ),
                details={"pup_error": error.as_dict(token=token)},
            ) from error
        raise SetupError(
            "ambiguous_datadog_post",
            (
                "Pup's POST result is ambiguous and no matching account is visible "
                "yet. No second POST was attempted."
            ),
            recoverable=False,
            details={"post_error": error.as_dict(token=token)},
        ) from error
    # The POST succeeded, so any failure from here on must not invite a plain rerun,
    # which could create a second account if the first is not listed yet.
    try:
        accounts = _list_accounts()
    except SetupError as verification_error:
        raise SetupError(
            "datadog_account_not_visible",
            (
                "Datadog accepted the account, but the registration check failed. "
                "Check the account before rerunning setup."
            ),
            recoverable=False,
            details={"verification_error": verification_error.as_dict(token=token)},
        ) from verification_error
    match = _existing_account(
        accounts,
        org_id=org_id,
        account_name=account_name,
    )
    if not match:
        raise SetupError(
            "datadog_account_not_visible",
            "Datadog accepted the account, but the registration check could not find it.",
            recoverable=False,
        )
    return match, []


def _default_account_name(org_id: str) -> str:
    return f"{DEFAULT_ACCOUNT_NAME_PREFIX} {org_id}"


def _app_host(site: str) -> str:
    """The Datadog app host for a site: app.<site> for US1-style sites, the site itself for us3.datadoghq.com etc."""
    return site if site.count(".") >= 2 else f"app.{site}"


def _links(site: str | None) -> dict[str, str]:
    """Where the user sees the new integration's data. Built from pup's site, so they point at the right region."""
    if not site:
        return {}
    host = _app_host(site.strip().lower())
    return {
        "integration_tile": f"https://{host}/integrations/chatgpt-enterprise",
        "agent_console": f"https://{host}/agent-console",
        "cloud_cost": f"https://{host}/cost/explorer",
        "metrics_explorer": f"https://{host}/metric/explorer?"
        + urllib.parse.urlencode({"exp_metric": "openai.chatgpt.cost.estimated_usd"}),
    }


def run_setup(
    *,
    org_id: str,
    account_name: str | None = None,
    agent_console_enabled: bool = True,
    cloud_cost_enabled: bool = True,
) -> dict[str, Any]:
    organization = _check_org_id(org_id)
    if not (agent_console_enabled or cloud_cost_enabled):
        raise SetupError(
            "no_dataflows_selected",
            "Both Agent Console and Cloud Cost Management are off, so the account would collect nothing.",
            recoverable=False,
        )
    name = (account_name or "").strip() or _default_account_name(organization)
    pup_identity = _validate_pup()
    existing = _existing_account(
        _list_accounts(),
        org_id=organization,
        account_name=name,
    )
    if existing:
        return {
            "status": "already_configured",
            "account": existing,
            "datadog_auth": {"provider": "pup", **pup_identity},
            "credential_requested": False,
            "links": _links(pup_identity.get("site")),
        }

    token: str | None = None
    try:
        token = _prompt_for_token()
        costs_check = _check_costs_access(organization, token)
        account, registration_warnings = _register_account(
            account_name=name,
            org_id=organization,
            token=token,
            agent_console_enabled=agent_console_enabled,
            cloud_cost_enabled=cloud_cost_enabled,
        )
        result = {
            "status": "complete",
            "account": account,
            "datadog_auth": {"provider": "pup", **pup_identity},
            "credential_storage": "memory_only",
            "agent_console_requested": agent_console_enabled,
            "cloud_cost_requested": cloud_cost_enabled,
            "metric_query": "openai.chatgpt.*",
            "costs_check": costs_check,
            "links": _links(pup_identity.get("site")),
        }
        if costs_check["status"] == "no_data_yet":
            registration_warnings = [*registration_warnings, "no_costs_data_yet"]
        elif costs_check["status"] == "unavailable":
            registration_warnings = [*registration_warnings, "costs_check_unavailable"]
        if registration_warnings:
            result["warnings"] = registration_warnings
        return result
    except SetupError:
        raise
    except Exception as error:
        raise SetupError(
            "unexpected_setup_error",
            "Setup failed without persisting the ChatGPT Enterprise Admin key.",
            details={
                "error_type": type(error).__name__,
                "message": _sanitize_text(str(error), token=token),
            },
        ) from error


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str):  # type: ignore[override]
        # argparse would print usage and exit; keep the JSON output contract.
        raise SetupError("invalid_arguments", message, recoverable=False)


def _accounts_status() -> dict[str, Any]:
    """Read-only report behind --list-accounts: no key is requested, nothing is written."""
    identity = _validate_pup()
    return {
        "status": "accounts",
        "site": identity.get("site"),
        "org": identity.get("org"),
        "accounts": _list_accounts(),
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = _ArgumentParser(
        description="Set up the Datadog ChatGPT Enterprise integration."
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--list-accounts",
        action="store_true",
        help="Read-only: report the existing Datadog ChatGPT Enterprise accounts and exit.",
    )
    mode.add_argument(
        "--open-org-page",
        action="store_true",
        help="Open the OpenAI organization settings page so the user can read the org-... ID.",
    )
    mode.add_argument(
        "--open-key-page",
        action="store_true",
        help="Open the OpenAI Admin Console's Admin keys page. Nothing is read or written.",
    )
    parser.add_argument("--org-id", help="The OpenAI organization ID (org-...) the Costs API uses.")
    parser.add_argument(
        "--account-name",
        help="Datadog account display name (default: ChatGPT Enterprise <org ID>).",
    )
    parser.add_argument(
        "--disable-agent-console",
        action="store_true",
        help="Do not collect usage data in Agent Console (on by default).",
    )
    parser.add_argument(
        "--disable-cloud-cost",
        action="store_true",
        help="Do not collect costs in Cloud Cost Management (on by default).",
    )
    args, unknown = parser.parse_known_args(
        list(sys.argv[1:] if argv is None else argv)
    )
    if unknown:
        raise SetupError(
            "unexpected_arguments",
            f"Unsupported arguments: {' '.join(unknown)}.",
            recoverable=False,
        )
    if not (args.list_accounts or args.open_org_page or args.open_key_page) and not args.org_id:
        raise SetupError(
            "invalid_arguments",
            "--org-id is required unless --list-accounts, --open-org-page or --open-key-page is set.",
            recoverable=False,
        )
    return args


def emit(value: dict[str, Any]) -> None:
    print(json.dumps(value, indent=2, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments and arguments[0] == "--credential-helper":
        if len(arguments) != 3:
            print("Invalid credential-helper invocation.", file=sys.stderr)
            return 1
        return _credential_helper(arguments[1], arguments[2])
    try:
        args = parse_args(arguments)
        if args.list_accounts:
            emit(_accounts_status())
            return 0
        if args.open_org_page:
            _open_page(ORG_PAGE_URL, "the OpenAI organization settings page")
            emit({"status": "opened", "url": ORG_PAGE_URL})
            return 0
        if args.open_key_page:
            _open_page(KEY_PAGE_URL, "the Admin keys page")
            emit({"status": "opened", "url": KEY_PAGE_URL, "required_permissions": list(REQUIRED_PERMISSIONS)})
            return 0
        emit(
            run_setup(
                org_id=args.org_id,
                account_name=args.account_name,
                agent_console_enabled=not args.disable_agent_console,
                cloud_cost_enabled=not args.disable_cloud_cost,
            )
        )
        return 0
    except SetupError as error:
        emit({"status": "error", "error": error.as_dict()})
        return 1
    except KeyboardInterrupt:
        emit(
            {
                "status": "error",
                "error": SetupError(
                    "setup_cancelled",
                    "Setup was cancelled.",
                ).as_dict(),
            }
        )
        return 130
    except Exception as error:
        # run_setup sanitizes failures after the token is read, so anything
        # reaching here happened before a credential was requested.
        emit(
            {
                "status": "error",
                "error": SetupError(
                    "unexpected_setup_error",
                    "Setup failed unexpectedly.",
                    details={
                        "error_type": type(error).__name__,
                        "message": _sanitize_text(str(error)),
                    },
                ).as_dict(),
            }
        )
        return 1


if __name__ == "__main__":
    sys.exit(main())
