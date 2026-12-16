---
name: troubleshoot-otel
description: Troubleshoot DDOT (Datadog OpenTelemetry) on Kubernetes when verify-otel fails - SDK not injected or not loaded, two SDKs in one pod, OTLP endpoint unreachable, a signal missing in Datadog, wrong service identity, duplicates, or a known gap of Datadog's guide for coding agents. Hypothesis-driven, read-only first.
metadata:
  version: "1.0.2"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,apm,kubernetes,opentelemetry,otel,ddot,troubleshooting
  alwaysApply: "false"
  tools: kubectl,curl,pup
---

# Troubleshoot DDOT on Kubernetes with OpenTelemetry

> **Before doing anything else:** Fully resolve all variables in `## Context to resolve before acting`, then state your ranked hypotheses before running checks.

## Triggers

Invoke this skill when:
- A check of `verify-otel` failed
- The user reports missing traces, metrics, or logs from workloads instrumented with DDOT SDKs or OpenTelemetry SDKs on Kubernetes

Do NOT invoke this skill if:
- The workloads use SSI — use `k8s-ssi/troubleshoot-ssi`

---

## Context to resolve before acting

| Variable | How to resolve |
|---|---|
| `FAILED_CHECK` | The step of `verify-otel` that failed, and its output |
| `APP_NAMESPACE`, `DEPLOYMENT_NAME`, `SELECTOR`, `SERVICE_NAME`, `ENV`, `ROLLOUT_TIME` | From `verify-otel` |
| `COLLECTOR_NAMESPACE`, `OTLP_ENDPOINT_HOST` | From `adapt-otel`: the `daemon` OpenTelemetry Collector Service, or `OTEL_EXPORTER_OTLP_ENDPOINT` of the pod |
| `DD_SITE` | From `adapt-otel` |

Load `## Known gaps` of the guide at the pinned revision; a failure that matches a known gap is `blocked`, not a bug to work around:

### Claude runs

```bash
GUIDE_REV=c7ecb51e47ddd57478ae10cd7b5e365b08950a47
# The cache of the guide that the other k8s-otel sub-skills share; download it only when missing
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
| No `opentelemetry-auto-instrumentation-*` init container | The pod predates the annotation; the annotation names no or the wrong `Instrumentation`; the OpenTelemetry Operator webhook isn't running | `kubectl get pod -o jsonpath='{.metadata.annotations}'`, `kubectl get instrumentations -A`, `kubectl logs` of the OpenTelemetry Operator | O-05 |
| Init container present, no `DATADOG TRACER CONFIGURATION` line | The SDK didn't load: unsupported runtime (DDOT SDK for Node.js 6.x needs Node.js 22), a second loader, an image without the expected shell or libc | `DD_TRACE_DEBUG=true` on one pod, then look for `Found incompatible runtime` | — |
| Pods restart, or `OOMKilled`, after the injection | The SDK's memory overhead, such as the non-heap memory of the DDOT SDK Java agent, on top of a heap sized for the old limit | `kubectl describe pod`: the last state and the memory limit; the heap settings, such as `-XX:MaxRAMPercentage` | — |
| `datadog-lib-*` and `opentelemetry-auto-instrumentation-*` in one pod | SSI and the OpenTelemetry Operator both instrument it | Pod labels: `admission.datadoghq.com/enabled: "false"` missing, or set as an annotation | A-04, O-05 |
| Two Java agents, or the Java agent bundled in the image plus injection | Duplicate activation | `JAVA_TOOL_OPTIONS` and the startup command: `kubectl exec ... -- cat /proc/1/cmdline` | S-09 |
| OTLP check returns `000` | Wrong endpoint host or port, a NetworkPolicy, or the OpenTelemetry Collector isn't deployed | The OTLP check of `adapt-otel` Step 4, `kubectl get svc,networkpolicy -n <COLLECTOR_NAMESPACE>` | C-13, S-12 |
| Traces arrive, metrics or logs don't | Protocol mismatch (some SDKs export metrics or logs over gRPC by default), the signal isn't enabled, cumulative metrics | `OTEL_EXPORTER_OTLP_*PROTOCOL`, `OTEL_METRICS_EXPORTER`, `OTEL_LOGS_EXPORTER`, `OTEL_EXPORTER_OTLP_METRICS_TEMPORALITY_PREFERENCE` | S-03, S-04, C-06 |
| No APM trace metrics (hits, errors, latency) | No Datadog connector, or sampling before it | The traces pipeline of the OpenTelemetry Collector | C-02 |
| Wrong or missing `service`, `env`, `version` | Unified Service Tagging and OpenTelemetry identity disagree; `deployment.environment.name` not set | `OTEL_SERVICE_NAME`, `OTEL_RESOURCE_ATTRIBUTES`, `tags.datadoghq.com/*` labels, `DD_*` variables | S-11, C-11, C-03 |
| Spans or logs not linked to Kubernetes or hosts | Missing resource attributes (`k8s.pod.name`, `k8s.cluster.name`), different cluster names | The `k8sattributes` and `resource` processors | C-03, C-10, A-06 |
| Spans sent to the Datadog Agent's OTLP endpoint have no pod tags, such as `pod_name` | The telemetry has neither `container.id` nor `k8s.pod.uid` with `k8s.container.name`: the Datadog Agent never associates it through the IP address of the connection; or it went to the Datadog Agent of another node, which doesn't know the pod | `OTEL_RESOURCE_ATTRIBUTES` of the pod (`kubectl exec ... -- env`), and the OTLP endpoint: the node IP from `status.hostIP` | S-12, S-08 |
| Two client spans per call | An upstream OpenTelemetry instrumentation library and the DDOT SDK instrument the same library | Group spans by `operation_name` and `@otel.library.name` | `## Adapt applications`, step 1 |
| Each log line twice | OTLP logs and the Datadog Agent both collect them | `DD_LOGS_OTEL_ENABLED`, `OTEL_LOGS_EXPORTER`, the Datadog Agent's log collection | S-10 |
| Duplicates or old attributes just after the rollout | The old pods keep sending with their previous SDK while they terminate | The `k8s.pod.name` of the data: compare with the pods created after `ROLLOUT_TIME` | — |
| Kubernetes metrics twice | The Datadog Agent and the OpenTelemetry Collectors both collect them | The `DatadogAgent` features, and the Datadog Agent's `container`, `kubelet`, and `docker` core checks, which A-01 doesn't cover: `kubectl exec <Datadog Agent pod> -n datadog -c agent -- agent status` | A-01 |
| Live Debugger, Dynamic Instrumentation, the Continuous Profiler, or Data Streams Monitoring don't work | No Datadog Agent for the add-ons, or the SDK can't reach it | `DD_AGENT_HOST`, TCP 8126 from the pod | S-02, A-03 |

### Claude runs

```bash
# OpenTelemetry Operator and its webhook
kubectl get pods -n <COLLECTOR_NAMESPACE> -l app.kubernetes.io/name=opentelemetry-operator
kubectl logs -n <COLLECTOR_NAMESPACE> -l app.kubernetes.io/name=opentelemetry-operator --tail=100 | grep -iE 'error|instrumentation'
# OpenTelemetry Collector export errors
kubectl logs -n <COLLECTOR_NAMESPACE> -l app.kubernetes.io/component=opentelemetry-collector --tail=300 | grep -iE 'error|refused|dropped|429|403'
```

ERROR: `403` from the Datadog exporter — the API key in the Secret is wrong or for another site: ask the user to fix the Secret; never print the key.

---

## Remediation

- Propose the fix as a change in the repository, with the rule ID, and apply it only with the user's approval, as in `adapt-otel` Step 3.
- A failure that matches `## Known gaps` is `blocked`: report it with its issue link, and keep the workload's previous path for that signal.
- After the fix is deployed, go back to `.claude/skills/dd-apm/k8s-otel/verify-otel/SKILL.md`.

---

## Done

Exit when every failed check of `verify-otel` passes after a fix, or is reported as `blocked` with the gap or the owner. Then offer to generate the onboarding report with `.claude/skills/dd-apm/k8s-otel/onboarding-summary-otel/SKILL.md`; if the user declines, tell them that they can run it later.

---

## Security constraints

- Never write a raw API key into any file or chat message, and never print a Secret
- Read-only until the user approves a fix; never run `kubectl delete` or restart a workload without user confirmation
