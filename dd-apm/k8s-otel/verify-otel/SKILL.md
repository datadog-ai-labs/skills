---
name: verify-otel
description: Verify DDOT (Datadog OpenTelemetry) end-to-end on Kubernetes after install-otel or adapt-otel - one active DDOT SDK or OpenTelemetry SDK per pod, its effective configuration, receipt of each signal by the OpenTelemetry Collector and in Datadog, and no duplicates. Only use after adapt-otel changes are deployed.
metadata:
  version: "1.2.3"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,apm,kubernetes,opentelemetry,otel,ddot,verification
  alwaysApply: "false"
  tools: kubectl,curl,pup
---

# Verify DDOT on Kubernetes with OpenTelemetry

> **Before doing anything else:** Fully resolve all variables in `## Context to resolve before acting`. Do not begin Step 1 until every variable has a concrete value.

> **Silent failure risk:** a trace in Datadog doesn't prove that metrics and logs arrive, and a healthy OpenTelemetry Collector receiver doesn't prove that it received this workload's data. Verify each enabled signal on its own. A `blocked` or `untested` signal is not a pass.

> **Old data looks like a pass:** for minutes after the rollout, Datadog still shows data from before the change, and the old pods keep sending with their previous SDK while they terminate. Count only data newer than `ROLLOUT_TIME` and from the new pods (`k8s.pod.name`, or `k8s.pod.uid` for a StatefulSet, whose new pod keeps the name of the old one). After a reinstall on the same host, such as a reset local cluster, host tags and Fleet Automation entries can still show the cluster name of the earlier installation for a while: `pup tags get <hostname>` shows the host tags. For the middleware rolled out before the applications, use `MIDDLEWARE_ROLLOUT_TIME` from `adapt-otel`.

## Triggers

Invoke this skill when:
- `adapt-otel` finished and its changes are deployed
- The user asks whether OpenTelemetry, DDOT, or the OpenTelemetry Operator injection works

Do NOT invoke this skill if:
- The changes aren't deployed yet — deploy them first
- The workloads use SSI — use `k8s-ssi/verify-ssi`

---

## The guide

The checks follow `## Verify and report` of Datadog's guide for coding agents, at the revision `adapt-otel` used:

### Claude runs

```bash
GUIDE_REV=c7ecb51e47ddd57478ae10cd7b5e365b08950a47
# The cache of the guide that the other k8s-otel sub-skills share; download it only when missing
GUIDE_DIR="${TMPDIR:-/tmp}/dd-apm-guide-$GUIDE_REV"; mkdir -p "$GUIDE_DIR"
G="$GUIDE_DIR/ADAPT-EXISTING-CONFIG.md"
[ -s "$G" ] || curl -fsSL -o "$G" https://raw.githubusercontent.com/DataDog/opentelemetry-examples/$GUIDE_REV/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot/ADAPT-EXISTING-CONFIG.md
awk -v h="## Verify and report" '/^## /{p=($0==h)} p' "$G"
```

---

## Prerequisites

- [ ] `adapt-otel` is complete, and its changes are deployed
- [ ] The instrumented pods were created after the changes (the OpenTelemetry Operator injects only into new pods)

### Claude runs

```bash
pup --version && pup auth status --site <DD_SITE>
```

ERROR: `pup` not found — `brew tap datadog-labs/pack && brew install datadog-labs/pack/pup`.
ERROR: not authenticated — `pup auth login --site <DD_SITE>` (opens a browser tab for OAuth). Without a browser, use an application key: `export DD_APP_KEY=<your-app-key>`, set by the user in their shell.

---

## Context to resolve before acting

| Variable | How to resolve |
|---|---|
| `APP_NAMESPACE`, `DEPLOYMENT_NAME` | The namespace and the Deployment (or StatefulSet, DaemonSet) of each workload `adapt-otel` changed |
| `SELECTOR` | The pod selector of the Deployment, not an assumed `app` label: `kubectl get deploy <DEPLOYMENT_NAME> -n <APP_NAMESPACE> -o jsonpath='{.spec.selector.matchLabels}'`, written as `key=value,...`. Check that it matches only the application's pods: charts often give the application and its middleware the same `app.kubernetes.io/name`, and only another label, such as `app.kubernetes.io/component`, tells them apart |
| `ROLLOUT_TIME` | Recorded by `adapt-otel` Step 4 when each workload restarted (UTC, RFC 3339): one per workload |
| `NEW_POD_NAME` | The newest running pod of the workload, created after `ROLLOUT_TIME`: the `POD` of Step 1 |
| `SERVICE_NAME` | `OTEL_SERVICE_NAME`, or the `resource.opentelemetry.io/service.name` pod annotation |
| `ENV` | `deployment.environment.name`: `OTEL_RESOURCE_ATTRIBUTES`, the `resource.opentelemetry.io/deployment.environment.name` annotation, or the OpenTelemetry Collector configuration (C-11) |
| `COLLECTOR_NAMESPACE` | The namespace of the `daemon` OpenTelemetry Collector, `opentelemetry-operator-system` with the installer |
| `SIGNALS` | The signals enabled for each workload in `adapt-otel` (traces, metrics, logs, runtime metrics) |
| `DD_SITE`, `K8S_CLUSTER_NAME` | From `adapt-otel` |

---

## Step 1: One SDK is active, with the intended configuration

### Claude runs

```bash
POD=$(kubectl get pod -l <SELECTOR> -n <APP_NAMESPACE> --field-selector=status.phase=Running --sort-by=.metadata.creationTimestamp -o jsonpath='{.items[-1:].metadata.name}')
# Init containers: opentelemetry-auto-instrumentation-<language> with OpenTelemetry Operator injection, none with the SDK of the
# image (S-08); no datadog-lib-* (SSI)
kubectl get pod "$POD" -n <APP_NAMESPACE> -o jsonpath='{.spec.initContainers[*].name}{"\n"}{.spec.initContainers[*].image}{"\n"}'
# Effective environment, with the values that the downward API resolves, which the pod spec only shows as valueFrom.
# It can contain credentials: show only the non-secret variables
kubectl exec "$POD" -n <APP_NAMESPACE> -- env | grep -E '^(OTEL_|DD_)' | grep -vE 'KEY|TOKEN|HEADERS' | sort
# DDOT SDK startup line: in the standard output for Java, Node.js, and Go
kubectl logs "$POD" -n <APP_NAMESPACE> | grep -m1 'DATADOG TRACER CONFIGURATION'
# .NET writes it to a file of the container
kubectl exec "$POD" -n <APP_NAMESPACE> -- sh -c 'grep -h -m1 "DATADOG TRACER CONFIGURATION" /var/log/datadog/dotnet/dotnet-tracer-managed-*.log'
# Python doesn't log it by default: check that the injected or installed package loads, and its version
kubectl exec "$POD" -n <APP_NAMESPACE> -- python -c 'import ddtrace; print(ddtrace.__version__)'
```

For Python, don't use `ddtrace-run --info` to check the export: it shows the service identity, but reports "Writing traces to" the Datadog Agent URL even when the DDOT SDK exports the traces over OTLP (observed with `ddtrace` 4.17.2). Check the OTLP export in Datadog instead (Step 4): the spans of the new pod carry the resource attributes of `OTEL_RESOURCE_ATTRIBUTES`, such as `service.instance.id` and `k8s.pod.name`.

Check:
- the DDOT SDK image or package is the intended one, and exactly one loader is active (no `datadog-lib-*` init container next to `opentelemetry-auto-instrumentation-*`)
- the activation variables of the DDOT SDK are set (rule S-01), with `OTEL_SERVICE_NAME`, the resource attributes, and the OTLP endpoint
- the startup line shows the OTLP export and the service identity (Java, Node.js, Go, .NET), or the injected `ddtrace` loads (Python). The keys of the OTLP export are `"OTEL_TRACES_EXPORTER":"otlp"` for Java, `"otlp_traces_export_enabled":true` for Node.js (`dd-trace` 6.23.0), and `"_dd.sdk.otlp_export":"true"` for Go. The `agent_url` on port 8126 that the line also shows is for the DDOT SDK add-ons, such as Remote Configuration: not a sign that the traces go to the Datadog Agent. The Java line shows `localhost:8126`, no socket, and `"agent_error":true` even when the add-ons use the hostPath socket of the Datadog Agent, and the same line shows when the socket doesn't work: check the add-ons by their data, such as profiles of the new pod in Datadog, and by no `Failed to connect to localhost` errors in its logs, not by the startup line. The `Detected /var/run/datadog/apm.socket` line doesn't prove it either: it shows even when the socket appears after the SDK starts, and the SDK then sends to `localhost:8126`

ERROR: no injection init container, for a workload that the OpenTelemetry Operator instruments (O-05) — none is expected with the SDK of the image (S-08): check its activation variables and its startup line instead. Otherwise, the pod predates the annotation, or the annotation doesn't name the right `Instrumentation`. Restart the workload (with user confirmation) and recheck, then `troubleshoot-otel`.
ERROR: both `datadog-lib-*` and `opentelemetry-auto-instrumentation-*` — SSI also instruments the pod: add the `admission.datadoghq.com/enabled: "false"` pod label (A-04, O-05).
ERROR: no startup line where the language writes it — with the DDOT SDK for Node.js, check the runtime version (Node.js 22 for 6.x); set `DD_TRACE_DEBUG=true` on one pod to see why it didn't load.

---

## Step 2: Generate identifiable traffic, and check that the application works

### Claude runs

```bash
# Skip this step when a load generator already sends traffic, and its pods run without restarts. For a flow with state, such
# as a cart and a checkout, run the repository's load generator or end-to-end scenario, or the same requests from a curl pod
# in the cluster: the curl loop that adapt-otel used for the baseline when the load generator couldn't run
kubectl port-forward deployment/<DEPLOYMENT_NAME> 8099:<APP_PORT> -n <APP_NAMESPACE> &
sleep 2 && for i in $(seq 1 20); do curl -s -o /dev/null http://localhost:8099/<PATH>; done
sleep 60 && kill %1 2>/dev/null
# Errors of each new pod since the rollout, to compare with the baseline that adapt-otel recorded before the change
# The same exclusions as the baseline of adapt-otel Step 1, so that the two counts compare
kubectl logs deployment/<DEPLOYMENT_NAME> -n <APP_NAMESPACE> --since-time=<ROLLOUT_TIME> --all-containers | grep -iE 'error|exception|refused|denied' \
  | grep -vE 'Exception Replay|"level":"(INFO|DEBUG)"| INFO ' | sort | uniq -c | sort -rn | head
```

Check that no pod restarted since the rollout: a `restartCount` above 0 or an `OOMKilled` last state, such as a Java workload whose memory limit doesn't leave room for the DDOT SDK Java agent (`kubectl get pods -n <APP_NAMESPACE> -o custom-columns='NAME:.metadata.name,RESTARTS:.status.containerStatuses[0].restartCount,LAST:.status.containerStatuses[0].lastState.terminated.reason'`).

Drive the flows that reach every service and middleware, not only the entry point: for example, a checkout that writes to a database and publishes to a message broker. Telemetry that arrives doesn't prove that the application works: a producer that a broker refuses still sends its HTTP spans.

ERROR: errors that the baseline didn't have — the change broke the application: go to `troubleshoot-otel`. Errors that the baseline had are pre-existing: report them as such, not as a pass of the application.

---

## Step 3: The OpenTelemetry Collector receives each signal

### Claude runs

```bash
kubectl get pods -n <COLLECTOR_NAMESPACE>
kubectl logs -n <COLLECTOR_NAMESPACE> -l app.kubernetes.io/component=opentelemetry-collector --tail=200 | grep -iE 'error|refused|dropped' | head -20
```

Then in Datadog, the **OpenTelemetry Collector** dashboard shows accepted and sent telemetry with no refused or failed data.

The raw OTLP that the SDK sends, for example its semantic convention attributes, can only be checked here: Datadog renames some attributes at intake, so the spans in Datadog show `http.status_code` and `http.method` even when the SDK sends `http.response.status_code` and `http.request.method`. To check it, add a `debug` exporter with `verbosity: detailed` to the traces pipeline of the `daemon` OpenTelemetry Collector temporarily, only with user approval, read its output with `kubectl logs`, and remove it after the check, with a `helm upgrade` without the overlay. Without it, record the semantic conventions as `untested`, not as failed. An overlay for the OpenTelemetry Kube Stack Helm chart, passed as a second `-f` after the values of the release:

```yaml
# Helm replaces lists: copy the receivers, processors, and exporters of the traces pipeline from the rendered
# OpenTelemetryCollector (kubectl get opentelemetrycollector <RELEASE>-daemon -n <COLLECTOR_NAMESPACE> -o json), and add debug
collectors:
  daemon:
    config:
      exporters:
        debug:
          verbosity: detailed
      service:
        pipelines:
          traces:
            receivers: [<EXISTING_RECEIVERS>]
            processors: [<EXISTING_PROCESSORS>]
            exporters: [<EXISTING_EXPORTERS>, debug]
```

ERROR: export errors in the OpenTelemetry Collector logs — go to `troubleshoot-otel`.

---

## Step 4: Datadog receives each signal

### Claude runs

```bash
export DD_SITE=<DD_SITE>
# Traces since the rollout, per service
pup traces search --query "env:<ENV> service:<SERVICE_NAME>" --from <ROLLOUT_TIME> --limit 50 \
  | jq -r '.data[]?.attributes | "\(.service) \(.operation_name) \(.custom.otel.library.name // "-")"' | sort | uniq -c
# The cluster name of the spans: the k8s.cluster.name resource attribute (C-10), not only the kube_cluster_name tag, which
# the Datadog Agent's host tags or the DDOT Collector's infraattributes add even when the attribute is missing. 0 spans: the
# OpenTelemetry Collector doesn't add it, such as with the chart's clusterName instead of resourceAttributes.k8s.cluster.name
pup traces search --query "env:<ENV> service:<SERVICE_NAME> @k8s.cluster.name:<K8S_CLUSTER_NAME>" --from <ROLLOUT_TIME> --limit 5 | jq '.data | length'
# APM trace metrics of the Datadog connector: trace.<Datadog APM operation name of the entry span>.hits, so find the Datadog APM operation names of the
# server spans first, with the traces search above, for example servlet.request and netty.request in Java, http.server.request in Go,
# Node.js, Python, and .NET: the services of one application in several languages have different trace metrics (S-13)
pup metrics query --query "sum:trace.<OPERATION_NAME>.hits{env:<ENV>,kube_cluster_name:<K8S_CLUSTER_NAME>} by {service}.as_count()" --from 10m | jq -r '.data.series[]?.expression'
# To check the correlation, start from a span: take the trace_id of a span that the traces search returned, and search the
# logs for it (trace_id:<TRACE_ID>). The other direction, from a log's trace_id to the traces search, often finds nothing:
# only the indexed spans are searchable
# Logs of the new pods: the trace correlation is the reserved trace_id of the log, outside .attributes.
# --storage indexes: without it, pup can print a Flex storage notice before the JSON, which breaks jq.
# The pod is the pod_name tag when the Datadog Agent tails the logs, and the @k8s.pod.name attribute when the daemon
# OpenTelemetry Collector does: the query matches both
pup logs search --storage indexes --query "env:<ENV> service:<SERVICE_NAME> (pod_name:<NEW_POD_NAME> OR @k8s.pod.name:<NEW_POD_NAME>)" --from <ROLLOUT_TIME> --limit 200 \
  | jq -r '[.data[]?.attributes] | "\(length) logs, \(map(select(.trace_id != null)) | length) with a trace_id"'
# Runtime metrics, when enabled (S-07), such as jvm.memory.used, dotnet.process.memory.working_set, nodejs.eventloop.delay.p50,
# v8js.memory.heap.used, go.goroutine.count, or runtime.python.mem.rss. Group by pod_name: Datadog maps the
# k8s.pod.name resource attribute of OTLP metrics to the pod_name tag, as the Datadog Agent tags DogStatsD data, so
# `by {k8s.pod.name}` returns N/A for both. A series of the new pod proves that its runtime metrics arrive
# Scoped to the environment and the cluster: other clusters of the organization can report the same service names
pup metrics query --query "avg:<RUNTIME_METRIC>{service:<SERVICE_NAME>,env:<ENV>,kube_cluster_name:<K8S_CLUSTER_NAME>} by {pod_name}" --from 10m | jq -r '.data.series[]?.scope'
# Continuous Profiler, when enabled: the service has profiles since the old pod stopped. Not per pod: the Profiles view of
# Datadog, filtered on pod_name:<NEW_POD_NAME>, shows the new pod's. pup profiling profiles list can need an enrollment
pup profiling services list --query "env:<ENV> service:<SERVICE_NAME>" --from 10m
```

The Logs Search API allows 10 requests per 10 seconds: pause between the queries of several services. Check `service`, `env`, and `version` on each signal. For runtime metrics, the name tells the transport for most languages, not the tags: OpenTelemetry names such as `jvm.memory.used`, `v8js.memory.heap.used`, and, for Go, `go.goroutine.count` came over OTLP, and `runtime.python.*`, `runtime.dotnet.*`, and `runtime.go.*` through DogStatsD. The DDOT SDK for Go sends its runtime metrics over OTLP only when the application imports `ddtrace/opentelemetry/metric`, and through DogStatsD otherwise, with no warning, also with Orchestrion (S-07). Keep the query on the default native telemetry, not the combined telemetry source, which can add the equivalent series of the other transport, such as `runtime.go.metrics.sched_goroutines.goroutines` for `go.goroutine.count` ([Telemetry Source](https://docs.datadoghq.com/dashboards/functions/telemetry_source/)): only a native `go.goroutine.count` series proves the import works. DogStatsD series can have no pod tag (`pod_name:N/A`, observed with `runtime.python.*` of `ddtrace` 4.17.2), before and after the change: compare with the same query before `ROLLOUT_TIME`, and count the series after the old pod terminated as the new pod's, or restore origin detection with the `DD_ENTITY_ID` and `DD_EXTERNAL_ENV` variables of S-08. With no OpenTelemetry Collector before the rollout, also compare the `host` tag of the OTLP metrics with the Datadog Agent's, for the `datadog.host.name` decision of `adapt-otel`. For the semantic convention attributes, see Step 3: Datadog's view of a span doesn't show what the SDK sent. Logs without a `trace_id` are expected when the application logs outside a request, or in plain text: the DDOT SDKs add the trace IDs to JSON logs.

Also check, from the same queries:
- **The spans that the application creates with the OpenTelemetry API** arrive: its custom spans, and the upstream instrumentation libraries that it wires itself, with their `otel.library.name`, such as `nestjs-otel`. The DDOT SDK also activates the OpenTelemetry API spans of the libraries the application uses, such as the many `internal` spans of the Kiota clients in Java: not duplicates, but more spans than before, to tell the user. When only the DDOT SDK's own instrumentation shows (`dd-trace-js`), the SDK doesn't register that API: for Node.js, the application must register the `TracerProvider` of the DDOT SDK (S-01). Otherwise these spans, and the trace IDs that a logger reads from the active span, are no-ops.
- **The middleware's telemetry shows under its own service:** group the logs of the middleware pods by `k8s.pod.name` and `service`. A database or a broker under the application's service lacks its `resource.opentelemetry.io/service.name` annotation (C-03).

ERROR: the service is missing — wait a few minutes and send traffic again; then `troubleshoot-otel`.
ERROR: traces arrive but not metrics or logs — check that signal's exporter and protocol (S-03), then `troubleshoot-otel`.

---

## Step 5: No duplicates

- One trace tree per request: group the spans of the service by `operation_name` and `@otel.library.name` in Datadog. As many `http.client.request` spans as `okhttp.request` spans in a Java service means an upstream OpenTelemetry library and the DDOT SDK both instrument OkHttp.
- One server span per request and Datadog APM operation name: two `server` spans of one service with the same Datadog APM operation name for the same request, even from different components, such as two `http.server.request` spans from `net/http` and `gin-gonic/gin` in Go with Orchestrion's `all/v2`, count each request twice in the same APM trace metric. Server spans with different Datadog APM operation names are expected in Java: the DDOT SDK Java agent creates `servlet.request` and `spring.handler`, or `netty.request` and a controller span, for each request, each with its own trace metric. Known exception, from S-13: in Next.js, the spans of the `http` and `next` components (`web.request` and `next.request` under the Datadog SDK) both become `http.server.request`, so its trace metric counts each request twice. Report it as expected, with S-13's workaround for the user: filter the trace metric on the resource names of one of the two spans.
- The signatures of the upstream libraries that duplicate the DDOT SDK Java agent: a child `http.client.request` span without a component under each `okhttp.request` span (`OkHttpTelemetry`), and a sibling `http.client.request` span, such as `POST /`, next to each `aws.http` span (the AWS SDK instrumentation).
- One copy of each log line (S-10): not both OTLP logs and the Datadog Agent or the `daemon` OpenTelemetry Collector tailing the same pod logs. Check it for the path of each workload's logs: when the `daemon` OpenTelemetry Collector tails them (`file_log`), the second query below; when the Datadog Agent tails them, such as at level 1 of C-14 for APM only, the OTLP logs of the service (`@otel.scope.name:*`) must be none while the SDK's OTLP logs are off (`DD_LOGS_OTEL_ENABLED` not `true`): the second query would match every log the Datadog Agent tails, and prove nothing. The DDOT SDKs for Java and Go run with `DD_LOGS_OTEL_ENABLED=true` (S-01), and export only the logs that the application emits with the OpenTelemetry Logs API: they don't capture Log4j 2, Logback, `java.util.logging`, or Go's logging libraries, so their OTLP logs aren't copies of the tailed lines. For them, expect OTLP logs only when the application uses the OpenTelemetry Logs API, and count a duplicate only when the same line arrives both over OTLP and tailed. Python and .NET also export the `logging` module and `ILogger` logs over OTLP, which duplicates tailed standard output: there, expect `DD_LOGS_OTEL_ENABLED=false`.
- No metric series reported by both the OpenTelemetry Collectors and the Datadog Agent (A-01), for example `container.cpu.usage` of one container from the Datadog Agent's core checks and from the `kubeletstats` receiver. A-01 covers the Datadog Agent's features, not its `container` and `kubelet` core checks: report a duplicate from these as `blocked` by the guide, with the metric names. Datadog merges the series of the same name and tags, so the query of the metric doesn't show the two sources: compare the checks that `agent status` lists in the Datadog Agent pod, and their metric samples, with the receivers of the OpenTelemetry Collectors, and report what overlaps.
- Log lines longer than 16 KB, such as JSON stack traces, can arrive split in several logs, unparsed and without the trace ID, with the Docker container runtime: record it, not as a duplicate.

### Claude runs

```bash
# Client spans of the service by Datadog APM operation name and instrumentation library: two libraries for one kind of call means two instrumentations
DD_SITE=<DD_SITE> pup traces search --query "env:<ENV> service:<SERVICE_NAME> @span.kind:client" --from <ROLLOUT_TIME> --limit 200 \
  | jq -r '.data[]?.attributes | "\(.operation_name) \(.custom.otel.library.name // "-")"' | sort | uniq -c
# When the Datadog Agent tails the pod logs: the OTLP logs of the service, none expected while the SDK's OTLP logs are off
# (Java and Go: only the logs of the OpenTelemetry Logs API, when the application uses it)
DD_SITE=<DD_SITE> pup logs search --storage indexes --query "env:<ENV> service:<SERVICE_NAME> @otel.scope.name:*" --from <ROLLOUT_TIME> --limit 50 \
  | jq -r '[.data[]?] | "\(length) OTLP logs"'
# When the daemon OpenTelemetry Collector tails them (file_log): the same message and timestamp, through file_log and through OTLP (scope other than filelogreceiver)
DD_SITE=<DD_SITE> pup logs search --storage indexes --query "env:<ENV> service:<SERVICE_NAME> -@otel.scope.name:*filelogreceiver" --from <ROLLOUT_TIME> --limit 200 \
  | jq -r '.data[]?.attributes | "\(.attributes.k8s.pod.name // "?") \(.attributes.otel.scope.name // "?")"' | sort | uniq -c
```

Logs over OTLP from a pod created before `ROLLOUT_TIME` come from the previous SDK while the pod terminates: not a duplicate of the new setup.

Before calling two client spans a duplicate, look at their parent and their `component`: one trace (`pup traces search --query "trace_id:<TRACE_ID>"`, with the trace ID of a span that a search returned: the search only finds the indexed spans) shows whether they describe the same call. For example, the DDOT SDK for Node.js adds `net` and `dns` child spans under each `fetch` span, all three `client` spans; the `net` and `dns` ones take the `client.request` Datadog APM operation name, next to `http.client.request` for the `fetch` span. An `http` span with a `fetch` child for each outgoing call, such as from Next.js, is the `fetch` implementation of Node.js calling `http`: compare the counts with the same query before `ROLLOUT_TIME`, and report the pair as pre-existing when the Datadog SDK produced it too. Two spans of the same `component` for the same call are a duplicate.

---

## Step 6: Platform data

### Claude runs

```bash
# The Kubernetes events in Datadog Event Management, which the Datadog Agent collects (OTEL-3509): restarts and rollouts
# since the rollout produce some. Scoped to the namespaces of the changed workloads and of the OpenTelemetry Collector:
# a looping system job, such as a k3s helm-install job in kube-system, can fill the whole page otherwise
DD_SITE=<DD_SITE> pup events search --query "source:kubernetes kube_cluster_name:<K8S_CLUSTER_NAME> kube_namespace:(<APP_NAMESPACE> OR <COLLECTOR_NAMESPACE>)" --from <ROLLOUT_TIME> --limit 20 \
  | jq -r '.data[]?.attributes.attributes.title // empty' | head
DD_SITE=<DD_SITE> pup fleet agents list --filter "cluster_name:<K8S_CLUSTER_NAME>" \
  | jq -c '.data[]?.attributes | {hostname, agent_version, otel_collector_distributions, otel_collector_deployment_types}'
```

Fleet Automation lists one entry per node, with the OpenTelemetry Collectors of the node as attributes: `Datadog OpenTelemetry Collector` in `otel_collector_distributions`, and their deployment types, such as `daemonset`, in `otel_collector_deployment_types`. The entry can show only one of the OpenTelemetry Collectors of the node at a time, for example `gateway` for the `cluster` OpenTelemetry Collector and later `daemonset`. Entries of the OpenTelemetry Collectors replaced by the rollout can stay listed for a while. The entry is keyed on the hostname: after a reinstall on the same host, it can keep the `cluster_name` of the earlier installation. A setup with no Datadog Agent is valid.

---

## Done

Exit when, for each workload, ALL of the following are recorded:
- [ ] Step 1: one active SDK, the intended configuration, and the startup line
- [ ] Step 2: no new errors in the application logs compared with the baseline, and the pre-existing ones listed
- [ ] Steps 3 and 4: each enabled signal received by the OpenTelemetry Collector and in Datadog since `ROLLOUT_TIME`, from the new pods, with `service`, `env`, and `version`, or marked `failed`, `blocked`, or `untested` with the reason
- [ ] Step 5: no duplicate spans, log lines, or metric series
- [ ] The traffic pod of `adapt-otel` deleted, and the load generator's replicas restored, when `adapt-otel` substituted it

If any check fails, go to `.claude/skills/dd-apm/k8s-otel/troubleshoot-otel/SKILL.md`.

When all checks are recorded, offer to generate the onboarding report with `.claude/skills/dd-apm/k8s-otel/onboarding-summary-otel/SKILL.md`. If the user declines, tell them that they can run `onboarding-summary-otel` later.

---

## Security constraints

- Never write a raw API key into any file or chat message
- Redact headers and credentials from the environment and logs you show or keep: drop the `status` of `DatadogAgent` resources, which holds the Cluster Agent token, before saving them
- Never run `kubectl delete`, restart a workload, or change a pipeline without user confirmation
