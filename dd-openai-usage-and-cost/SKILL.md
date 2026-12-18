---
name: dd-openai-usage-and-cost
description: Connects an OpenAI organization to Datadog so the user can see its API usage metrics in Datadog and its costs in Cloud Cost Management. Use when the user wants OpenAI API usage or cost data in Datadog, or asks to connect or configure the Datadog OpenAI or OpenAI Usage and Costs integration. Not for tracing OpenAI calls from application code (use dd-instrument-llmo), OpenAI Codex usage (use dd-openai-codex-onboarding), ChatGPT Enterprise usage (use dd-chatgpt-enterprise-onboarding), or changing an existing OpenAI account.
metadata:
  version: "1.0.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,openai,integration,metrics,cost,ccm
  alwaysApply: "false"
  tools: pup,python3
---

# Datadog OpenAI Usage and Costs Integration

**Estimated time:** < 10 minutes

Use `scripts/setup.py` relative to this file. It owns opening the OpenAI Admin keys page, hidden admin key
entry in a separate terminal, the OpenAI key check, Pup validation, duplicate prevention, one-shot
registration, the registration check, and secret redaction. Do not reproduce its API reads or writes.

The integration collects, for one OpenAI organization:

- **Usage metrics** (always on): organization-wide API usage as `openai.*` metrics, such as
  `openai.completions.*`, `openai.embeddings.*`, `openai.images.*`, `openai.audio_*` and
  `openai.vector_stores.*`, tagged with the model and project.
- **Costs** (on by default here): OpenAI organization costs in Cloud Cost Management (CCM), for the past
  15 months, within about 24 hours.

Out of scope: tracing an application's own OpenAI calls. That is LLM Observability instrumentation (the
`dd-instrument-llmo` skill), not this integration. Admin keys cannot call model endpoints, so this account
cannot run LLM Observability evaluations either.

## Phase 0: Preflight

**Datadog for Government is not supported.** If `pup auth status` reports a `ddog-gov.com` site, stop and tell
the user to set up the integration from the Datadog app instead. The script refuses Government sites too.

**Pup.** Installed and authenticated. The setup script performs every Datadog request through `pup api`, which
owns authentication selection, OAuth refresh, site, and organization selection, and it validates Pup itself
before touching anything:

```bash
pup auth status
```

- `authenticated: true` → continue.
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

**Desktop session.** Key entry needs a local graphical terminal: Terminal.app on macOS; gnome-terminal,
konsole, xterm or x-terminal-emulator with `DISPLAY` or `WAYLAND_DISPLAY` set on Linux; a console on Windows
or WSL; or a new tmux window when the agent session runs inside tmux, which also works on headless hosts. If
none is available, such as over SSH without tmux or in a container, stop before approval and ask the user to
run this from a machine with a desktop session or inside tmux.

**OpenAI admin key.** Only OpenAI organization owners can create one, and OpenAI shows it only once. A
**project key** (`sk-proj-...`) cannot read organization usage or costs, so the script refuses it. If the
user is not an organization owner, stop before approval: ask them to have an owner run the setup.

**Costs.** Appear in Cloud Cost Management only if the Datadog org uses CCM.

### Confirm the logged-in Datadog org

Read the org's name from the same pup session this run uses with `pup api /api/v2/current_user` (the `name` of
the `orgs` entry under `included`; the site is the one `pup auth status` reported). Then ask once with the
host's native question tool (for example Claude Code's `AskUserQuestion`), options **Yes** and **No**:

> Do you want to set up this integration for the Datadog org **<org name>** on **<site>**?

- **Yes** → continue.
- **No** → stop. Have the user sign pup into the right org, then ask again. Never continue on an org the user
  did not confirm.

## Workflow

Ask every question with the host's native question tool, never as a line of chat. In a host with no such tool,
ask the same question in chat as a short numbered list of the options and wait for the answer. A question
takes two to four options and the tool adds a free-text **Other** choice itself; never add your own "Other".

```markdown
- [ ] Existing accounts checked
- [ ] Values gathered (name, costs, custom tags)
- [ ] Approval received
- [ ] setup.py ran; status recorded
- [ ] Result handled per Results and recovery
- [ ] Background verification started and reported
```

1. **Check for existing accounts** (read-only; no key is requested):

   ```bash
   python3 <SKILL_DIR>/scripts/setup.py --list-accounts
   ```

   If `accounts` is not empty, tell the user each account's `name` and whether it collects costs
   (`cost_data_enabled`), and ask whether to connect **another** OpenAI organization or stop because theirs
   is already connected. Each OpenAI organization needs only one account. If they stop, skip to
   [Getting the Most Out of Your Integration](#getting-the-most-out-of-your-integration).

2. **Gather values** in one question-tool call whose questions are:

   - **Datadog integration display name:** recommend a name that identifies the OpenAI organization, such as
     `openai-production`, as the first option; any other name goes into the built-in **Other** choice. It
     must differ from the names listed in step 1.
   - **Costs:** "Which OpenAI data should Datadog collect besides usage metrics, which are always
     collected?", options **Usage metrics and costs (recommended)**, which adds organization costs in Cloud
     Cost Management, and **Usage metrics only**.
   - **Custom tags (optional):** one multi-select question with the options `No tags`, `env:prod` and
     `env:staging`; custom `key:value` tags (such as `team:ml`) go into **Other**, separated by commas or
     spaces. `No tags` alone means none. Each tag needs a non-empty key and value, and no spaces or commas.

3. **Ask for approval** once. Nothing has been opened yet: the Admin keys page opens only after this approval,
   as part of the setup run.
   - **Title:** `Approve OpenAI Usage and Costs setup`
   - **Question:**

     > May I run the interactive setup? It will:
     >
     > - Open the OpenAI Admin keys page in your browser.
     > - Ask you to paste a new OpenAI admin key into a hidden prompt in a new terminal.
     > - Check the key with OpenAI.
     > - Register the Datadog account **<NAME>**, collecting usage metrics<, and costs in Cloud Cost Management>.
     > - Check in the background that usage metrics arrive.
     >
     > The key is never visible to the agent, and will not be printed, passed as a command argument, stored in a file, or returned in output.
   - **Approve option:** `Approve and open the Admin keys page`
   - **Cancel option:** `Cancel without making changes`

   Never ask the user to paste the key into chat, and never pass it through a command argument, environment
   variable, shell pipe, redirected input, or file. If the user pastes it into chat anyway, do not use it:
   tell them to revoke it on the Admin keys page, create a new one, and rerun.

4. **After approval, tell the user how to create the key**, as a numbered list, then run the setup script:

   1. On the OpenAI Admin keys page that opens
      (`https://platform.openai.com/settings/organization/admin-keys`), select **Create new admin key**
      and name it (for example `Datadog`).
   2. Copy the key. OpenAI shows it only once. **Do not paste it into this chat**: paste it into the secure
      terminal prompt that opens.

   ```bash
   python3 <SKILL_DIR>/scripts/setup.py --account-name "<NAME>"
   ```

   Append `--disable-cost-data` if the user chose usage metrics only, and `--custom-tags <key:value>` once per
   custom tag. On Windows, use `python` and one line. Pup picks the Datadog site from `DD_SITE` (default
   `datadoghq.com`): if the user's Pup session is on another site, run the command with `DD_SITE` set to it
   (e.g. `datadoghq.eu`); if they selected a named Pup organization session, also set `DD_ORG` to that
   session's name. Set them the way the shell expects: a `NAME=value` prefix on POSIX shells,
   `$env:NAME="value";` in PowerShell, or `set "NAME=value" &&` in cmd.exe. Do not detach the process or
   redirect its input.

   Use the longest command timeout your tool allows (at least 10 minutes): the hidden prompt waits up to
   5 minutes for the key, and killing the command during registration leaves the outcome unknown. If the user
   closes the Admin keys page by mistake, `setup.py --open-key-page` reopens it without touching the running
   setup.

5. **Point the user to the new terminal.** The script opens a new graphical terminal, a new tmux window named
   `openai-token` when the agent session runs inside tmux, or a Windows console for hidden key entry, and fails
   instead of prompting in place. Tell the user to paste the admin key there once they have created it.

6. **Handle the result** per [Results and recovery](#results-and-recovery). Start verification only after
   `complete`.

7. **Verify in the background** per
   [Getting the Most Out of Your Integration](#getting-the-most-out-of-your-integration).

Before asking for a key, the setup run lists the accounts again: an account with the same display name returns
`already_configured` without requesting a key, and several fail closed. The script checks the key with OpenAI
before anything reaches Datadog, never POSTs twice, and keeps the key in memory only.

## Results and recovery

Report the script's status, warnings and error reason without exposing credentials. On failure, the script
prints `status: error` and an `error.reason`.

| Result | Action |
| --- | --- |
| `complete` | Account registered; continue with [Getting the Most Out of Your Integration](#getting-the-most-out-of-your-integration). |
| `complete` with warning `post_reported_error_but_account_exists` | The account exists even though the registration request reported an error; continue as for `complete`. |
| `already_configured` | An account with this name exists and was left unchanged; no key was requested. If `settings_differ` is present, tell the user the account's costs setting differs from what they asked for. If a warning starts with `dataflow_broken:`, collection is failing, usually because the admin key was revoked or expired. For either, send the user to the integration tile (`links.integration_tile`) to update the account. Do not start verification. |
| `admin_key_required` | The user pasted a project key; nothing was written. Ask them to create an admin key on the Admin keys page (organization owners only) and rerun. |
| `invalid_openai_key`, `openai_key_rejected` | Nothing was written to Datadog. Ask the user to create a fresh admin key and rerun. |
| `openai_check_failed` | OpenAI could not be reached or answered with a temporary error, so the key was neither accepted nor rejected; nothing was written. Rerun shortly, and make sure the network allows `api.openai.com`. |
| `credential_entry_timeout`, `terminal_helper_not_connected`, `credential_entry_cancelled` | Nothing was written. Ask whether the user is ready, then rerun the same command. |
| `terminal_launch_failed`, `terminal_launch_unsupported`, `interactive_tty_required` | Nothing was written. Follow the **Desktop session** item in Phase 0, or point the user to the integration tile to enter the key there. |
| `datadog_create_failed` | Datadog refused the account and nothing was written. Report `details.pup_error.http_status`. A 422 usually means Datadog could not use the key (not an admin key, or revoked); create a fresh admin key and rerun. Fix any other cause before rerunning. |
| `duplicate_datadog_accounts` | Several accounts share the name. Point the user to the integration tile to clean them up, and do not create another. |
| `ambiguous_datadog_post` | The write may still land, so do not rerun. Run `--list-accounts`: if the name is listed, the account was created. If not, send the user to the integration tile to check. |
| `datadog_account_not_visible` | Datadog accepted the account, but the registration check could not see it. Wait a minute and run `--list-accounts`; do not rerun setup. |
| `pup_not_authenticated`, `pup_authentication_failed`, `pup_scopes_missing` | Run `pup auth refresh`; if that fails, ask before running `pup auth login` with the reported missing scopes. |
| `pup_cli_missing`, `pup_cli_outdated` | Ask before installing or upgrading Pup (see Phase 0), then rerun. |
| `datadog_gov_unsupported` | Stop: set up the integration from the Datadog app instead. |
| Any other reason | Relay `error.message` and fix the cause before rerunning. If the key had already been entered, run `--list-accounts` first. |

This skill does not change or delete an existing account. To update one (a new key, costs on or off, tags),
point the user to the Datadog OpenAI integration tile (`links.integration_tile`, or `/integrations/openai` on
their Datadog app host).

## Getting the Most Out of Your Integration

After the setup script returns `complete`, confirm that data is arriving, then show the user what they can do
with it, without blocking the conversation:

1. Start a background subagent with this task, using `python` instead of `python3` on Windows. The subagent
   runs in a fresh shell, so give it the **same `DD_SITE` and `DD_ORG` settings setup used**; otherwise it
   falls back to the default site and could check the wrong one:

   > Run `python3 <SKILL_DIR>/scripts/verify_data.py --account-name "<NAME>"` with the same `DD_SITE` and
   > `DD_ORG` setup used (omit any it did not set), passed through the execution tool's environment settings
   > or set in the same shell invocation. Run it with a command timeout of at least 16 minutes. It polls
   > Datadog for up to 15 minutes and prints JSON. Do not retry it or change anything. Report back its
   > `status` (`succeeded`, `failed`, or `error`), `checks`, `links`, `cost_data_enabled`, `message`, and any
   > `error` object.

2. Tell the user:

   > "Your OpenAI Usage and Costs integration is set up! I'm now checking in the background that your usage
   > metrics are arriving in Datadog. This can take up to 15 minutes, and I'll let you know as soon as they
   > show up. Feel free to keep working in the meantime."

3. When the subagent reports, relay the result.

If no subagent tool is available, run the same command yourself and report the result the same way.

**`succeeded`: celebrate.** Lead with an upbeat headline that starts with 🎉, such as "🎉 Your OpenAI usage
metrics are now live in Datadog!". Do not list what was set up. Then, in a few lines:

- **Where to see it:** the `links.metrics` link (an `openai.*` metric from this account in the Metrics
  Explorer). Usage points are stamped with when the usage happened, so tell the user to widen the time range if
  the graph looks empty.
- **When to expect costs:** when `cost_data_enabled` is `true`, OpenAI costs appear in Cloud Cost Management
  (`links.costs`) within about 24 hours.
- **What to do next**, a sentence each: chart token usage by `model` and `project_name`; set a monitor on
  token usage to catch spikes; and, once costs arrive, break down OpenAI spend by project in Cloud Cost
  Management.

Only describe what the script confirmed.

**`failed`:** stay encouraging and relay the script's `message`. Metrics only exist for API usage, OpenAI
reports usage with a delay, and the first data can take longer to appear; suggest checking `openai.*` metrics
later before treating it as broken.

**`error`:** report the reason. For `datadog_read_not_permitted`, ask before running the reported
`pup auth login --extra-scopes ...` command.
