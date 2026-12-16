---
name: dd-instrument-ai-guard
description: Sets up Datadog AI Guard in an LLM application (Python or Node.js sending data through a Datadog Agent) by fetching the live `ai_guard_onboarding` MCP tool schema and project-specific instructions directly from Datadog's MCP endpoint over HTTP, then applying the approved changes. Use when asked to install, enable, set up, or configure Datadog AI Guard for an LLM or AI agent application. Not for App and API Protection (use dd-instrument-aap) or standalone LLM Observability (use dd-instrument-llmo).
metadata:
  version: "0.1.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,ai-guard,security,llm,genai,agents,instrumentation,python,nodejs
  alwaysApply: "false"
---

# Datadog AI Guard

Datadog AI Guard detects and blocks prompt injections, jailbreaks, and unsafe tool or model actions in LLM applications. It reports through a Datadog Agent.

## How it works

- **Live instructions from Datadog MCP over HTTP.** This skill does not hardcode SDK version tables, environment variables, or the `ai_guard_onboarding` input schema. Its stdlib-only helper script `scripts/ai_guard_mcp.py` calls `https://mcp.<DD_SITE>/v1/mcp?toolsets=onboarding` directly over HTTP (performing the MCP `initialize` session handshake, fetching the live `ai_guard_onboarding` schema via `tools/list`, and invoking `tools/call`), so no Datadog MCP client configuration is required in the user's coding agent.
- **Credentials.** `DD_API_KEY`, `DD_APP_KEY`, and `DD_SITE` come from the terminal environment (for example from the Datadog onboarding page or `dd-account-setup`) or from a gitignored `.env.local` / `.env` file (`shell env > .env.local > .env`). Never print key values in the conversation or commit them to project files.
- **Datadog Agent.** AI Guard requires a Datadog Agent. When dispatched through `dd-orchestrator`, the orchestrator schedules the platform Agent installer before this skill. Do not install or reconfigure an externally managed Agent outside the instructions returned by `ai_guard_onboarding`.
- **Fail closed.** If `ai_guard_onboarding` cannot be listed or invoked, stop and report the exact blocker. Never substitute assumptions, training-data knowledge, or guessed setup steps.

## Set up

Copy these steps into your reply and tick them off as you go. Resolve `<SKILL_DIR>` to the directory containing this `SKILL.md`.

1. **Choose the target.** List the repository by file and directory names. Each directory with an application dependency manifest (such as `pyproject.toml`, `requirements.txt`, or `package.json`) is a candidate. When several candidates exist, ask the user which service to instrument and wait for their reply. Keep later reads and edits inside the chosen target.

2. **Fetch the live `ai_guard_onboarding` schema.** Run:

   ```bash
   python3 "<SKILL_DIR>/scripts/ai_guard_mcp.py" schema
   ```

   Pass `--site <DD_SITE>` only when the user explicitly specified a site that differs from the environment.

   If the command exits non-zero, **stop immediately** and report the blocker to the user without editing any files:
   - Exit `3` (missing credentials): ask the user to run `dd-account-setup` or export `DD_API_KEY`, `DD_APP_KEY`, and `DD_SITE` in this terminal.
   - Exit `4` (unsupported site): tell the user that Datadog MCP Server is not supported on that site (for example `ddog-gov.com`).
   - Exit `5` (auth or access denied): tell the user to verify `DD_API_KEY`, `DD_APP_KEY`, `DD_SITE`, and that MCP access is enabled for their Datadog organization.
   - Exit `6` (tool unavailable): tell the user that `ai_guard_onboarding` is not available for their organization (AI Guard agentic onboarding may not be enabled for this org, or the org may have compliance restrictions such as HIPAA).
   - Exit `8` (transport/protocol error): report the network or server error and ask the user to retry once connectivity is restored.

3. **Inspect the project against the live schema.** Read the `description` and `inputSchema` printed in Step 2 carefully. Inspect the target's dependency manifests, application entry points, LLM client imports/calls, existing Datadog tracer / LLM Observability configuration, and deployment configuration (Kubernetes manifests, Dockerfile, Compose, ECS task definitions, etc.) to determine every required and applicable optional argument:
   - Follow every rule and enum in the returned `inputSchema` descriptions verbatim.
   - Never guess `ddServiceName` or `ddEnv`: pass them only when the codebase explicitly sets them.
   - Never invent a generic `repoName` like `"app"` unless the project configuration confirms it.
   - When a required fact (such as deployment environment or whether a tracer is injected externally) cannot be determined from the repository, ask the user before calling the tool.

4. **Retrieve project-specific setup instructions.** Send the JSON arguments object on stdin (never embed secrets):

   ```bash
   python3 "<SKILL_DIR>/scripts/ai_guard_mcp.py" call <<'JSON'
   { ...arguments matching the live inputSchema... }
   JSON
   ```

   - If the command exits `7` (tool validation error), read the error message on stderr, correct the arguments (asking the user if a missing fact cannot be read from the repo), and retry.
   - If instructions still cannot be retrieved, stop and report the blocker instead of guessing.

5. **Confirm and apply the changes.** Present a concise plan summarizing the files, dependencies, and configuration changes required by the returned instructions, and **ask the user to approve before modifying files**. After approval, apply every required step from the returned instructions faithfully without adding unrelated changes or writing API/App keys into tracked files.

6. **Verify and summarize.** Run the project's build, typecheck, or test command to confirm the edits do not break the application, and fix any error your edits introduced. End with a short summary:

```text
AI Guard: configured | blocked (<reason>)
Target: <language> on <deploymentEnvironment> (<service or repo>)
Changed: <files, or none>
Checks: <build/test checks run, and any remaining user steps such as deploying or confirming traces in Datadog AI Guard>
```
