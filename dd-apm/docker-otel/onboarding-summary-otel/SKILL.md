---
name: onboarding-summary-otel
description: Generate the DDOT (Datadog OpenTelemetry) onboarding report for a Docker Compose application - the status of every rule of Datadog's guide for coding agents (applied, already satisfied, skipped, blocked), the per-service evidence of each signal, the placeholders and workarounds left, how to roll back, and deep links into Datadog. Only use after the docker-otel adapt-otel, and verify-otel or troubleshoot-otel, have run.
metadata:
  version: "1.1.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,apm,docker,docker-compose,opentelemetry,otel,ddot,onboarding,summary
  alwaysApply: "false"
---

# DDOT onboarding report for Docker Compose

## Triggers

Invoke this skill when:
- `verify-otel` of the `docker-otel` path recorded a result for every service
- `troubleshoot-otel` resolved the failures, or reported them as `blocked`
- `adapt-otel` prepared changes that don't run yet: report them, with the verification as `untested`
- The user declined `verify-otel`: report the verification as `untested`
- The user asks "is everything working?" or "what's left?" after an OpenTelemetry onboarding in Docker Compose

---

## Context to resolve before acting

| Variable | How to resolve |
|---|---|
| `FINDINGS` | The rule findings of `adapt-otel` Step 2, with their final status |
| `RESULTS` | The per-service results of `verify-otel` |
| `GUIDE_REV` | The revision of the guide the skills used: `e55bc51a268092c9776271f02563aa9df2a8950a` |
| `COMPOSE_FILE`, `DD_SITE`, `ENV`, `SERVICE_NAME`s | From `adapt-otel` and `verify-otel` |

Fill in every value from the recorded output. Don't leave a placeholder unfilled: a value that can't be confirmed is `untested`.

---

## Present the report

---

**DDOT onboarding of `<COMPOSE_PROJECT>`**

<The statuses of the DDOT components used, from `## Instructions for coding agents` of the guide>

**Rules** (guide revision `<GUIDE_REV>`, rules that `### Run the OpenTelemetry Collector outside Kubernetes` selects)

| Rule | Component | Status | Detail |
|---|---|---|---|
| C-02 | `ddot-collector` | applied | Datadog connector before sampling |
| S-09 | `<SERVICE_NAME>` | applied | `OTEL_SDK_DISABLED` removed; the OpenTelemetry Spring Boot starter disabled in `application.yml` |

List every rule that applies, including `already satisfied` and `skipped` with the reason.

**Services**

| Service | Starting point | Activation | Traces | Metrics | Logs | Runtime metrics | Duplicates | Outcome |
|---|---|---|---|---|---|---|---|---|
| `<SERVICE_NAME>` | Datadog SDK | `-javaagent` in the image | OK | OK | OK, correlated, collected by the Datadog Agent | OTLP | none | passed |

Outcome: `passed`, `failed`, `blocked`, or `untested`, with the reason. A blocked or untested signal is not a pass. Limit the claim to the recorded languages, versions, runtimes, and signals.

**Pre-existing issues**

The failures that the baseline of `adapt-otel` Step 1 recorded before the change, with whether this change fixes them. Without any: "None found in the logs before the change".

**Run and roll back**
- Run with DDOT: `docker compose -f <COMPOSE_FILE> -f docker-compose.ddot.yml up -d`
- Roll back: `docker compose -f <COMPOSE_FILE> up -d`, with what the rollback restores, from `### Roll out and roll back in Docker Compose`

**Left to do**
- Placeholders to fill: `<list>`
- Workarounds commented in the files, to remove once fixed: `<setting>: <issue>`, such as `DD_OTELCOLLECTOR_CONVERTER_FEATURES=pprof,zpages` (OTEL-3513)
- Unverified estimates to confirm: the memory of the DDOT SDK Java agent (**Memory** of S-09), when a Java service gained one
- Untested settings to confirm: `DD_TRACE_REMOVE_INTEGRATION_SERVICE_NAMES_ENABLED` on a Go service (O-06), with what `verify-otel` saw

---

**Your services in Datadog — click to open:**

Construct each URL with real values. Don't print placeholder URLs.

| View | URL |
|---|---|
| Service overview | `https://app.<DD_SITE>/apm/services/<SERVICE_NAME>?env=<ENV>` |
| Traces explorer | `https://app.<DD_SITE>/apm/traces?query=service:<SERVICE_NAME>%20env:<ENV>` |
| Logs | `https://app.<DD_SITE>/logs?query=service:<SERVICE_NAME>%20env:<ENV>` |
| Fleet Automation (Datadog Agents and OpenTelemetry Collectors) | `https://app.<DD_SITE>/fleet-automation` |

---

## Idempotence check

Tell the user that running `adapt-otel` again on the adapted repository must report every rule as `already satisfied`, with no change to dependencies, activation, provider registration, exporters, or the override file.

---

## Security constraints

- Never write a raw API key into any file or chat message
- Redact keys and credentials from the evidence in the report
