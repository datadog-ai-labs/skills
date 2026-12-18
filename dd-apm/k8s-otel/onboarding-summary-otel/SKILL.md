---
name: onboarding-summary-otel
description: Generate the DDOT (Datadog OpenTelemetry) onboarding report on Kubernetes - the status of every rule of Datadog's guide for coding agents (applied, already satisfied, skipped, blocked), the per-application evidence of each signal, the placeholders and blocked changes left for their owners, and deep links into Datadog. Only use after adapt-otel, and verify-otel or troubleshoot-otel, have run.
metadata:
  version: "1.0.2"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,apm,kubernetes,opentelemetry,otel,ddot,summary,verification
  alwaysApply: "false"
---

# DDOT Onboarding Summary — Kubernetes with OpenTelemetry

## Triggers

Invoke this skill when:
- `verify-otel` recorded a result for every workload
- `troubleshoot-otel` resolved the failures, or reported them as `blocked`
- `adapt-otel` prepared changes that aren't deployed yet: report them, with the verification as `untested`
- The user declined `verify-otel` after the rollout: report the verification as `untested`
- The user asks "is everything working?" or "what's left?" after an OpenTelemetry onboarding

---

## Context to resolve before acting

| Variable | How to resolve |
|---|---|
| `FINDINGS` | The rule findings of `adapt-otel` Step 2, with their final status |
| `RESULTS` | The per-workload results of `verify-otel` |
| `GUIDE_REV` | The revision of the guide the skills used: `c7ecb51e47ddd57478ae10cd7b5e365b08950a47` |
| `DD_SITE`, `ENV`, `SERVICE_NAME`s | From `adapt-otel` and `verify-otel` |

Fill in every value from the recorded output. Don't leave a placeholder unfilled: a value that can't be confirmed is `untested`.

---

## Present the report

---

**DDOT onboarding on `<K8S_CLUSTER_NAME>`**

DDOT SDKs are in Preview, the DDOT Collector deployed by the OpenTelemetry Operator is in Public Preview, and the DDOT Full-Host Profiler, when installed, is in Limited Availability.

**Rules** (guide revision `<GUIDE_REV>`)

| Rule | Component | Status | Detail |
|---|---|---|---|
| C-02 | `daemon` OpenTelemetry Collector | applied | Datadog connector before sampling |
| A-04 | Datadog Agent | blocked | Owned by the platform team: add the `admission.datadoghq.com/enabled: "false"` label to the pods of `<namespace>` |

List every rule of the components found, including `already satisfied` and `skipped` with the reason.

**Applications**

| Application | Starting point | Activation | Traces | Metrics | Logs | Runtime metrics | Duplicates | Outcome |
|---|---|---|---|---|---|---|---|---|
| `<SERVICE_NAME>` | upstream OpenTelemetry | `inject-java` | OK | OK | OK, correlated | OTLP | none | passed |

Outcome: `passed`, `failed`, `blocked`, or `untested`, with the reason. A blocked or untested signal is not a pass. Limit the claim to the recorded languages, versions, runtimes, and signals.

**Pre-existing issues**

The failures that the baseline of `adapt-otel` Step 1 recorded before the change, such as `orders: the message broker refuses its user`, with whether this change fixes them. Without any: "None found in the logs before the change".

**Left to do**
- Placeholders to fill: `<list>`
- Changes for other owners: `<owner>: <change> (<rule>)`
- Workarounds commented in the files, to remove once fixed: `<setting>: <issue link>`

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

Tell the user that running `adapt-otel` again on the adapted repository must report every rule as `already satisfied`, with no change to dependencies, activation, provider registration, exporters, or deployment configuration.

---

## Security constraints

- Never write a raw API key into any file or chat message
- Redact headers and credentials from the evidence in the report
