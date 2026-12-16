---
name: troubleshoot-otel
description: Troubleshoot DDOT (Datadog OpenTelemetry) in Docker Compose when verify-otel fails - SDK not loaded or turned off, two SDKs in one service, DDOT Collector unreachable or not exporting, a signal missing in Datadog, logs missing, wrong service identity or host, duplicates, or a known gap of Datadog's guide for coding agents. Hypothesis-driven, read-only first.
metadata:
  version: "1.1.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,apm,docker,docker-compose,opentelemetry,otel,ddot,troubleshooting
  alwaysApply: "false"
  tools: docker,curl,pup
---

# Troubleshoot DDOT in Docker Compose

## Triggers

Invoke this skill when:
- A check of the `docker-otel` `verify-otel` failed
- The user reports that a Docker Compose service migrated to DDOT sends no or wrong telemetry

Do NOT invoke this skill if:
- The application runs on Kubernetes: use `k8s-otel/troubleshoot-otel`

---

## Context to resolve before acting

| Variable | How to resolve |
|---|---|
| `FAILED_CHECK` | The step of `verify-otel` that failed, and its output |
| `COMPOSE`, `SERVICE_NAME`, `ENV`, `ROLLOUT_TIME`, `DD_HOSTNAME` | From `verify-otel` |
| `COMPOSE_PROJECT` | `docker compose ls` |
| `DD_SITE` | From `adapt-otel` |

Load `## Known gaps` of the guide at the pinned revision; a failure that matches a known gap is `blocked`, not a bug to work around:

### Claude runs

```bash
GUIDE_REV=e55bc51a268092c9776271f02563aa9df2a8950a
# The cache of the guide that the other docker-otel sub-skills share; download it only when missing
GUIDE_DIR="${TMPDIR:-/tmp}/dd-apm-guide-$GUIDE_REV"; mkdir -p "$GUIDE_DIR"
G="$GUIDE_DIR/ADAPT-EXISTING-CONFIG.md"
[ -s "$G" ] || curl -fsSL -o "$G" https://raw.githubusercontent.com/DataDog/opentelemetry-examples/$GUIDE_REV/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md
awk -v h="## Known gaps" '/^## /{p=($0==h)} p' "$G"
# A rule a hypothesis points to
awk -v id="S-03" '/^## /{p=0} /^### [A-Z]-[0-9][0-9]:/{p=(index($0,"### " id ":")==1)} p' "$G"
# A section a hypothesis points to, for example the container logs and metrics in Docker Compose
awk -v h="### Collect the container logs and metrics in Docker Compose" '/^##/{if(p&&$0!=h)exit} $0==h{p=1} p' "$G"
```

---

## Hypotheses

Before investigating, state your ranked hypotheses from `FAILED_CHECK`, then check them in order. Load the guide location of a hypothesis before proposing its fix:

| Symptom | Likely cause | Check | Guide |
|---|---|---|---|
| No `DATADOG TRACER CONFIGURATION` line in a Java service, no traces, no OTLP metrics | `OTEL_SDK_DISABLED=true`, or the `otel.sdk.disabled` system property or configuration file key | `$COMPOSE exec <SERVICE> env \| grep OTEL_SDK_DISABLED`, `JAVA_TOOL_OPTIONS`, the startup scripts. Fix: the S-09 requirement | S-09 |
| No startup line in another language | The SDK didn't load: unsupported runtime, a second loader, a missing package | `DD_TRACE_DEBUG=true` on the service, then look for `Found incompatible runtime` | `### 2. Install or reuse one SDK` |
| The service restarts, or `OOMKilled`, after the switch | The memory of a DDOT SDK Java agent added to a service without one | `docker inspect -f '{{.State.OOMKilled}}' <CONTAINER>`, `docker stats`, the `mem_limit` | **Memory** of S-09 |
| Two SDKs in one service, one of them injected | Single Step APM Instrumentation on the host (`dd-shim`) | `docker system info --format '{{.DefaultRuntime}}'`, `docker inspect <CONTAINER> --format '{{.HostConfig.Runtime}}'`. Fix: `DD_INSTRUMENT_SERVICE_WITH_APM=false`, then recreate the container | `### Prevent double instrumentation in Docker` |
| Two SDKs in one service | An in-app OpenTelemetry SDK that still starts, or two Java agents | The startup command (`docker inspect -f '{{.Config.Cmd}} {{.Config.Entrypoint}}'`), `JAVA_TOOL_OPTIONS`, `NODE_OPTIONS` | S-09, `### 1. Inspect the existing setup` |
| OTLP check returns `000` | The DDOT Collector isn't running, or isn't on the service's network | `$COMPOSE ps ddot-collector`, `docker network inspect <COMPOSE_PROJECT>_default`, the `networks:` of both services | `### Service identity and endpoints` |
| `403` from the DDOT Collector | `DD_API_KEY` is wrong or for another site | `DD_SITE` of the DDOT Collector service; ask the user to fix the key in their shell or `.env`; never print it | C-01 |
| Traces arrive, metrics or logs don't | Protocol mismatch, the signal isn't enabled, cumulative metrics | `OTEL_EXPORTER_OTLP_*PROTOCOL`, `OTEL_METRICS_EXPORTER`, `DD_METRICS_OTEL_ENABLED`, the metrics pipeline | S-03, S-04, C-06 |
| No container logs, or logs without `service` | Nothing collects the standard output, or the Docker labels `com.datadoghq.tags.*` are missing | `$COMPOSE ps`: the `dd-agent` service and its log settings, or `receiver_creator/logs` in the DDOT Collector's `logs` pipeline; the labels of the service | S-10, S-11, `### Collect the container logs and metrics in Docker Compose` |
| The first lines of a container are missing, with the logs collected by the DDOT Collector | `start_at: end` | `start_at` and `storage` of the `file_log` template | **`start_at: beginning` with `file_storage`** pitfall of `### Collect the container logs and metrics in Docker Compose` |
| Container logs with `source:otlp_log_ingestion`, so no integration pipeline parses them, collected by the DDOT Collector | The `resource.opentelemetry.io/datadog.log.source` label is missing on the service, or the `receiver_creator` rules don't copy it | `docker inspect -f '{{json .Config.Labels}}' <CONTAINER>`; `datadog.log.source` in the `resource_attributes` of the `receiver_creator` rules | **`datadog.log.source`** pitfall, same section |
| Java container logs with `source:java`, all `info`, with `log.level` and `log.logger` attributes | The application logs in the ECS JSON format, which the Java integration pipeline doesn't map | One log line: `$COMPOSE logs --no-log-prefix --tail 1 <SERVICE>`. Report the options of the pitfall to the user; don't change the application's log format without asking | **JSON logs** pitfall, same section |
| `failed to compile expression` in the DDOT Collector logs, and no container logs | An `if` expression of an operator that doesn't parse, such as `?[...]` | The first `startReceiver` error of `receiver_creator/logs` | **Operator expressions** pitfall, same section |
| Only about ten `starting receiver` lines for more containers | Not a failure | Count the open log files: `docker exec <DDOT_COLLECTOR> sh -c 'ls -l /proc/[0-9]*/fd' \| grep -c json.log` | `### Verify in Docker Compose` |
| Logs or container metrics of `k8s_*` containers, with the environment of the application | A Kubernetes cluster runs on the same Docker engine, such as Rancher Desktop with the `dockerd (moby)` runtime | `docker ps --filter name=^k8s_`; the `receiver_creator` rules and the processors of the metrics pipeline | **A Kubernetes cluster on the same Docker engine** pitfall, same section |
| `Bind for 0.0.0.0:4318 failed: port is already allocated` when the DDOT Collector starts | The existing OpenTelemetry Collector still publishes the OTLP port | The `ports:` of both services. Fix: the temporary `ports: !reset []` file (`adapt-otel` Step 4) | `### Roll out and roll back in Docker Compose` |
| Two server spans for each request in a Go service, `component:net/http` above the framework's span | Orchestrion weaves `net/http` next to a framework integration, often through `orchestrion/all/v2` | `orchestrion.tool.go`, `go mod why -m github.com/DataDog/dd-trace-go/contrib/net/http/v2`. Fix: list only the service's integrations, rebuild | **Orchestrion integrations** of O-06 |
| Services named `gorm.db` or `mysql.db` next to a Go service | The `gorm` and `database/sql` integrations | Whether `DD_TRACE_REMOVE_INTEGRATION_SERVICE_NAMES_ENABLED=true` is set and removed them. Its effect on OTLP spans isn't tested: report the result | O-06 |
| No APM trace metrics (hits, errors, latency) | No Datadog connector, or sampling before it | The traces pipeline of `ddot-collector/config.yaml` | C-02 |
| Wrong or missing `service`, `env`, `version` | `OTEL_SERVICE_NAME` and `OTEL_RESOURCE_ATTRIBUTES` disagree with `DD_SERVICE`, `DD_ENV`, `DD_VERSION` | `$COMPOSE exec <SERVICE> env \| grep -E '^(DD_(SERVICE\|ENV\|VERSION)\|OTEL_(SERVICE_NAME\|RESOURCE_ATTRIBUTES))='` | S-11, C-11, `### Service identity and endpoints` |
| Traces and container metrics on different hosts | The DDOT Collector's `DD_HOSTNAME` differs from the Datadog Agent's hostname | `$COMPOSE exec <DD_AGENT_SERVICE> agent hostname`, `DD_HOSTNAME` of the DDOT Collector, its log `is ignored in the embedded collector` | **Hostname** of `### Configure the DDOT Collector service` |
| `Failed to scrape Prometheus endpoint` every 60 seconds in the DDOT Collector logs | The converter's default features | `DD_OTELCOLLECTOR_CONVERTER_FEATURES` of the DDOT Collector service | **Converter** of `### Configure the DDOT Collector service` |
| Two client spans per call | An upstream OpenTelemetry instrumentation library and the DDOT SDK instrument the same library | Group spans by Datadog APM operation name and `@otel.library.name`, or `@component` for Java | `### 1. Inspect the existing setup` |
| Each log line twice | OTLP logs and the collection of the standard output both carry them | `DD_LOGS_OTEL_ENABLED`, `OTEL_LOGS_EXPORTER` | S-10 |
| Live Debugger, Dynamic Instrumentation, Data Streams Monitoring, or the Continuous Profiler don't work | No Datadog Agent, or the SDK can't reach it | `DD_AGENT_HOST` of the service, `DD_APM_NON_LOCAL_TRAFFIC` and `DD_DOGSTATSD_NON_LOCAL_TRAFFIC` of the Datadog Agent | S-02 |

### Claude runs

```bash
$COMPOSE ps --format 'table {{.Service}}\t{{.State}}\t{{.Status}}'
# DDOT Collector export errors
$COMPOSE logs --no-color --since <ROLLOUT_TIME> ddot-collector | grep -iE 'error|refused|dropped|429|403|ignored' | head -30
# The merged configuration of the service, redacted: the override file's environment, labels, and networks
$COMPOSE config <SERVICE> | sed -E 's/(KEY|TOKEN)(:|=).*/\1\2 <redacted>/'
```

---

## Remediation

- Propose the fix as a change of the override file, the DDOT Collector configuration, or the image, with the rule ID, and apply it only with the user's approval, as in `adapt-otel` Step 3.
- A failure that matches `## Known gaps` is `blocked`: report it with its issue, and keep the service's previous path for that signal. To roll back one service, start it without the override file.
- After the fix runs, go back to `.claude/skills/dd-apm/docker-otel/verify-otel/SKILL.md`.

---

## Done

Exit when every failed check of `verify-otel` passes after a fix, or is reported as `blocked` with the gap. Then offer to generate the onboarding report with `.claude/skills/dd-apm/docker-otel/onboarding-summary-otel/SKILL.md`; if the user declines, tell them that they can run it later.

---

## Security constraints

- Never write a raw API key into any file or chat message, and never print one: redact `env` and `docker compose config` output
- Read-only until the user approves a fix; never run `docker compose up`, `down`, `restart`, or `rm` without user confirmation
