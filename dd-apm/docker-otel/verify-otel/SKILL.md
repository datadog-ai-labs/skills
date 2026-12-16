---
name: verify-otel
description: Verify DDOT (Datadog OpenTelemetry) end-to-end in Docker Compose after adapt-otel - one active DDOT SDK or OpenTelemetry SDK per service, its effective configuration, receipt of each signal by the DDOT Collector and in Datadog, the service identity, and no duplicates. Only use after the docker-otel adapt-otel changes run with the Compose override file.
metadata:
  version: "1.1.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,apm,docker,docker-compose,opentelemetry,otel,ddot,verify
  alwaysApply: "false"
  tools: docker,curl,pup
---

# Verify DDOT in Docker Compose

> **Before doing anything else:** Fully resolve all variables in `## Context to resolve before acting`.

## Triggers

Invoke this skill when:
- `adapt-otel` of the `docker-otel` path finished, and the services run with its changes (`docker-compose.ddot.yml`, or the observability overlay edited in place)
- The user asks to check that the OpenTelemetry telemetry of a Docker Compose application reaches Datadog

Do NOT invoke this skill if:
- The application runs on Kubernetes: use `k8s-otel/verify-otel`
- The changes aren't running yet: run `adapt-otel` Step 4 first

---

## The guide

The checks follow `### Verify in Docker Compose` and `## Verify and report` of Datadog's guide for coding agents, at the same revision as `adapt-otel`, without the Kubernetes items. Load a rule or a section that a check cites when you need its details, with the commands of `adapt-otel`.

### Claude runs

```bash
GUIDE_REV=e55bc51a268092c9776271f02563aa9df2a8950a
GUIDE_BASE=https://raw.githubusercontent.com/DataDog/opentelemetry-examples/$GUIDE_REV/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot
GUIDE_DIR="${TMPDIR:-/tmp}/dd-apm-guide-$GUIDE_REV"; mkdir -p "$GUIDE_DIR"
[ -s "$GUIDE_DIR/ADAPT-EXISTING-CONFIG.md" ] || curl -fsSL -o "$GUIDE_DIR/ADAPT-EXISTING-CONFIG.md" "$GUIDE_BASE/ADAPT-EXISTING-CONFIG.md"
awk -v h="### Verify in Docker Compose" '/^##/{if(p&&$0!=h)exit} $0==h{p=1} p' "$GUIDE_DIR/ADAPT-EXISTING-CONFIG.md"
awk -v h="## Verify and report" '/^## /{p=($0==h)} p' "$GUIDE_DIR/ADAPT-EXISTING-CONFIG.md"
```

---

## Context to resolve before acting

| Variable | How to resolve |
|---|---|
| `COMPOSE` | The Compose command that runs the migrated application: `docker compose -f <COMPOSE_FILE> -f <OVERRIDE_FILE>` (`OVERRIDE_FILE` of `adapt-otel`) |
| `SERVICES` | The services that `adapt-otel` switched, with their `ROLLOUT_TIME` (`docker inspect -f '{{.State.StartedAt}}' <CONTAINER>`) |
| `ENV` | `deployment.environment.name` of the services (C-11) |
| `DD_SITE` | The site of the DDOT Collector |
| `DD_HOSTNAME` | `DD_HOSTNAME` of the DDOT Collector service |

---

## Step 1: One SDK is active, with the intended configuration

### Claude runs

```bash
# The effective environment: the DDOT SDK activation settings of S-01, the endpoint, the identity, and no OTEL_SDK_DISABLED on a JVM
$COMPOSE exec <SERVICE> env | grep -E '^(DD|OTEL)_' | sed -E 's/(KEY|TOKEN)=.*/\1=<redacted>/' | sort
# The startup configuration line of the SDK, a few seconds after the start
$COMPOSE logs --no-color <SERVICE> | grep -m1 -E 'DATADOG TRACER CONFIGURATION|DATADOG CONFIGURATION'
```

Check, for each service:
- all the activation settings of S-01, not only some of them;
- the endpoints of `### Service identity and endpoints`: `OTEL_EXPORTER_OTLP_ENDPOINT` at the DDOT Collector service, `DD_AGENT_HOST` at the Datadog Agent service;
- `OTEL_SERVICE_NAME` and `OTEL_RESOURCE_ATTRIBUTES` match `DD_SERVICE`, `DD_ENV`, and `DD_VERSION` (S-11);
- one loader only: one Java agent, one `--require`, no in-app OpenTelemetry SDK that also starts.

ERROR: no `DATADOG TRACER CONFIGURATION` line — apply the **Verify** item of S-09: when it says the tracing is off, go to `troubleshoot-otel`; when it says the line can be missing, confirm in Datadog APM instead.

---

## Step 2: Generate identifiable traffic, and check that the application works

Drive the main flows with the repository's load generator or a `curl` loop, the same flows as the baseline of `adapt-otel` Step 1, for a few minutes. Compare the errors of each service with the baseline: a new error is a regression of the migration.

### Claude runs

```bash
$COMPOSE ps --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'
$COMPOSE logs --no-color --since <ROLLOUT_TIME> <SERVICE> | grep -iE 'error|exception|refused' | sort | uniq -c | sort -rn | head
```

---

## Step 3: The DDOT Collector receives each signal

### Claude runs

```bash
$COMPOSE logs --no-color --since <ROLLOUT_TIME> ddot-collector | grep -iE 'error|refused|dropped|failed' | head -20
# The health_check extension of the reference configuration
docker run --rm --network <COMPOSE_PROJECT>_default curlimages/curl -s http://ddot-collector:13133/
```

Then in Datadog, the **OpenTelemetry Collector** dashboard shows accepted and sent telemetry with no refused or failed data.

The raw OTLP that the SDK sends can only be checked here: Datadog renames 10 HTTP span attributes at ingestion, so the spans in Datadog show `http.status_code` and `http.method` even when the SDK sends `http.response.status_code` and `http.request.method`. To check it, add a `debug` exporter with `verbosity: detailed` to the traces pipeline of `ddot-collector/config.yaml` temporarily, only with user approval, read its output with `$COMPOSE logs ddot-collector`, and remove it after.

ERROR: export errors in the DDOT Collector logs, such as `403` — go to `troubleshoot-otel`.

---

## Step 4: Datadog receives each signal

### Claude runs

```bash
export DD_SITE=<DD_SITE>
# Traces since the rollout, per service
pup traces search --query "env:<ENV> service:<SERVICE_NAME>" --from <ROLLOUT_TIME> --limit 50 \
  | jq -r '.data[]?.attributes | "\(.service) \(.operation_name) \(.custom.otel.library.name // "-")"' | sort | uniq -c
# The host of the spans: DD_HOSTNAME of the DDOT Collector, the same as the Datadog Agent's
pup traces search --query "env:<ENV> service:<SERVICE_NAME> host:<DD_HOSTNAME>" --from <ROLLOUT_TIME> --limit 5 | jq '.data | length'
# APM trace metrics of the Datadog connector: trace.<Datadog APM operation name of the entry span>.hits
pup metrics query --query "sum:trace.<OPERATION_NAME>.hits{env:<ENV>} by {service}.as_count()" --from 10m | jq -r '.data.series[]?.expression'
# Container logs, collected by the Datadog Agent: count, and how many carry a trace_id.
# --storage indexes: without it, pup can print a Flex storage notice before the JSON, which breaks jq
pup logs search --storage indexes --query "env:<ENV> service:<SERVICE_NAME>" --from <ROLLOUT_TIME> --limit 200 \
  | jq -r '[.data[]?.attributes] | "\(length) logs, \(map(select(.trace_id != null)) | length) with a trace_id"'
# Runtime metrics, when enabled (S-07): OpenTelemetry names such as jvm.memory.used came over OTLP
pup metrics query --query "avg:<RUNTIME_METRIC>{service:<SERVICE_NAME>,env:<ENV>}" --from 10m | jq -r '.data.series[]?.scope'
```

The Logs Search API allows 10 requests per 10 seconds: pause between the queries of several services. Check:
- `service`, `env`, and `version` on each signal, and that the container logs carry the same `service` as the traces (**Service names of the container logs** in the pitfalls of `### Collect the container logs and metrics in Docker Compose`);
- that the list of services has only the expected ones. For `gorm.db` or `mysql.db` next to a Go service, report whether `DD_TRACE_REMOVE_INTEGRATION_SERVICE_NAMES_ENABLED=true` (`adapt-otel` Step 3) removed them: O-06 says its effect on OTLP spans isn't tested;
- for the container logs, the `source` tag that the service's `resource.opentelemetry.io/datadog.log.source` label sets, not `otlp_log_ingestion` (**`datadog.log.source`** in the same pitfalls), and for JSON logs, that the status, the logger, and the `trace_id` are parsed (**JSON logs** in the same pitfalls);
- for runtime metrics, the transport that S-07 expects for the language and SDK version, told by the metric name as S-07 describes.

ERROR: the service is missing — wait a few minutes and send traffic again; then `troubleshoot-otel`.
ERROR: traces arrive but not the logs, or not the first lines of a container — check what collects the container logs (S-10, `### Collect the container logs and metrics in Docker Compose`), then go to `troubleshoot-otel`.
ERROR: the container logs have `source:otlp_log_ingestion`, or a JSON log has the status `info` whatever its level — go to `troubleshoot-otel` (**`datadog.log.source`** and **JSON logs** pitfalls).

---

## Step 5: No duplicates

- **One trace tree per request:** group the spans of each service by Datadog APM operation name and `@otel.library.name`, and by `@component` for Java (S-13). Two libraries for one kind of call means an upstream instrumentation library and the DDOT SDK both instrument it (`### 1. Inspect the existing setup`). Two server spans for each request in Go, `component:net/http` above the framework's span, means the **Orchestrion integrations** item of O-06 isn't applied. The `spring.handler` server spans under `servlet.request` in Java are expected (S-13): report them, don't fix them.
- **One copy of each log line** (S-10): OTLP logs (`@otel.scope.name:*`) of lines that the standard output also carries are copies. Leave the `filelogreceiver` scope out of the check (`### Verify in Docker Compose`). Which SDKs export which logs over OTLP, and the `DD_LOGS_OTEL_ENABLED` value per language: S-10.
- **No metric series reported twice**, by the DDOT Collector and by the Datadog Agent, for the same container.

### Claude runs

```bash
DD_SITE=<DD_SITE> pup traces search --query "env:<ENV> service:<SERVICE_NAME> @span.kind:(client OR server)" --from <ROLLOUT_TIME> --limit 200 \
  | jq -r '.data[]?.attributes | "\(.custom.span.kind // "-") \(.operation_name) \(.custom.otel.library.name // .custom.component // "-")"' | sort | uniq -c
DD_SITE=<DD_SITE> pup logs search --storage indexes --query "env:<ENV> service:<SERVICE_NAME> @otel.scope.name:* -@otel.scope.name:*filelogreceiver" --from <ROLLOUT_TIME> --limit 50 \
  | jq -r '[.data[]?] | "\(length) OTLP logs"'
```

---

## Step 6: Fleet Automation

### Claude runs

```bash
DD_SITE=<DD_SITE> pup fleet agents list --filter "hostname:<DD_HOSTNAME>" \
  | jq -c '.data[]?.attributes | {hostname, agent_version, otel_collector_distributions}'
```

The Datadog Agent's entry lists the DDOT Collector as `Datadog OpenTelemetry Collector` in `otel_collector_distributions`, when the DDOT Collector's `datadog` extension reports with the same hostname (C-07).

---

## Done

Exit when ALL of the following are true:
- [ ] Each switched service has one active SDK with the S-01 settings (Step 1)
- [ ] Traces, the APM trace metrics, and the logs of each service arrive in Datadog with its `service`, `env`, and `version` (Step 4), or each missing signal has a reason
- [ ] No duplicate spans or log lines (Step 5)

When every check passes, ask the user whether to generate the onboarding report with `.claude/skills/dd-apm/docker-otel/onboarding-summary-otel/SKILL.md`. When a check fails, ask whether to proceed to `.claude/skills/dd-apm/docker-otel/troubleshoot-otel/SKILL.md`. If they decline, offer the report with the failing checks listed.

---

## Security constraints

- Never print `DD_API_KEY` or other keys: redact them from `env` and `docker compose config` output
- Only add the `debug` exporter with user approval, and remove it after the check
- Read-only otherwise: no `docker compose up`, `down`, or `restart` without user confirmation
