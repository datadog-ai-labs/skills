---
name: verify-otel
description: Verify DDOT (Datadog OpenTelemetry) end-to-end in Docker Compose after adapt-otel - one active DDOT SDK or OpenTelemetry SDK per service, its effective configuration, receipt of each signal by the DDOT Collector and in Datadog, the service identity, and no duplicates. Only use after the docker-otel adapt-otel changes run with the Compose override file.
metadata:
  version: "1.0.0"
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

The checks follow `## Verify and report` of Datadog's guide for coding agents, at the same revision as `adapt-otel`, without its Kubernetes items, and the **Verify** paragraph of `### Run the OpenTelemetry Collector outside Kubernetes`.

### Claude runs

```bash
GUIDE_REV=5d04e676726d37fc26f050439b85c0acaf34ccd7
GUIDE_BASE=https://raw.githubusercontent.com/DataDog/opentelemetry-examples/$GUIDE_REV/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot
GUIDE_DIR="${TMPDIR:-/tmp}/dd-apm-guide-$GUIDE_REV"; mkdir -p "$GUIDE_DIR"
[ -s "$GUIDE_DIR/ADAPT-EXISTING-CONFIG.md" ] || curl -fsSL -o "$GUIDE_DIR/ADAPT-EXISTING-CONFIG.md" "$GUIDE_BASE/ADAPT-EXISTING-CONFIG.md"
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
- all the activation settings of S-01, with `DD_TRACE_OTEL_SEMANTICS_ENABLED=true`: OTLP export alone, or OpenTelemetry semantics alone, isn't a DDOT SDK;
- `OTEL_EXPORTER_OTLP_ENDPOINT` points at the DDOT Collector service, and `DD_AGENT_HOST` at the Datadog Agent service;
- `OTEL_SERVICE_NAME` and `OTEL_RESOURCE_ATTRIBUTES` match `DD_SERVICE`, `DD_ENV`, and `DD_VERSION` (S-11);
- one loader only: one Java agent, one `--require`, no in-app OpenTelemetry SDK that also starts.

ERROR: no `DATADOG TRACER CONFIGURATION` line on a Java service with the default logging — tracing is off, for example because of `OTEL_SDK_DISABLED=true` (S-09): go to `troubleshoot-otel`. The line is also missing when `DD_TRACE_STARTUP_LOGS=false` or when the tracer logs to a file: confirm in Datadog APM instead.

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

The Logs Search API allows 10 requests per 10 seconds: pause between the queries of several services. Check `service`, `env`, and `version` on each signal, and that the container logs carry the same `service` as the traces: without the Docker labels `com.datadoghq.tags.*` or `DD_SERVICE`, the Datadog Agent or the DDOT Collector names them after the image. Check that the list of services has only the expected ones: `gorm.db` or `mysql.db` next to a Go service means `DD_TRACE_REMOVE_INTEGRATION_SERVICE_NAMES_ENABLED` is missing (`adapt-otel` Step 3). For JSON logs, check that `message` isn't empty, and that the level and the `trace_id` are parsed. For runtime metrics, the name tells the transport for most languages: `jvm.memory.used` and `v8js.memory.heap.used` came over OTLP, `runtime.python.*` and `runtime.dotnet.*` through DogStatsD. The DDOT SDK for Go sends OpenTelemetry names, such as `go.goroutine.count`, over OTLP only when the application imports `ddtrace/opentelemetry/metric`, and `runtime.go.*` through DogStatsD otherwise (S-07).

ERROR: the service is missing — wait a few minutes and send traffic again; then `troubleshoot-otel`.
ERROR: traces arrive but not the logs — check that a Datadog Agent or the DDOT Collector collects the container logs: the DDOT SDKs don't export the logs of the usual logging libraries over OTLP in Java, Go, and Node.js (S-10). When the DDOT Collector collects them, the logs written before its receiver for a new container started are missing with `start_at: end`: go to `troubleshoot-otel`.
ERROR: the container logs have an empty `message` — a parsed `log` attribute, such as the `log` object of Spring Boot's ECS format: go to `troubleshoot-otel`.

---

## Step 5: No duplicates

- **One trace tree per request:** group the spans of each service by Datadog APM operation name and `@otel.library.name`, and by `@component` for Java: the spans of `dd-java-agent` have no `otel.library.name`. Two libraries for one kind of call, such as `okhttp.request` and `http.client.request` in Java, means an upstream instrumentation library and the DDOT SDK both instrument it. Two server spans for each request in Go, `component:net/http` (resource `GET`, no route) above the framework's span, means Orchestrion weaves `net/http` or `orchestrion/all/v2` next to the framework integration (`adapt-otel` Step 3). In Java, `spring.handler` spans with `span.kind: server` under `servlet.request` are expected with `dd-java-agent` 1.69.1 and the OpenTelemetry semantics: the Datadog connector then computes `trace.spring.handler.hits` next to `trace.servlet.request.hits`; report it, don't fix it.
- **One copy of each log line** (S-10): the Datadog Agent or the DDOT Collector collects the standard output, so OTLP logs (`@otel.scope.name:*`) of the same lines are copies. The logs that the DDOT Collector reads have the scope `.../receiver/filelogreceiver`: leave them out of the check. The DDOT SDKs for Java and Go run with `DD_LOGS_OTEL_ENABLED=true` and export only the OpenTelemetry Logs API logs: not copies of the standard output. Python and .NET also export `logging` and `ILogger` logs: they need `DD_LOGS_OTEL_ENABLED=false`.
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
