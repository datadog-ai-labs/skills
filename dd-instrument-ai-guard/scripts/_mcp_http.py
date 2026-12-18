"""Datadog MCP HTTP transport and credential loading (Python stdlib only)."""

from __future__ import annotations

import http.client
import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass
from enum import IntEnum
from pathlib import Path
from typing import Final, TypeAlias

TOOLSET: Final[str] = "onboarding"
PROTOCOL_VERSION: Final[str] = "2025-06-18"
DEFAULT_SITE: Final[str] = "datadoghq.com"
HTTP_TIMEOUT_SECONDS: Final[float] = 30.0
ACCEPT_HEADER: Final[str] = "application/json, text/event-stream"

SUPPORTED_SITES: Final[frozenset[str]] = frozenset(
    {
        "datadoghq.com",
        "us3.datadoghq.com",
        "us5.datadoghq.com",
        "datadoghq.eu",
        "ap1.datadoghq.com",
        "ap2.datadoghq.com",
        "uk1.datadoghq.com",
        "datad0g.com",
    }
)

ENV_LINE_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^(?:export\s+)?(DD_SITE|DD_API_KEY|DD_APP_KEY)\s*=\s*(.*)$"
)

JsonScalar: TypeAlias = str | int | float | bool | None
JsonValue: TypeAlias = JsonScalar | list["JsonValue"] | dict[str, "JsonValue"]
JsonObject: TypeAlias = dict[str, JsonValue]


class ExitCode(IntEnum):
    OK = 0
    INVALID_INPUT = 2
    MISSING_CREDENTIALS = 3
    UNSUPPORTED_SITE = 4
    AUTH_OR_ACCESS_DENIED = 5
    TOOL_UNAVAILABLE = 6
    TOOL_ERROR = 7
    TRANSPORT_OR_PROTOCOL_ERROR = 8


@dataclass(frozen=True, slots=True)
class Credentials:
    api_key: str
    app_key: str
    site: str

    def endpoint_url(self) -> str:
        return f"https://mcp.{self.site}/v1/mcp?toolsets={TOOLSET}"


@dataclass(frozen=True, slots=True)
class HttpResult:
    content_type: str
    session_id: str | None
    body: str


class AiGuardMcpError(Exception):
    def __init__(self, exit_code: ExitCode, message: str) -> None:
        super().__init__(message)
        self.exit_code: Final[ExitCode] = exit_code
        self.message: Final[str] = message


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    # Refuse redirects so API/App key headers are never forwarded to another host.
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: http.client.HTTPResponse,
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        return None


def _strip_quotes(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def _read_env_file(path: Path) -> tuple[str, str, str]:
    found = {"DD_API_KEY": "", "DD_APP_KEY": "", "DD_SITE": ""}
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return "", "", ""
    for line in lines:
        matched = ENV_LINE_PATTERN.match(line.strip())
        if matched and not found[matched.group(1)]:
            found[matched.group(1)] = _strip_quotes(matched.group(2))
    return found["DD_API_KEY"], found["DD_APP_KEY"], found["DD_SITE"]


def load_credentials(cwd: Path, explicit_site: str | None = None) -> Credentials:
    api_key = os.environ.get("DD_API_KEY", "").strip()
    app_key = os.environ.get("DD_APP_KEY", "").strip()
    site = (explicit_site or os.environ.get("DD_SITE", "")).strip()

    for filename in (".env.local", ".env"):
        file_api, file_app, file_site = _read_env_file(cwd / filename)
        api_key = api_key or file_api
        app_key = app_key or file_app
        site = site or file_site

    resolved_site = (site or DEFAULT_SITE).lower()
    if resolved_site not in SUPPORTED_SITES:
        raise AiGuardMcpError(
            ExitCode.UNSUPPORTED_SITE,
            (
                f"Datadog MCP Server is not supported on site '{resolved_site}'. "
                f"Supported sites: {', '.join(sorted(SUPPORTED_SITES))}."
            ),
        )

    missing = [
        k for k, v in (("DD_API_KEY", api_key), ("DD_APP_KEY", app_key)) if not v
    ]
    if missing:
        raise AiGuardMcpError(
            ExitCode.MISSING_CREDENTIALS,
            (
                f"Missing {', '.join(missing)}. Run dd-account-setup or export "
                "DD_API_KEY, DD_APP_KEY, and DD_SITE in this terminal."
            ),
        )
    return Credentials(api_key=api_key, app_key=app_key, site=resolved_site)


def _decode_json_object(raw: str) -> JsonObject:
    try:
        parsed: JsonValue = json.loads(raw)
    except json.JSONDecodeError as error:
        raise AiGuardMcpError(
            ExitCode.TRANSPORT_OR_PROTOCOL_ERROR,
            f"MCP server returned invalid JSON: {error.msg}.",
        ) from None
    if not isinstance(parsed, dict):
        raise AiGuardMcpError(
            ExitCode.TRANSPORT_OR_PROTOCOL_ERROR,
            "MCP server returned a non-object JSON-RPC payload.",
        )
    return parsed


def parse_mcp_payload(content_type: str, body: str) -> JsonObject:
    is_sse = "text/event-stream" in content_type.lower() or body.lstrip().startswith(
        ("event:", "data:")
    )
    if not is_sse:
        return _decode_json_object(body)
    last_obj: JsonObject | None = None
    data_lines: list[str] = []
    for raw_line in (*body.splitlines(), ""):
        line = raw_line.rstrip("\r")
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip(" "))
        elif not line and data_lines:
            candidate = _decode_json_object("\n".join(data_lines))
            data_lines.clear()
            last_obj = candidate
            if "result" in candidate or "error" in candidate:
                return candidate
    if last_obj is not None:
        return last_obj
    raise AiGuardMcpError(
        ExitCode.TRANSPORT_OR_PROTOCOL_ERROR,
        "MCP SSE response contained no JSON-RPC data event.",
    )


def post_jsonrpc(
    url: str,
    creds: Credentials,
    payload: JsonObject,
    session_id: str | None = None,
) -> HttpResult:
    opener = urllib.request.build_opener(_NoRedirects)
    req = urllib.request.Request(
        url, method="POST", data=json.dumps(payload).encode("utf-8")
    )
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", ACCEPT_HEADER)
    req.add_header("DD-API-KEY", creds.api_key)
    req.add_header("DD-APPLICATION-KEY", creds.app_key)
    if session_id is not None:
        req.add_header("Mcp-Session-Id", session_id)
    try:
        with opener.open(req, timeout=HTTP_TIMEOUT_SECONDS) as resp:
            return HttpResult(
                content_type=str(resp.headers.get("Content-Type", "")),
                session_id=resp.headers.get("Mcp-Session-Id"),
                body=resp.read().decode("utf-8", errors="replace"),
            )
    except urllib.error.HTTPError as error:
        code = int(error.code)
        if code in (401, 403):
            raise AiGuardMcpError(
                ExitCode.AUTH_OR_ACCESS_DENIED,
                (
                    f"Datadog MCP rejected the request (HTTP {code}). Verify "
                    "DD_API_KEY, DD_APP_KEY, DD_SITE, and that MCP access is "
                    "enabled for your organization."
                ),
            ) from None
        raise AiGuardMcpError(
            ExitCode.TRANSPORT_OR_PROTOCOL_ERROR,
            f"Datadog MCP returned HTTP {code}.",
        ) from None
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        TimeoutError,
        OSError,
    ) as error:
        raise AiGuardMcpError(
            ExitCode.TRANSPORT_OR_PROTOCOL_ERROR,
            f"Failed to reach Datadog MCP endpoint: {error}.",
        ) from None


def unwrap_jsonrpc_result(envelope: JsonObject) -> JsonObject:
    rpc_error = envelope.get("error")
    if isinstance(rpc_error, dict):
        message = rpc_error.get("message")
        detail = message if isinstance(message, str) else "unknown JSON-RPC error"
        if "disabled" in detail.lower() or "access denied" in detail.lower():
            raise AiGuardMcpError(
                ExitCode.AUTH_OR_ACCESS_DENIED, f"MCP error: {detail}"
            )
        if rpc_error.get("code") == -32602:
            raise AiGuardMcpError(ExitCode.TOOL_ERROR, f"MCP error: {detail}")
        raise AiGuardMcpError(
            ExitCode.TRANSPORT_OR_PROTOCOL_ERROR, f"MCP error: {detail}"
        )
    result = envelope.get("result")
    if not isinstance(result, dict):
        raise AiGuardMcpError(
            ExitCode.TRANSPORT_OR_PROTOCOL_ERROR,
            "MCP JSON-RPC response is missing a 'result' object.",
        )
    return result


def initialize_session(url: str, creds: Credentials) -> str:
    init_payload: JsonObject = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "dd-instrument-ai-guard", "version": "0.1.0"},
        },
    }
    resp = post_jsonrpc(url, creds, init_payload)
    unwrap_jsonrpc_result(parse_mcp_payload(resp.content_type, resp.body))
    if not resp.session_id:
        raise AiGuardMcpError(
            ExitCode.TRANSPORT_OR_PROTOCOL_ERROR,
            "Datadog MCP initialize response omitted the Mcp-Session-Id header.",
        )
    return resp.session_id
