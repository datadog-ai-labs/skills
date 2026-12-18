#!/usr/bin/env python3
"""CLI for fetching the live `ai_guard_onboarding` schema and setup instructions."""

from __future__ import annotations

import argparse
import json
import sys
from enum import Enum
from pathlib import Path
from typing import Final, TypedDict

from _mcp_http import (
    AiGuardMcpError,
    Credentials,
    ExitCode,
    JsonObject,
    JsonValue,
    initialize_session,
    load_credentials,
    parse_mcp_payload,
    post_jsonrpc,
    unwrap_jsonrpc_result,
)

TOOL_NAME: Final[str] = "ai_guard_onboarding"


class Command(str, Enum):
    SCHEMA = "schema"
    CALL = "call"


class ToolSchemaOutput(TypedDict):
    name: str
    description: str
    inputSchema: JsonValue


def fetch_tool_schema(url: str, creds: Credentials) -> ToolSchemaOutput:
    session_id = initialize_session(url, creds)
    payload: JsonObject = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/list",
        "params": {},
    }
    resp = post_jsonrpc(url, creds, payload, session_id=session_id)
    result = unwrap_jsonrpc_result(parse_mcp_payload(resp.content_type, resp.body))
    tools = result.get("tools")
    if not isinstance(tools, list):
        raise AiGuardMcpError(
            ExitCode.TRANSPORT_OR_PROTOCOL_ERROR,
            "MCP tools/list response is missing a 'tools' array.",
        )
    for item in tools:
        if isinstance(item, dict) and item.get("name") == TOOL_NAME:
            input_schema = item.get("inputSchema")
            if not isinstance(input_schema, dict):
                raise AiGuardMcpError(
                    ExitCode.TRANSPORT_OR_PROTOCOL_ERROR,
                    f"Tool '{TOOL_NAME}' is missing a valid inputSchema object.",
                )
            description = item.get("description")
            return ToolSchemaOutput(
                name=TOOL_NAME,
                description=description if isinstance(description, str) else "",
                inputSchema=input_schema,
            )
    raise AiGuardMcpError(
        ExitCode.TOOL_UNAVAILABLE,
        (
            f"Tool '{TOOL_NAME}' is not available for this organization. "
            "AI Guard agentic onboarding may not be enabled for this org, or "
            "the org may have compliance restrictions (such as HIPAA)."
        ),
    )


def _extract_text_blocks(content: JsonValue) -> str:
    if not isinstance(content, list):
        return ""
    return "\n".join(
        text
        for block in content
        if isinstance(block, dict)
        and block.get("type") == "text"
        and isinstance((text := block.get("text")), str)
    )


def call_onboarding_tool(url: str, creds: Credentials, arguments: JsonObject) -> str:
    session_id = initialize_session(url, creds)
    payload: JsonObject = {
        "jsonrpc": "2.0",
        "id": 2,
        "method": "tools/call",
        "params": {"name": TOOL_NAME, "arguments": arguments},
    }
    resp = post_jsonrpc(url, creds, payload, session_id=session_id)
    result = unwrap_jsonrpc_result(parse_mcp_payload(resp.content_type, resp.body))
    text = _extract_text_blocks(result.get("content"))
    if result.get("isError") is True:
        raise AiGuardMcpError(
            ExitCode.TOOL_ERROR, text or f"Tool '{TOOL_NAME}' returned an error."
        )
    instructions = text
    try:
        decoded: JsonValue = json.loads(text)
    except json.JSONDecodeError:
        decoded = None
    if isinstance(decoded, dict) and isinstance(decoded.get("instructions"), str):
        instructions = str(decoded["instructions"])
    if not instructions.strip():
        raise AiGuardMcpError(
            ExitCode.TRANSPORT_OR_PROTOCOL_ERROR,
            f"Tool '{TOOL_NAME}' returned empty instructions.",
        )
    return instructions


def _read_arguments(args_file: Path | None) -> JsonObject:
    if args_file is not None:
        try:
            raw = args_file.read_text(encoding="utf-8")
        except OSError as error:
            raise AiGuardMcpError(
                ExitCode.INVALID_INPUT,
                f"Could not read arguments file '{args_file}': {error}.",
            ) from None
    else:
        raw = sys.stdin.read()
    try:
        parsed: JsonValue = json.loads(raw)
    except json.JSONDecodeError as error:
        raise AiGuardMcpError(
            ExitCode.INVALID_INPUT,
            f"Arguments must be valid JSON: {error.msg}.",
        ) from None
    if not isinstance(parsed, dict):
        raise AiGuardMcpError(
            ExitCode.INVALID_INPUT, "Arguments must be a JSON object."
        )
    return parsed


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Fetch schema or call Datadog MCP ai_guard_onboarding over HTTP.",
    )
    sub = parser.add_subparsers(dest="command", required=True)
    schema_cmd = sub.add_parser("schema", help="Print live ai_guard_onboarding schema.")
    schema_cmd.add_argument("--site", help="Override DD_SITE.")
    call_cmd = sub.add_parser("call", help="Call ai_guard_onboarding with JSON args.")
    call_cmd.add_argument("--site", help="Override DD_SITE.")
    call_cmd.add_argument("--args-file", type=Path, help="Read JSON args from file.")
    return parser


def run(argv: list[str] | None = None, cwd: Path | None = None) -> int:
    parsed = _build_parser().parse_args(argv)
    command = Command(parsed.command)
    work_dir = cwd or Path.cwd()
    try:
        creds = load_credentials(work_dir, explicit_site=parsed.site)
        endpoint = creds.endpoint_url()
        if command is Command.SCHEMA:
            print(json.dumps(fetch_tool_schema(endpoint, creds), indent=2))
        else:
            args = _read_arguments(parsed.args_file)
            print(call_onboarding_tool(endpoint, creds, args))
    except AiGuardMcpError as error:
        print(f"error: {error.message}", file=sys.stderr)
        return int(error.exit_code)
    return int(ExitCode.OK)


if __name__ == "__main__":
    raise SystemExit(run())
