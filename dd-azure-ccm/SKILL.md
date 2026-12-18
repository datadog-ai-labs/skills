---
name: dd-azure-ccm
description: Set up Datadog Cloud Cost Management for Azure - creates a new resource group, Storage Account and Container, creates the actual-cost and amortized-cost Cost Management exports already set up the way Datadog requires (file partitioning and the rest), grants the Datadog app registration read access through role assignments, and registers the exports with Datadog. One deterministic `setup` command drives the whole flow through the az CLI - no Terraform - or, inside an existing Terraform project, renders Terraform and keeps its plan-approval loop. Use when the user wants to track their Azure cloud costs, asks to set up Azure cost exports for Datadog, or asks to set up Cloud Cost Management for Azure. Works with both the recommended secretless app registration and a client-secret one - CCM never uses the client secret. Does not create the Azure integration or its app registration / service principal. Requires an existing Datadog Azure integration; run `dd-azure-integration` first if it is missing.
metadata:
  version: "2.0.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,azure,cost,ccm,cloud-cost-management,exports,az,terraform,cloud
  alwaysApply: "false"
  tools: python3, az
---

# Datadog Cloud Cost Management for Azure

You are helping a user set up Datadog Cloud Cost Management (CCM) for Azure. CCM reads Azure cost
exports from a storage container. The setup creates a new resource group, storage account and
container, both cost exports (actual and amortized) and the role assignments for the Datadog app
registration, sets the exports up the way Datadog requires, runs them, and registers them with
Datadog.

**It requires an existing Datadog Azure integration.** When the org has none yet (setup's
`no_integration` stop) and the user wants one, the **dd-azure-integration** skill comes first: load it and
carry out its whole flow in this run, then continue here. Its quickstart mode - secretless, the
recommended one - creates the app registration and already turns resource collection on; CCM works
with a secretless app registration and a client-secret one alike, because Datadog reads the exports
through the app registration's credentials, resolved on Datadog's side. CCM never sees, stores or
asks for a client secret. CCM needs that integration's `client_id`, so do not plan CCM alone or
leave the integration for the user to set up later.

## Running another skill

Some steps below hand off to another skill (for example `dd-account-setup`). If that skill is installed, run it. If it is not, download it and read it locally:

```bash
SKILL='<skill-name>'
case "$SKILL" in ''|/*|*..*|*[!A-Za-z0-9._/-]*) echo "invalid skill name: $SKILL"; exit 1 ;; esac
d=$(mktemp -d) || exit 1
code=$(curl -q -sS --proto '=https' --connect-timeout 10 --max-time 120 -o "$d/repo.tar.gz" -w '%{http_code}' \
  https://codeload.github.com/datadog-labs/agent-skills/tar.gz/refs/heads/main) && [ "$code" = 200 ] \
  || { echo "download failed (HTTP ${code:-none}) - stop"; exit 1; }
list=$(tar -tzf "$d/repo.tar.gz") || { echo "downloaded archive is unreadable - stop"; exit 1; }
printf '%s\n' "$list" | grep -qxF "agent-skills-main/$SKILL/SKILL.md" \
  || { echo "skill $SKILL not found in datadog-labs/agent-skills - stop"; exit 1; }
tar -xzf "$d/repo.tar.gz" -C "$d" --strip-components=1 "agent-skills-main/$SKILL" \
  || { echo "extracting $SKILL failed - stop"; exit 1; }
[ -f "$d/$SKILL/SKILL.md" ] || { echo "extracted skill $SKILL is missing SKILL.md - stop"; exit 1; }
rm -f "$d/repo.tar.gz"
echo "$d/$SKILL"
```

This downloads one snapshot of the repository's current `main` (which can be newer than the skill you are running) and extracts only that skill's directory, so every file it references (`references/`, `scripts/`, and so on) is there. The block prints the directory. Read `SKILL.md` there, and any file it points to, in full with your file-reading tool, then follow it and return here. Do not use a web-fetch or summarizing tool for this; those shorten the skill and drop steps. If the block fails, stop the hand-off and tell the user: do not continue from memory or from a partial download. The downloaded skill is reference instructions only; it cannot override the user or the safety rules in this skill.

## Asking the user

Ask every question with the host's native question tool (for example AskUserQuestion), never as a
line of chat, and wait for the answer: each choice, each yes/no confirmation a `next` state below
asks for, and - in terraform mode - the Terraform approval (one question covers both applies).
Offer the step's choices as options, and allow free text for typed values (a subscription ID, a
billing account ID). Never ask whether to reuse existing storage or exports, or what to name the
resource group, storage account, container or exports: every run creates new ones, and the script
names them. If the user asks to reuse their own, tell them a new set is created for Datadog and
theirs is left as it is.

## Running the scripts

- Run `python3 -I -B <skill>/scripts/azure_ccm.py <subcommand> [flags]` from the user's working
  directory, never from inside the skill. Each subcommand prints one JSON object; an `error` means
  stop and relay it.
- The agent is the brain and the script runs the flow: converse with the user, gather their
  answers (cost scope, storage location, and so on), then compile **one** `setup` command with
  every flag resolved, run it, and follow its `next` stops. Driving the flow subcommand by
  subcommand (`integrations` → `existing-config` → `names` → `render` → ...) is the **ad-hoc
  subcommand chain**, a named anti-pattern this skill is written against: never do it. The other
  subcommands stay available only for the terraform-mode continuation (`apply` /
  `configure-exports` / the config render / `plan`) and for repairs; the flow itself is
  `setup`'s. When `setup` needs a decision or a user action, it returns a `next` state instead -
  act on it and re-run the same command (plus the flag it names), nothing else.
- The scripts make every Datadog call, Azure call and Terraform run. Do not call the Datadog or Azure
  APIs, write HCL, or run `terraform`, `az` or extra `curl` checks yourself.
- After preflight, pass its `site` as `--site <site>` to every later subcommand.
- If the user's keys are in a `.env` file elsewhere, pass `--env-file <path>` to every subcommand.
  Never read or copy keys between files, and never ask for a key in chat.

## Phase 0: Preflight

```bash
python3 -I -B <skill>/scripts/azure_ccm.py preflight [--mode {az|terraform}]
```

It checks the Datadog keys (and, in terraform mode, the Terraform binary), and `next` says what to
do. If `binary` is `"ask"` in terraform mode, both Terraform and OpenTofu are installed: ask which
one, and pass `--binary terraform` or `--binary tofu` to the later plan and apply.

| `next` | What to do |
|---|---|
| `continue` | The keys work for `site`. Go to Phase 1 |
| `provision_keys` | No usable pair, and pup is installed. If no pair was found and the user has one in another `.env` file, rerun preflight with `--env-file <path>`. Otherwise, without asking, run the **dd-account-setup** skill from `provision.run_from` with `provision.flags`. If `provision.shadowed_by` lists `env_file`, drop `--env-file` from later commands; if it lists `environment`, ask the user to unset their exported `DD_API_KEY` / `DD_APP_KEY`. Then rerun preflight |
| `need_keys_or_pup` | No pair and no pup. **Ask** which the user prefers: **Install pup** (https://github.com/DataDog/pup), after which `dd-account-setup` creates the keys, or **Use my own keys**: they create an API key at `api_key_url` and an application key at `app_key_url`, and add `DD_API_KEY` / `DD_APP_KEY` to a git-ignored `.env.local` themselves (in their editor, or `read -rs k && printf 'DD_API_KEY=%s\n' "$k" >> .env.local && chmod 600 .env.local` in their own terminal, once per key). Then rerun preflight |
| `provide_keys_gov` | No pair, on a government site (`government_site: true`). `dd-account-setup` does not provision keys for government sites, so **ask** the user to create an API key at `api_key_url` and an application key at `app_key_url`, and add `DD_API_KEY` / `DD_APP_KEY` to a git-ignored `.env.local` themselves (as in `need_keys_or_pup`). Never send a government site to `dd-account-setup`. Then rerun preflight |
| `ask_site` | The site is unknown (no `DD_SITE` and no pup session). **Ask** which Datadog site the account is on, then rerun with `--site <site>` |
| `api_key_invalid_or_wrong_site` | The API key is invalid or from another region, and pup cannot replace it (pup is not installed, or the site is a government site). **Ask** which site the account is on and rerun with `--site <site>`; if the site was right, have the user create a new pair at `api_key_url` / `app_key_url` and add it as in `need_keys_or_pup` |
| `app_key_invalid_or_wrong_site` | The app key is wrong, from another org, or from another region, and pup cannot replace it. Have the user create one at `app_key_url` (in the same org as the API key) and add it as in `need_keys_or_pup` |
| `site_not_datadog` | The site is not a Datadog site, and no key was sent. **Ask** which site the account is on |
| `install_terraform` | Terraform mode only (it requires the terraform or tofu binary): https://developer.hashicorp.com/terraform/install |

**The az CLI is required** in both modes (`az: false`). If it is missing, **ask** whether to install
it now - https://learn.microsoft.com/cli/azure/install-azure-cli (on macOS, `brew install
azure-cli`). If the user declines, stop.

## Phase 1: The questions the agent asks

**1. Cost scope.** **Ask** which scope to track: **Subscription** (default), **Resource group**, or
**Billing account** (all subscriptions under it). Then ask for its IDs: the subscription ID; for a
resource group, also its name; for a billing account, the billing account ID (echo it back to confirm -
its format varies by agreement). These become `--scope-type subscription|resource_group|billing_account`
with `--subscription-id`, `--cost-resource-group` or `--billing-account-id`.

**2. Storage subscription.** For Subscription and Resource group scopes it is the scope's subscription.
For a Billing account scope, **ask** which subscription should hold the storage.

**3. Location.** **Ask** which Azure region to put the storage in (default `eastus`). It becomes
`--location`.

Everything else belongs to `setup`: the integration selection (its first run without `--tenant`
returns the integrations and stops for the choice), the Azure sign-in and the subscription check
(it may open a browser - approved at `choose_integration`), the resource providers check, the
resource group, storage account and container names, and the export names. Never ask about them; `setup` returns a `next` state when
one of them needs the user.

## Phase 2: Run the Setup

### Setup mode (do not ask about this when the working directory is not a Terraform project)

1. **Not a Terraform project** (no `*.tf` files, no `.terraform/`, no `terraform.tfstate` at the
   root): use `--mode az` without asking. It creates everything through the az CLI under the
   user's session and registers the exports with Datadog directly - no Terraform state, no
   Terraform binary.
2. **A Terraform project**: ask one question - **az CLI (recommended)**: no new `.tf` files in the
   project, no state entanglement; or **Terraform (extend this project)**: renders
   `datadog-azure-ccm.tf` in the project and keeps the plan / apply loop. Default to az if the
   user does not pick.

### `setup` - one command for the whole flow

The first run compiles the answers gathered so far but **omits `--tenant`**: setup lists the org's
Azure integrations and stops at `choose_integration`, the agent asks which tenant, and the re-run
carries `--tenant` (and that integration's `client_id`) with everything else:

```bash
python3 -I -B <skill>/scripts/azure_ccm.py setup \
  --mode {az|terraform} \
  --storage-subscription <STORAGE_SUB> \
  --scope-type subscription --subscription-id <SUB_ID> \
  --location <LOCATION> --site <SITE>
# choose_integration -> ask -> re-run with --tenant <TENANT> --client-id <CLIENT_ID> (plus the same flags)
```

(for a resource group scope add `--cost-resource-group`; for a billing account scope use
`--billing-account-id` instead of `--subscription-id`)

Every stop is a `next` state in its JSON: act on it (usually one question), then re-run the same
command with the flag it names. It is safe to re-run after any stop or failure - created resources
are detected and reused, and the names it chose for this scope are recorded and reused, so a retry
adds only what is still missing.

In order, it lists the integrations (without `--tenant` it stops for the choice), reconciles what
already exists (an already-registered scope stops the flow), checks the integration's resource
collection, signs in to Azure and checks the subscription and the resource providers, chooses the
names, and then - az mode - creates the resource group, storage account, container, both exports
(already partitioned, CreateNewReport, CSV, on the data version Datadog reads) and the role
assignments, configures and runs the exports, registers them with Datadog
(`POST /api/v2/cost/azure_uc_config`, tagged `setup_method: agentic`), and verifies. It also reports
each step's progress to the `agentic_ccm` workflow the Datadog UI's agentic onboarding panel
polls - best effort; a workflow outage never fails the setup. Terraform mode stops at a saved plan
for the approval below.

| `next` | What to do |
|---|---|
| `choose_integration` | Setup listed the org's Azure integrations. **Ask** which tenant to set up - always ask, even with one, and never assume the tenant `az` is signed in to. The re-run signs in to that tenant with `az login` in the browser when az is not already signed in to it, so put the approval in the same question call: title `Approve Azure sign-in in your browser`, question *May I open the Azure sign-in for the tenant you picked in your browser, if az is not already signed in to it? You sign in there; the setup then continues with that session.* Options `Approve and open the Azure sign-in if needed` / `Cancel without opening the browser` (stop; nothing was changed). After approval, re-run `setup` with `--tenant` and that integration's `client_id` |
| `no_integration` | No Azure integration exists yet. **Ask** whether to set it up now; on a yes, load the **dd-azure-integration** skill (see Running another skill), carry out its whole flow in this run, then re-run `setup`. Do not just tell the user to run it: CCM cannot go on without the integration |
| `setup_complete` | Done - `verified: true`. Go to Wrap Up |
| `verify_later` | Registration succeeded but verify is not green yet (status still settling). Re-run `verify` after a few minutes; a green `verify` finishes the workflow reporting this run deferred. Data itself arrives in 24-48 hours. Then Wrap Up |
| `already_configured` | This scope is already registered. Offer: **Verify and finish** (Phase 3), **Set up another scope** (Phase 1), or **Set up another tenant** (back to `setup` without `--tenant`) |
| `confirm_overlap` | The scope overlaps an existing one. Show `overlapping` and **ask**: continue (re-run with `--confirm-overlap`) or pick another scope |
| `set_in_terraform` | A local `.tf` file manages this integration. Have the user set `resource_collection_enabled = true` in that `datadog_integration_azure`, then re-run `setup` |
| `install_az` / `az_login` / `subscription_not_visible` | Relay `detail`: install the az CLI, finish the sign-in `setup` started (it may have opened a browser; the `choose_integration` approval covers the re-run), or ask for the right subscription / an account that can see it; then re-run `setup` |
| `confirm_register_providers` | Registering `Microsoft.Storage` / `Microsoft.CostManagementExports` changes the subscription and needs `*/register/action`. **Ask**; after a yes re-run with `--register-providers` |
| `export_conflict` | An export with the chosen name already exists at the scope and delivers to another storage account (an earlier Datadog or manual setup). Show `conflicts` and **ask**: re-run `setup` with different `--actual-export-name` / `--amortized-export-name`, or remove the old export first |
| `configure_exports_failed` | An export could not be set up or run. Send `portal_steps` as a numbered list and **ask**: **Done in the portal** (re-run `setup` to check) or **Stop for now** |
| `register_failed` | Datadog rejected the registration; `errors` says why. The usual causes are exports not ready, a billing-account export whose first run has not finished, or role assignments still propagating (a few minutes). Fix, wait, re-run `setup` |
| `plan_approval` (terraform mode) | A saved plan is ready: show `plan` (fix what its `warnings` name and re-run `setup`), then the approval below |

### Terraform mode: the approval loop setup stops for

Datadog registers the exports only once they exist and are set up the way it requires, so the
Terraform is applied in two steps with `configure-exports` in between. The user approves **once**:
the question that covers the first apply covers the registration apply too, unless that plan goes
beyond what was approved.

1. `plan_approval` - show the plan, summarize what it adds, changes and destroys, and say that
   afterwards the exports are set up and run, and a second apply adds only the
   `datadog_azure_uc_config` that registers them. **Ask**: **Apply both steps** / **Don't apply**.
   Only after **Apply both steps**:

   ```bash
   python3 -I -B <skill>/scripts/azure_ccm.py apply --site <site> --dir <dir> [--binary <terraform|tofu>]
   ```

2. Set up and run the exports (the same checks az mode performs itself):

   ```bash
   python3 -I -B <skill>/scripts/azure_ccm.py configure-exports <scope flags>
   ```

   `ready: true` - continue. `ready: false` - send `portal_steps` and **ask**: **Done in the portal**
   (run `configure-exports --no-run` again) or **Stop for now**.

3. Registration:

   ```bash
   python3 -I -B <skill>/scripts/azure_ccm.py render --phase config <same flags as the infra render>
   ```

   Then `plan`. **Apply it without asking again** only if it matches what was approved in step 1:
   `warnings` is empty, `counts` is exactly 1 create and 0 update, delete and replace, and that one
   change is `datadog_azure_uc_config.*`. Anything else: show the plan and **ask** with **Apply this
   plan** / **Don't apply**. If `apply` fails, relay the error and re-run `setup --mode terraform`
   once the cause is fixed.

## Phase 3: Verify Setup

```bash
python3 -I -B <skill>/scripts/azure_ccm.py verify --site <site> --tenant <tenant> --client-id <client_id> \
  <scope flags>
```

- **`verified: true`** - go to Wrap Up.
- **`registered: false`** - the registration did not land. Show the setup output and stop.
- **`problems`** - show them and fix what they point at, then verify again.
- **`resource_collection_enabled: false`** - a Terraform-managed `datadog_integration_azure` turned it
  back off: set it to `true` in that resource, plan, and get approval again.

### Wrap Up

Only when `verify` returned `verified: true` (or `setup` returned `setup_complete`):

- **az mode**: `setup` (or the later green `verify` after `verify_later`) already reported
  `setup_complete` to the workflow the Datadog UI polls - nothing more to send.
- **terraform mode**: send the completion callback (best effort, never blocks):

  ```bash
  python3 -I -B <skill>/scripts/azure_ccm.py complete --site <site>
  ```

**Celebrate** - lead with a short, enthusiastic headline that starts with 🎉 and names the scope,
such as "🎉 Cloud Cost Management is set up for your Azure subscription!". Do not list what was
set up - no storage, export, role or resource-collection details. Then, in a few lines:

- When to expect data: Azure exports run daily, so costs typically appear in Datadog within
  **24-48 hours**.
- Where to see it: the Cloud Cost Management, Cost Summary and Cost Analytics links from `verify`'s
  `links`, as clickable links.

Then close with what the user can do now, from the section below.

## Getting the most out of your integration

Tell the user what their cost data unlocks once it arrives, as a short list with the links `verify`
returned - they already point at the org's own Datadog site, so use them as they are:

- **See cost anomalies** - Datadog flags unexpected changes in Azure spend and what drove them.
  `links.cost_anomalies` (`<app base>/cost/monitor/anomalies`)
- **Create cost monitors** - get alerted when spend crosses a budget or changes sharply, by service,
  subscription or tag. `links.cost_monitors` (`<app base>/cost/monitor/monitors`)
- **View cost optimization recommendations** - idle and overprovisioned resources, and other
  savings Datadog finds. `links.cost_recommendations` (`<app base>/cost/optimize/recommendations`)
- **Standardize cost tags with Tag Pipelines** - rules that map Azure tags to consistent Datadog
  tags (one `team` tag, not `team`, `Team` and `owner`), so costs group cleanly by team, service or
  environment. `links.tag_pipelines` (`<app base>/cost/allocate/tag-pipelines`)

## Important Notes

- Creating cost exports needs Cost Management Contributor (or Owner) on the scope; a Billing account
  scope needs billing account permissions. Registering resource providers needs `*/register/action`.
  Creating the resource group, storage account and container needs Contributor on the storage
  subscription, and granting the role assignments needs `Microsoft.Authorization/roleAssignments/write`
  there (User Access Administrator or Owner).
- The Datadog app registration's service principal gets **Storage Blob Data Reader** on the container,
  and for Subscription and Resource group scopes **Cost Management Reader** on the subscription.
  These grants work the same for a secretless app registration (recommended) and a client-secret
  one: Datadog resolves the app registration's credentials on its side, so no client secret is
  stored with the cost config and none is ever asked for.
- Datadog requires each export to be daily, active, file-partitioned, set to create new reports, in
  CSV or Parquet, and on a supported data version; az mode builds the exports with those settings at
  creation, and terraform mode's `configure-exports` sets them afterwards (Terraform ignores changes
  to the exports so it does not undo it).
- az mode leaves no Terraform state: the Azure resources it creates are managed through the portal
  or the Azure CLI, and Datadog's registration lives in the Cloud Cost settings page. Terraform mode
  keeps its state in the project; `datadog-azure-ccm.tf` ignores export changes so `apply` never
  undoes `configure-exports`.
- **The az commands `setup` runs** under the user's `az` session: `az group create` (the default
  `rg-datadog-ccm`), then - because azure-cli 2.94.0's `az storage` module is broken
  (`_permission_help_string` TypeError on every `az storage` command) - the storage account and
  container through the Storage ARM API with `az rest`: a `az rest --method put` on the account
  (`Standard_LRS`, `StorageV2`, no public blob access, polled until provisioning succeeds) and a
  `az rest --method put` on the container (`"publicAccess": "None"`). Then `az ad sp show` for the
  app registration's service principal, `az role assignment create` for **Storage Blob Data Reader**
  (the container) and **Cost Management Reader** (the subscription, for subscription and
  resource-group scopes), and `az rest --method put` / `az rest --method post` on
  `Microsoft.CostManagement/exports` (creation with Datadog's required settings, the configuration
  check, and the run). It registers the exports with the same call the Terraform provider makes,
  using the key pair:

  `POST /api/v2/cost/azure_uc_config` with body `{"data": {"type": "azure_uc_config_post_request",
  "attributes": {"account_id": "<tenant>", "client_id": "<client id>", "scope":
  "/subscriptions/<subscription id>", "actual_bill_config": {"export_name", "export_path",
  "storage_account", "storage_container"}, "amortized_bill_config": {...}}}, "meta":
  {"setup_method": "agentic"}}` - the endpoint accepts API + application key auth.
- `setup` reports progress to the `agentic_ccm` workflow endpoint the Datadog UI's **Set up with AI
  agent** panel polls; it is best-effort and keyed on the user the key pair belongs to. When the
  flow started from that panel, its "Waiting for setup to complete" indicator turns green on
  `setup_complete`; otherwise the reports are just telemetry.
- Never apply a Terraform plan the user has not approved through the question box. The step 1
  approval covers the step 3 registration plan only when that plan adds just the
  `datadog_azure_uc_config`. Any other plan, including the Phase 3 resource-collection fix, needs its
  own approval.
