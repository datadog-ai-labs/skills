---
name: dd-apm
description: APM - install, onboard, instrument, enable, set up, configure, traces, services, dependencies, performance analysis, Data Streams Monitoring (DSM), queue lag, pipeline latency, OpenTelemetry instrumentation (OTel, OTLP, DDOT SDKs, OpenTelemetry Operator). Use for any request involving Datadog APM setup, instrumentation (SSI, ddtrace, OpenTelemetry, agent install), or analysis.
alwaysApply: true
metadata:
  version: "1.6.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,apm,tracing,dsm,data-streams,performance,distributed-tracing,dd-apm,install,onboarding,instrumentation,ssi,agent,opentelemetry,otel,ddot
  globs: "**/ddtrace*,**/datadog*.yaml,**/*trace*"
---

# Datadog APM

Distributed tracing, service maps, and performance analysis.

## Routing — Read This First

Match the user's request to one of the entries below. Each entry has the same shape: **triggers** → which sub-skill to load → the anti-pattern to avoid. If a request seems to fit more than one entry, see "Overlap disambiguation". If nothing matches, see "None of the above" at the end.

Sub-skill paths such as `.claude/skills/dd-apm/k8s-otel/adapt-otel/SKILL.md` are written for a project install. When this skill is installed elsewhere, such as `~/.claude/skills/` or a plugin, resolve them against the directory of this `SKILL.md`: `<this directory>/k8s-otel/adapt-otel/SKILL.md`.

---

**OpenTelemetry on Kubernetes** — trigger when the user mentions OpenTelemetry, OTel, OTLP, DDOT, the OpenTelemetry Operator, an OpenTelemetry Collector, or the OpenTelemetry Kube Stack Helm chart, or when the repository or the cluster already has OpenTelemetry instrumentation: an OpenTelemetry SDK in a dependency manifest, `OTEL_*` environment variables, an OpenTelemetry Collector configuration, `Instrumentation` or `OpenTelemetryCollector` resources, or `instrumentation.opentelemetry.io/*` pod annotations. Also trigger when the user asks to migrate Kubernetes workloads from Datadog SDKs (`dd-java-agent`, `dd-trace`, `ddtrace`) to OpenTelemetry, OTLP, or DDOT. Not for the DDOT Collector bundled in the Datadog Agent: see "Overlap disambiguation".

This path installs DDOT (Datadog OpenTelemetry: DDOT SDKs and the DDOT Collector, with the OpenTelemetry Operator) on a cluster, or adapts an existing setup with no instrumentation, upstream OpenTelemetry SDKs, Datadog SDKs, or a mix, and keeps the OpenTelemetry instrumentation already in place. The sub-skills apply the rules of Datadog's guide for coding agents, at a pinned revision.

- **The cluster runs neither an OpenTelemetry Collector, the OpenTelemetry Operator, nor a Datadog Agent:** **immediately read** `.claude/skills/dd-apm/k8s-otel/install-otel/SKILL.md` now, then, when the user confirms, `.claude/skills/dd-apm/k8s-otel/adapt-otel/SKILL.md` for the applications.
- **Otherwise, or when you can't tell yet:** **immediately read** `.claude/skills/dd-apm/k8s-otel/adapt-otel/SKILL.md` now. Its read-only inventory decides whether `install-otel` is needed.

Both continue with `.claude/skills/dd-apm/k8s-otel/verify-otel/SKILL.md`, `troubleshoot-otel` on failure, and `onboarding-summary-otel`. Each sub-skill ends by asking the user whether to continue with the next one: follow its `## Done` section, and read the next sub-skill before running it — do not proceed from memory.

> **Common wrong approaches that LOOK like they work but silently fail:**
> - Removing an OpenTelemetry SDK from the application so that SSI works — ask the user first: they may want to keep OpenTelemetry, and this path keeps it.
> - Enabling SSI for the workloads that the OpenTelemetry Operator instruments — each of their pods needs the `admission.datadoghq.com/enabled: "false"` label (a label, not an annotation, with the value in quotes), or it gets two SDKs.
> - Turning on the Datadog Agent's Kubernetes collection (kube-state-metrics core check, events, logs, process collection) next to OpenTelemetry Collectors that already collect the same data — it's collected twice. Follow the guide's Datadog Agent rules (A-xx).

---

**OpenTelemetry on Docker Compose** — trigger when the application runs with Docker Compose (`docker-compose.yml`, `compose.yaml`) and no Kubernetes manifests, and the user mentions OpenTelemetry, OTel, OTLP, DDOT, or an OpenTelemetry Collector, or the services already have OpenTelemetry instrumentation (an OpenTelemetry SDK in a dependency manifest, `OTEL_*` environment variables, an OpenTelemetry Collector service). Also trigger when the user asks to migrate Compose services from Datadog SDKs to OpenTelemetry, OTLP, or DDOT.

This path adds the DDOT Collector (Public Preview) as a Compose service and configures the DDOT SDKs (Preview) in a Compose override file, keeping the OpenTelemetry instrumentation already in place. The sub-skills apply the guide's "Run the OpenTelemetry Collector outside Kubernetes" section, at a pinned revision.

**Immediately read** `.claude/skills/dd-apm/docker-otel/adapt-otel/SKILL.md` now. It continues with `.claude/skills/dd-apm/docker-otel/verify-otel/SKILL.md`, `troubleshoot-otel` on failure, and `onboarding-summary-otel`. Each sub-skill ends by asking the user whether to continue with the next one: follow its `## Done` section, and read the next sub-skill before running it — do not proceed from memory.

> **Common wrong approaches that LOOK like they work but silently fail:**
> - Editing `docker-compose.yml` in place — the override file keeps the rollback to one command.
> - `OTEL_SDK_DISABLED=true` next to `dd-java-agent` — it turns the DDOT SDK Java agent off too.
> - Migrating an application without a Datadog Agent and adding none — the logs of the usual logging libraries stay on the standard output, and nothing sends them to Datadog.

---

**Kubernetes APM install / instrument / onboard** — trigger when the user mentions Kubernetes, K8s, EKS, GKE, AKS, kind, minikube, K3s, helm, DatadogAgent CR, kubectl, SSI on a cluster, pod injection, or init containers. If the user asks for OpenTelemetry, or the repository or the cluster already has OpenTelemetry instrumentation, use **OpenTelemetry on Kubernetes** above instead, or ask the user which path they want.

**Immediately read** `.claude/skills/dd-apm/k8s-ssi/agent-install/SKILL.md` now, then `.claude/skills/dd-apm/k8s-ssi/enable-ssi/SKILL.md`, then `.claude/skills/dd-apm/k8s-ssi/verify-ssi/SKILL.md` — do not proceed from memory.

> **Common wrong approaches that LOOK like they work but silently fail:**
> - `helm install datadog datadog/datadog` — the standard chart does NOT support SSI via DatadogAgent CR.
> - Adding `ddtrace` imports or `ddtrace-run` to the app — SSI auto-instruments WITHOUT any code changes.
> - The `admission.datadoghq.com/enabled` pod label (a label, not an annotation) — that's admission controller config injection, not SSI init container injection.

---

**Linux APM install / instrument / onboard** — trigger when the user mentions a single host, VM, EC2 instance, bare-metal, RHEL/Ubuntu/Debian, systemd, or no orchestrator.

**Immediately read** `.claude/skills/dd-apm/linux-ssi/agent-install/SKILL.md` now, then `.claude/skills/dd-apm/linux-ssi/enable-ssi/SKILL.md`, then `.claude/skills/dd-apm/linux-ssi/verify-ssi/SKILL.md` — do not proceed from memory.

> **Do NOT** install the agent via plain `apt-get install datadog-agent` (or yum equivalent) and assume SSI follows — host auto-instrumentation requires the install script with the SSI flags, which the sub-skill walks through.

---

**ECS Fargate, Google Cloud Run, Azure Container Apps, and Azure App Service (Linux)** — trigger when the user mentions, or the repository defines, an Amazon ECS Fargate task/service, Google Cloud Run service or 2nd gen function, Azure Container App, or code-based Azure App Service Linux Web App and wants Datadog APM or no-code-change instrumentation (SSI).

Read `serverless-ssi/SKILL.md` (in this skill's directory) for supported tools (`datadog-ci`, Terraform modules, AWS CDK Construct), compatibility and exclusions, and when to choose manual instrumentation over SSI.

---

**Service rename / service remapping** — trigger when the user mentions renaming a service, collapsing multiple service names, stripping suffixes/prefixes, or cleaning up inferred services.

**Immediately read** `.claude/skills/dd-apm/service-remapping/SKILL.md` now — do not proceed from memory.

> **Do NOT** change `tags.datadoghq.com/service` labels or `DD_SERVICE` env vars to rename a service in Datadog. That requires a rollout and only affects new data. Use a service remapping rule — it rewrites the name at ingestion time with no deployment change.

---

**Data Streams Monitoring (DSM) / queue and pipeline monitoring**: trigger when the user mentions data streams, DSM, consumer or queue lag, pipeline latency, end-to-end latency across queues, or monitoring Kafka / RabbitMQ / SQS / SNS / Kinesis / Pub/Sub flows between services.

**Immediately read** `.claude/skills/dd-apm/enable-dsm/SKILL.md` now. Do not proceed from memory.

> **Do NOT** install a separate DSM agent, package, or library. DSM runs in the Datadog SDK that APM already injected and is enabled with one setting per service. **Do NOT** enable it without first telling the user it is included with APM Pro and Enterprise and billed separately on base APM.

---

### Overlap disambiguation

When a request could plausibly fit more than one entry above, use these tiebreakers:

| Hint | Route to |
|---|---|
| Cluster orchestrator mentioned (EKS/GKE/AKS/kind/K3s/minikube) — even if "just one node" | k8s-ssi, unless OpenTelemetry is mentioned or already in use (next rows) |
| Kubernetes, and the user mentions OpenTelemetry, OTel, OTLP, DDOT, or the OpenTelemetry Operator | OpenTelemetry on Kubernetes |
| The user asks to enable DDOT, OTLP intake, or an OpenTelemetry Collector in the Datadog Agent itself (the Datadog Helm chart's `datadog.otelCollector`, the `DatadogAgent`'s `features.otelCollector`), without mentioning DDOT SDKs or the OpenTelemetry Operator | Not this skill: the DDOT Collector section of `dd-agent-install-kubernetes`. Don't load the k8s-otel sub-skills |
| Kubernetes workloads run Datadog SDKs, and the user asks to "migrate" or "modernize" their APM instrumentation without naming OpenTelemetry or SSI | Ask: DDOT SDKs with OpenTelemetry (OpenTelemetry on Kubernetes, `adapt-otel`, which renames some operations: S-13), or SSI to manage the Datadog SDKs (k8s-ssi) |
| An OpenTelemetry SDK, an OpenTelemetry Collector, or an `Instrumentation` resource is found, and the user asked for Datadog APM without naming SSI or OpenTelemetry | Ask: keep OpenTelemetry (OpenTelemetry on Kubernetes), or move to Datadog-native APM with SSI (k8s-ssi, which requires removing the OpenTelemetry SDK) |
| Docker Compose project (`docker-compose.yml`, `compose.yaml`), no Kubernetes manifests, and OpenTelemetry mentioned or already in use | OpenTelemetry on Docker Compose (`docker-otel`) |
| Containers started with `docker run` or scripts, without a Compose file, and OpenTelemetry | The "Run the OpenTelemetry Collector outside Kubernetes" section of Datadog's guide for coding agents; the `docker-otel` sub-skills cover Docker Compose only |
| OpenTelemetry on a single host, VM, or EC2 instance, with no orchestrator | The "Adapt applications" section of Datadog's guide for coding agents (https://raw.githubusercontent.com/DataDog/opentelemetry-examples/main/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md); there's no host sub-skill for OpenTelemetry yet |
| Mixed cluster: some workloads on OpenTelemetry, others on SSI | k8s-otel for the OpenTelemetry workloads, with the `admission.datadoghq.com/enabled: "false"` pod label; k8s-ssi for the others |
| Single host, VM, or EC2 with no orchestrator | linux-ssi |
| Amazon ECS Fargate, Google Cloud Run (container service or 2nd gen function), Azure Container Apps, or code-based Azure Linux Web App | `serverless-ssi/SKILL.md` (covers SSI and when to prefer manual instrumentation with the same Datadog tools) |
| Amazon ECS on EC2 | Not this skill: `dd-agent-install-ecs` |
| AWS Lambda, 1st gen Cloud Functions, Cloud Run jobs, Azure Functions, Windows or containerized Azure App Service, or Go on these platforms | Not supported by SSI: use `dd-instrument-lambda`, `dd-instrument-cloud-run`, `dd-instrument-azure-serverless`, or `dd-agent-install-ecs` |
| "Several services that should be one" | service-remapping — the sub-skill picks the rule type based on whether the duplicates are real instrumented services or inferred entities (DBs, queues, external APIs) |
| "My service shows under the wrong name" | First check `DD_SERVICE` on the deploy. If correct and the name is still wrong → service-remapping. |
| "Monitor Kafka" / "monitor my queues" | Ask whether they mean broker/cluster health (Kafka Console, an Agent check: https://docs.datadoghq.com/data_streams/kafka/setup/) or message flow between their services (enable-dsm) |
| "Reduce APM volume / cost / noise" | No sub-skill yet. Ask whether the user means sampling (fewer ingested traces) or retention filters (less indexed data) before suggesting commands. |

---

### None of the above

If the request doesn't match any entry above, continue reading the trace-search, service analysis, and metrics content below. If even that doesn't fit, **ask the user to clarify** — do not invent a workflow.

---

## Requirements

Datadog Labs Pup should be installed. See [Setup Pup](https://github.com/datadog-labs/agent-skills/tree/main?tab=readme-ov-file#setup-pup) if not.

## Command Execution Order (Token-Efficient)

For scoped commands, use this order:

1. Check context first (prior outputs, conversation, saved values).
2. If a required value is missing, run a discovery command first.
3. If still ambiguous, ask the user to confirm.
4. Then run the target command.
5. Avoid speculative commands likely to fail.

## Quick Start

```bash
pup auth login
# Confirm env tag with the user first (do not assume production/prod/prd).
pup apm services list --env <env> --from 1h --to now
pup traces search --query "service:api-gateway" --from 1h
```

## Services

### List Services

```bash
pup apm services list --env <env> --from 1h --to now
pup apm services stats --env <env> --from 1h --to now
```

### Service Stats

```bash
pup apm services stats --env <env> --from 1h --to now
```

### Service Map

```bash
# View dependencies
pup apm flow-map --query "service:api-gateway&from=$(($(date +%s)-3600))000&to=$(date +%s)000" --env <env> --limit 10
```

## Traces

### Search Traces

```bash
# By service
pup traces search --query "service:api-gateway" --from 1h

# Errors only
pup traces search --query "service:api-gateway status:error" --from 1h

# Slow traces (>1s)
pup traces search --query "service:api-gateway @duration:>1000ms" --from 1h

# With specific tag
pup traces search --query "service:api-gateway @http.url:/api/users" --from 1h
```

### Trace Detail

```bash
# No direct get command for a single trace ID.
# Use traces search with a narrow query and time window.
pup traces search --query "trace_id:<trace_id>" --from 1h
```

## Key Metrics

| Metric | What It Measures |
|--------|------------------|
| `trace.http.request.hits` | Request count |
| `trace.http.request.duration` | Latency |
| `trace.http.request.errors` | Error count |
| `trace.http.request.apdex` | User satisfaction |

## Service Level Objectives

Link APM to SLOs:

```bash
pup slos create --file slo.json
```

## Common Queries

| Goal | Query |
|------|-------|
| Slowest endpoints | `avg:trace.http.request.duration{*} by {resource_name}` |
| Error rate | `sum:trace.http.request.errors{*} / sum:trace.http.request.hits{*}` |
| Throughput | `sum:trace.http.request.hits{*}.as_rate()` |

## Troubleshooting

| Problem | Fix |
|---------|-----|
| No traces | Check ddtrace installed, DD_TRACE_ENABLED=true |
| Missing service | Verify DD_SERVICE env var |
| Traces not linked | Check trace headers propagated |
| High cardinality | Don't tag with user_id/request_id |

## References/Docs

- [APM Setup](https://docs.datadoghq.com/tracing/)
- [Trace Search](https://docs.datadoghq.com/tracing/trace_explorer/)
