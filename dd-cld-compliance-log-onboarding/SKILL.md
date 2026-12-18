---
name: dd-cld-compliance-log-onboarding
description: Connects an Anthropic organization's audit activity to Datadog so the user can see Claude compliance logs — SSO sign-ins, API key lifecycle, member and role changes, and chat and file access — in Log Explorer and Cloud SIEM. Use when the user wants Claude or Anthropic compliance or audit logs in Datadog, or asks to connect, configure, or repair the Datadog Claude Compliance integration — even when they only ask about who signs in to Claude, member and role changes, or who accessed which conversation or file. Not for Anthropic API usage and cost data (use dd-anthropic-usage-and-costs-onboarding), or tracing LLM calls in an application (use dd-instrument-llmo).
metadata:
  version: "1.0.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,anthropic,claude,integration,logs,security,siem
  alwaysApply: "false"
  tools: pup,python3
---

# Datadog Claude Compliance Logs Integration

**Estimated time:** < 10 minutes

This skill connects an Anthropic organization's audit activity to Datadog. The
integration (`claude-compliance`) ingests compliance logs from Anthropic's
Compliance API — SSO sign-ins and authentication events, API key lifecycle,
member and role changes, and Claude chat and file access — tagged
`source:claude-compliance-logs` in Log Explorer, with Cloud SIEM detection
rules and an out-of-the-box dashboard and monitor. Audit logs are the only
data it collects and are always on; there is nothing to toggle.

Use `scripts/setup.py` relative to this file. It owns browser handoff, hidden
key entry in a separate terminal, the Anthropic key check, Pup OAuth
validation, duplicate prevention, one-shot registration, and secret redaction
(it registers the account through the [Claude Compliance Integration
accounts](https://docs.datadoghq.com/api/latest/claude-compliance-integration/)
API, `POST /api/v2/integration-interfaces/claude-compliance/accounts`).
Do not reproduce its API reads or writes, except the read-only account
listing under [Results and recovery](#results-and-recovery).

## Phase 0: Preflight

**Datadog for Government is not supported.** If `pup auth status` reports a
`ddog-gov.com` site, stop and tell the user to set up the integration from the
Datadog app instead. The script refuses Government sites too.

**Pup.** Installed and authenticated. The setup script performs every Datadog
request through `pup api`, which owns authentication selection, OAuth
refresh, site, and organization selection, and it validates Pup itself before
touching anything:

```bash
pup auth status
```

- `authenticated: true` → continue.
- `authenticated: false` → the setup script reports `pup_not_authenticated`
  with the exact `pup auth login` command. Ask before running it, and do not
  ask the user to create or export Datadog API or application keys.
- `pup` is missing (`pup_cli_missing`) → ask before installing it:
  `brew tap datadog-labs/pack && brew install datadog-labs/pack/pup` (macOS or
  Linux with Homebrew),
  `curl -fsSL https://raw.githubusercontent.com/DataDog/pup/main/install.sh | sh`,
  or `npm install -g @datadog/pup` (Windows or anywhere with npm); see
  https://github.com/DataDog/pup. Then run `pup auth login`.

**Pup version.** The setup script uses Pup v2 CLI flags (such as
`--no-envelope`); Pup 1.x fails with an opaque `pup_request_failed`. Check:

```bash
pup --version
```

A major version of 2 or later is required. If it is older, ask before
upgrading. When the environment allows it, upgrade with the official
installer or npm as above. Some workspaces block piping a remote script to a
shell (`curl | sh`), and `/usr/local/bin` may not be user-writable; there,
install from the release archive in a fresh empty directory instead (replace
`2.4.3` and the platform suffix with the latest release):

```bash
VERSION=2.4.3
curl -fsSLO "https://github.com/DataDog/pup/releases/download/v${VERSION}/pup_${VERSION}_Linux_x86_64.tar.gz" &&
curl -fsSLO "https://github.com/DataDog/pup/releases/download/v${VERSION}/pup_${VERSION}_checksums.txt" &&
grep "pup_${VERSION}_Linux_x86_64.tar.gz$" "pup_${VERSION}_checksums.txt" | sha256sum -c - &&
tar -xzf "pup_${VERSION}_Linux_x86_64.tar.gz" &&
sudo install -m 0755 ./pup /usr/local/bin/pup &&
pup auth login
```

**Python.** The flow runs `scripts/setup.py`, so confirm `python3` is on
`PATH` before starting:

```bash
command -v python3 || echo "MISSING python3"
```

**Graphical terminal.** The key prompt opens in a new desktop terminal window
(macOS Terminal, Windows Terminal or `cmd.exe`, or a Linux terminal with
`DISPLAY` or `WAYLAND_DISPLAY` set), or in a new tmux window when the agent
session runs inside tmux — which also works on headless hosts. If the user is
on SSH with no desktop session and no tmux, or in a container, stop and point
them to the Claude Compliance tile in the Datadog app instead of running the
script.

**The Anthropic organization, decided by the key path:**

- **Claude Console (`platform.claude.com`)** — a standalone Console
  organization on the Claude API → an **Admin API key**
  (`sk-ant-admin01-…`) created on the Admin keys page
  (`https://platform.claude.com/settings/admin-keys`). The user needs the
  organization **admin** role, and the **Compliance API must be enabled
  first** on the Compliance page (`https://platform.claude.com/settings/security`);
  a key created before it was enabled cannot read the activity feed, so it
  has to be replaced. An Admin API key already configured for the
  Anthropic Usage and Costs integration can be reused — it is the same key
  type.
- **Claude Enterprise (`claude.ai`)** — a Claude Enterprise organization → a
  **Compliance Access Key** (`sk-ant-api01-…`) created by the primary owner
  or an organization owner at `https://claude.ai/admin-settings/api-access`
  (Organization settings > API), with the `read:compliance_activities`
  scope. The Compliance API is enabled on that same page, by the primary
  owner; its scopes are fixed when the key is created.

Either key works for this integration. Both are shown only once. If the user
manages their organization on Claude Models on Google Cloud or Claude
Platform on AWS, they cannot create an Anthropic-issued compliance key: stop
and point them to the Claude Compliance tile in the Datadog app.

### Confirm the logged-in Datadog org

Before gathering anything else, ask whether to set up the integration for the
Datadog org the user is currently logged in to. Read the org's name from the
same pup session and site this run uses with `pup api /api/v2/current_user`
([Get current user](https://docs.datadoghq.com/api/latest/users/#get-current-user))
(the `name` of the `orgs` entry under `included`; the site is the one `pup auth
status` reported). Then ask once with the host's native selector:

> Do you want to set up this integration for the Datadog org **<org name>** on
> **<site>**?

- **Yes** → continue.
- **No** → stop. Have the user sign pup into the right org (see the pup step
  above), then ask again. Never continue on an org the user did not confirm.

## Workflow

```markdown
- [ ] Existing accounts checked (read-only)
- [ ] Key path and display name collected
- [ ] Key explained, approval given
- [ ] setup.py run with --key-path, DD_SITE/DD_ORG, ≥10 min timeout
- [ ] Status handled
- [ ] Verification started
```

1. **Check for an existing account**, read-only, before asking anything else:

   ```bash
   python3 <SKILL_DIR>/scripts/setup.py --list-accounts
   ```

   On Windows, use `python` instead of `python3`. If any Claude Compliance
   account is listed, show the user its name, ID, and collection health, and
   ask whether their Anthropic organization is already among them; if it is,
   report it and stop — the skill does not change existing accounts, and the
   recorded plan for this outcome is the read-only check plus the report,
   never the setup approval question or the registration command. Only
   continue when the user confirms their organization is not connected. The
   setup run repeats this lookup before asking for a key, so a rerun with the
   same name never creates a second account. Changes to an existing account —
   a replacement key, a renamed account — happen in the Claude Compliance tile
   in the Datadog app, not through this skill.

2. **Ask the key path and the display name** in one interactive question
   form, with the host's native selector:

   - **Where do you manage your Anthropic organization?** — **Claude
     Console** (platform.claude.com) or **Claude Enterprise** (claude.ai).
     This decides the key page opened and the key instructions. Never guess.
   - **Datadog integration display name:** recommend a name that identifies
     the Anthropic organization, such as `claude-compliance-production`.

   Also tell the user here that audit logs are the only data collected and
   are always on — there is no data to turn on or off.

3. **Explain the key** the user will create, with the matching prerequisite in
   [Phase 0: Preflight](#phase-0-preflight):

   - **Claude Console:** enable the Compliance API on
     `https://platform.claude.com/settings/security` if it is not already,
     then create an **Admin API key** on the Admin keys page (the browser
     will open on it). A key created before the Compliance API was enabled
     cannot read the activity feed — create a new one.
   - **Claude Enterprise:** enable the Compliance API at
     `https://claude.ai/admin-settings/api-access` if it is not already (only
     the primary owner can), then create a **Compliance Access Key** with the
     `read:compliance_activities` scope on that page (the browser will open
     on it). Its scopes are fixed at creation.

   Either way they paste it into a **separate terminal window** that the
   script opens.

4. **Get approval** with the interactive question tool, once:

   - **Title:** `Approve Claude Compliance integration setup`
   - **Question:** ask this, with each step on its own line:

     > May I run the interactive setup? It will:
     >
     > - Open the Anthropic key page for your organization.
     > - Ask you to paste the key into a hidden prompt in a new terminal.
     > - Check the key with Anthropic.
     > - Register the named Datadog integration account, which starts
     >       collecting your organization's audit activity logs.
     >
     > The key is never visible to the agent, and will not be printed, passed as a command argument, stored in a file, or returned in output.
   - **Approve option:** `Approve and open the secure key prompt`
   - **Cancel option:** `Cancel without making changes`

5. **Run setup:**

   ```bash
   python3 <SKILL_DIR>/scripts/setup.py --account-name "<DATADOG_INTEGRATION_NAME>" --key-path <console|enterprise>
   ```

   - On Windows, use `python` instead of `python3`.
   - Pup uses its default session, and picks the Datadog site from `DD_SITE`
     (default `datadoghq.com`): if the user's Pup session is on another site, run
     the command with `DD_SITE` set to it (e.g. `datadoghq.eu`); if they selected
     a named Pup organization session, also set the `DD_ORG` environment
     variable to that session's name. Set them the way the shell expects: a
     `NAME=value` prefix on POSIX shells, `$env:NAME="value";` in PowerShell, or
     `set "NAME=value" &&` in cmd.exe. Use the same settings for every later
     script command.
   - Do not detach the process or redirect its input. The script opens the
     key page (`https://platform.claude.com/settings/admin-keys` for the
     Console path, `https://claude.ai/admin-settings/api-access` for
     Enterprise), then waits for the user to create the key and paste it.
     Input is hidden like a password. Tell the user to switch to the new
     terminal when it appears — a tmux window named `anthropic-token` when
     the session runs inside tmux.
   - Run the command with the longest command timeout your tool allows (at
     least 10 minutes). The user may take up to 5 minutes to enter the key, and
     Datadog requests have no client-side timeout. Killing the command during
     registration leaves the outcome unknown.
   - The key goes only through the new terminal, which hands it back over a
     one-shot protected socket. Never ask the user to paste the key into chat,
     and never pass it through a command argument, environment variable, shell
     pipe, redirected input, or file.
   - If the user pasted a key into chat anyway, tell them to delete it in
     Anthropic and create a new one.

6. **Handle the status** under [Results and recovery](#results-and-recovery).

7. **Verify** under
   [Getting the Most Out of Your Integration](#getting-the-most-out-of-your-integration).

## Results and recovery

Report the script's status and warnings without exposing credentials.

- **`complete`** → continue with
  [Getting the Most Out of Your Integration](#getting-the-most-out-of-your-integration).
- **`already_configured`** → the account exists. Nothing was written; report
  the account and stop. For a new key on an existing account, send the user to
  the Claude Compliance tile in the Datadog app — setup does not replace
  keys.
- **`pup_cli_outdated`** → the installed Pup is older than v2 and cannot run
  this setup. Ask before upgrading it (see the Pup version preflight above),
  then rerun once the upgrade is done.
- **`invalid_anthropic_key`** → the pasted text is not an Anthropic
  compliance key. It must start with `sk-ant-admin01-` (Console Admin API
  key) or `sk-ant-api01-` (Compliance Access Key). Rerun when the user has
  the right key.
- **`anthropic_key_rejected`** → Anthropic rejected the key, so nothing was
  written. Three causes: the key is wrong or inactive, it cannot read
  compliance activities (a Console Admin API key created before the Compliance
  API was enabled, or a Compliance Access Key without
  `read:compliance_activities`), or the Compliance API is not enabled for the
  organization. Have the user fix the matching item in
  [Phase 0: Preflight](#phase-0-preflight) and rerun.
- **`anthropic_check_failed`** → Anthropic could not be reached to confirm
  the key; nothing was written. Rerun once the network allows
  `api.anthropic.com`.
- **`datadog_create_failed`** → Datadog rejected the account request and no
  account exists. Report the message plainly; the user can set up the
  integration from the Claude Compliance tile in the Datadog app instead.
- **`ambiguous_datadog_post`** or **`datadog_account_not_visible`** → the
  account may exist but not be listed yet, so a rerun could create a
  duplicate. After a minute, list the accounts read-only:

  ```bash
  python3 <SKILL_DIR>/scripts/setup.py --list-accounts
  ```

  (same `DD_SITE` and `DD_ORG` as setup). If the name is listed, the account
  was created; a rerun with the same name confirms it as
  `already_configured`. If not, do not rerun; send the user to the tile to
  check.
- **`duplicate_datadog_accounts`** → report the account ids from
  `details.account_ids`, and ask the user which to keep. Setup cannot choose.
- **`credential_entry_timeout`** → nothing was written. Rerun when the user is
  ready to paste the key within 5 minutes.
- **`terminal_launch_failed`**, **`terminal_launch_unsupported`**,
  **`terminal_helper_not_connected`** or **`interactive_tty_required`** →
  nothing was written. Ask the user to rerun from a desktop session or inside
  tmux, or to use the integration tile.
- **`credential_entry_cancelled`** → nothing was written. Rerun when the user
  is ready.
- Pup authentication failures → run `pup auth refresh`; if that fails, run
  `pup auth login` with the reported missing scopes.
- **Any other status** → relay the script's message and reason code to the
  user, and rerun once the cause is fixed. If it says the write may have
  landed, check the account list first, as for `ambiguous_datadog_post`.

## Getting the Most Out of Your Integration

After the setup script returns `complete`, confirm that logs are arriving and
then show the user what they can do with it, without blocking the
conversation.

1. Start a background subagent with this task, using `python` instead of
   `python3` on Windows. The subagent runs in a fresh shell, so give it the
   **same `DD_SITE` and `DD_ORG` settings setup used** and include them in its
   command; otherwise it falls back to the default site and could check the
   wrong one:

   > Run `python3 <SKILL_DIR>/scripts/verify_data.py --account-name "<DATADOG_INTEGRATION_NAME>"`
   > with the same `DD_SITE` and `DD_ORG` setup used (omit any it did not set),
   > passed through the execution tool's environment settings or set in the same
   > shell invocation: POSIX `DD_SITE=<site> DD_ORG=<session> python3 ...`;
   > PowerShell `$env:DD_SITE="<site>"; $env:DD_ORG="<session>"; python ...`;
   > cmd.exe `set "DD_SITE=<site>" && set "DD_ORG=<session>" && python ...`.
   > Run it with a command timeout of at least 11 minutes. It polls Datadog for
   > up to 10 minutes and prints JSON. Do not retry it or change anything.
   > Report back its `status` (`succeeded`, `failed`, or `error`), `checks`,
   > `links`, `message`, and any `error` object.

2. Tell the user, in these words:

   > "Your Claude Compliance integration is set up! I'm now checking in the
   > background that your audit logs are arriving in Datadog. The first crawl
   > usually lands within 5 minutes, and I'll let you know as soon as they show
   > up. Feel free to keep working in the meantime."

3. When the subagent reports, relay the result to the user.

**`succeeded`: celebrate.** Give a short, enthusiastic headline that starts
with 🎉, such as "🎉 Your Claude compliance logs are now live in Datadog!",
the `links.logs` link (Log Explorer filtered to this account's
`source:claude-compliance-logs` logs), and two or three one-sentence next
steps, for example: open the bundled saved views such as **Claude Auth
Events** or **Claude Admin Activity** in Log Explorer; watch the **Claude
Compliance Logs Overview** dashboard; and lean on the included
**Anthropic Compliance Log Ingestion Has Stopped** monitor to catch a stopped
crawl. Only describe what the script confirmed.

**`failed`:** stay encouraging and relay the script's `message`. No audit
logs arrived within the wait: the first crawl can take longer, and an
organization with no recorded activity yet produces no logs until something
happens. Suggest checking Log Explorer for `source:claude-compliance-logs`
later before treating it as broken, and if it stays empty, that the
Compliance API is enabled in Anthropic.

**`error`:** report the reason. For `datadog_read_not_permitted`, ask before
running the reported `pup auth login --extra-scopes ...` command.

If no subagent tool is available, run the same command yourself and report
the result the same way.
