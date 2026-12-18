---
name: dd-aws-integration
description: Set up the Datadog AWS integration with the CloudFormation quickstart - the same pinned main_workflow.yaml stack the Datadog UI links to, driven through the AWS CLI - creating the cross-account IAM role Datadog assumes (external ID, no stored credentials), the permission policies Datadog publishes, and optionally the Datadog Forwarder Lambda for CloudWatch log forwarding, then registering the account with Datadog. Terraform mode remains for users who want the integration in their own project. Use when the user has AWS resources they want to monitor, wants to connect an AWS account to Datadog, wants AWS logs forwarded to Datadog, asks to set up or repair the AWS integration, or needs the Datadog IAM role and external ID provisioned.
metadata:
  version: "2.1.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,aws,integration,cloudformation,quickstart,iam,cloud,logs
  alwaysApply: "false"
  tools: terraform, python3
---

# Datadog AWS Integration

**Estimated time:** <20 minutes

You are helping a user set up the Datadog AWS integration. The default path is the **CloudFormation
quickstart** - the same pinned `main_workflow.yaml` stack the Datadog UI's recommended flow links to,
run through the `aws` CLI instead of the browser: the stack creates the cross-account IAM role Datadog
assumes (external ID, no stored credentials) with the permission policies Datadog publishes, and
deploys the **Datadog Forwarder Lambda** when the user wants CloudWatch logs forwarded. A workflow
status Lambda inside the stack reports progress back to Datadog, and when the stack completes the
script makes the same registration call the UI fires - AWS metrics, the resource catalog, and CSPM
findings start flowing. **Terraform mode** remains for the user who wants the integration as code in
their own project; it renders a standalone project with the same role, policies, and forwarder.

This is a hands-on setup: run the commands yourself as part of the conversation, keep the user in
the loop, and pause for explicit confirmation before `terraform apply` (terraform mode only - the
quickstart's stack is the apply, exactly as in the console flow).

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


## Deterministic scripts

Every mechanical step is a subcommand of `scripts/aws.py` (single entry point, Python 3.11+
stdlib only). `<skill>` is this skill's directory. Run each as:

```bash
python3 -I -B <skill>/scripts/aws.py <subcommand> [options]
```

The script loads `DD_SITE` / `DD_API_KEY` / `DD_APP_KEY` itself - environment first, then
`.env.local`, then `.env` (first match wins) - and sends the keys only as in-process HTTP headers,
as environment variables of the Terraform / helper processes it starts, or as stack parameters
inside a 0600 parameters file the AWS CLI reads (`file://`). They never appear on a command line,
in `ps`, or in the transcript, and the script never prints key values. The sibling scripts it drives
(`aws-setup.sh` for sign-in, `tf.py` for precheck / generation / collision recovery, `verify.py` for
the registration check) are internal - call them only through `aws.py`.

| Subcommand | Deterministic step |
|---|---|
| `setup --mode {quickstart\|terraform} --account <ID> [options]` | the whole flow in one command. **quickstart** (default): keys, credentials, the duplicate gate, a fresh external ID and workflow id, `aws cloudformation create-stack` from the SHA-256-verified pinned template (parameters through a 0600 file, never argv), wait to `CREATE_COMPLETE`, then the registration POST - no Terraform, no browser, no console. **terraform**: keys, credentials, trusted-account resolution, duplicate reconciliation, `generate`, `terraform init`, `terraform plan -out=tfplan` - stopping at the first decision |
| `preflight [--site S]` | load and validate both keys, resolve `APP_BASE`, check `terraform` / `aws` availability, print a verdict |
| `setup-keys [--site S]` | create the missing DD key pair through the authenticated pup session (logged in, key scopes, matching site) directly into `.env.local` - no browser; only when it reports neither works, invoke dd-account-setup, which owns the sign-in |
| `sign-in [--region R] [--profile P] [--console-ready]` | establish AWS credentials - browser sign-in via `aws login` when none verify, the account discovered from the session (the agent never picks the method); when the browser flow is needed it refuses (exit 4) until the user confirms they are signed in to the AWS console and it is re-run with `--console-ready` |
| `discover [--aws-profile P]` | the current AWS identity via `sts get-caller-identity`: account id, ARN, partition |
| `check-existing --account <ID> [--site S]` | quickstart mode's duplicate gate: is the account already registered with Datadog (via List all AWS integration accounts, HTTP 200 required before any conclusion)? Exit 3 when it is |
| `trusted-account [--site S] [--aws-profile P]` | resolve the Datadog trusted AWS account id from the site and the credentials' ARN partition (terraform mode; the quickstart template carries the ids in its own mappings); refuses GovCloud / China partitions and `us2.ddog-gov.com` and says where to read the id instead |
| `check-forwarder --regions R1[,R2...] [--aws-profile P]` | terraform mode's read-only gather before the log questions: the CLI's configured region (suggestion), the forwarder deployment rights (capability-probed; MISSING means skip logs and proceed metrics-only), and any existing `DatadogForwarder` in the target regions (the module would collide - review, never re-deploy blindly) |
| `generate --account <ID> --trusted-account <ID> [options]` | terraform mode: render the Terraform configuration; `--enable-log-forwarding --forwarder-regions R1[,R2...] --log-sources S1[,S2...]` additionally writes `datadog-aws-log-forwarding.tf` (Forwarder Lambda module + empty secret container) and wires `logs_config.lambda_forwarder` to it |
| `plan [--dir D] [--site S]` / `apply [--dir D] [--site S]` | terraform mode: `terraform plan -out=tfplan` (umask 077) / `terraform apply tfplan` with the loader applied; a stale plan is invalidated before every plan, `apply` deletes the plan file on every exit path and exits 1 on failure |
| `fix [--dir D] [--aws-profile P]` | terraform mode: recover from an apply 409 `EntityAlreadyExists` on the integration's policy names: rewrite them with a verified-free date suffix, then re-plan |
| `seed-forwarder-key --regions R1[,R2...] [--aws-profile P]` | terraform mode, **after apply**: seed the DD API key into the forwarder's Secrets Manager secret in every region, out-of-band through a 0600 temp file (`file://`) - the key never lands on a command line, in `ps`, or in Terraform state; prints `SEEDED_AT` for verification |
| `verify --account <ID> [--forwarder-regions R1[,R2...]] [--since T] [--site S]` | confirm the account is registered with Datadog (config_id, role_name, external_id); with `--forwarder-regions`, also verify each region's forwarder ARN (account/region checked) and its events since `--since` (default: last 15 minutes - pass `SEEDED_AT` in terraform mode) |
| `metrics --account <ID> [--site S]` | query `aws.ec2.cpuutilization` and render a sparkline widget from real data |

**No-shell environments** (batch runs without command execution): write the command sequence you
would run instead of running it. Outside a Terraform project that is the quickstart: `preflight`,
`setup --mode quickstart ...` (naming the Datadog endpoints it drives - key validation, the
registration list, external-ID generation, the registration POST - as the full `curl` commands),
`verify`, and `metrics`, with each question the flow would ask stated as a numbered list of
options. In a Terraform project, or when the user chose terraform mode, read
`references/terraform.md`, substitute the placeholders by hand, and write the ordered steps from
this document with the Datadog endpoint names quoted in each phase and the raw `terraform`
commands from Phase 2. The quickstart itself cannot run without the `aws` CLI.

## Phase 0: Preflight

Python 3.11+ and the `aws` CLI (2.32.0+ for `aws login` sign-in) are always required; `terraform`
is required only when the working directory is a Terraform project (Phase 2 decides the mode).
When a tool is missing, install it from the official installers -
[terraform](https://developer.hashicorp.com/terraform/install) (pick the archive matching `uname -m`,
verify it against its `SHA256SUMS`) and
[aws](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html). Whatever
the method, the tool must resolve on `PATH` before continuing. Snippets are POSIX shell; under
PowerShell use the Windows equivalents.

**The Datadog keys come from `setup-keys` when pup is logged in** (it checks the session and
creates the pair directly into `.env.local` - no browser), else from dd-account-setup, which
owns the sign-in (or, on `ddog-gov.com` / `us2.ddog-gov.com`, from the user directly in `.env`
- never pasted into the conversation). Do not reach for any other ambient credential source: a
stray source can carry keys for a different org, and everything downstream would run against the
wrong org. The AWS side needs no manual sign-in: `setup`'s credential step establishes and
verifies it (browser sign-in via `aws login` when no usable credentials exist, account-matched
against `--account`).

## Phase 1: Determine Scope

Settle everything in **two** `AskUserQuestion` calls (a third only on the terraform-mode branch
below). A question allows two to four options and adds a free-text **Other** choice
automatically; never add your own "Other" option, which renders with no place to type. Skip any
value the user already supplied.

**Call 1 - the account, the regions (terraform projects only), and logs:**

- **Account:** `Which AWS account should Datadog monitor?` Options: `Run discovery` (recommended
  when the user is not sure - the script reads the account id, ARN, and partition from the
  current AWS credentials; on this answer run the command below, report the identity it prints,
  and use that account), `A different account` (choose Other and type the 12-digit account id).
  A typed id must be exactly 12 digits; if it is not, name what was wrong and ask the account
  question again.
- **Regions** *(only when the working directory holds a Terraform project - see Phase 2; the
  quickstart monitors the whole account and takes no region list)*:
  `Which AWS regions should Datadog monitor?` Options: `All regions (recommended)` (pass no
  `--regions` flag), `A specific list` (choose Other and type comma-separated AWS region names).
- **Log forwarding:** `Forward AWS logs to Datadog too?` Options: `Yes, forward logs` /
  `No, metrics and resource collection only`. In the quickstart the Forwarder Lambda runs in the
  stack's region and forwards that region's logs only; in terraform mode one forwarder is needed
  per region with logs. Each selected log source adds Datadog ingestion and indexing cost plus
  Lambda invocation and CloudWatch cost in AWS - say that when asking, and never default to the
  full source menu.

**Call 2 - when the answer to logs is yes:** `Which log sources should Datadog auto-subscribe?`
multiSelect of at most four from `cloudtrail`, `lambda`, `s3`, `vpc` (the common high-volume
picks), or choose Other and type a comma-separated list. The full menu (`elbv2`, `eks`,
`cloudfront`, `rds`, `route53`, `waf`, ...) is what `GET /api/v2/integration/aws/logs/services`
returns for this org; the script validates the chosen names against it. In both modes an empty
list is a legitimate answer - the forwarder deploys without autosubscription and the user
subscribes log groups later - but confirm the cost note before running setup.

```bash
python3 -I -B <skill>/scripts/aws.py discover
```

It prints the current identity's account id, ARN, and partition. If the credentials are missing,
it says so - the sign-in happens inside `setup`, not here.

Do **not** ask for or guess the Datadog trusted AWS account ID (terraform mode): it depends on
the Datadog site *and* the AWS partition, and `setup` resolves it from the verified credentials -
including refusing GovCloud / China partitions and `us2.ddog-gov.com` (US2-FED), whose ids
Datadog publishes separately and this skill deliberately does not carry.

## Phase 2: Run the Setup

### Setup mode (do not ask about this when the directory is not a Terraform project)

Pick the mode from the working directory, silently:

1. **If the working directory is not a Terraform project** (no `*.tf` files, no `.terraform/`,
   no `terraform.tfstate` at the root), use **quickstart** without asking the user. It is the
   Datadog UI's own recommended flow, run through the CLI: no local Terraform state, no
   Terraform CLI needed.
2. **If the working directory is a Terraform project**, ask one `AskUserQuestion`:
   - **Quickstart (recommended)** - runs the pinned CloudFormation stack in the account through
     the AWS CLI; no new `.tf` files in your project, no state entanglement.
   - **Terraform (extend this project)** - renders `main.tf` (+ `datadog-aws-log-forwarding.tf`
     when logs are on) in the current directory and `terraform plan` / `apply` runs locally.
     Requires the `terraform` CLI.
   Default to **Quickstart** if the user does not pick.

On the **quickstart** branch, ask one more `AskUserQuestion` call (this option only exists
there):

- **Cloud Security Management:** `Enable Cloud Security Management (compliance scanning)?`
  `Yes` / `No (recommended for a metrics-first onboarding)`. Yes sets the registration's
  `cloud_security_posture_management_collection` (with `extended_collection`).

On the **terraform** branch, keep the existing flow: the `check-forwarder` gather before the
follow-up questions, then the forwarder-region and log-source questions exactly as before
(sources were already settled in Phase 1; use them).

### `setup`

One command runs the whole flow. Quickstart mode runs it **end to end** - the stack is the
apply, exactly like the console's one-click quickcreate - so before running it, tell the user
what it will create (the IAM role `DatadogIntegrationRole` with Datadog's permission policies,
a workflow-status Lambda that reports progress to Datadog, and - when logs are on - the
Forwarder Lambda in the stack's region), that the forwarder runs continuously and bills per
invocation, and then run:

```bash
python3 -I -B <skill>/scripts/aws.py setup \
  --mode quickstart \
  --account <AWS_ACCOUNT_ID> \
  [--region <REGION>] [--stack-name <NAME>] [--role-name <NAME>] \
  [--enable-log-forwarding --log-sources cloudtrail,lambda] \
  [--cspm] \
  [--aws-profile <NAME>] [--site <DD_SITE>] [--console-ready]
```

In order: it validates both keys (the API key against
[Validate API key](https://docs.datadoghq.com/api/latest/authentication/#validate-api-key), the app
key against [Get current user details](https://docs.datadoghq.com/api/latest/users/#get-current-user-details);
`DD_SITE` and `APP_BASE` come from that step), runs the credential step (sign in / verify,
matching the account; `--aws-profile` pins a named profile, ambient credentials need no flag),
refuses GovCloud / China partitions (the pinned template bucket is the commercial one - direct
those users to the AWS integration tile in the Datadog UI), checks the account is not already
registered, checks no `DatadogIntegration` stack already exists in the region, generates the
external ID via [Generate a new external ID](https://docs.datadoghq.com/api/latest/aws-integration/#generate-a-new-external-id)
and a fresh workflow id, downloads the pinned template and verifies its SHA-256, writes the
stack parameters (the console quickcreate URL's exact names, keys included) into a 0600
parameters file, runs `aws cloudformation create-stack` with `--template-body file://` and
`--parameters file://` (nothing rides a command line; the template marks APIKey/APPKey
`NoEcho`, so `describe-stacks` masks them afterwards) and `--capabilities CAPABILITY_IAM
CAPABILITY_NAMED_IAM`, polls the stack to a terminal status (on failure it prints the failed
stack events), then makes the same registration POST the Datadog UI fires on `stack_complete`
([Create an AWS integration](https://docs.datadoghq.com/api/latest/aws-integration/#create-an-aws-integration)):
account id, partition, role name, external ID, the CSM config, and - when logs are on - the
forwarder ARN from the stack output plus the chosen sources in `logs_config.lambda_forwarder`.

The stack's region is the explicit `--region`, else the CLI's configured region, else
`us-east-1` (the console flow's default). IAM is global; the region decides where the
workflow-status Lambda and the forwarder run, and the forwarder forwards logs from that region
only - users with logs in several regions should either run the quickstart in the region with
logs or use terraform mode (one forwarder per region).

Terraform mode keeps its own command shape (the flags below are terraform-only, and the script
refuses them in quickstart mode - and vice versa):

```bash
python3 -I -B <skill>/scripts/aws.py setup \
  --mode terraform \
  --account <AWS_ACCOUNT_ID> \
  [--regions us-east-1,eu-west-1] \
  [--aws-profile <NAME>] [--role-name <NAME>] [--trusted-account <ID>] \
  [--enable-log-forwarding --forwarder-regions <R1[,R2...]> --log-sources <S1[,S2...]>] \
  [--dir ./dd-aws-integration] [--site <DD_SITE>] [--force] [--console-ready]
```

It resolves the trusted account, reconciles what already exists (local state + Datadog
registrations + IAM names; default-name collisions auto-resolve with a verified-free date
suffix), generates the configuration, runs `terraform init`, and saves `terraform plan
-out=tfplan` (umask 077, keys via the environment only). Run it from one directory that holds
the `.env` (or a symlink to it). With `--enable-log-forwarding` the generate step writes
`main.tf` (the integration, with `logs_config.lambda_forwarder` carrying every regional
forwarder ARN and the confirmed sources) and `datadog-aws-log-forwarding.tf` (per region: a
region-pinned provider alias with the account precondition, the empty
`datadog-forwarder-api-key` secret container, and the `DataDog/log-lambda-forwarder-datadog/aws`
module wired to it with `create_dd_api_key_secret = false`).

| Stop | What to do |
|---|---|
| quickstart: stack complete + registered (exit 0) | Skip to Phase 4 - `verify` and `metrics` |
| quickstart: stack failed / rolled back (exit 1) | The output prints the failed stack events; fix what they name (usually missing IAM rights) and re-run - a rolled-back stack must be deleted first (`aws cloudformation delete-stack --stack-name DatadogIntegration --region <R>`) |
| `keys_unset` / `api_key_invalid` / `app_key_invalid` | On a commercial site, run **`setup-keys --site <DD_SITE>`** first: it creates **both keys directly through the authenticated pup session** into `.env.local` - no browser. **Only if it reports neither works** (pup missing, not logged in, missing scopes, wrong-site session, or creation failed), invoke the dd-account-setup skill, which owns the browser sign-in. On `ddog-gov.com` / `us2.ddog-gov.com`, ask the user for the keys directly |
| sign-in gate (exit 4) | **Your AWS session has expired, please login in the browser.** Tell the user exactly that, wait for them to login in the browser, then ask **Continue or Abandon** as the approval for the browser sign-in - a binary question with no wait option. Title `Approve AWS sign-in in your browser`; question: *May I open the AWS sign-in page in your browser? It will: open the `aws login` page, where you confirm the sign-in with the console session you just started; then finish `setup` with those credentials, checked against account <ID>.* Options `Continue and open the AWS sign-in` / `Abandon without opening the browser` (Abandon changes nothing and stops the flow; it can be re-run any time). On Continue, re-run `setup` (or `sign-in`) with `--console-ready` |
| credentials exit 6 | The browser sign-in timed out - the output tells the user to login in the browser and re-run `setup` |
| credentials exit 7 | The credentials belong to a different account - re-run with `--aws-profile <NAME>` for the target account |
| `import_needed` / already registered (exit 3) | The account is already integrated with Datadog - nothing to do, and applying would create a duplicate. Confirm health with `verify`; give the user the printed `config_id` and the integration tile (`<APP_BASE>/integrations/amazon-web-services`). Do not offer to import, re-create, or "fix" the registration |
| quickstart: stack exists (exit 1) | A `DatadogIntegration` stack already exists in the region. When its status is `CREATE_COMPLETE` and the account is not registered, `setup` does not stop: it **adopts** the stack - reads the external ID back from the created role's trust policy and completes the registration (the original run's `--log-sources` / `--cspm` were not recorded, so pass them again). Any other status is a failed previous run: delete the stack first or pass a different `--stack-name`; never stack a second integration over it |
| generate exit 2 (terraform) | `main.tf` (or `datadog-aws-log-forwarding.tf`) already exists - re-run with `--force` only after reviewing what it replaces |
| stale forwarding file (exit 1, terraform) | `datadog-aws-log-forwarding.tf` exists from a previous `--enable-log-forwarding` run but this generate is metrics-only - re-run with the flag to regenerate it, or delete the file by hand and review the destroy the next plan implies (never let Terraform keep loading it silently) |
| forwarder rights missing (exit 1, terraform) | The gate probed the forwarder deployment rights and found them missing - skip logs: re-run without `--enable-log-forwarding` (metrics-only), ask for the printed actions, and re-run with the flag once granted |
| lookup errors (exit 1) | Do not assume "not connected" or "nothing exists" - surface the printed response and resolve it first |

**Existing Terraform project**: `setup --mode terraform` writes its own standalone project. To
extend an existing one, read its `.tf` files, reuse the existing `datadog` / `aws` provider
blocks - never regenerate them - and add the resources from `references/terraform.md` in a new
file, then run `plan` / `apply`. If the state already holds the integration's role or policies,
keep their existing names: both force replacement, and renaming destroys the role Datadog is
assuming.

## Phase 3: Confirm and Apply (Terraform mode only)

**Quickstart mode:** `setup --mode quickstart` already ran everything - the stack was created,
waited to `CREATE_COMPLETE`, and the registration POST succeeded. There is no saved plan to
approve and no separate apply step; skip straight to Phase 4. The only pauses here are failures
the setup surfaces (missing IAM rights, a rolled-back stack, a registration error) - fix what
the output names and re-run.

**Terraform mode:** Show the plan output to the user and **wait for explicit confirmation**. Never
`-auto-approve`, never apply without a reviewed saved plan. Apply the saved plan (the script
removes the plan file on every exit path and exits 1 on failure):

```bash
python3 -I -B <skill>/scripts/aws.py apply --dir <DIR> --site <DD_SITE>
```

Re-plan after any change with the `plan` subcommand (it invalidates any stale saved plan first).
If the apply fails with a 409 `EntityAlreadyExists` on a policy name, run `fix --dir <DIR>` and
re-plan - never hand-edit `main.tf` or delete the colliding policies.

**With log forwarding in terraform mode, the apply is not the end**: the secret container now
exists but is empty, and a forwarder whose secret has no value is non-functional. Seed the key
into every forwarder region immediately after a successful apply:

```bash
python3 -I -B <skill>/scripts/aws.py seed-forwarder-key --regions <FORWARDER_REGIONS> --aws-profile <NAME>
```

It writes the key from the loader through a 0600 temp file (`file://`), never on a command line,
prints `SEEDED_AT` for the verification step, and exits 1 if any region failed - fix and re-run
before verifying. (The quickstart needs no seeding: the stack passes the API key to the
forwarder as a template parameter.)

## Phase 4: Verify and Show First Data

```bash
python3 -I -B <skill>/scripts/aws.py verify --account <AWS_ACCOUNT_ID> [--forwarder-regions <R1[,R2...]> --since <SEEDED_AT>] --site <DD_SITE>
python3 -I -B <skill>/scripts/aws.py metrics --account <AWS_ACCOUNT_ID> --site <DD_SITE>
```

`verify` fails loudly if the account is not registered - surface its response rather than
guessing. With `--forwarder-regions` it also resolves each region's forwarder ARN (checked
against the account and region - a mismatch means the wrong credentials) and searches
[Logs events search](https://docs.datadoghq.com/api/latest/logs/#search-logs-events) for events
that forwarder sent since `--since` (default: last 15 minutes; in terraform mode pass the
`SEEDED_AT` the seeding step printed so only new events count; the quickstart's forwarder has no
seeding, so the default window is right). No events yet means subscriptions may still be
settling - give it a few minutes and re-run; a non-200 is an API error, not "no logs".
`metrics` queries `aws.ec2.cpuutilization` over the last 15 minutes via
[Query timeseries points](https://docs.datadoghq.com/api/latest/metrics/#query-timeseries-points)
and renders a sparkline per host (top 3 by average, scaled to each series' real min/max); when
no series exist yet it says metrics are still propagating. First AWS metrics usually take 10-15
minutes - the check is a quick look, not a wait. Do not render a chart or claim metrics are
flowing until real datapoints exist.

Then point the user at (all links use `APP_BASE` from the preflight step):

- **AWS integration tile**: `<APP_BASE>/integrations/amazon-web-services` - pre-built dashboard, verify the integration is active.
- **Metrics Explorer**: `<APP_BASE>/metric/explorer?exp_metric=aws.ec2.cpuutilization`.
- **Resource Catalog** / **Infrastructure Map**: `<APP_BASE>/infrastructure/catalog`, `<APP_BASE>/infrastructure/map`.
- **Cloud Security**: `<APP_BASE>/security/compliance` - CSPM findings across AWS resources.
- **Monitors** worth creating at `<APP_BASE>/monitors/create`: EC2 CPU utilization, RDS free storage, Lambda error rate, ELB unhealthy host count.
- **Log Management** (`<APP_BASE>/logs`) - already forwarding when log forwarding was enabled;
  otherwise setup: https://docs.datadoghq.com/logs/guide/forwarder/, plus **APM**
  (`<APP_BASE>/apm/getting-started`), **Notebooks** (`<APP_BASE>/notebook`).

**Report at the end.** Close the run with a short report using these sections, in this order: what
was set up (the account, the mode - quickstart stack or Terraform project - and the role name),
whether log forwarding is on (forwarder region and sources) or metrics-only and why, the
registration `config_id`, the verification evidence (registration confirmed; logs and metrics
seen, or still propagating with the re-run command), and the integration tile link. Use
categories and counts, not the user's infrastructure identifiers (account ids, ARNs) - the user
already knows their own identifiers, and a report can travel further than the terminal.

## Important Notes

- **The quickstart template is pinned and verified.** `main_workflow.yaml` is fetched at a pinned
  version (`v4.22.1`) and its SHA-256 is checked on every download; the stack is created from
  those exact bytes via `--template-body` (the template is under CloudFormation's 51,200-byte
  body limit), never a mutable "latest" fetch. The Datadog UI resolves "latest" at runtime from
  Datadog's public version catalog; this skill prefers determinism - upgrading means reviewing
  the diff and bumping the version and the digest together, the same way the release pin is
  updated.
- **The quickstart flow is the UI's flow.** A client-generated workflow id identifies the run;
  the stack's workflow-status Lambda reports each step to Datadog
  (`POST /api/unstable/integration/aws/workflow/setup`) and reports `stack_deleted` if the stack
  is deleted; the external ID comes from the public
  [Generate a new external ID](https://docs.datadoghq.com/api/latest/aws-integration/#generate-a-new-external-id)
  endpoint; and the registration is created by the same
  [Create an AWS integration](https://docs.datadoghq.com/api/latest/aws-integration/#create-an-aws-integration)
  POST the UI fires when the workflow reports `stack_complete` - account id, partition
  (`aws`), role name (`DatadogIntegrationRole` by default), the external ID, the CSM config,
  and the forwarder ARN plus sources in `logs_config.lambda_forwarder` when logs are on.
- The user must have IAM permissions to create roles, policies, and policy attachments in their
  AWS account (CloudFormation surfaces any gap as a stack event - a `CREATE_FAILED` on the
  nested `DatadogIntegrationRole` stack names the missing right). In terraform mode with log
  forwarding they additionally need Lambda, Secrets Manager, and the forwarder module's
  supporting-resource permissions in every forwarder region.
- GovCloud / China partitions are refused in both modes: the quickstart's pinned template bucket
  is the commercial one (the GovCloud variant lives in a bucket this environment cannot
  verify), and the terraform path deliberately carries no trusted-account ids for those
  partitions. Direct those users to the AWS integration tile in the Datadog UI.
- The external ID is generated by Datadog and included in the stack's trust policy and the
  registration - it is not hardcoded. The IAM permissions come from Datadog (in the quickstart,
  embedded in the pinned template's nested role stack; in terraform mode, from
  `datadog_integration_aws_iam_permissions`, split into multiple policies to stay under the
  AWS 6144-character IAM policy limit) and may change over time.
- The Datadog API and app keys are never passed as values on any command line: in the quickstart
  they travel as stack parameters inside a 0600 parameters file (`--parameters file://`), and the
  template marks both `NoEcho` so `describe-stacks` masks them afterwards; in terraform mode the
  `datadog` provider reads `DD_API_KEY` / `DD_APP_KEY` from the environment. Don't declare key
  variables, and don't write the keys into a `.tfvars` file or any persistent file.
- **Terraform-mode log forwarding keeps that promise end to end**: Terraform creates only the
  empty secret container; `seed-forwarder-key` writes the value into Secrets Manager
  out-of-band after apply (through a 0600 temp file, never a command line), so neither
  Terraform state nor the saved plan ever holds the key. The quickstart's forwarder receives
  the API key as a stack parameter (masked `NoEcho` by the forwarder's own template) - that is
  the console flow's own shape.
- The Forwarder Lambda runs in the user's account and incurs AWS cost (Lambda invocations,
  CloudWatch); each subscribed source adds Datadog ingestion and indexing cost. The quickstart's
  forwarder forwards only from the stack's region; terraform mode deploys one module per
  forwarder region with all ARNs in `logs_config`.
- **Quickstart teardown** is the reverse of the setup: delete the registration in Datadog
  (Delete an AWS integration, or the integration tile), then
  `aws cloudformation delete-stack --stack-name DatadogIntegration --region <R>` - deleting the
  stack also makes the workflow-status Lambda report `stack_deleted` to Datadog. Terraform-mode
  teardown is plain `terraform destroy` (unsubscribing sources stops with the `logs_config`
  registration, the desired shape for an onboarding-owned forwarder).
- Never run `terraform apply` (terraform mode) without showing the plan to the user first.
