---
name: dd-nebius-ccm
description: Set up Datadog Cloud Cost Management for Nebius - turns on cost collection for a Nebius Cloud tenant already connected to Datadog, so Nebius costs appear in Cloud Cost Management. Use when the user wants Nebius costs or billing data in Datadog, wants to track their Nebius cloud spend, or asks to set up Cloud Cost Management (CCM) for Nebius, even if they don't say "CCM" or "billing". Not for connecting a Nebius tenant or collecting its logs (use dd-nebius-integration), or for costs from other clouds (use dd-aws-ccm, dd-azure-ccm, dd-gcp-ccm, or dd-oci-ccm).
metadata:
  version: "1.1.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,nebius,ccm,cost,cloud
  alwaysApply: "false"
---

# Datadog Cloud Cost Management for Nebius

**Estimated time:** <10 minutes

Use `scripts/setup.py` relative to this file. It owns every Datadog call (through Pup) and every Nebius call
(through the `nebius` CLI): finding the Datadog Nebius account, creating the export bucket, opening the Nebius
console, creating the Object Storage access key, and turning on cost collection. It lists and updates the
account through the [Nebius Cloud integration API](https://docs.datadoghq.com/api/latest/nebius-cloud-integration/)
(`GET` and `PATCH /api/v2/integration-interfaces/nebius-cloud/accounts`). Run it instead of making those calls
yourself, so the access key's secret never passes through the agent.

Datadog reads Nebius's hourly cost export (FOCUS CSV files) from an Object Storage bucket. The Nebius CLI cannot
create that export, so the user creates it once in the Nebius console; the script does everything else.

## Phase 0: Preflight

**Datadog for Government is not supported.** If `pup auth status` reports a `ddog-gov.com` site, stop and tell
the user to set this up from the Datadog app. The script refuses Government sites too.

**Pup.** Installed (v2 or later) and authenticated: check `pup auth status` and `pup --version`. The session
needs the `integrations_read` and `manage_integrations` permissions.

- `pup` is missing or older than v2 → ask before installing or upgrading it, with one of:
  `brew tap datadog-labs/pack && brew install datadog-labs/pack/pup` (macOS or Linux with Homebrew),
  `curl -fsSL https://raw.githubusercontent.com/DataDog/pup/main/install.sh | sh`, or
  `npm install -g @datadog/pup` (see https://github.com/DataDog/pup).
- `authenticated: false` → ask before running `pup auth login` (it opens a browser). Do not ask the user to
  create or export Datadog API or application keys: Pup's session is enough.

**Python.** Confirm `command -v python3`; if it is missing, ask the user to install it and stop.

**The Nebius CLI.** Installed and signed in, with a profile whose tenant is the one connected to Datadog and
whose parent project will hold the export bucket. Check `command -v nebius`.

- Missing → explain that this downloads and installs the CLI binary Nebius publishes (the same source the
  official installer uses), and ask before running `python3 <SKILL_DIR>/scripts/setup.py --install-cli`. Use
  the skill's installer, not Nebius's official remote-script installer: agent sessions commonly block `curl`,
  so the official command is refused even when the user approves it. The skill's installer needs no root
  privileges, is a no-op when the CLI is already present, installs to `~/.nebius/bin/nebius` — which the
  script finds by itself, so no shell reload is needed — and for the user's own terminal the PATH line is
  `export PATH="$HOME/.nebius/bin:$PATH"`. Nebius publishes the CLI for macOS and Ubuntu; on other systems,
  point the user to https://docs.nebius.com/cli/install.
- Not signed in, or no profile → ask before running `nebius profile create`, which opens a browser sign-in.
  Choose the tenant connected to Datadog and the project for the export bucket. If the CLI was just
  installed above and is not on `PATH` yet, run `~/.nebius/bin/nebius profile create` instead.

### Confirm the logged-in Datadog org

Read the org's name with `pup api /api/v2/current_user` ([Get current user](https://docs.datadoghq.com/api/latest/users/#get-current-user); the `name` of the `orgs` entry under `included`). Then ask
once with `AskUserQuestion`:

> Do you want to set up Nebius Cloud Cost Management for the Datadog org **<org name>** on **<site>**?

- **Yes** → continue. **No** → stop, and have the user sign Pup into the right org.

## Workflow

Ask every question with `AskUserQuestion`, never as a line of chat. Keep this checklist for your own tracking
(do not show it to the user), and tick each step off as it finishes:

```markdown
- [ ] 1. Find the Datadog Nebius account
- [ ] 2. Ask to open, then open the Periodic export page in the Nebius console
- [ ] 3. Ask whether a periodic export exists (if it does, get its bucket, export ID and prefix)
- [ ] 4. Get the user's approval
- [ ] 5. No export yet: create the bucket, and have the user create the export
- [ ] 6. Turn on cost collection (once)
- [ ] 7. Check the result, then celebrate
```

1. **Find the account.**

   ```bash
   python3 -I -B <SKILL_DIR>/scripts/setup.py --list-accounts
   ```

   - No account in `accounts` → the tenant is not connected; run `dd-nebius-integration` first and stop.
   - Several → ask which account to use, listing each account's `name` (show `tenant_id` only if two names
     are the same); prefer the one with `matches_nebius_profile: true`.
   - `cost_collection_enabled: true` → costs are already collected; tell the user and go to
     [Getting the Most Out of Cloud Cost Management](#getting-the-most-out-of-cloud-cost-management).
   - `matches_nebius_profile: false` for the chosen account → tell the user their Nebius CLI profile is signed
     in to tenant **<nebius_profile.tenant_name>**, not this account's, and ask them to switch profiles
     (`nebius profile activate <name>`), then rerun this step.
   - `nebius_profile.error` → act on its reason as in [Results and recovery](#results-and-recovery).

2. **Open the Periodic export tab**, on every run, using the chosen account's `tenant_id`. It needs no
   credential and changes nothing. Ask first with `AskUserQuestion`:
   - **Title:** `Approve opening the Nebius Periodic export page in your browser`
   - **Question:**

     > May I open the **Periodic export** tab of your Nebius console billing in your browser? It will:
     >
     > - Show whether your contract already has a periodic cost export (you may need to sign in).
     > - Change nothing; I only ask you what the tab shows.
   - **Approve option:** `Approve and open the Periodic export page`
   - **Cancel option:** `Don't open it; give me the link` → give the user
     `https://console.nebius.com/<TENANT_ID>/billing/export/periodic` to open themselves, and go on to step 3.

   On approval, run:

   ```bash
   python3 -I -B <SKILL_DIR>/scripts/setup.py --open-billing-page --tenant-id "<TENANT_ID>"
   ```

   It opens `https://console.nebius.com/<TENANT_ID>/billing/export/periodic`. Tell the user to sign in if asked.
   Nebius has no CLI or API call that lists periodic exports, so this tab is the only place to see whether one
   exists.

3. **Ask whether a periodic export exists**, with `AskUserQuestion`:

   > Does the **Periodic export** tab show an export? (Each Nebius contract can have only one.)

   - **Yes, one exists** → ask for its details in one free-text question (none of them is secret), all shown on
     the export's row on that tab:
     - the **bucket name**: the **Destination bucket** of the export;
     - the **export ID**: under **Name and ID**, starting with `billingexport-`;
     - the **prefix**, if one was set (blank otherwise).

     Then ask for approval (step 4) and go straight to step 6. Do not create a second export: Nebius allows
     one per contract, and deleting the existing one stops an export someone else may rely on.
   - **No** → ask for approval (step 4), then step 5 creates the bucket for the new export.

   If the user cannot see the tab or the page (no access to Billing), stop: someone with billing access to the
   contract has to create or look up the export, and the user reruns the skill afterwards.

4. **Ask for approval** once. List only what this path does:
   - **Title:** `Approve Nebius cost collection setup`
   - **Question:**

     > May I run the setup? It will:
     >
     > - *(No export yet)* Create the Object Storage bucket `datadog-cost-export-<tenant>` in your Nebius project **<nebius_profile.project_name>** (or reuse it), for you to choose when you create the periodic export.
     > - Create an Object Storage access key for the Datadog integration's service account, so Datadog can read the export.
     > - Turn on Cloud Cost Management for the Datadog Nebius account **<name>**, reading from bucket **<bucket name>**.
     >
     > The access key's secret is never shown to the agent, printed, passed as a command argument or stored in a file.
   - **Approve option:** `Approve and create the export bucket` when there is no export yet, or
     `Approve and turn on cost collection` for an existing export.
   - **Cancel option:** `Cancel without making changes`

5. **No export yet: create the bucket.**

   ```bash
   python3 -I -B <SKILL_DIR>/scripts/setup.py --prepare --account-id "<ACCOUNT_ID>"
   ```

   On `export_needed`, give the user the bucket and the steps, using `bucket_name` and `project_name` from the
   output. Name the project by `project_name`, the name the console's project list shows; never show the
   `project-…` ID, which the user cannot match to anything there:

   > Your export bucket is **`<bucket_name>`**, in project **<project_name>**. On the **Periodic export** tab:
   >
   > 1. Select **Create export**.
   > 2. Start with the current month, choose project **<project_name>** and bucket **`<bucket_name>`**, and leave the
   >    prefix empty.
   > 3. Select **Create export**, then copy the export's **ID** (it starts with `billingexport-`).

   Then ask for the export ID with a free-text question. Do not continue to step 6 until the user gives an ID
   from the Periodic export tab: without the real ID, Datadog reads the wrong folder and finds no costs. If the
   user cannot create the export (no **Create export** button), stop: someone with billing access to the contract has to create it with the same steps, and
   the user reruns the skill afterwards. If the page was closed, run
   `setup.py --open-billing-page --tenant-id "<TENANT_ID>"` again (step 2's approval covers it) or give the link again.

6. **Turn on cost collection**, once you have the export ID:

   ```bash
   # No export yet (the bucket from step 5):
   python3 -I -B <SKILL_DIR>/scripts/setup.py --enable --account-id "<ACCOUNT_ID>" --export-id "<EXPORT_ID>"

   # Existing export:
   python3 -I -B <SKILL_DIR>/scripts/setup.py --enable --account-id "<ACCOUNT_ID>" --export-id "<EXPORT_ID>" \
     --bucket-name "<BUCKET_NAME>" --prefix "<PREFIX or empty>"
   ```

   Add `--bucket-region` only if the script returns `bucket_region_unknown`. Run it once: each run creates a new
   access key.

7. **Check `status`:** `complete` or `already_configured` → celebrate. `error` → act on it as in
   [Results and recovery](#results-and-recovery) and stop.

## Results and recovery

Report the script's status, warnings and reason without exposing credentials.

| Result | Action |
| --- | --- |
| `complete` | Cost collection is on; celebrate. |
| `complete` with warning `patch_reported_error_but_cost_collection_enabled` | The update reported an error, but cost collection is on; celebrate. |
| `already_configured` | Cost collection was already on; celebrate without changing anything. |
| `export_needed` | Expected after `--prepare`; give the user the bucket and console steps (step 5). |
| `invalid_tenant_id` | Pass the chosen account's `tenant_id` from `--list-accounts` to `--open-billing-page`. |
| `invalid_export_id` | Ask again for the ID on the Periodic export tab (it starts with `billingexport-`). |
| `bucket_region_unknown`, `invalid_bucket_region` | Ask which region the bucket is in (such as `eu-north1`), then rerun `--enable` with `--bucket-region`. |
| `invalid_bucket_name`, `invalid_prefix` | Ask for the bucket name or prefix exactly as set on the export, then rerun. |
| `nebius_profile_tenant_mismatch` | Have the user activate the Nebius CLI profile for the account's tenant, then rerun. |
| `nebius_cli_missing`, `nebius_profile_incomplete` | Follow the Nebius CLI steps in Phase 0, then rerun. |
| `nebius_bucket_create_failed`, `nebius_command_failed`, `nebius_command_timed_out` | Relay the CLI error. Bucket names are global, so if the name is taken, the user can create a bucket in the console and pass it with `--bucket-name`. |
| `nebius_access_key_unreadable` | The key was created but could not be read. Have the user delete it (`details.nebius_access_key_id`), then rerun `--enable`. |
| `datadog_update_rejected` | Datadog refused the settings; relay its error. Have the user delete the unused key with `details.cleanup`, fix the cause and rerun. |
| `ambiguous_datadog_update`, `cost_collection_not_enabled` | Do not rerun. Run `--list-accounts`: if `cost_collection_enabled` is true, celebrate; otherwise send the user to the Nebius integration tile. |
| `datadog_account_not_found`, `nebius_service_account_unknown` | The Datadog Nebius account is missing or incomplete; run `dd-nebius-integration`. |
| `pup_not_authenticated`, `pup_scopes_missing`, `pup_cli_outdated`, `pup_cli_missing` | Fix Pup as in Phase 0 (ask first), then rerun. |
| `datadog_gov_unsupported` | Stop; point the user to the Datadog app. |
| `pup_request_failed`, `pup_transport_error`, `pup_response_invalid` | Fix Pup as in Phase 0, then rerun. If this came from `--enable`, run `--list-accounts` first: cost collection may already be on. |
| `nebius_response_invalid`, `nebius_access_key_create_failed` | Relay the CLI error; check the Nebius CLI version (`nebius version`) and that the profile can manage the service account's access keys, then rerun. |
| `account_id_required`, `export_id_required` | Rerun with the missing argument from `--list-accounts` or the Periodic export tab. |
| Any other status | Relay the script's message and reason code, and rerun once the cause is fixed. |

This skill does not change other Nebius settings and does not turn cost collection off. To change the bucket or
key later, use the Nebius Cloud integration tile in Datadog.

## Getting the Most Out of Cloud Cost Management

When the script returns `complete` or `already_configured`, **celebrate right away**. Start with a 🎉 headline,
such as "🎉 Your Nebius costs are on their way to Datadog Cloud Cost Management!". Do not list what was set up.
Then, in a few lines:

- **When to expect data:** Nebius writes the export once an hour, and costs usually appear in Cloud Cost
  Management within a few hours to a day.
- **Where to see it**, as links from the script's `links`: Cloud Cost Management (`links.cloud_cost_management`)
  and the Nebius Cloud integration tile (`links.integration_tile`), which shows any problem Datadog finds with
  the bucket, such as an empty export or a permission error.
- **What to do next:** set up a cost monitor or budget for Nebius spend, and tag Nebius resources so costs can
  be split by team or project.
