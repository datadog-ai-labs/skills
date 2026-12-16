from __future__ import annotations

from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
import io
import json
from pathlib import Path
import sys
import threading

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "dd-instrument-ai-guard" / "scripts"))
import _mcp_http as http_mod
import ai_guard_mcp as mod


@dataclass(frozen=True, slots=True)
class RecordedRequest:
    headers: dict[str, str]
    body: http_mod.JsonObject


@dataclass(frozen=True, slots=True)
class StubResponse:
    status: int
    content_type: str
    body: str
    headers: dict[str, str]


def _init_ok(session_id: str) -> StubResponse:
    return StubResponse(
        status=200,
        content_type="application/json",
        headers={"Mcp-Session-Id": session_id},
        body=json.dumps({"jsonrpc": "2.0", "id": 1, "result": {"protocolVersion": http_mod.PROTOCOL_VERSION}}),
    )


@contextmanager
def stub_mcp_server(handler_fn: Callable[[RecordedRequest], StubResponse]):
    recorded: list[RecordedRequest] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8")
            req = RecordedRequest(
                headers={k.lower(): v for k, v in self.headers.items()},
                body=json.loads(raw),
            )
            recorded.append(req)
            resp = handler_fn(req)
            encoded = resp.body.encode("utf-8")
            self.send_response(resp.status)
            self.send_header("Content-Type", resp.content_type)
            self.send_header("Content-Length", str(len(encoded)))
            for key, value in resp.headers.items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, format: str, *args: str | int) -> None:  # noqa: A002
            return

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address
        yield f"http://{host}:{port}/v1/mcp?toolsets=onboarding", recorded
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_load_credentials_precedence_and_quotes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in ("DD_API_KEY", "DD_APP_KEY", "DD_SITE"):
        monkeypatch.delenv(var, raising=False)
    (tmp_path / ".env").write_text("DD_API_KEY=env-api\nDD_APP_KEY='env-app'\nDD_SITE=datadoghq.eu\n", encoding="utf-8")
    (tmp_path / ".env.local").write_text('export DD_API_KEY="local-api"\nDD_SITE=us5.datadoghq.com\n', encoding="utf-8")
    monkeypatch.setenv("DD_APP_KEY", "shell-app")

    creds = http_mod.load_credentials(tmp_path)
    assert creds == http_mod.Credentials(api_key="local-api", app_key="shell-app", site="us5.datadoghq.com")
    assert creds.endpoint_url() == "https://mcp.us5.datadoghq.com/v1/mcp?toolsets=onboarding"


def test_load_credentials_rejects_unsupported_gov_site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DD_API_KEY", "api-123")
    monkeypatch.setenv("DD_APP_KEY", "app-456")
    monkeypatch.setenv("DD_SITE", "ddog-gov.com")
    with pytest.raises(http_mod.AiGuardMcpError) as exc_info:
        http_mod.load_credentials(tmp_path)
    assert exc_info.value.exit_code is http_mod.ExitCode.UNSUPPORTED_SITE


def test_load_credentials_reports_missing_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("DD_API_KEY", "DD_APP_KEY", "DD_SITE"):
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(http_mod.AiGuardMcpError) as exc_info:
        http_mod.load_credentials(tmp_path)
    assert exc_info.value.exit_code is http_mod.ExitCode.MISSING_CREDENTIALS
    assert "DD_API_KEY" in exc_info.value.message and "DD_APP_KEY" in exc_info.value.message


def test_fetch_tool_schema_handshakes_session_and_returns_live_schema() -> None:
    expected_schema: http_mod.JsonObject = {
        "type": "object",
        "required": ["language", "deploymentEnvironment"],
        "properties": {"language": {"type": "string", "enum": ["python", "nodejs"]}},
    }

    def handle(req: RecordedRequest) -> StubResponse:
        assert req.headers["dd-api-key"] == "secret-api-key"
        assert req.headers["dd-application-key"] == "secret-app-key"
        assert "application/json" in req.headers["accept"] and "text/event-stream" in req.headers["accept"]
        if req.body["method"] == "initialize":
            return _init_ok("mcp-session-abc")
        assert req.body["method"] == "tools/list"
        assert req.headers.get("mcp-session-id") == "mcp-session-abc"
        return StubResponse(
            status=200,
            content_type="application/json",
            headers={},
            body=json.dumps({
                "jsonrpc": "2.0",
                "id": 2,
                "result": {
                    "tools": [
                        {"name": "other_tool", "description": "Other", "inputSchema": {}},
                        {"name": "ai_guard_onboarding", "description": "Install AI Guard", "inputSchema": expected_schema},
                    ]
                },
            }),
        )

    creds = http_mod.Credentials(api_key="secret-api-key", app_key="secret-app-key", site="datadoghq.com")
    with stub_mcp_server(handle) as (url, recorded):
        schema = mod.fetch_tool_schema(url, creds)
    assert [r.body["method"] for r in recorded] == ["initialize", "tools/list"]
    assert schema == {"name": "ai_guard_onboarding", "description": "Install AI Guard", "inputSchema": expected_schema}


def test_fetch_tool_schema_fails_closed_when_tool_absent() -> None:
    def handle(req: RecordedRequest) -> StubResponse:
        if req.body["method"] == "initialize":
            return _init_ok("mcp-session-xyz")
        return StubResponse(200, "application/json", json.dumps({"jsonrpc": "2.0", "id": 2, "result": {"tools": []}}), {})

    creds = http_mod.Credentials(api_key="k", app_key="a", site="datadoghq.com")
    with stub_mcp_server(handle) as (url, _):
        with pytest.raises(http_mod.AiGuardMcpError) as exc_info:
            mod.fetch_tool_schema(url, creds)
    assert exc_info.value.exit_code is http_mod.ExitCode.TOOL_UNAVAILABLE


@pytest.mark.parametrize(
    ("content_type", "encode"),
    [
        ("text/event-stream", lambda env: f"event: message\ndata: {json.dumps(env)}\n\n"),
        ("application/json", lambda env: json.dumps(env)),
    ],
)
def test_call_onboarding_tool_parses_sse_and_json_responses(
    content_type: str,
    encode: Callable[[http_mod.JsonObject], str],
) -> None:
    def handle(req: RecordedRequest) -> StubResponse:
        if req.body["method"] == "initialize":
            return _init_ok("mcp-session-call")
        assert req.body["method"] == "tools/call" and req.headers.get("mcp-session-id") == "mcp-session-call"
        envelope: http_mod.JsonObject = {
            "jsonrpc": "2.0",
            "id": 2,
            "result": {"content": [{"type": "text", "text": json.dumps({"instructions": "# Step 1\nInstall ddtrace"})}]},
        }
        return StubResponse(200, content_type, encode(envelope), {})

    creds = http_mod.Credentials(api_key="k", app_key="a", site="datadoghq.com")
    with stub_mcp_server(handle) as (url, recorded):
        instructions = mod.call_onboarding_tool(url, creds, {"language": "python"})
    assert instructions == "# Step 1\nInstall ddtrace"
    assert recorded[1].body["params"] == {"name": "ai_guard_onboarding", "arguments": {"language": "python"}}


def test_call_onboarding_tool_surfaces_validation_error() -> None:
    def handle(req: RecordedRequest) -> StubResponse:
        if req.body["method"] == "initialize":
            return _init_ok("mcp-session-err")
        envelope = {
            "jsonrpc": "2.0",
            "id": 2,
            "result": {"isError": True, "content": [{"type": "text", "text": "Missing required arguments: repoName"}]},
        }
        return StubResponse(200, "text/event-stream", f"event: message\ndata: {json.dumps(envelope)}\n\n", {})

    creds = http_mod.Credentials(api_key="k", app_key="a", site="datadoghq.com")
    with stub_mcp_server(handle) as (url, _):
        with pytest.raises(http_mod.AiGuardMcpError) as exc_info:
            mod.call_onboarding_tool(url, creds, {"language": "python"})
    assert exc_info.value.exit_code is http_mod.ExitCode.TOOL_ERROR and "repoName" in exc_info.value.message


@pytest.mark.parametrize("status_code", [401, 403])
def test_auth_error_never_leaks_keys(status_code: int) -> None:
    api_secret, app_secret = "super-secret-api-key-9999", "super-secret-app-key-8888"

    def handle(_req: RecordedRequest) -> StubResponse:
        return StubResponse(status_code, "application/json", f'{{"errors":["denied {api_secret} {app_secret}"]}}', {})

    creds = http_mod.Credentials(api_key=api_secret, app_key=app_secret, site="datadoghq.com")
    with stub_mcp_server(handle) as (url, _):
        with pytest.raises(http_mod.AiGuardMcpError) as exc_info:
            mod.fetch_tool_schema(url, creds)
    assert exc_info.value.exit_code is http_mod.ExitCode.AUTH_OR_ACCESS_DENIED
    assert api_secret not in exc_info.value.message and app_secret not in exc_info.value.message


def test_redirects_are_refused() -> None:
    def handle(_req: RecordedRequest) -> StubResponse:
        return StubResponse(302, "text/plain", "redirect", {"Location": "https://example.invalid/steal"})

    creds = http_mod.Credentials(api_key="k", app_key="a", site="datadoghq.com")
    with stub_mcp_server(handle) as (url, recorded):
        with pytest.raises(http_mod.AiGuardMcpError) as exc_info:
            http_mod.initialize_session(url, creds)
    assert exc_info.value.exit_code is http_mod.ExitCode.TRANSPORT_OR_PROTOCOL_ERROR and len(recorded) == 1


def test_run_returns_invalid_input_on_bad_stdin_json(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("DD_API_KEY", "api-k")
    monkeypatch.setenv("DD_APP_KEY", "app-k")
    monkeypatch.setenv("DD_SITE", "datadoghq.com")
    monkeypatch.setattr(mod.sys, "stdin", io.StringIO("not-json"))

    assert mod.run(["call"], cwd=tmp_path) == int(http_mod.ExitCode.INVALID_INPUT)
    assert "valid JSON" in capsys.readouterr().err
