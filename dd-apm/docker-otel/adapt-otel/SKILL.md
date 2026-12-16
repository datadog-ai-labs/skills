---
name: adapt-otel
description: Adapt a Docker Compose application to DDOT (Datadog OpenTelemetry) - services with no instrumentation, upstream OpenTelemetry SDKs, Datadog SDKs, or a mix, with or without a Datadog Agent or an OpenTelemetry Collector - by inventorying it read-only, auditing it against the rules of Datadog's guide for coding agents, and preparing a Compose override file with the DDOT Collector and the DDOT SDK settings. Keeps the OpenTelemetry instrumentation in place. Only use when the dd-apm router selected the OpenTelemetry on Docker Compose path.
metadata:
  version: "1.1.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,apm,docker,docker-compose,opentelemetry,otel,ddot,migration,opentelemetry-collector
  alwaysApply: "false"
  tools: docker,curl,git,pup
---

# Adapt a Docker Compose application to DDOT with OpenTelemetry

> **Before doing anything else:** Fully resolve all variables in `## Context to resolve before acting`. Do not begin Step 1 until every variable has a concrete value.

> **Common wrong approaches that LOOK like they work but silently fail:**
> - Removing the OpenTelemetry API calls or the OpenTelemetry instrumentation of the application — keep them: DDOT SDKs implement the OpenTelemetry API.
> - Editing the base `docker-compose.yml` in place — put the DDOT Collector and the DDOT SDK variables in an override file (`docker-compose.ddot.yml`): rolling back is then starting without it. When the repository already has an observability overlay that its README or CI applies, such as `docker-compose.tracing.yml`, edit that overlay instead of adding a second one: rolling back is then reverting the commit.
> - Setting `OTEL_SDK_DISABLED=true` to keep an in-app OpenTelemetry SDK off next to `dd-java-agent` — S-09: never; disable the in-app SDK in the application's own configuration.
> - Migrating an application that has no Datadog Agent without collecting the standard output of the containers — apply the decision table of the guide's `### Collect the container logs and metrics in Docker Compose`.
> - Setting `hostname` in the `datadog` exporter of the DDOT Collector — set `DD_HOSTNAME` instead (**Hostname** of `### Configure the DDOT Collector service`).

## Triggers

Invoke this skill when:
- The `dd-apm` router selected **OpenTelemetry on Docker Compose**: the application runs with Docker Compose (`docker-compose.yml`, `compose.yaml`), and the user asks for OpenTelemetry, OTel, OTLP, or DDOT, or the services already use an OpenTelemetry SDK
- The user asks to migrate Compose services from upstream OpenTelemetry SDKs or from Datadog SDKs to DDOT SDKs

Do NOT invoke this skill if:
- The application runs on Kubernetes: use the `k8s-otel` sub-skills
- The application runs on Amazon ECS: use `dd-agent-install-ecs`
- The containers are started with `docker run` or scripts without a Compose file: follow the guide's `### Run the OpenTelemetry Collector outside Kubernetes` and the container-generic subsections of `## Containers outside Kubernetes` directly; this skill covers Docker Compose only
- The user chose Datadog-native APM: use `dd-agent-install-docker`

---

## The guide

This skill applies the rules of Datadog's guide for coding agents, at a pinned revision. Each rule has an ID (`C-xx` OpenTelemetry Collector, `S-xx` DDOT SDKs), a requirement, a fix, and conflicts. Outside Kubernetes, the guide's `### Run the OpenTelemetry Collector outside Kubernetes` section chooses the OpenTelemetry Collector and lists the rules that apply, and `## Containers outside Kubernetes` applies them to Docker Compose. **Load only the sections and rules you need**, not the whole 250 KB guide.

### Claude runs

```bash
GUIDE_REV=e55bc51a268092c9776271f02563aa9df2a8950a
GUIDE_BASE=https://raw.githubusercontent.com/DataDog/opentelemetry-examples/$GUIDE_REV/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot
# One cache per guide revision, shared by the docker-otel sub-skills: download only what is missing
GUIDE_DIR="${TMPDIR:-/tmp}/dd-apm-guide-$GUIDE_REV"; mkdir -p "$GUIDE_DIR"
for f in ADAPT-EXISTING-CONFIG.md values.yaml; do [ -s "$GUIDE_DIR/$f" ] || curl -fsSL -o "$GUIDE_DIR/$f" "$GUIDE_BASE/$f"; done
G="$GUIDE_DIR/ADAPT-EXISTING-CONFIG.md"
```

Extract what a step needs:

```bash
# A level-3 section, for example the choice of the OpenTelemetry Collector and the rules that apply outside Kubernetes
awk -v h="### Run the OpenTelemetry Collector outside Kubernetes" '/^##/{if(p&&$0!=h)exit} $0==h{p=1} p' "$G"
# A level-2 section, for example "## Adapt applications" or "## Known gaps"
awk -v h="## Adapt applications" '/^## /{p=($0==h)} p' "$G"
# The Docker Compose instructions: service identity, endpoints, DDOT Collector service, container logs and metrics, rollout, verification
awk -v h="## Containers outside Kubernetes" '/^## /{p=($0==h)} p' "$G"
# One rule, by ID
awk -v id="S-09" '/^## /{p=0} /^### [A-Z]-[0-9][0-9]:/{p=(index($0,"### " id ":")==1)} p' "$G"
# The link targets that a section uses ([text][ref])
grep -E '^\[[^]]+\]: ' "$G"
```

`values.yaml` (downloaded above) is the reference configuration: read the DDOT Collector image from `opentelemetry-operator.manager.collectorImage` (`repository` and `tag`) and the DDOT SDK activation settings from `instrumentation.env`, never from prose.

| Section | Rules | Load when |
|---|---|---|
| `## Instructions for coding agents` | — | Always, Step 1 |
| `### Run the OpenTelemetry Collector outside Kubernetes` | Lists the rules that apply | Always, Steps 1 and 2 |
| `## Containers outside Kubernetes` | Applies them to Docker Compose | Always, Steps 1 to 4 |
| `## Adapt applications` | — | Always, for each service |
| `## OpenTelemetry Collector rules` | C-01, C-02, C-04, C-06 to C-09, C-11 | The OpenTelemetry Collector of the application, existing or added |
| `## DDOT SDK environment rules` | S-01 to S-07, S-09, S-10, S-13; S-08 and S-11 through `### Service identity and endpoints` | Always, for the services; S-09 for a Java agent bundled in the image, S-13 from Datadog SDKs |
| `` ## OpenTelemetry Operator and `Instrumentation` rules `` | O-06 only | Go services |
| `## Known gaps` | — | Always, Step 2 |

`### Run the OpenTelemetry Collector outside Kubernetes` also lists the rules that don't apply outside Kubernetes: skip them.

---

## Context to resolve before acting

Do not ask the user for information you can find yourself.

| Variable | How to resolve |
|---|---|
| `COMPOSE_FILES` | The Compose files that start the application, in order: `docker-compose.yml`, `compose.yaml`, and the `-f` files of its README, Makefile, scripts, or CI workflows |
| `OVERRIDE_FILE` | An observability overlay among `COMPOSE_FILES`, such as `docker-compose.tracing.yml` with an OpenTelemetry Collector service, else `docker-compose.ddot.yml`, a new file |
| `COMPOSE_PROJECT` | `docker compose ls`, or the `name:` of the Compose file, or the directory name |
| `DOCKER_ACCESS` | `docker compose -f <COMPOSE_FILES> ps` works: `yes`; otherwise `no` (inventory from the files only) |
| `SERVICES` | The services of the Compose files that run the application's code, and the middleware (databases, brokers, caches) |
| `DD_SITE` | `DD_SITE` of an existing `dd-agent` service or of `.env`, or ask |
| `DD_ENV` | `DD_ENV` of the services or of the Datadog Agent, or ask. Becomes `deployment.environment.name` (C-11) |
| `DD_HOSTNAME` | The hostname of the existing Datadog Agent (`docker compose exec <DD_AGENT_SERVICE> agent hostname`), else `DD_HOSTNAME` of `.env`, else ask. The DDOT Collector and the Datadog Agent must report the same host |

---

## Step 1: Inventory, read-only

Load `## Instructions for coding agents`, `### Run the OpenTelemetry Collector outside Kubernetes`, `## Containers outside Kubernetes`, and `### 1. Inspect the existing setup` of `## Adapt applications`. Change nothing in this step.

**In the repository**, for each service: language and runtime, image build (Dockerfile or a prebuilt image), SDK packages and resolved versions, activation (`-javaagent`, `--require`, CLR profiler, Orchestrion, `ddtrace-run`), code that registers a `TracerProvider`, `MeterProvider`, or `LoggerProvider` (for example the OpenTelemetry Spring Boot starter), every `OTEL_*` and `DD_*` setting (`environment`, `env_file`, `.env`, Dockerfile `ENV`, startup scripts), and destinations. Then the components: a Datadog Agent service (`gcr.io/datadoghq/agent`, `datadog/agent`), an OpenTelemetry Collector service and its configuration, and the Docker labels (`com.datadoghq.tags.*`, `com.datadoghq.ad.*`).

**In Docker**, when `DOCKER_ACCESS` is `yes`:

### Claude runs

```bash
docker compose -f <COMPOSE_FILE> config --services
# dd-shim means Single Step APM Instrumentation: see the guide's `### Prevent double instrumentation in Docker`
docker system info --format '{{.DefaultRuntime}}'
docker compose -f <COMPOSE_FILE> ps --format 'table {{.Service}}\t{{.Image}}\t{{.State}}\t{{.Status}}'
# The effective environment of each running service: what the image, env_file, and environment give together
docker compose -f <COMPOSE_FILE> exec <SERVICE> env | grep -E '^(DD|OTEL|JAVA_TOOL_OPTIONS|NODE_OPTIONS)' | sed -E 's/(KEY|TOKEN)=.*/\1=<redacted>/'
# The startup configuration line of a Datadog SDK: its service, env, version, and Agent URL in effect
docker compose -f <COMPOSE_FILE> logs --no-color <SERVICE> | grep -m1 -E 'DATADOG TRACER CONFIGURATION|DATADOG CONFIGURATION'
# Errors of each service before the change
docker compose -f <COMPOSE_FILE> logs --no-color --since 1h <SERVICE> | grep -iE 'error|exception|refused' | sort | uniq -c | sort -rn | head
```

For the services that already report to Datadog APM, record the `service`, `env`, and `version` in effect, from the startup line or Datadog APM (S-11):

```bash
pup traces search --query "env:<DD_ENV>" --from 1d --limit 200 | jq -r '.data[]?.attributes | "\(.service) \(.env // "-") \(.custom.version // "-")"' | sort | uniq -c
```

Record also how each service logs (plain text, or JSON with the trace IDs, S-10, and which JSON format, such as Logstash or ECS), and its health before the change: drive the main flows, preferably with the repository's load generator, so that `verify-otel` tells a pre-existing failure from one that the migration causes.

Show the inventory to the user as two tables, and **stop for confirmation**:

| Service | Language and runtime | Starting point | Activation | Providers registered in code | Destinations | Logs |
|---|---|---|---|---|---|---|

Starting point: `none`, `upstream OpenTelemetry`, `Datadog SDK`, or `mixed` (from `### 1. Inspect the existing setup`). Ruby, PHP, and `nginx-datadog` keep their Datadog SDK, pointed at the Datadog Agent (`### 2. Install or reuse one SDK`, S-13).

| Component | Compose file | Image and version |
|---|---|---|

---

## Step 2: Audit against the rules, read-only

Load the rules that `### Run the OpenTelemetry Collector outside Kubernetes` lists for the inventory, and `## Known gaps`; use `## Containers outside Kubernetes` for how each rule applies in Docker Compose. Compare the version of each Datadog SDK with the minimums of `### 2. Install or reuse one SDK`, and look for SDKs that the image downloads without a version, such as `dd-java-agent` from a `latest` URL (S-09).

Look for these traps in particular:
- **`OTEL_SDK_DISABLED=true`**, the `otel.sdk.disabled=true` system property, or the same key in an OpenTelemetry configuration file, on a JVM that will run `dd-java-agent` (S-09). `to apply`: disable the in-app SDK in the application's own configuration instead.
- **Logs that only the standard output carries** (S-10, **When the application has no Datadog Agent** of `### Collect the container logs and metrics in Docker Compose`): list the logging libraries of each service whose logs the DDOT SDK doesn't export over OTLP, and whether something collects the standard output today.
- **Instrumentation libraries that register themselves**, such as `*-autoconfigure` artifacts and `*Telemetry` client wrappers (`### 1. Inspect the existing setup`). `to apply`: the replacement that section gives.
- **Monitors, SLOs, and dashboards** of the services that move from a Datadog SDK (S-13): those that depend on what S-13 says changes are `blocked` until the user updates them.
- **Tests and dashboards of the other backends**, such as trace assertions against Jaeger, for the services that move from an upstream OpenTelemetry SDK: compare them with the span name and attribute changes of `### 2. Install or reuse one SDK`, and report the matching ones as `blocked` until the user updates them.

For each rule, record one finding, with the rule ID as its stable ID:

| Rule | Component | Status | Change needed |
|---|---|---|---|

Status: `already satisfied`, `to apply`, `skipped` (with the reason), or `blocked` (a known gap or a missing value). Follow each rule's **Conflicts** line; when it doesn't cover the conflict, ask the user.

[DECISION: changes] Ask the user to approve the `to apply` findings, with these defaults. When you recommend DDOT components, give the statuses of `## Instructions for coding agents`. Preserve explicit disables and intentional secondary exporters unless the user approves a change.

| Decision | Default | Alternative |
|---|---|---|
| OpenTelemetry Collector | The DDOT Collector as a Compose service, `ddot-collector` (level 1 of `### Run the OpenTelemetry Collector outside Kubernetes`) | An existing OpenTelemetry Collector service, adapted (C-01 to C-11); or levels 2 and 3 of that section, in its order of preference |
| Container logs and metrics, and the Datadog Agent | The row of the decision table of `### Collect the container logs and metrics in Docker Compose` that matches the inventory: keep an existing Datadog Agent, or add the `dd-agent` service | The DDOT Collector collects them (**Collect them with the DDOT Collector**), with a `dd-agent` service for the Datadog-specific features only; or no Datadog Agent: the standard output logs and the Datadog-specific features of S-02 are `blocked` |
| SDK delivery (`### 2. Install or reuse one SDK`, S-09) | The Datadog SDK of the image, when it already has one, configured by environment variables | Add the DDOT SDK to the image: a rebuild, with a tag that tells it from the released one, such as `<release>-ddot` |
| In-app OpenTelemetry SDK next to a DDOT SDK | Disable it in the application's own configuration (S-09, `### 1. Inspect the existing setup`); register the upstream instrumentation libraries only when it runs | Keep the upstream SDK on that service, without a DDOT SDK |
| Logs linked to traces (S-10) | JSON lines with the trace and span IDs, collected from the standard output, as S-10 describes | Keep plain text: the logs aren't linked to the traces |
| Trace sampling after the switch (S-13) | The keep rate computation and the sampling in the `traces/sampling` pipeline of S-13, after the Datadog connector (C-02) | Sample in each SDK (`DD_TRACE_SAMPLE_RATE`) |
| Go instrumentation (O-06) | Orchestrion with the DDOT SDK for Go, with only the integrations the application needs. When the application creates spans with the OpenTelemetry API, the Orchestrion item of `## Known gaps` makes it `blocked`. See the Go notes of Step 3 | The upstream OpenTelemetry SDK for Go, with no DDOT SDK features |
| Runtime below the SDK's minimum (`### 2. Install or reuse one SDK`) | Upgrade the runtime of the image | The SDK's older release line that the same section gives; or keep the service on its current instrumentation |
| Middleware monitoring | Keep what monitors it today, such as the Datadog Agent's Autodiscovery checks | `skipped` |

---

## Step 3: Prepare the changes in Git

Work on a new branch; don't run the application with the changes yet. Load the whole rule of each `to apply` finding before writing its change: the audit leaves out the **Fix** bullets. Put the changes in `OVERRIDE_FILE`: a new `docker-compose.ddot.yml` next to the application's Compose file, so that the default `docker compose up` stays unchanged, or the existing observability overlay, edited in place:

1. **The DDOT Collector service and its configuration** (`ddot-collector/config.yaml`, or the configuration file of the existing OpenTelemetry Collector, rewritten), from the service and configuration examples of `### Configure the DDOT Collector service`, with its **Hostname** and **Converter** items: the image of `opentelemetry-operator.manager.collectorImage` in `values.yaml`, `DD_HOSTNAME`, and the converter workaround with its comment. Check that the result keeps C-02, C-06, and C-11. Keep a secondary exporter of the existing OpenTelemetry Collector, such as Jaeger, in the traces pipeline, with the exporter type of C-01. Don't add the components that `### Run the OpenTelemetry Collector outside Kubernetes` excludes, such as the `k8s_attributes` processor.
2. **The Datadog Agent service**, when Step 2 added one: the `dd-agent` example of **When the application has no Datadog Agent** in `### Collect the container logs and metrics in Docker Compose`, with the same `DD_HOSTNAME` as the DDOT Collector.
3. **Each migrated service:**
   - the DDOT SDK activation settings of S-01 from `instrumentation.env` in `values.yaml`, all of them, with the `DD_LOGS_OTEL_ENABLED` value of S-10 for its language;
   - the endpoints, `depends_on: [ddot-collector]`, and the service identity of `### Service identity and endpoints` (S-02, S-11), and the Docker labels of Unified Service Tagging from the same variables (`### Collect the container logs and metrics in Docker Compose`);
   - when Step 1 found the `dd-shim` runtime: `DD_INSTRUMENT_SERVICE_WITH_APM=false` (`### Prevent double instrumentation in Docker`);
   - for a JVM with `dd-java-agent`: S-09, no `OTEL_SDK_DISABLED`; the in-app SDK disabled in the application's configuration (Step 2);
   - runtime metrics as S-07 gives them per language (`DD_RUNTIME_METRICS_ENABLED=true`, and for Go the import that S-07 names, or the DogStatsD path to the Datadog Agent);
   - for Go with Orchestrion: the **Orchestrion integrations** item of O-06 (only the service's integrations in `orchestrion.tool.go`, checked again after each `orchestrion pin`). For the `gorm.db` and `mysql.db` services, propose `DD_TRACE_REMOVE_INTEGRATION_SERVICE_NAMES_ENABLED=true` as a change to verify: O-06 says its effect on OTLP spans isn't tested, so `verify-otel` checks the service list. For the propagation styles of the Go services, apply the `dd-trace-go` item of S-13's propagation requirement (`DD_TRACE_PROPAGATION_STYLE`, since `OTEL_PROPAGATORS` drops `baggage`);
   - when an in-app OpenTelemetry SDK stays in the image, gate its start on the DDOT SDK (`### 1. Inspect the existing setup`; for Go, **One image for several deployments** of O-06).
4. **Image changes**, when the SDK isn't in the image: following `### 2. Install or reuse one SDK` and S-09, with a pinned SDK version.

While writing the changes:
- **How Compose merges the override file:** apply the merge rules of `### Roll out and roll back in Docker Compose`. Check the merged result with `docker compose -f <COMPOSE_FILE> -f docker-compose.ddot.yml config`, and redact its output: it prints the interpolated environment, keys included.
- **Secrets stay out of the files:** `DD_API_KEY: ${DD_API_KEY}`, from the user's shell or a `.env` file that Git ignores. Never write the key, and check that `.env` is in `.gitignore`.
- **Unknown values are placeholders** (`<DD_HOSTNAME>`), listed in the report.
- **Workarounds get a comment** next to the setting: what it works around, the issue, and what to remove once it's fixed.
- **Memory of the Java services** (**Memory** of S-09): for a service that gains a DDOT SDK Java agent, compare `docker stats` before and after the switch of the first service, and propose raising the `mem_limit` or `deploy.resources.limits.memory` of a service close to its limit.

Write the commands in the README of the change, following `### Roll out and roll back in Docker Compose`: with a new override file, start with `docker compose -f <COMPOSE_FILE> -f docker-compose.ddot.yml up -d`, roll back with `docker compose -f <COMPOSE_FILE> up -d`; with the existing overlay, roll back by reverting the commit and rebuilding. Show the diff, and commit only when the user asks.

### Container logs and metrics collected by the DDOT Collector

When the user chose the DDOT Collector for the container logs and metrics in Step 2, apply **Collect them with the DDOT Collector** of the guide's `### Collect the container logs and metrics in Docker Compose`: the volumes of the `ddot-collector` service, the reduced collection of the `dd-agent` service, and the components of its tested `ddot-collector/config.yaml`. Don't write this configuration from memory.

- **Merge** its receivers, processors, and extensions into the configuration of item 1, and its `metrics` and `logs` pipelines with the existing ones, keeping the processor order of the guide.
- **Check** each point of the list that follows the configuration, and put the Docker labels of Unified Service Tagging on each migrated service.
- **Log source:** put the `resource.opentelemetry.io/datadog.log.source` label on each service whose logs an integration pipeline parses (**`datadog.log.source`** pitfall), with the `source` of its `com.datadoghq.ad.logs` label when it has one.
- **Log format:** for a service that logs in JSON, compare its format, recorded in Step 1, with the **JSON logs** pitfall. When the integration pipeline doesn't map it, such as the ECS format for Java, report the options of the pitfall to the user and apply the one they choose; don't change the application's log format or add operators without asking.

---

## Step 4: Check the OTLP endpoint, then roll out

[DECISION: rollout] Ask before starting the DDOT Collector and before each service restart.

Start the DDOT Collector, and the Datadog Agent when Step 3 added it, then check that the OTLP endpoint answers from the application's network. Any HTTP status code proves it's reachable; `000` means it isn't.

When the existing OpenTelemetry Collector publishes the OTLP ports on the host, such as `4318:4318`, follow `### Roll out and roll back in Docker Compose`: keep the old one until the last service is switched, start the DDOT Collector with the temporary `ports: !reset []` file, kept outside the repository and passed as the last `-f`, then remove the old OpenTelemetry Collector with the command of that section, without the temporary file.

### Claude runs

```bash
docker compose -f <COMPOSE_FILE> -f <OVERRIDE_FILE> up -d ddot-collector
docker compose -f <COMPOSE_FILE> -f <OVERRIDE_FILE> logs --no-color ddot-collector | grep -iE 'error|Everything is ready' | head
# The network of the project: <COMPOSE_PROJECT>_default unless the Compose file names others
docker run --rm --network <COMPOSE_PROJECT>_default curlimages/curl -s -o /dev/null -w '%{http_code}\n' \
  -X POST -H 'Content-Type: application/json' -d '{}' http://ddot-collector:4318/v1/traces
```

ERROR: `000` — **stop: don't switch the services.** The DDOT Collector isn't on the services' network, or isn't running: check `docker compose ps` and its logs, then `troubleshoot-otel`.

Then switch the services one at a time (S-13): `docker compose -f <COMPOSE_FILE> -f <OVERRIDE_FILE> up -d <SERVICE>`, record its `ROLLOUT_TIME` (`docker inspect -f '{{.State.StartedAt}}' <CONTAINER>`), and check that its traces arrive in Datadog (`verify-otel` Step 4) before the next one.

---

## Done

Exit when ALL of the following are true:
- [ ] The user confirmed the inventory (Step 1) and approved the changes (Step 2)
- [ ] Every rule that `### Run the OpenTelemetry Collector outside Kubernetes` selects has a status: `applied`, `already satisfied`, `skipped` with a reason, or `blocked`
- [ ] The changes are on a branch, and the OTLP endpoint check passed from the application's network (Step 4)

When the services run with the changes, ask the user whether to proceed to `.claude/skills/dd-apm/docker-otel/verify-otel/SKILL.md` to verify telemetry. If they decline, offer to generate the onboarding report with `onboarding-summary-otel`, with the verification reported as `untested`.

---

## Security constraints

- Never write a raw API key into any file, command line, or chat message; reference `${DD_API_KEY}` from the user's shell or a `.env` file that Git ignores
- Read-only in Steps 1 and 2; never run `docker compose up`, `down`, `restart`, or `rm` without user confirmation
- When the user asks for a dry run or a plan, stop at each `[DECISION]` with the read-only results, and ask whether to apply: approving a plan isn't approving a change to the running application
- Never remove the OpenTelemetry instrumentation, an explicit disable, or a secondary exporter without user approval
- Redact keys and tokens from the output you show or keep, such as `docker compose config`, which prints the interpolated environment
