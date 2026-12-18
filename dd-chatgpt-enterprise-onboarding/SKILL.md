---
name: dd-chatgpt-enterprise-onboarding
description: Connects a ChatGPT Enterprise workspace to Datadog so the user can see its usage, tokens, credits and estimated costs across ChatGPT Chat, ChatGPT Work and Codex in Agent Console and Cloud Cost Management. Use when the user wants ChatGPT Enterprise usage or cost data in Datadog, or asks to connect or configure the Datadog ChatGPT Enterprise integration — even when they only ask to track or break down ChatGPT spending or usage. Not for OpenAI API usage and costs (use dd-openai-onboarding), Codex analytics and AI Impact (use dd-openai-codex-onboarding), or changing an existing ChatGPT Enterprise account.
metadata:
  version: "1.0.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,openai,chatgpt,chatgpt-enterprise,ai,integration,metrics,cloud-cost
  alwaysApply: "false"
  tools: pup,python3
---

# Datadog ChatGPT Enterprise Integration

Use `scripts/setup.py` relative to this file. It owns opening the OpenAI console pages needed for setup,
hidden Admin key entry, a read-only check with OpenAI that the key can read this organization's costs, Pup
validation, duplicate prevention, one-shot registration, the registration check (that the new account is
listed), and secret redaction. Do not reproduce its API reads or writes.

The integration collects OpenAI Costs records for one OpenAI organization's Enterprise usage: activity,
input/cached/output tokens, credits and estimated USD costs across ChatGPT Chat, ChatGPT Work and Codex, broken
down by product, model and user where OpenAI provides them. Data is collected hourly. Reported costs are
estimates, not invoice amounts.

- **Usage in Agent Console** (on by default): usage and estimated costs in Datadog Agent Console.
- **Costs in Cloud Cost Management** (on by default here): ChatGPT Enterprise costs in Cloud Cost
  Management. These costs are excluded from CCM spend-monitored billing.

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

**OpenAI.** The user needs a ChatGPT Enterprise workspace with access to OpenAI's Costs API, and the **Owner**
or **Admin** role in that workspace to create its Admin key. Being a global admin or an API Platform
organization owner is not enough on its own.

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

1. **Get the OpenAI organization ID.** Open the OpenAI organization settings page:

   ```bash
   python3 <SKILL_DIR>/scripts/setup.py --open-org-page
   ```

   Tell the user to sign in and copy the **Organization ID** (it starts with `org-`). It is the API Platform
   organization ID that the Costs API uses for their Enterprise usage, **not** the ChatGPT workspace UUID or
   their Datadog organization ID; if they are unsure which one applies, they should confirm it with their
   workspace owner or OpenAI support. Then ask for it with a free-text question. It is not a secret.

2. **Check for an existing account.**

   ```bash
   python3 <SKILL_DIR>/scripts/setup.py --list-accounts
   ```

   If an account in `accounts` has this `org_id`, the organization is already connected: tell the user its
   name and which data it collects (`agent_console_enabled`, `cloud_cost_enabled`), skip to
   [Getting the Most Out of Your Integration](#getting-the-most-out-of-your-integration), and do not create a
   second account (it would count the same costs twice).

3. **Ask which data to collect** in one multi-select question, with both options selected by default:

   > Which ChatGPT Enterprise data should Datadog collect?

   - **Usage in Agent Console** (recommended)
   - **Costs in Cloud Cost Management** (recommended; not counted toward CCM billing)

   Wait for the answer before step 4. If the user unticks both, tell them the account would collect nothing,
   and ask again.

4. **Ask for approval** once. Nothing has been opened yet: the Admin keys page opens only after this
   approval, as part of the setup run.
   - **Title:** `Approve ChatGPT Enterprise integration setup`
   - **Question:**

     > May I run the interactive setup? It will:
     >
     > - Open the Admin keys page in the OpenAI Admin Console.
     > - Ask you to paste the new Admin key into a hidden terminal prompt.
     > - Check with OpenAI (read-only) that the key can read costs for organization <ORG_ID>.
     > - Register the Datadog ChatGPT Enterprise account for organization <ORG_ID>, collecting <usage in Agent Console><, costs in Cloud Cost Management>.
     > - Verify the account.
     >
     > The key is never visible to the agent, and will not be printed, passed as a command argument, stored in a file, or returned in output.
   - **Approve option:** `Approve and open the Admin keys page`
   - **Cancel option:** `Cancel without making changes`

   Never ask the user to paste the Admin key into chat, and never pass it through a command argument,
   environment variable, shell pipe, redirected input, or file. If the user pastes it into chat anyway, do not
   use it: tell them to revoke it in the Admin Console, create a new one, and rerun.

5. **After approval, tell the user how to create the key**, as a numbered list, then run the setup script:

   1. On the Admin keys page that opens, pick the ChatGPT Enterprise workspace if asked. Create the key here,
      not in the API Platform admin-key console.
   2. Select **Create new admin key**. Name it (for example `Datadog`) and pick an expiration.
   3. Workspace owners choose **Custom permissions**; workspace admins set the categories directly.
   4. Set **Costs** to **Read** and leave every other category at **None**. That is everything the
      integration uses, for both Agent Console and Cloud Cost Management.
   5. Select **Submit** and copy the secret. OpenAI shows it only once. **Do not paste it into this chat**:
      paste it into the secure terminal prompt that opens.

   ```bash
   python3 <SKILL_DIR>/scripts/setup.py --org-id "<ORG_ID>"
   ```

   The script opens the Admin keys page, then the hidden key prompt. Append `--disable-agent-console` and/or
   `--disable-cloud-cost` for each option the user unticked. The Datadog account is named
   `ChatGPT Enterprise <ORG_ID>`; pass `--account-name` only if the user asked for a different name. If the
   user selected a named Pup organization session, set `DD_ORG` to that session's name. On Windows, use
   `python` and one line. Do not redirect its input.

   **Run it as a background command** (in Claude Code, Bash with `run_in_background: true`; in other hosts,
   their background or async shell), so the chat stays free while the user creates the key. The script never
   reads its own input: the key arrives from the separate terminal over a private socket, so running in the
   background is safe. You are notified when it exits; do not poll its output while waiting. If the host has
   no background shell, run it in the foreground with the longest timeout your tool allows (at least
   10 minutes): the hidden prompt waits up to 5 minutes for the key.

   While it runs:
   - Answer the user's questions (where to find a setting, what Costs: Read covers, and so on).
   - Never start a second `setup.py --org-id` run, and never stop the running one: killing it during
     registration leaves the outcome unknown. The read-only `--list-accounts` is safe at any time.
   - If the user closes the Admin keys page by mistake, `setup.py --open-key-page` reopens it without touching
     the running setup.

6. **Point the user to the new terminal** right after starting the background run. The script opens a new
   graphical terminal, a new tmux window when the agent session runs inside tmux, or a Windows console for
   hidden key entry. Tell the user to paste the Admin key there once they have created it, and that they can
   keep asking questions here meanwhile.

7. **When the run finishes, check `status`** in the script's JSON output (the background command's output):
   - `complete` or `already_configured` → celebrate, as in
     [Getting the Most Out of Your Integration](#getting-the-most-out-of-your-integration).
   - `error` → act on it as in [Results and recovery](#results-and-recovery) and stop.

## Results and recovery

Report the script's status, warnings and error reason without exposing credentials.

| Result | Action |
| --- | --- |
| `complete` | Account registered; celebrate. |
| `complete` with warning `no_costs_data_yet` | OpenAI accepted the key and organization but has no cost records for it yet; celebrate, and say data appears once OpenAI reports usage. |
| `complete` with warning `costs_check_unavailable` | The OpenAI check could not run (network, rate limit or an OpenAI error), so the key and organization ID were not confirmed; celebrate, and say that if no data appears within a few hours, the key or organization ID is the first thing to check. |
| `complete` with warning `post_reported_error_but_account_exists` | The account exists even though the registration request reported an error; celebrate. |
| `already_configured` | This organization (or this name) already has an account, and no key was requested. Compare its `agent_console_enabled` and `cloud_cost_enabled` with what the user asked for and tell them about any difference, then celebrate. |
| `no_dataflows_selected` | Both data options were off, so nothing was created. Ask the data question again with at least one option. |
| `invalid_org_id` | Ask for the organization ID again: `org-` followed by letters and digits, from the OpenAI organization settings page. A workspace UUID does not work. |
| `terminal_launch_failed`, `terminal_launch_unsupported`, `terminal_helper_not_connected` | The key terminal could not be opened or did not connect within 60 seconds; the script never prompts in place. Point the user to the ChatGPT Enterprise integration tile (`/integrations/chatgpt-enterprise` on their Datadog app host) to enter the key there. |
| `credential_entry_timeout`, `credential_entry_cancelled` | No key was entered, and nothing was created. Rerun step 5 when the user is ready. |
| `chatgpt_key_rejected` | OpenAI refused the key for reading costs, and nothing was created. The key is usually an API Platform organization key or lacks **Costs: Read**. Have the user create a workspace Admin key in the OpenAI Admin Console with **Costs** set to **Read**, then rerun step 5. |
| `chatgpt_org_not_found` | OpenAI did not find costs for this organization with this key, and nothing was created. The `org-...` ID is usually wrong (a workspace UUID, or another organization). Ask for the organization ID again, confirmed with the workspace owner, then rerun from step 2. |
| `invalid_chatgpt_admin_key`, `datadog_create_failed` | The key was rejected, or Datadog refused the account. Check that the key is a workspace Admin key created in the OpenAI Admin Console (API Platform organization keys do not work) with **Costs** set to **Read**, and that the organization ID is right. Create a replacement key and rerun only after confirming that Datadog did not create the account. |
| `datadog_account_not_visible` | Datadog accepted the account, but the registration check could not see it. Run `--list-accounts` before rerunning, or a rerun can create a duplicate. |
| `datadog_account_name_conflict` | The requested `--account-name` already belongs to a different OpenAI organization, so nothing was created. Rerun without `--account-name` (the default name includes the organization ID) or with another name. |
| `ambiguous_datadog_post` | The write may still land, so do not rerun. Run `--list-accounts`: if the organization is listed, the account was created. If not, send the user to the integration tile to check. |
| `duplicate_datadog_accounts` | Several accounts already use this organization or name. Point the user to the integration tile to clean them up. |
| `pup_not_authenticated`, `pup_authentication_failed`, `pup_scopes_missing` | Run `pup auth refresh`; if that fails, ask before running `pup auth login` with the reported missing scopes. |
| `pup_cli_outdated` | The installed Pup is older than v2; ask before upgrading it, then rerun. |
| Any other status | Relay the script's message and reason code, and rerun once the cause is fixed. |

This skill does not change an existing account. To update one (a new key, or a toggle), point the user to the
Datadog ChatGPT Enterprise integration tile (`/integrations/chatgpt-enterprise` on their Datadog app host). Do
not delete or recreate the account.

## Getting the Most Out of Your Integration

When the setup script returns `complete` (or `already_configured`), the integration is set up: **celebrate
right away**. Do not wait for or check for metrics. Datadog collects ChatGPT Enterprise costs hourly, and
OpenAI reports recent activity with a delay, so there is often nothing to see yet, and that is expected.

Lead with an upbeat headline that starts with 🎉 and names the organization, such as "🎉 ChatGPT Enterprise
(<ORG_ID>) is now connected to Datadog!". Do not list what was set up. Then, in a few lines:

- **When to expect data:** data OpenAI already has appears within about an hour; the most recent activity can
  take longer because of OpenAI's reporting delay.
- **Where to see it**, as clickable links from the script's `links`: usage and estimated costs in **Agent
  Console** (`links.agent_console`), ChatGPT Enterprise costs in **Cloud Cost Management**
  (`links.cloud_cost`, if that option is on), and the `openai.chatgpt.*` metrics in the Metrics Explorer
  (`links.metrics_explorer`).
- **What to do next**, a sentence each:
  - Break spend down by `product` (Chat, Work, Codex), `model` and `user_email` in Agent Console to see who
    and what drives usage.
  - Create a monitor on `openai.chatgpt.cost.estimated_usd` or `openai.chatgpt.cost.credits` so the team
    hears about a spending spike. Credits and USD are separate units; do not add them together.
  - If the team uses Codex, connect it with `dd-openai-codex-onboarding` for Codex analytics and AI Impact.

If data never appears, the usual causes are a key created in the wrong workspace or without **Costs: Read**,
or an organization ID that does not match the Enterprise usage. Mention this only if the user asks.
