---
name: troubleshoot-otel
description: Troubleshoot DDOT (Datadog OpenTelemetry) in Docker Compose when verify-otel fails - SDK not loaded or turned off, two SDKs in one service, DDOT Collector unreachable or not exporting, a signal missing in Datadog, logs missing, wrong service identity or host, duplicates, or a known gap of Datadog's guide for coding agents. Hypothesis-driven, read-only first.
metadata:
  version: "1.0.0"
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
GUIDE_REV=5d04e676726d37fc26f050439b85c0acaf34ccd7
# The cache of the guide that the other docker-otel sub-skills share; download it only when missing
GUIDE_DIR="${TMPDIR:-/tmp}/dd-apm-guide-$GUIDE_REV"; mkdir -p "$GUIDE_DIR"
G="$GUIDE_DIR/ADAPT-EXISTING-CONFIG.md"
[ -s "$G" ] || curl -fsSL -o "$G" https://raw.githubusercontent.com/DataDog/opentelemetry-examples/$GUIDE_REV/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md
awk -v h="## Known gaps" '/^## /{p=($0==h)} p' "$G"
# A rule a hypothesis points to
awk -v id="S-03" '/^## /{p=0} /^### [A-Z]-[0-9][0-9]:/{p=(index($0,"### " id ":")==1)} p' "$G"
```

---

## Hypotheses

Before investigating, state your ranked hypotheses from `FAILED_CHECK`, then check them in order:

| Symptom | Likely cause | Check | Rule |
|---|---|---|---|
| No `DATADOG TRACER CONFIGURATION` line in a Java service, no traces, no OTLP metrics | `OTEL_SDK_DISABLED=true`, the `otel.sdk.disabled=true` system property, or the same key in an OpenTelemetry configuration file: the DDOT SDK Java agent reads them and turns itself off. Applications that start the OpenTelemetry Spring Boot starter often set it | `$COMPOSE exec <SERVICE> env \| grep OTEL_SDK_DISABLED`, `JAVA_TOOL_OPTIONS`, the startup scripts. Fix: disable the in-app SDK in `application.yml` instead (ahead of the guide, DataDog/opentelemetry-examples#606) | S-09 |
| No startup line in another language | The SDK didn't load: unsupported runtime (the DDOT SDK for Node.js 6.x needs Node.js 22), a second loader, a missing package | `DD_TRACE_DEBUG=true` on the service, then look for `Found incompatible runtime` | — |
| The service restarts, or `OOMKilled`, after the switch | The non-heap memory of a DDOT SDK Java agent added to a service without one, on top of a memory limit sized before | `docker inspect -f '{{.State.OOMKilled}}' <CONTAINER>`, `docker stats`, the `mem_limit` | — |
| Two SDKs in one service, one of them injected | APM Instrumentation (Single Step Instrumentation) on the host: the `dd-shim` runtime injects a Datadog tracer into every new container | `docker system info --format '{{.DefaultRuntime}}'` prints `dd-shim`, and `docker inspect <CONTAINER> --format '{{.HostConfig.Runtime}}'`. Fix: `DD_INSTRUMENT_SERVICE_WITH_APM=false` in the service's environment, then recreate it | — |
| Two SDKs in one service | An in-app OpenTelemetry SDK that still starts, or two Java agents | The startup command (`docker inspect -f '{{.Config.Cmd}} {{.Config.Entrypoint}}'`), `JAVA_TOOL_OPTIONS`, `NODE_OPTIONS` | S-09, `## Adapt applications` |
| OTLP check returns `000` | The DDOT Collector isn't running, or isn't on the service's network | `$COMPOSE ps ddot-collector`, `docker network inspect <COMPOSE_PROJECT>_default`, the `networks:` of both services | — |
| `403` from the DDOT Collector | `DD_API_KEY` is wrong or for another site | `DD_SITE` of the DDOT Collector service; ask the user to fix the key in their shell or `.env`; never print it | C-01 |
| Traces arrive, metrics or logs don't | Protocol mismatch (some SDKs export metrics or logs over gRPC by default), the signal isn't enabled, cumulative metrics | `OTEL_EXPORTER_OTLP_*PROTOCOL`, `OTEL_METRICS_EXPORTER`, `DD_METRICS_OTEL_ENABLED`, the metrics pipeline | S-03, S-04, C-06 |
| No container logs, or logs without `service` | No Datadog Agent collects the standard output, which carries the logs that the DDOT SDKs don't export over OTLP (Logback, Log4j 2, winston, pino); or the Docker labels `com.datadoghq.tags.*` are missing | `$COMPOSE ps`: a `dd-agent` service with `DD_LOGS_ENABLED` and `DD_LOGS_CONFIG_CONTAINER_COLLECT_ALL`; the labels of the service | S-10, S-11 |
| No APM trace metrics (hits, errors, latency) | No Datadog connector, or sampling before it | The traces pipeline of `ddot-collector/config.yaml` | C-02 |
| Wrong or missing `service`, `env`, `version` | `OTEL_SERVICE_NAME` and `OTEL_RESOURCE_ATTRIBUTES` disagree with `DD_SERVICE`, `DD_ENV`, `DD_VERSION`, which can take precedence in the DDOT SDKs | `$COMPOSE exec <SERVICE> env \| grep -E '^(DD_(SERVICE\|ENV\|VERSION)\|OTEL_(SERVICE_NAME\|RESOURCE_ATTRIBUTES))='` | S-11, C-11 |
| Traces and container metrics on different hosts | The DDOT Collector's `DD_HOSTNAME` differs from the Datadog Agent's hostname; the `hostname` setting of the `datadog` exporter is ignored | `$COMPOSE exec <DD_AGENT_SERVICE> agent hostname`, `DD_HOSTNAME` of the DDOT Collector, its log `hostname ... is ignored in the embedded collector` | — |
| `Failed to scrape Prometheus endpoint` every 60 seconds in the DDOT Collector logs | The converter's default features add a `prometheus` receiver | `DD_OTELCOLLECTOR_CONVERTER_FEATURES=pprof,zpages` on the DDOT Collector service (workaround, OTEL-3513) | — |
| Two client spans per call | An upstream OpenTelemetry instrumentation library and the DDOT SDK instrument the same library | Group spans by Datadog APM operation name and `@otel.library.name` | `## Adapt applications`, step 1 |
| Each log line twice | OTLP logs and the Datadog Agent both collect them, in Python or .NET with `DD_LOGS_OTEL_ENABLED=true` | `DD_LOGS_OTEL_ENABLED`, `OTEL_LOGS_EXPORTER` | S-10 |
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

- Propose the fix as a change of the override file or the image, with the rule ID, and apply it only with the user's approval, as in `adapt-otel` Step 3.
- A failure that matches `## Known gaps` is `blocked`: report it with its issue, and keep the service's previous path for that signal. To roll back one service, start it without the override file.
- After the fix runs, go back to `.claude/skills/dd-apm/docker-otel/verify-otel/SKILL.md`.

---

## Done

Exit when every failed check of `verify-otel` passes after a fix, or is reported as `blocked` with the gap. Then offer to generate the onboarding report with `.claude/skills/dd-apm/docker-otel/onboarding-summary-otel/SKILL.md`; if the user declines, tell them that they can run it later.

---

## Security constraints

- Never write a raw API key into any file or chat message, and never print one: redact `env` and `docker compose config` output
- Read-only until the user approves a fix; never run `docker compose up`, `down`, `restart`, or `rm` without user confirmation
