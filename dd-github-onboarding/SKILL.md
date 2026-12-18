---
name: dd-github-onboarding
description: Connect GitHub to Datadog through the Datadog GitHub App so Datadog can show source code in stack traces and comment on pull requests. Checks whether a GitHub account is already connected first; the user installs the app on the GitHub organization or account they choose, and the skill verifies what the connection unlocked. Optionally also adds a `service.datadog.yaml` to a repository so its services appear in Datadog's Software Catalog. Use when the user wants to connect or configure the Datadog GitHub integration, code snippets in stack traces, or Datadog feedback on pull requests. Not for GitHub Copilot usage metrics (use dd-github-copilot-onboarding) or GitHub billing and costs in Cloud Cost Management (use dd-github-costs-onboarding).
metadata:
  version: "2.2.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,github,integration,source-code,pull-requests
  alwaysApply: "false"
  tools: pup,python3,gh
---

# Datadog GitHub integration

**Estimated time:** <5 minutes

Connect GitHub to Datadog in two moves: **the install** on GitHub's install
screen (the user installs the Datadog GitHub App on a GitHub org/account they
own), then Datadog **linking** that installation so it can read the chosen
repositories. The background poll drives the link.

The install is the user's — this skill never installs on their behalf and
never writes credentials. All `/api/` calls go through `pup api`, which
authenticates with the user's own session; that session needs the
**Integrations Manage** (`manage_integrations`) permission, which is what
authorizes the connect (see **Important Notes** when it is missing). The install
URL is minted through the Datadog API, so it carries a short-lived Datadog
`state` and GitHub's post-install redirect lands back on Datadog cleanly; its
bearer is captured from `pup auth token` in process memory only.

`scripts/github_setup.py` owns every step — the preflight checks, site
resolution, install-URL minting, account and installation discovery, linking,
verification, and the API calls. **`preflight` and `connect` are the two
commands this skill runs**; do not reproduce that logic yourself, and do not
stitch the granular subcommands together by hand when `connect` covers the
step. The API reference is
<https://docs.datadoghq.com/api/latest/integrations/>.

Not for GitHub Copilot usage metrics (use `dd-github-copilot-onboarding`) or
GitHub billing and costs in Cloud Cost Management (use
`dd-github-costs-onboarding`). Monitors and notifications are out of scope.

- [ ] 0. `preflight` → one question to ask (or a blocker to relay)
- [ ] 1. Approval to open the install screen → `connect --open` (add `--continue` only after the user chose continue) → exit 0
- [ ] 2. Offer the Software Catalog demo (optional, only after a yes)
- [ ] 3. Final message

## Phase 0: Preflight — every check in one call

One read-only command does what this skill used to ask the host to do a
dozen shell calls for: pup presence and authentication, the site (Datadog
for Government is refused), the Datadog org, the Integrations Manage
permission, and any GitHub accounts and installations already connected:

```bash
python3 -I -B <skill>/scripts/github_setup.py preflight
```

It prints one JSON object and names the only question this run still needs a
human for — ask exactly that, nothing else. `status: needs-input` (exit 0):
ask `decisions[0].question` with the host's native selector and act on the
answer. `status: blocked` (exit 2): relay the decision; there is no path
forward until it is cleared.

Decision kinds:

- **`confirm_org`** — "Set up the GitHub integration for the Datadog org
  `<org_name>` on `<site>`?" **Yes** → run `connect --open` (Phase 1).
  **No** → stop; the user signs pup into the right org and the flow
  restarts. Never continue on an org the user did not confirm.
- **`existing_accounts`** — accounts are already connected; the question is
  stop-or-continue. **(1) stop** → end the flow here; do not modify the
  existing accounts or installations. **(2) continue** → run
  `connect --open --continue`.
- **`install_pup`** — pup is missing. Ask before installing it:
  `brew tap datadog-labs/pack && brew install datadog-labs/pack/pup`
  (macOS or Linux with Homebrew),
  `curl -fsSL https://raw.githubusercontent.com/DataDog/pup/main/install.sh | sh`,
  or `npm install -g @datadog/pup` (Windows or anywhere with npm); see
  <https://github.com/DataDog/pup>. Then `pup auth login`, and re-run
  `preflight`.
- **`authenticate`** — pup is not authenticated. Do not declare the user
  unauthenticated yet: pup reports the session for the site in `DD_SITE`
  (default `datadoghq.com`) or the named `--org` — a login for another
  site (e.g. staging `datad0g.com`) shows as unauthenticated under the
  default. Ask which site/org they authenticated for; re-running with
  `--site <site>` (or passing `--org <name>` to every command) usually
  resolves it. Still blocked → the user runs
  `DD_SITE=<site> pup auth login` (it needs a browser). Never guess a site.
- **`permission`** — the session lacks `manage_integrations`; see
  **Important Notes**. Once an admin grants it, re-run `preflight`.
- **`unsupported_site`** — Datadog for Government; stop and tell the user
  to set up the integration from the Datadog app instead.
- **`pup_unusable`** — pup is on `PATH` but is not the Datadog CLI (e.g. a
  same-named proto tool shadowing it). Point the script at the real binary
  with `--pup <path-to-pup>`; `--site <site>` bypasses pup for site
  resolution only, the rest still needs a working pup.
- **`error`** — anything else; relay `detail`.

The object also carries, without a decision of their own:
`permission: unknown` (the profile's permission include never arrived —
proceed; `connect` surfaces a 403 with its own guidance if it truly is
missing) and `broken_installation` (a stale leftover from an earlier
install — see **Important Notes**; it does not block anything — mention it
in passing).

If the script itself fails to launch with `python3: command not found`,
offer to install python3 the same way: ask first.

Pass the same context to **every** script command in this skill: the
`--site` / `--pup` / `--org` preflight needed, every time.

If the user's repositories are on GitHub Enterprise Server or GHE.com,
stop and point them to the GitHub integration tile in Datadog: this flow
connects github.com only.

**Browser.** The install needs a browser logged into both GitHub and the
Datadog app. `connect --open` opens it. On a headless host, drop `--open`,
give the user the `url` from the `authorize` progress object, and run
`connect` in the background anyway — its poll lands whichever install the
user completes.

## Phase 1: Connect — one command

After the user answered preflight's question with a yes (or a continue),
**ask for approval** once, before anything opens, with the host's native
selector (e.g. AskUserQuestion):

- **Title:** `Approve opening GitHub's install screen in your browser`
- **Question:**

  > May I open GitHub's install screen for the Datadog GitHub App in your browser? It will:
  >
  > - Let you pick the GitHub org or account, and the repositories, to connect to the Datadog org **<org name>**.
  > - Then I wait in the background for the install to land and check what it unlocked; I never install for you or see any GitHub credential.
- **Approve option:** `Approve and open the install screen`
- **Cancel option:** `Don't open it; give me the link` → run `connect` without `--open` and give the user the `url` from its `authorize` progress object.

Re-running `connect --open` later in this flow is covered by this approval.

```bash
python3 -I -B <skill>/scripts/github_setup.py connect --open
```

- Add `--continue` only when the user chose **(2) continue**.
- Start it **as a background process** (the host's process manager or a
  shell `&`): it prints an `authorize` progress object first (`url`,
  `minted`, `opened_browser`), then drives the whole landing itself —
  poll, link, verify — and prints one final object.
- Never complete the install for the user, and **do not wait for them to
  report back**. When the screen opens, tell the user:
  - The URL expires in about **five minutes** (re-run `connect` if it
    does), and the browser needs a Datadog session for the site. After
    Install they land on Datadog's GitHub configuration page.
  - **Only when `minted: false`:** GitHub's redirect after Install shows
    a Datadog error page — harmless, the connect still lands; say so
    before they click Install.
  - Install on a GitHub org they own (or their personal account);
    otherwise the installation is `NOT_LINKED_MISSING_PERMISSIONS` and
    cannot land — say so plainly rather than retrying.

**Exit 0** → the final object is the complete, verified summary:
`installation_id`, `github_account_name`, `sync_status`,
`source_code_integration`, `code_repositories` /
`code_repository_count`, `pr_comment_repositories` /
`pr_comment_repository_count` (up to 10 names each, full totals
alongside). **It needs nothing after it: do not run any other command —
not `accounts`, not `verify`, nothing — go straight to the demo offer or
the final message.** `installation_id: null` means the installations
list was unreadable (`broken_installation`) and the connect was detected
through the connected-accounts list — same outcome; the account is the
identifier. A healthy connection with `code_repository_count: 0` is also
a success — the org has no readable repositories yet, which is a fact
about its content, not the setup: relay the `note` (pick repositories on
the installation) in the final message, and report the integration as
connected.

**Exit 2** → the final object is an error envelope:
`{ok: false, phase, code, error}`. **The envelope is the complete answer —
it already contains the connect state and the verify result. Do not re-run
`accounts` or `verify` (or any other command) to diagnose it; relay the
envelope and act on `code`.** `connected: true` on an envelope means the
connect landed and only verification came up short — report that, not
"failed". Relay `error` verbatim — it already carries the route — and act
on `code`:

- **`existing_accounts`** (phase `authorize`) → ask stop-or-continue as in
  preflight; re-run with `--continue` on a continue.
- **`permission`** → the session lacks `manage_integrations`; see
  **Important Notes**. Re-run after an admin grants it.
- **`unauthenticated`** → the user runs `pup auth login`, then re-run.
- **`poll_timeout`** → re-check the caveats above (the install landed on
  a GitHub org the user owns; the URL expired). If the install completed
  before the poll started, run `status`: a connect that landed anyway
  shows there, and `link <installation_id>` finishes it by hand.
  Otherwise re-run `connect`.
- **`choose_installation`** → several installations became linkable at
  once; pick one with the user and run `link <installation_id>`.
- **`broken_installation`** → the envelope carries the record (with
  `poll_timeout`): relay the cleanup, and check `status` for a connect
  that landed anyway.
- **`unverified`** (phase `verify`) → the connect landed (`connected:
  true`) but is not healthy: the repository sync never finished
  (`sync_status: running` → re-run `status` in a few minutes) or
  Datadog cannot read the account's code (`source_code_integration:
  false` → the token or installation permissions are the problem; the
  install may need redoing on an org the user owns). Say exactly which
  check came up short and give that next step. An empty
  `code_repositories` on an otherwise-healthy connection is NOT this
  case — see the note under exit 0.
- **`api`** → relay `error`; one retry after a minute is reasonable, then
  report.

### Edge flows

The granular subcommands stay for the cases `connect` does not cover:
`status` (re-check the full state — accounts, installations, and what the
account unlocked — in **one** call; prefer it over running `accounts` and
`verify` as two separate commands), `link` / `unlink` (by installation
id), `authorize` (mint a URL alone), `wait` (a poll alone), `verify`
(a bare re-check). Prefix each with
`python3 -I -B <skill>/scripts/github_setup.py`.

### Uninstall (when asked)

The Software Catalog only drops a GitHub-synced entry while the integration can
still see the change, so remove the demo files **before** unlinking:

1. `catalog-cleanup --account <github_account_name> --dry-run --json` — finds
   the repositories with demo entries through the Software Catalog (no scan of
   every repository) and lists the demo files `catalog-pr` added (only files
   tagged `source:dd-github-onboarding`; the user's own definitions are never
   touched). Relay any per-repository `error` or `needs_choice` (ask which `gh`
   account, pass `--gh-user`). No `service_names` → go to step 4.
2. Ask with the host's native selector, listing the files: **Yes, open the
   removal PRs** / **No, unlink now** (the demo entries then stay in the
   catalog until deleted there by hand). On yes, re-run without `--dry-run`
   and give the user each `pr_url` to merge.
3. After they merge, in the background, per name in `service_names`:
   `catalog-wait --service-name <name> --absent --json`. Exit 2 → not merged
   yet: ask whether to keep waiting or unlink anyway.
4. `unlink <installation_id>` (`accounts` lists the ids). Uninstalling the app
   on GitHub, if wanted, comes after this — never before step 3.

Prefix each command with `python3 -I -B <skill>/scripts/github_setup.py`.

## Getting the Most Out of Your Integration

**Show it in action (optional).** A PR that adds a `service.datadog.yaml` to one
of `code_repositories`; once merged, the repository appears in the Software
Catalog within seconds. It writes to the user's repository, so it starts with
a question. First run `gh auth status --hostname github.com`; if `gh` is
missing (see <https://cli.github.com>) or not logged in, skip the demo and say
why.

0. **Offer it with the host's native selector** (e.g. AskUserQuestion) — never
   just in prose: "Want to see it in action? I can open a pull request that
   adds your repository to Datadog's Software Catalog." Options: one per
   repository in `code_repositories` (up to three, e.g. **Yes, use
   `Test-Repository`**) and **No, skip it**. No → go to **Final message**.

1. **Preview** the chosen repository (writes nothing):

   ```bash
   python3 -I -B <skill>/scripts/github_setup.py catalog-pr --repo <owner>/<repo> --dry-run --json
   ```

   The script picks the GitHub account — never switch the user's active `gh`
   account or try accounts yourself. `gh_user` is the only logged-in account
   that can push; `needs_choice: true` → ask which (list the `push` ones in
   `accounts`) and re-run with `--gh-user`. It refuses, before writing, if the
   repo already has a catalog file (skip the demo), if the service name is
   already in the catalog (offer `--service-name <other>`), or if an earlier
   demo PR is still open. Each run uses a fresh branch
   (`datadog/software-catalog-<6 hex>`, shown in `branch`); it never reuses or
   deletes one.
2. **Ask** with the host's native selector, showing the file and naming the
   account: "I'll open a pull request in `<owner>/<repo>` as `<gh_user>` adding
   this `service.datadog.yaml`; once you merge it, the repository shows up in
   the Software Catalog." **Yes, open the pull request** / **No, skip it**.
   Never open it without a yes.
3. **Open** it: the same command without `--dry-run`, always with
   `--gh-user <gh_user>`. It never touches the default branch or merges. Give
   the user `pr_url` to merge.
4. **Wait** in the background (up to an hour, for the merge):
   `catalog-wait --service-name <service_name> --json`. Exit 0 → include both
   links in the final message, `link` (the catalog; search for the name) and
   `entity.github_url` (the file it syncs from). Exit 2 → check the PR is
   merged, and look in Event Management for
   `source:software_catalog status:error`.

### Final message

Only after `connect` exits 0 (never celebrate after a failure), built only from
its final object, in this order:

1. 🎉 GitHub is connected: `<account>`. With readable repositories,
   name the counts: code from `<n>` repositories (`<first names>`) in
   stack traces, and pull request comments in `<m>` (mention PR comments
   only for `pr_comment_repositories`). With `code_repository_count: 0`,
   say the connection is live and code snippets and PR comments start
   once repositories are readable, with the `note`'s route for picking
   some.
2. Only if the demo ran: Software Catalog: `<service_name>` — `link`,
   `entity.github_url` (or the open `pr_url` if not merged yet).
3. What else it unlocks, in a sentence or two: **code in context** (code
   snippets and GitHub links in Error Tracking, APM, and Profiler stack
   traces, with Error Tracking assigning issues to the owning team),
   **feedback on pull requests** (Code Security and Test Optimization), and
   **ownership** (Software Catalog definitions in GitHub, GitHub Teams mapped
   to Datadog Teams). Docs: <https://docs.datadoghq.com/integrations/github/>.

## Important Notes

The script's errors carry their route (`preflight` decisions and `connect`'s
`code` envelope), so relay that text rather than inventing one. When
classifying by hand:

- **Permission / `403` / `Forbidden` / `manage_integrations`** — the user's
  Datadog session is not allowed to start the connect. Tell them they need
  **Integrations Manage** (`manage_integrations`) on their Datadog org: an org
  admin grants it through RBAC, and it is on the default Datadog Standard
  Role. The related **Integrations Read** (`integrations_read`) is view-only
  and is **not** sufficient. Reference:
  <https://docs.datadoghq.com/account_management/rbac/permissions/>. Once an
  admin grants the permission, re-run `connect --open`.
- **`401` / not authenticated** — the pup token itself is missing, stale, or
  org-unbound; re-authenticate (`pup auth login`, see Phase 0) and re-run.
- **`github_integration_config_error` / `UNEXPECTED_PERMISSION_DENIED` /
  "broken installation"** — a *stale* GitHub App installation record from an
  earlier install: Datadog cannot read that installation (it was suspended,
  permission-trimmed, or disconnected on GitHub's side), and one such record
  fails the whole installations list. The script reports it as
  `broken_installation` and keeps going — relay the record (account name,
  installation id) and its cleanup: remove or reconnect the Datadog App for
  that GitHub account on GitHub (Settings → Applications) or in the Datadog
  GitHub integration tile. It is **not** this flow failing and **not** a
  missing Datadog permission (that is the 403 case above).
- **Error page after Install** — expected only when `minted: false`; ignore
  it. With a minted URL it means the URL expired or the browser had no
  Datadog session — the connect still lands an install that happened,
  otherwise re-run `connect --open`.
