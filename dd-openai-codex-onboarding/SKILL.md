---
name: dd-openai-codex-onboarding
description: Connects an OpenAI Codex workspace to Datadog so the user can see Codex usage, code attribution and turn-level metrics, and Codex's effect on delivery in AI Impact. Use when the user wants Codex usage or cost metrics in Datadog, wants Codex in AI Impact, or asks to connect or configure the Datadog OpenAI Codex integration — even when they only ask to see or track Codex usage, spend or analytics. Not for OpenAI API usage and costs (use dd-openai-onboarding), or changing an existing Codex account.
metadata:
  version: "1.0.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,openai,codex,ai,integration,metrics,ai-impact
  alwaysApply: "false"
  tools: pup,python3
---

# Datadog OpenAI Codex Integration

Use `scripts/setup.py` relative to this file. It owns opening the OpenAI Admin console pages, hidden Admin
key entry, Pup validation, duplicate prevention, one-shot registration, the registration check (that the new
account is listed), and secret redaction. Do not reproduce its API reads or writes.

The integration collects, for one Codex workspace:

- **Usage metrics** (always on): Codex usage, tokens, credits, code attribution and code review, collected
  once per day.
- **AI Impact attribution** (on by default): Codex engagement in AI Impact and the Delivery Performance
  Explorer.
- **Codex turn metrics** (on by default): turn-level identity, classification, token usage, credits,
  estimated cost and tool activity, hourly.

## Phase 0: Preflight

**Datadog for Government is not supported.** If `pup auth status` reports a `ddog-gov.com` site, stop and tell
the user to set up the integration from the Datadog app instead. The script refuses Government sites too.

**Pup.** Installed and authenticated. The setup script performs every Datadog request through `pup api`, which
owns authentication selection, OAuth refresh, site, and organization selection, and it validates Pup itself
before touching anything:

```bash
pup auth status
```

- `authenticated: true` → the organization in the response is where the account will be registered. If it may
  not be the intended one, run `pup auth login` and have the user select the organization in the browser
  flow; do not ask them to type an organization name or an org UUID.
- `pup` is missing → ask before installing it: `brew tap datadog-labs/pack && brew install
  datadog-labs/pack/pup` (macOS or Linux with Homebrew), `curl -fsSL
  https://raw.githubusercontent.com/DataDog/pup/main/install.sh | sh`, or `npm install -g @datadog/pup`
  (Windows or anywhere with npm); see https://github.com/DataDog/pup. Then run `pup auth login`.
- `authenticated: false` → ask before running `pup auth login`, and do not ask the user to create or export
  Datadog API or application keys.

**Pup version.** The setup script uses Pup v2 CLI flags (such as `--no-envelope`); Pup 1.x fails with an
opaque `pup_request_failed`. Check `pup --version`: a major version of 2 or later is required. If it is older,
ask before upgrading it with the official installer or npm as above.

**Python.** The flow runs `scripts/setup.py`, so confirm Python 3 is on `PATH` before starting
(`command -v python3`; on Windows, `Get-Command python -ErrorAction SilentlyContinue`). If it is missing, ask
the user to install it and stop.

**OpenAI.** The workspace must be an OpenAI enterprise workspace (ChatGPT Enterprise, Edu or Healthcare) with
Codex enabled, and the user must have the **Owner** or **Admin** role in that workspace to create its Admin key.

### Confirm the logged-in Datadog org

Read the org's name from the same pup session this run uses with `pup api /api/v2/current_user` (the `name` of
the `orgs` entry under `included`; the site is the one `pup auth status` reported). Then ask once with the
host's native selector:

> Do you want to set up this integration for the Datadog org **<org name>** on **<site>**?

- **Yes** → continue.
- **No** → stop. Have the user sign pup into the right org, then ask again. Never continue on an org the user
  did not confirm.

## Workflow

Ask every question with the host's native question tool, never as a line of chat.

1. **Get the workspace ID.** Open the OpenAI Admin console:

   ```bash
   python3 <SKILL_DIR>/scripts/setup.py --open-workspace-page
   ```

   Tell the user to sign in and pick the Codex workspace to connect, and that the **workspace ID is the string
   after `/workspace/`** in the page's address. Then ask for it with a free-text question. It is not a
   secret.

2. **Check for an existing account.**

   ```bash
   python3 <SKILL_DIR>/scripts/setup.py --list-accounts
   ```

   If an account in `accounts` has this `workspace_id`, the workspace is already connected: tell the user its
   name and which data it collects (`ai_impact_enabled`, `turn_metrics_enabled`), skip to
   [Getting the Most Out of Your Integration](#getting-the-most-out-of-your-integration), and do not create a
   second account.

3. **Ask which data to collect** in one multi-select question, with both options selected by default:

   > Which Codex data should Datadog collect besides usage metrics, which are always collected?

   Give each option its description, so the user knows what they are choosing:

   - **Use for attribution in AI Impact** (recommended): counts Codex use in AI Impact and the Delivery
     Performance Explorer, so you can see how Codex affects your team's delivery.
   - **Codex turn metrics** (recommended): hourly metrics for each Codex turn: who ran it, what kind of task
     it was, tokens, credits, estimated cost and tool use.

   Wait for the answer before step 4.

4. **Ask for approval** once. Nothing has been opened yet: the Admin keys page opens only after this
   approval, as part of the setup run.
   - **Title:** `Approve OpenAI Codex integration setup`
   - **Question:**

     > May I run the interactive setup? It will:
     >
     > - Open your workspace's Admin keys page in the OpenAI Admin console.
     > - Ask you to paste the new Admin key into a hidden terminal prompt.
     > - Register the Datadog OpenAI Codex account for workspace <WORKSPACE_ID>, collecting usage metrics<, AI Impact attribution><, turn metrics>.
     > - Verify the account.
     >
     > The key is never visible to the agent, and will not be printed, passed as a command argument, stored in a file, or returned in output.
   - **Approve option:** `Approve and open the Admin keys page`
   - **Cancel option:** `Cancel without making changes`

   Never ask the user to paste the Admin key into chat, and never pass it through a command argument,
   environment variable, shell pipe, redirected input, or file. If the user pastes it into chat anyway, do not
   use it: tell them to revoke it in the Admin console, create a new one, and rerun.

5. **After approval, tell the user how to create the key**, as a numbered list, then run the setup script:

   1. On the Admin keys page that opens, select **Create new admin key**. Name it (for example `Datadog`) and
      pick an expiration.
   2. Under **Permissions**, choose **Restricted** and set **Codex analytics API** to **Read**
      (`codex.enterprise.analytics.read`).
   3. Also grant `chatgpt.enterprise.compliance_logs_platform.workspace_analytics.read`, which Codex turn
      metrics need. Granting it now means turning turn metrics on later never needs a new key.
   4. Select **Submit** and copy the secret. OpenAI shows it only once. **Do not paste it into this chat**:
      paste it into the secure terminal prompt that opens.

   ```bash
   python3 <SKILL_DIR>/scripts/setup.py --workspace-id "<WORKSPACE_ID>"
   ```

   The script opens the Admin keys page, then the hidden key prompt. Append `--disable-ai-impact` and/or
   `--disable-turn-metrics` for each option the user unticked. The Datadog account is named
   `OpenAI Codex <WORKSPACE_ID>`; pass `--account-name` only if the user asked for a different name. If the
   user selected a named Pup organization session, set `DD_ORG` to that session's name. On Windows, use
   `python` and one line. Do not detach the process or redirect its input.

   Use the longest command timeout your tool allows (at least 10 minutes): the hidden prompt waits up to
   5 minutes for the key, and killing the command during registration leaves the outcome unknown. If the user
   closes the Admin keys page by mistake, `setup.py --open-key-page --workspace-id "<WORKSPACE_ID>"` reopens it
   without touching the running setup.

6. **Point the user to the new terminal.** The script opens a new graphical terminal, a new tmux window when
   the agent session runs inside tmux, or a Windows console for hidden key entry. Tell the user to paste the
   Admin key there once they have created it.

7. **Check `status`** in the script's JSON output:
   - `complete` or `already_configured` → celebrate, as in
     [Getting the Most Out of Your Integration](#getting-the-most-out-of-your-integration).
   - `error` → act on it as in [Results and recovery](#results-and-recovery) and stop.

## Results and recovery

Report the script's status, warnings and error reason without exposing credentials.

| Result | Action |
| --- | --- |
| `complete` | Account registered; celebrate. |
| `complete` with warning `post_reported_error_but_account_exists` | The account exists even though the registration request reported an error; celebrate. |
| `already_configured` | This workspace (or this name) already has an account, and no key was requested. Compare its `ai_impact_enabled` and `turn_metrics_enabled` with what the user asked for and tell them about any difference, then celebrate. |
| `invalid_workspace_id` | Ask for the workspace ID again: the string after `/workspace/` in the Admin console address. |
| `terminal_launch_failed`, `terminal_launch_unsupported`, `terminal_helper_not_connected` | The key terminal could not be opened or did not connect within 60 seconds; the script never prompts in place. Point the user to the OpenAI Codex integration tile (`/integrations/openai-codex` on their Datadog app host) to enter the key there. |
| `invalid_codex_admin_key`, `datadog_create_failed` | The key was rejected, or Datadog refused the account. Check that the key is a workspace Admin key for this workspace (API Platform organization keys do not work) with Codex analytics API set to Read. Create a replacement key and rerun only after confirming that Datadog did not create the account. |
| `datadog_account_not_visible` | Datadog accepted the account, but the registration check could not see it. Run `--list-accounts` before rerunning, or a rerun can create a duplicate. |
| `datadog_account_name_conflict` | The requested `--account-name` already belongs to a different Codex workspace, so nothing was created. Rerun without `--account-name` (the default name includes the workspace ID) or with another name. |
| `ambiguous_datadog_post` | The write may still land, so do not rerun. Run `--list-accounts`: if the workspace is listed, the account was created. If not, send the user to the integration tile to check. |
| `duplicate_datadog_accounts` | Several accounts already use this workspace or name. Point the user to the integration tile to clean them up. |
| `pup_not_authenticated`, `pup_authentication_failed`, `pup_scopes_missing` | Run `pup auth refresh`; if that fails, ask before running `pup auth login` with the reported missing scopes. |
| `pup_cli_outdated` | The installed Pup is older than v2; ask before upgrading it, then rerun. |
| Any other status | Relay the script's message and reason code, and rerun once the cause is fixed. |

This skill does not change an existing account. To update one (a new key, or a toggle), point the user to the
Datadog OpenAI Codex integration tile (`/integrations/openai-codex` on their Datadog app host). Do not delete or
recreate the account.

## Getting the Most Out of Your Integration

When the setup script returns `complete` (or `already_configured`), the integration is set up: **celebrate
right away**. Do not wait for or check for metrics. Datadog collects Codex usage once per day, so there is
usually nothing to see yet, and that is expected.

Lead with an upbeat headline that starts with 🎉 and names the workspace, such as "🎉 Your OpenAI Codex
workspace <WORKSPACE_ID> is now connected to Datadog!". Do not list what was set up. Then, in a few lines:

- **When to expect data:** usage metrics are collected once per day, so they can take up to a day to appear.
  If turn metrics are on, they are collected hourly, so they usually show up within about an hour.
- **Where to see it**, as clickable links from the script's `links`: the **OpenAI Codex Overview** dashboard
  (`links.dashboards`), and Codex metrics in the Metrics Explorer (`links.metrics_explorer`).
- **What to do next**, a sentence each:
  - If AI Impact attribution is on, see Codex's effect on delivery in the Delivery Performance Explorer once
    data arrives.
  - Enable the **Usage metrics stopped reporting** monitor from the integration (`links.integration_tile`),
    so the team hears about it if collection ever stops.

If turn metrics are on and the Admin key turns out to lack the turn-metrics permission, only the turn-metrics
data flow reports a configuration error on the integration tile; usage metrics keep working. Mention this only
if the user asks why turn metrics are missing.
