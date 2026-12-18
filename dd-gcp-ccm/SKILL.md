---
name: dd-gcp-ccm
description: Set up Datadog Cloud Cost Management for GCP - gets the BigQuery and BigQuery Data Transfer APIs enabled, creates the billing export dataset and opens the Cloud Billing detailed-usage export page, then by default creates the new GCS bucket, grants the predefined IAM role bindings Datadog documents for the Datadog service account, and registers the cost config directly through the Datadog API (scripted, no Terraform); in a Terraform project, or when the user prefers it, the same resources are rendered as Terraform and applied with a plan the user approves. Use when the user wants to track their GCP cloud costs, asks to set up a GCP billing export for Datadog, or asks to set up Cloud Cost Management for GCP. Does not create the GCP integration or the Datadog service account itself. Requires an existing Datadog GCP integration; run `dd-gcp-integration` first if it is missing.
metadata:
  version: "1.2.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,gcp,cost,ccm,cloud-cost-management,bigquery,billing,terraform,cloud
  alwaysApply: "false"
  tools: gcloud, python3
---

# Datadog Cloud Cost Management for GCP

You are helping a user set up Datadog Cloud Cost Management (CCM) for GCP. CCM reads GCP billing data
from a BigQuery billing export. The setup enables the BigQuery APIs, creates the export dataset, has
the user turn on the Detailed usage cost export in the Console, then creates a new GCS bucket, grants
the Datadog service account access, and registers the cost config with Datadog - directly through
gcloud and the Datadog API by default, or as rendered Terraform when the user prefers that. It
requires an existing Datadog GCP integration.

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
line of chat, and wait for the answer: each choice, each yes/no confirmation before a change, and the
approval of a Terraform plan. Offer the step's choices as options, and allow free text for typed
values (a project ID, a billing account ID). Never ask whether to reuse a bucket, or what to name the
bucket or a new dataset: every run creates a new bucket, and the script names them. Do ask whether to
use an existing billing export dataset (scripted mode's question 2, terraform mode's Phase 2).

## Running the scripts

- Run `python3 -I -B <skill>/scripts/gcp_ccm.py <subcommand> [flags]` from the user's working
  directory, never from inside the skill. Each subcommand prints one JSON object; an `error` means
  stop and relay it.
- In scripted mode, `setup` is the only subcommand you run (after `preflight`): be the brain -
  gather the user's answers, compile them into its flags, run it once, and follow its `next`
  stops. Do not discover things by chaining `accounts`, `existing-config`, `billing-accounts` or
  `billing-export` first: the flow is deterministic and controlled by the script. The other
  subcommands are terraform mode's own.
- The scripts make every Datadog call, Google lookup and Terraform run. Do not call the Datadog or
  Google APIs, write HCL, or run `terraform`, `gcloud`, `bq` or extra `curl` checks yourself.
- After preflight, pass its `site` as `--site <site>` to every later subcommand.
- If the user's keys are in a `.env` file elsewhere, pass `--env-file <path>` to every subcommand.
  Never read or copy keys between files, and never ask for a key in chat.

## Pick the mode

Pick the mode from the working directory, silently:

1. **If the working directory is not a Terraform project** (no `*.tf` files, no `.terraform/`, no
   `terraform.tfstate` at the root), use **scripted** without asking the user. One `setup` call
   runs the whole flow - account lookup, billing account, dataset, bucket, the predefined role
   grants, the registration - through the signed-in gcloud account and the Datadog key pair: no
   Terraform files, no Terraform CLI, no local state.
2. **If the working directory is a Terraform project**, ask one `AskUserQuestion`:
   - **Scripted (recommended)** - the bucket, bindings and cost config are made directly; no new
     `.tf` files in the project, no state entanglement.
   - **Terraform (extend this project)** - `render` writes `datadog-gcp-ccm.tf` (plus a providers
     file when the project lacks them) and `terraform plan` / `apply` run locally. Requires the
     `terraform` (or `tofu`) CLI.
   Default to **Scripted** if the user does not pick.

Pass the chosen value to `preflight` and later subcommands as `--mode scripted` or
`--mode terraform` (the default inside `preflight` is already `scripted`, so omitting it is
equivalent when you have decided the cwd is not a Terraform project). An explicit user preference
overrides the cwd default: when the user says to put the CCM setup in their Terraform, or names a
state backend for it, use `--mode terraform` even in a directory that is not yet a Terraform
project - say which mode you picked and why. The same holds in reverse: in a Terraform project
whose owner asks to keep Terraform out of the CCM setup, run scripted and write no `.tf` files.

## Phase 0: Preflight

```bash
python3 -I -B <skill>/scripts/gcp_ccm.py preflight [--mode scripted|terraform]
```

It checks the Datadog keys and gcloud, and `next` says what to do. In **terraform mode** it also
needs a Terraform binary; scripted mode runs without one. If `binary` is `"ask"`, both Terraform
and OpenTofu are installed: ask which one, and pass `--binary terraform` or `--binary tofu` to
`plan` and `apply`.

| `next` | What to do |
|---|---|
| `continue` | The keys work for `site`. Continue with scripted mode's questions, or terraform mode's Phase 1 |
| `provision_keys` | No usable pair, and pup is installed. If no pair was found and the user has one in another `.env` file, rerun preflight with `--env-file <path>`. Otherwise, without asking, run the **dd-account-setup** skill from `provision.run_from` with `provision.flags`. If `provision.shadowed_by` lists `env_file`, drop `--env-file` from later commands; if it lists `environment`, ask the user to unset their exported `DD_API_KEY` / `DD_APP_KEY`. Then rerun preflight |
| `need_keys_or_pup` | No pair and no pup. **Ask** which the user prefers: **Install pup** (https://github.com/DataDog/pup), after which `dd-account-setup` creates the keys, or **Use my own keys**: they create an API key at `api_key_url` and an application key at `app_key_url`, and add `DD_API_KEY` / `DD_APP_KEY` to a git-ignored `.env.local` themselves (in their editor, or `read -rs k && printf 'DD_API_KEY=%s\n' "$k" >> .env.local && chmod 600 .env.local` in their own terminal, once per key). Then rerun preflight |
| `provide_keys_gov` | No pair, on a government site (`government_site: true`). `dd-account-setup` does not provision keys for government sites, so **ask** the user to create an API key at `api_key_url` and an application key at `app_key_url`, and add `DD_API_KEY` / `DD_APP_KEY` to a git-ignored `.env.local` themselves (as in `need_keys_or_pup`). Never send a government site to `dd-account-setup`. Then rerun preflight |
| `ask_site` | The site is unknown (no `DD_SITE` and no pup session). **Ask** which Datadog site the account is on, then rerun with `--site <site>` |
| `api_key_invalid_or_wrong_site` | The API key is invalid or from another region, and pup cannot replace it (pup is not installed, or the site is a government site). **Ask** which site the account is on and rerun with `--site <site>`; if the site was right, have the user create a new pair at `api_key_url` / `app_key_url` and add it as in `need_keys_or_pup` |
| `app_key_invalid_or_wrong_site` | The app key is wrong, from another org, or from another region, and pup cannot replace it. Have the user create one at `app_key_url` (in the same org as the API key) and add it as in `need_keys_or_pup` |
| `site_not_datadog` | The site is not a Datadog site, and no key was sent. **Ask** which site the account is on |
| `install_terraform` | Neither binary is installed. **Terraform mode only** - scripted mode does not need one, so with `--mode scripted` this never appears and preflight just reports `binary: null`. In terraform mode: https://developer.hashicorp.com/terraform/install |

**The gcloud CLI is required** (`gcloud: false`). If it is missing, **ask** whether to install it now -
https://cloud.google.com/sdk/docs/install (on macOS, `brew install --cask google-cloud-sdk`). If the
user declines, stop.

## Scripted mode (default): ask once, compile one command

You are the brain; the script runs the flow. Ask the user for their choices first - with the
host's question tool - then compile every answer into a single `setup` command and run it. Never
walk the subcommands (`accounts`, `existing-config`, `billing-accounts`, `billing-export`,
`bucket-name`, ...) one by one to discover things: `setup` does every lookup and validation
itself, deterministically, and stops with a `next` only where a human must answer or click.

**Ask first** - only what the user's request has not already said:

1. Which GCP project to track costs for, and whether the billing export lives in that project or
   a different one (`--export-project`).
2. Whether they already have a **Detailed usage cost export** to reuse (`--existing-export` with
   its `--dataset`; an existing export is reused, never moved) or want a new dataset (`--dataset`
   if they want a name other than `datadog_billing_export`; `--location` when they name a location
   for it).
3. A bucket name, if they insist on one (`--bucket-name`); otherwise the script picks the default.

Do not ask about the service account, the billing account, the BigQuery APIs or the console
export yet: `setup` finds those, and its `next` says what to ask.

**Then confirm and run.** Tell the user what the command will do - track `<project>`'s costs
through the Datadog service account; create the export dataset in `<location>` when it is new; a
new GCS bucket colocated with it (public access prevented, soft delete off); the predefined role
grants (`roles/bigquery.admin` on the export project - broad, full BigQuery control over it -,
`roles/bigquery.dataEditor` on the dataset, `roles/storage.legacyObjectReader` plus
`roles/storage.legacyBucketWriter` on the bucket, and the export project's BigQuery Data Transfer
service agent `service-<project number>@gcp-sa-bigquerydatatransfer.iam.gserviceaccount.com`
getting `roles/iam.serviceAccountTokenCreator` on the service account); and the cost config
registered with Datadog - then **ask** one confirmation: **Run it** / **Stop**. Pass
`--export-saved` when the user has already turned the export on.

```bash
python3 -I -B <skill>/scripts/gcp_ccm.py setup --site <site> \
  --project <project> \
  [--export-project <export_project>] [--client-email <client_email>] \
  [--billing-account <billing_account>] [--dataset <dataset>] [--existing-export] \
  [--location <location>] [--bucket-name <bucket_name>] [--export-saved] \
  [--enable-resource-collection]
```

### What a `next` stop means

Each stop is one question for the user or one action for you - then the same command, rerun with
the flag that carries the answer:

| `next` | What to do |
|---|---|
| `integration_missing` | No GCP integration exists. Run the **dd-gcp-integration** skill first (its own mode pick applies), then rerun `setup` unchanged |
| `choose_account` | Several service accounts are integrated. **Ask** which one (the `accounts` list), rerun with `--client-email <email>` |
| `resource_collection_off` | CCM needs resource collection. **Ask** whether to turn it on for that account; after a yes, rerun with `--enable-resource-collection` |
| `already_configured` | The export project already has a cost config - never add a second. Name its dataset, bucket and `status` from `configs`, and **ask**: **CCM is already set up - verify and finish** (Phase 4), **Set up a different project**, or **Stop** |
| `choose_billing_account` | Several billing accounts are open. **Ask** which one pays for the projects to track (always ask, even with two), rerun with `--billing-account <id>` |
| `create_billing_account` | No open billing account. Tell the user to create one at `create_page` and link the export project to it, then rerun `setup` |
| `run_gcp_setup` | The Google sign-in or the BigQuery APIs are missing (`apis` says which). Run `gcp-setup.sh --project <export_project>` (terraform mode's Phase 2 describes it and its approval), then rerun `setup` unchanged |
| `choose_location` | A new dataset needs a location. **Ask**: **US (multi-region, default)**, **EU (multi-region)**, or **a specific region** (free text, such as `us-central1`), rerun with `--location` |

An `error` means stop and relay it. Reruns are idempotent: `created_bucket: false`, a shorter
`grants` list and `already_registered: true` say what the retry found already in place. An error
from the registration itself says the bucket and bindings are in place and only the Datadog
config is missing - do not recreate the bucket or re-grant.

### After the run

- **`billing_export.already_enabled: false`** - relay `billing_export.steps` as a numbered list,
  word for word, with `role_needed`, and have the user turn on **Detailed usage cost** in the
  console (only Detailed works - not Standard usage cost or Pricing). The registration is already
  done: Datadog registers in `warn` before Google has created the table and turns it `active` on
  its own - never retry, re-run or recreate anything for that.
- **`resource_collection.action: "set_in_terraform"`** - a local Terraform project manages the
  integration: set `resource_collection_enabled = true` in the `datadog_integration_gcp_sts` its
  `files` name, then plan and apply that directory with the same approval question as terraform
  mode's Phase 3. Its `separate_from_ccm_dir` says when that is another directory.
- **`project_not_listed`** - mention it to the user in passing; Datadog's registration is the test.

Then go to Phase 4 (verify).

## Terraform mode (opt-in): the same setup, rendered

Everything below is terraform mode's own flow: the same lookups, split into subcommands so the
Terraform and its plan can be prepared and approved step by step. Scripted mode never runs these.

### Phase 1: Select the GCP integration

```bash
python3 -I -B <skill>/scripts/gcp_ccm.py accounts --site <site>
```

Each entry is a Datadog service account (`client_email`) with the projects it can see
(`accessible_projects`).

- **Accounts found** - **ask** which service account and which project to set up, plus an option to
  add a new project. Always ask, even with one, and never assume the project `gcloud` is set to. If
  `accessible_projects` is empty, let them type the project ID. Keep the account's `id` and
  `client_email`, and the project ID.
- **No accounts, or a new project** - ask whether to set up the GCP integration now. If yes, run the
  **dd-gcp-integration** skill through its own setup and verification (its own mode pick applies -
  quickstart unless the user's directory or words say Terraform), then start this phase again.

**Resource collection.** CCM needs it. If `resource_collection_enabled` is `false`, **ask** whether
to turn it on for that service account. After a yes:

```bash
python3 -I -B <skill>/scripts/gcp_ccm.py enable-resource-collection --site <site> \
  --account-id <id> --client-email <client_email> --project <project_id>
```

`action: "set_in_terraform"` means a local `.tf` file manages the integration: set
`resource_collection_enabled = true` in that `datadog_integration_gcp_sts`, so it is part of the plan
the user approves in Phase 3. If `separate_from_ccm_dir` lists a directory, that edit is not in the CCM
plan: plan and apply that directory too in Phase 3, with the same approval question.

**Existing configuration.**

```bash
python3 -I -B <skill>/scripts/gcp_ccm.py existing-config --site <site> --project <project_id>
```

- **`state: "none"`** - continue to Phase 2.
- **`state: "configured"`** - never add a second config. Name its dataset, bucket and `status`, and
  **ask**: (1) **CCM is already set up - verify and finish** (go to Phase 4), (2) **Set up a different
  project** (back to the start of this phase), or (3) **Add a new project** (`dd-gcp-integration`, then
  this phase again).

### Phase 2: Billing export

**1. Export project.** **Ask** which project hosts the billing export dataset: **the selected
project** (default) or **another project** (free text). If it is another project, run
`existing-config --project <export_project>` for it too, and handle the result as in Phase 1.

**2. Google sign-in and APIs.** Run `gcp-setup.sh` directly (not through `gcp_ccm.py`): it may open a
browser. **Ask for approval** first (also when `run_gcp_setup` sends you here, or for another project):

- **Title:** `Approve Google sign-in in your browser`
- **Question:** *May I check your Google sign-in and the BigQuery API for `<export_project>`? It may open
  in your browser: - the Google sign-in, if gcloud is not signed in; - the BigQuery API page, where you
  click **Enable**, if the API is off. It then waits for both; nothing in your projects changes.*
- **Approve option:** `Approve and open what is needed` - **Cancel option:**
  `Cancel without opening the browser` (stop here; nothing was changed).

```bash
<skill>/scripts/gcp-setup.sh --project <export_project>
```

If the BigQuery API is off, it opens the API's page: **tell the user to click Enable there**. Relay its
progress lines.

- **Exit 0** - continue.
- **Any other exit** - stop and relay its output.
  - **2** - run it again once the user has signed in.
  - **5** - offer to install `gcloud`, as in Phase 0.
  - **6** - run it again once the user has clicked Enable.
  - **7** - ask for the right project ID, or for the user to sign in with an account that has access.

**3. Billing account.**

```bash
python3 -I -B <skill>/scripts/gcp_ccm.py billing-accounts
```

- **`count` is 1 or more** - **ask** which billing account pays for the projects to track (always
  ask, even with one).
- **`count` is 0** (`next: "create_billing_account"`) - **tell the user** they need a billing account
  linked to the export project, and **ask for approval**: title
  `Approve opening the billing account page in your browser`, question *May I open Google Cloud's
  Create billing account page in your browser? It will: open the page where you create a billing
  account and link `<export_project>` to it; then wait for the new account to appear.* Options
  `Approve and open the billing page` (run `billing-accounts --create`) / `Don't open it; give me the
  link` (give `create_page`, run `billing-accounts --create --no-browser`).
  If `created: true`, ask which one as above. If `created: false`, **ask**: **I created it** (run
  `billing-accounts` again), or **My organization already has one I can't see** (free text, the ID).
- **An `error`** - let the user type the ID from https://console.cloud.google.com/billing.

**4. Dataset and the billing export.** First **ask** whether to use a billing export they already
have - Google allows one Detailed usage cost export per billing account, so an existing one is
reused, never moved: **Create a new dataset for Datadog** (default, `datadog_billing_export`) or
**Use my existing Detailed usage cost export** (free text, `<project>.<dataset>`).

- **Existing export** - if its project differs from the export project, run `existing-config` and
  `gcp-setup.sh` for it and use it as the export project from here on. Then read the dataset:

  ```bash
  python3 -I -B <skill>/scripts/gcp_ccm.py billing-export --project <project> \
    --billing-account <billing_account> --dataset <dataset>
  ```

  If `dataset_exists` is `false`, say so and ask again. Otherwise keep its `location`, skip the export
  page and question below, and go to Phase 3.
- **New dataset** - continue. If the user already named the dataset, pass it as
  `--dataset <name>` to `billing-export`, `render` and `verify`; otherwise the default is used:

```bash
python3 -I -B <skill>/scripts/gcp_ccm.py billing-export --project <export_project> \
  --billing-account <billing_account>
```

If it returns `next: "ask_location"`, **ask** where the dataset should live (the bucket goes there
too): **US (multi-region)** (default), **EU (multi-region)**, or **a specific region** (free text).
Then rerun with `--create --location <location>`.

**Always send the user to the billing export page** - Google has no API that shows whether Detailed
usage cost is on, so every run asks. **Tell them exactly what to do**: send `steps` as a numbered
list, word for word, then `role_needed`. Never shorten it to "enable the billing export as
described" - only **Detailed usage cost** into `datadog_billing_export` works, not Standard usage
cost or Pricing. For example:

> One step needs you in the Google Cloud Console - turning on the billing export:
>
> 1. Open the Billing export page for billing account `<billing_account>`: <export_page>
> 2. On the **BigQuery export** tab, find **Detailed usage cost** - not Standard usage cost or Pricing.
> 3. Click **Edit settings** under Detailed usage cost.
> 4. Set **Project** to `<export_project>` and **Dataset** to `datadog_billing_export`.
> 5. Click **Save**.
>
> You need **Billing Account Costs Manager** or **Billing Account Administrator** on that billing
> account. If Detailed usage cost already exports to `datadog_billing_export`, there is nothing to
> change.

Then **ask for approval** to open the page:

- **Title:** `Approve opening the billing export page in your browser`
- **Question:** *May I open the Billing export page for billing account `<billing_account>` in your
  browser? It will: open the page where you turn on Detailed usage cost as above; then ask you
  whether it is on - the agent reads nothing from the page.*
- **Approve option:** `Approve and open the billing export page` (rerun the same `billing-export`
  command with `--open`) - **Cancel option:** `Don't open it; give me the link` (the link is in step 1;
  open nothing).

Then **ask** before continuing: **Detailed usage cost is enabled** or **It already exports to another
dataset** (free text, `<project>.<dataset>`).

- **Enabled** - go to Phase 3.
- **Another dataset** - use theirs rather than moving it (Google allows one Detailed usage cost
  export per billing account): run `existing-config` and `gcp-setup.sh` for that project if it
  differs, then `billing-export --project <project> --dataset <dataset>` for its `location`, and use
  that project, dataset and location from here on.

Keep the result's `location` for the bucket.

### Phase 3: Render, plan, apply

**Bucket - not asked.**

```bash
python3 -I -B <skill>/scripts/gcp_ccm.py bucket-name --project <export_project>
```

Use the returned `bucket_name`. If the user already chose a bucket name, pass it as `--bucket-name`;
on an error, relay it and ask for another name or the default. **`reused: true`** means an earlier
attempt already wrote this project's Terraform: reuse its bucket, and render with the `location`,
`dataset` and `billing_account` in `earlier_setup`, so the plan only adds what is still missing
instead of a second bucket.

**Render:**

```bash
python3 -I -B <skill>/scripts/gcp_ccm.py render --site <site> \
  --project <export_project> --billing-account <billing_account> --dataset <dataset> \
  --location <location> --bucket-name <bucket_name> --client-email <client_email>
```

`render` picks where the files go - never ask, and pass `--dir` only if the user asked for a
location. **Tell the user** its `dir` as a notice, pass that `dir` as `--dir` to `plan` and `apply`,
and act on every entry in `notes` before planning.

If `render` stops because the project manages the dataset's access through inline `access` blocks, add
the `access` block its error names to that `google_bigquery_dataset` resource, then rerun `render` with
`--dataset-access-in-project`.

**Plan:**

```bash
python3 -I -B <skill>/scripts/gcp_ccm.py plan --site <site> --dir <dir> [--binary <terraform|tofu>]
```

Show the user the plan. If `warnings` says it would turn resource collection off, set
`resource_collection_enabled = true` in that resource and plan again. Then **ask** whether to apply
it, summarizing what it adds, changes and destroys, and saying that `roles/bigquery.admin` gives the
Datadog service account full BigQuery control over the export project. Offer **Apply this plan** and
**Don't apply**. Only after **Apply this plan**:

```bash
python3 -I -B <skill>/scripts/gcp_ccm.py apply --site <site> --dir <dir> [--binary <terraform|tofu>]
```

If `apply` returns **`dataset_not_found: true`**, Datadog could not find the export dataset (the bucket
and IAM grants are applied; only the Datadog config is missing). Do not verify or celebrate. Tell the
user to check that dataset `<dataset>` exists in project `<export_project>` and is the one the Billing
export page writes to, then retry once it does.

On the retry, run `bucket-name` (it returns `reused: true` with the earlier bucket and values), then
`render`, `plan` and `apply` - the plan should only create the Datadog config. If it would create or
replace a bucket or IAM grant, stop and show the user before applying.

If Phase 1 returned `separate_from_ccm_dir`, plan and apply that directory too, with the same
approval question.

## Phase 4: Verify Setup

```bash
python3 -I -B <skill>/scripts/gcp_ccm.py verify --site <site> \
  --project <export_project> --dataset <dataset> --account-id <id>
```

- **`verified: true`** - go to Wrap Up. With **`waiting_for_billing_data: true`**, setup is done and
  Datadog is waiting for Google to create the Detailed usage cost table; it keeps checking and turns
  the config active by itself, so do not retry or change anything.
- **`registered: false`** - the apply (terraform mode) or `setup` (scripted mode) did not register
  the config. Show the user its output and stop.
- **`standard_export_only: true`** - the dataset has only the Standard usage cost table. Send the
  user to the Billing export page to turn on **Detailed usage cost** for the same dataset (as in
  Phase 2), then verify again.
- **`check_billing_account: true`** - the dataset has Detailed tables, but for other billing
  accounts. Confirm the billing account ID with the user; if it was wrong, `render`, `plan` and
  `apply` again with the right one.
- **Any other `status` `warn` or `error`, or `error_messages`** - show the messages, fix what they
  point at, and verify again.
- **`resource_collection_enabled: false`** - a Terraform-managed `datadog_integration_gcp_sts` turned
  it back off: set it to `true` in that resource, plan, and get approval again.

### Wrap Up

Only when `verify` returned `verified: true`, send the best-effort completion callback (a failure
never blocks setup):

```bash
python3 -I -B <skill>/scripts/gcp_ccm.py complete --site <site>
```

**Celebrate** - only after `verify` returned `verified: true`. Lead with a short, enthusiastic
headline that starts with 🎉 and names the project, such as "🎉 Cloud Cost Management is set up for
GCP project my-project!". Do not list what was set up - no dataset, bucket, region, role or
resource-collection details. Then, in a few lines:

- When to expect data: GCP billing data typically appears in Datadog within **24-48 hours** of the
  export being turned on. With `waiting_for_billing_data`, say Google creates the export table when
  the first cost data lands - usually within a day, up to five days for a backfill - and Datadog
  starts reading it then on its own.
- Where to see it: the Cloud Cost Management, Cost Summary and Cost Analytics links from `verify`'s
  `links`, as clickable links.

Then close with what the user can do now, from the section below.

## Getting the most out of your integration

Tell the user what their cost data unlocks once it arrives, as a short list with the links `verify`
returned - they already point at the org's own Datadog site, so use them as they are:

- **See cost anomalies** - Datadog flags unexpected changes in GCP spend and what drove them.
  `links.cost_anomalies` (`<app base>/cost/monitor/anomalies`)
- **Create cost monitors** - get alerted when spend crosses a budget or changes sharply, by service,
  project or label. `links.cost_monitors` (`<app base>/cost/monitor/monitors`)
- **View cost optimization recommendations** - idle and overprovisioned resources, and other
  savings Datadog finds. `links.cost_recommendations` (`<app base>/cost/optimize/recommendations`)
- **Standardize cost tags with Tag Pipelines** - rules that map GCP labels to consistent Datadog
  tags (one `team` tag, not `team`, `Team` and `owner`), so costs group cleanly by team, service or
  environment. `links.tag_pipelines` (`<app base>/cost/allocate/tag-pipelines`)

## Important Notes

- Turning on the billing export needs **Billing Account Costs Manager** or **Billing Account
  Administrator** on the billing account; Billing Account Viewer is not enough. It can only be done in
  the Console.
- The user also needs **BigQuery User** on the export project to set up the export.
- Datadog's service account gets the predefined roles Datadog documents: `roles/bigquery.admin` on the
  export project (broad), `roles/bigquery.dataEditor` on the export dataset, and
  `roles/storage.legacyObjectReader` plus `roles/storage.legacyBucketWriter` on the bucket. The export
  project's BigQuery Data Transfer service agent gets `roles/iam.serviceAccountTokenCreator` on the
  Datadog service account.
- The bucket must be in the same location as the export dataset.
- The signed-in gcloud account needs, on the export project: creating buckets and setting their
  IAM, setting project IAM, and updating the dataset; and `iam.serviceAccounts.setIamPolicy` on the
  Datadog service account, which can live in a different project. In scripted mode that account
  makes these changes directly; in terraform mode its credentials feed the Google provider, and a
  missing Terraform binary blocks only that mode.
- Never apply a Terraform plan the user has not approved through the question box, and never run
  `setup` without the one confirmation above.
