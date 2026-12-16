---
name: adapt-otel
description: Adapt an existing Kubernetes setup to DDOT (Datadog OpenTelemetry) - applications with no instrumentation, upstream OpenTelemetry SDKs, Datadog SDKs, or a mix, and existing OpenTelemetry Collectors, OpenTelemetry Operator, or Datadog Agent - by inventorying it read-only, auditing it against the rules of Datadog's guide for coding agents, and preparing the changes in Git. Keeps the OpenTelemetry instrumentation in place. Only use when the dd-apm router selected the OpenTelemetry on Kubernetes path.
metadata:
  version: "1.2.2"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,apm,kubernetes,opentelemetry,otel,ddot,migration,opentelemetry-operator,opentelemetry-collector
  alwaysApply: "false"
  tools: kubectl,helm,curl,git,pup
---

# Adapt a Kubernetes setup to DDOT with OpenTelemetry

> **Before doing anything else:** Fully resolve all variables in `## Context to resolve before acting`. Do not begin Step 1 until every variable has a concrete value.

> **Common wrong approaches that LOOK like they work but silently fail:**
> - Removing the OpenTelemetry API calls or the OpenTelemetry instrumentation of the application — keep them: DDOT SDKs implement the OpenTelemetry API.
> - Reinstalling the OpenTelemetry Collectors, the OpenTelemetry Operator, or the Datadog Agent with the installer — adapt the installed ones; the installer stops on an existing operator.
> - Switching a workload to OTLP before checking that the OTLP endpoint answers from its namespace — its telemetry is dropped with no error in the application.
> - Leaving SSI enabled for the workloads that the OpenTelemetry Operator instruments — each of their pods needs the `admission.datadoghq.com/enabled: "false"` label (a label, not an annotation, with the value in quotes), or it gets two SDKs (A-04, O-05).
> - Setting a Helm list value (pipeline `receivers`/`processors`/`exporters`, `env`) with only the new items — Helm replaces lists: repeat the existing items.

## Triggers

Invoke this skill when:
- The `dd-apm` router selected **OpenTelemetry on Kubernetes**, and the cluster or the repository already has an OpenTelemetry Collector, the OpenTelemetry Operator, a Datadog Agent, or instrumented applications
- `install-otel` finished, and the applications need instrumentation
- The user asks to migrate workloads from upstream OpenTelemetry SDKs or from Datadog SDKs to DDOT SDKs

Do NOT invoke this skill if:
- The cluster runs neither an OpenTelemetry Collector, the OpenTelemetry Operator, nor a Datadog Agent, and none of them is to be reused: run `install-otel` first
- The user chose Datadog-native APM with SSI: use `k8s-ssi`

---

## The guide

This skill applies the rules of Datadog's guide for coding agents, at a pinned revision. Each rule has an ID (`C-xx` OpenTelemetry Collector, `O-xx` OpenTelemetry Operator, `S-xx` DDOT SDKs, `A-xx` Datadog Agent and Datadog Operator), a requirement, a fix, and conflicts. **Load only the sections and rules of the components you found**, not the whole 250 KB guide.

### Claude runs

```bash
GUIDE_REV=c7ecb51e47ddd57478ae10cd7b5e365b08950a47
GUIDE_BASE=https://raw.githubusercontent.com/DataDog/opentelemetry-examples/$GUIDE_REV/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot
# One cache per guide revision, shared by the k8s-otel sub-skills: download only what is missing
GUIDE_DIR="${TMPDIR:-/tmp}/dd-apm-guide-$GUIDE_REV"; mkdir -p "$GUIDE_DIR"
for f in ADAPT-EXISTING-CONFIG.md values.yaml datadog-agent.yaml; do [ -s "$GUIDE_DIR/$f" ] || curl -fsSL -o "$GUIDE_DIR/$f" "$GUIDE_BASE/$f"; done
# The installer is one level up: ddot/install is a deprecated wrapper that pins no chart version. Cached as
# kube-stack-install: an `install` file in this cache can be that wrapper, left by an earlier version of this skill
KUBE_STACK_BASE=${GUIDE_BASE%/ddot}
[ -s "$GUIDE_DIR/kube-stack-install" ] || curl -fsSL -o "$GUIDE_DIR/kube-stack-install" "$KUBE_STACK_BASE/install"
G="$GUIDE_DIR/ADAPT-EXISTING-CONFIG.md"
```

Extract what a step needs:

```bash
# A level-2 section, for example "## Adapt applications" or "## Known gaps"
awk -v h="## Adapt applications" '/^## /{p=($0==h)} p' "$G"
# The introduction of a rule section, before its first rule
awk -v h="## OpenTelemetry Collector rules" '/^## /{p=($0==h)} /^### /{if(p)exit} p' "$G"
# One rule, by ID
awk -v id="C-03" '/^## /{p=0} /^### [A-Z]-[0-9][0-9]:/{p=(index($0,"### " id ":")==1)} p' "$G"
# The requirement, recommendation, and conflicts lines of rules, for the audit of Step 2: much smaller than whole rules.
# Also keeps the first line of each nested bullet, and lists the other bullets of the rule as "(also)" lines, such as
# "**Node.js: register the TracerProvider of the DDOT SDK.**" in S-01: load the whole rule when one applies.
# A requirement given as a YAML or code block, such as A-03's, prints "(code block: load the whole rule)"
for id in C-01 C-02 C-03; do
  awk -v id="$id" '/^## /{p=0} /^### [A-Z]-[0-9][0-9]:/{p=(index($0,"### " id ":")==1)} p' "$G" \
    | awk '/^```/{c=!c; next} c{next}
      /^### /{print; next}
      /^- \*\*(Requirement|Recommendation|Recommended|Conflicts)/{q=1; t=1; print; next}
      /^- \*\*/{q=0; t=0; if ($0 !~ /^- \*\*(Why|Fix|Docs)/) print "  (also) " $0; next}
      /^[^ ]/{q=0; t=0; next}
      q && /^ +```/{if (!b) print "  (code block: load the whole rule)"; b=!b; next}
      b{next}
      /^$/{t=0; next}
      q && /^  - \*\*/{t=1; print; next}
      q && /^  - /{t=0; next}
      q && t'
done
# The link targets that a section uses ([text][ref])
grep -E '^\[[^]]+\]: ' "$G"
```

Relative links resolve against `$GUIDE_BASE`: `values.yaml` and `datadog-agent.yaml` (downloaded above) are the reference configuration. Read image versions from them, never from prose.

| Section | Rules | Load when |
|---|---|---|
| `## Instructions for coding agents` | — | Always, Step 1 |
| `## Adapt applications` | — | Always, for each application |
| `## OpenTelemetry Collector rules` | C-01 to C-14 (there's no C-05) | An OpenTelemetry Collector exists, or one is added (C-14) |
| `## OpenTelemetry Operator and \`Instrumentation\` rules` | O-01 to O-06 | The OpenTelemetry Operator or an `Instrumentation` exists, or the user wants injection |
| `## DDOT SDK environment rules` | S-01 to S-13 | Always, for the workloads; S-08 without the OpenTelemetry Operator, S-09 for a Java agent bundled in the image, S-12 for OTLP to the Datadog Agent, S-13 from Datadog SDKs |
| `## Datadog Agent and Datadog Operator rules` | A-01 to A-06 | A Datadog Agent, a Datadog Operator, or the `datadog` Helm chart exists |
| `## Known gaps` | — | Always, Step 3 |

---

## Context to resolve before acting

Do not ask the user for information you can find yourself.

| Variable | How to resolve |
|---|---|
| `CLUSTER_ACCESS` | `kubectl config current-context` succeeds and `kubectl get ns` works: `yes`; otherwise `no`. Confirm the context with the user before reading the cluster |
| `APPLICATIONS` | The services of the repository: Dockerfiles, dependency manifests, Kubernetes manifests, Helm charts, Kustomize overlays |
| `COMPONENT_OWNERS` | For each component found in Step 1, the repository that deploys it: this one, an Argo CD `Application` or Flux source, or another team's (ask) |
| `DD_SITE` | An existing Datadog configuration (`spec.global.site`, `datadog.site`, `DD_SITE`), or ask |
| `K8S_CLUSTER_NAME` | `spec.global.clusterName` of the `DatadogAgent`, `datadog.clusterName`, the OpenTelemetry Collector's `k8s.cluster.name`, or ask (C-10, A-06) |
| `DEPLOY_TOOLS` | The tools the repository deploys with, such as `helmfile`, `kustomize`, or `skaffold`, and their pinned versions (`.mise.toml`, `.tool-versions`, CI files): check that each is installed (`command -v`), or ask the user to install it, before Step 3. A different version than the pinned one only matters when a command of the repository fails with it: record it |

When the repository and the cluster give different values, such as a `DatadogAgent` manifest with `datadoghq.com` and a cluster whose `DatadogAgent` has `datadoghq.eu`, use the cluster's running values, and report the drift in the inventory.

---

## Step 1: Inventory, read-only

Load `## Instructions for coding agents` and `### 1. Inspect the existing setup` of `## Adapt applications`. Change nothing in this step, except the substitution of the load generator below, with its own confirmation.

**In the repository**, for each application: runtime and version, image build, SDK packages and resolved versions, activation (Java agent, `--require`, CLR profiler, Orchestrion, `ddtrace-run`), code that registers a `TracerProvider`, `MeterProvider`, or `LoggerProvider`, every `OTEL_*` and `DD_*` setting, destinations, and upstream OpenTelemetry instrumentation libraries wired in code. Then the Kubernetes components: OpenTelemetry Collector configurations, `Instrumentation` and `OpenTelemetryCollector` custom resources, `instrumentation.opentelemetry.io/*` annotations, `DatadogAgent` custom resources, `datadog` and `datadog-operator` Helm values.

**In the cluster**, when `CLUSTER_ACCESS` is `yes`:

### Claude runs

```bash
# One command per type: a combined `kubectl get a,b,c` fails as a whole when one type doesn't exist, and hides the others
for type in datadogagents opentelemetrycollectors instrumentations; do kubectl get "$type" --all-namespaces; done
helm list --all-namespaces
# Installed with the OpenTelemetry Kube Stack DDOT installer: its options, including DD_INSTALL_FLOW (upstream or ddot)
kubectl get configmap opentelemetry-kube-stack-install-options -n opentelemetry-operator-system -o jsonpath='{.data}' 2>/dev/null
kubectl get daemonsets,deployments --all-namespaces \
  -o custom-columns='NS:.metadata.namespace,NAME:.metadata.name,IMAGES:.spec.template.spec.containers[*].image'
kubectl get applications.argoproj.io --all-namespaces 2>/dev/null
kubectl get kustomizations.kustomize.toolkit.fluxcd.io,helmreleases.helm.toolkit.fluxcd.io --all-namespaces 2>/dev/null
```

Also record, for the audit and the rollout:
- **The middleware** that the charts or the cluster run next to the applications, such as databases, message brokers, and caches: its `app.kubernetes.io/name` label, often the one of the application, from which the OpenTelemetry Collector derives `service.name`, so that its logs show under the application's service (C-03); and its storage, `emptyDir`, in memory, or a PersistentVolumeClaim (Step 4).
- **The existing metrics**: `prometheus.io/scrape` pod annotations, and what scrapes them today, if anything (C-12).
- **Where the environment-specific values are set**: the environment (`DD_ENV`, `tags.datadoghq.com/env`, `env:` in `DD_TAGS`, `deployment.environment.name` in `OTEL_RESOURCE_ATTRIBUTES` or a `resource.opentelemetry.io/*` annotation) and the cluster name (`k8s.cluster.name`), for each workload, the OpenTelemetry Collectors (`resourceAttributes`, `resource` processors), and the Datadog Agent (`spec.global.tags`, `spec.global.clusterName`). Record, for each value, whether the workloads get it and how: a literal in the manifest, or the deployment tooling, which renders a value per environment, such as `envsubst`, Helm values, or a Kustomize overlay. Then record whether the pipelines set it, the OpenTelemetry Collectors or the Datadog Agent. The workloads' values are `none`, `all`, or `split`: `split` when the workloads get some values and others are only in the pipelines, such as `DD_ENV` rendered into the manifests and the cluster name only in the Datadog Agent's `clusterName` (Step 2).
- **How each workload reaches the Datadog Agent today**: a hostPath socket volume (`/var/run/datadog/apm.socket`, `dsd.socket`), `DD_AGENT_HOST` or `DD_TRACE_AGENT_URL`, or the Admission Controller (`admission.datadoghq.com/*` labels, injected `DD_*` variables); and the namespace of the `DatadogAgent`. The DDOT SDK add-ons, such as the Continuous Profiler and Remote Configuration, keep using that path: a working socket mount needs no `DD_AGENT_HOST`, so keep it as it is, also when the workload mounts the socket directory and sets no URL, which the SDKs detect by themselves; S-08's `DD_AGENT_HOST` example is for workloads without a socket. Check that the socket works, not only that it's mounted: an SDK that started before the Datadog Agent created the socket, such as after a node restart, falls back to `localhost:8126` and drops its traces, profiles, and DogStatsD data, and the DDOT SDK add-ons keep that behavior. The proof is the workload's data in Datadog since its pod started, such as its traces (the query below) and profiles, and no `Failed to connect to localhost` errors in its logs. Neither line of the Java SDK proves it: `Detected /var/run/datadog/apm.socket` shows even when the socket appears seconds later and every trace then fails to `localhost:8126`, and the startup line shows `localhost:8126` and `"agent_error":true` whether the socket works or not. A workload that fails this check before the change is a pre-existing failure: report it, and tell the user that `DD_AGENT_HOST` to the local Service of the Datadog Agent (S-08) doesn't depend on the order of startup. When a rule's fix names a host such as `datadog-agent.datadog.svc`, take the namespace and the Service name from the `DatadogAgent`, not from the example (S-02).
- **The health of each application before the change**, so that `verify-otel` tells a pre-existing failure from one that the migration causes. Drive the main flows first, the same ones as `verify-otel` Step 2, preferably with the repository's load generator or end-to-end scenario, or from a `curl` pod in the cluster when the application's Service isn't reachable from your machine, such as a checkout that writes to a database and publishes to a broker: an idle application logs no errors, and a broker that refuses the application's user only shows when it publishes. Before relying on the load generator, check that its pods run and that the nodes are healthy: an image built for another architecture than the nodes' (`kubectl get nodes -o jsonpath='{.items[*].status.nodeInfo.architecture}'`) crashes or runs under emulation, and a headless browser under emulation can fill the node's disk with core dumps until the kubelet evicts pods (`DiskPressure` in `kubectl describe node`). [DECISION: load generator] When the load generator's pods restart or are evicted, or a node has `DiskPressure`: default, scale it to 0 and drive the same flows with a `curl` loop in a pod of the cluster, for the whole run, until `verify-otel` Step 5; alternative, keep it. Emulation alone isn't a reason: keep a load generator that runs under emulation without restarts. This is the one change to the cluster in Steps 1 and 2: ask for its confirmation, even when the user approved a plan. The loop calls what the browser calls, not only the pages: the API calls that the pages make from the browser, such as `fetch` calls in the frontend's components, which can be the only traffic of some services. Record the substitution, and after `verify-otel`, delete the traffic pod and restore the load generator's replicas:

### Claude runs

```bash
# A curl loop for a flow with state, from a pod of the cluster: keep the cookies so that each iteration reuses its session.
# Add a curl line for each API that the pages call from the browser, such as /services/ads/ads,
# such as a cart created by the first request. Replace the paths with the flows of the application; keep the script in the
# repository's change (for example out/), so that verify-otel Step 2 drives the same flows
# Runs until deleted (kubectl delete pod traffic -n <APP_NAMESPACE>): the run, from the baseline to verify-otel, takes 20 to 30 minutes
kubectl run traffic --restart=Never --namespace <APP_NAMESPACE> --image=curlimages/curl --command -- sh -c '
  i=0; while true; do i=$((i+1))
    j=/tmp/c$i; curl -s -o /dev/null -c $j -b $j http://<SERVICE>:<PORT>/ ; curl -s -o /dev/null -c $j -b $j http://<SERVICE>:<PORT>/<FLOW_PATH>
    sleep 2
  done'
# Readiness and restarts of each workload, twice a few minutes apart: a workload that isn't ready, or whose restarts rise,
# fails before the change, and its rollout can't complete (Step 4)
kubectl get pods -n <APP_NAMESPACE> -o custom-columns='NAME:.metadata.name,READY:.status.containerStatuses[*].ready,RESTARTS:.status.containerStatuses[*].restartCount,LAST:.status.containerStatuses[*].lastState.terminated.reason'
# Errors of each workload before the change, for example a message broker that refuses the application's user. The
# exclusions are INFO lines of the Datadog SDKs that contain these words, such as "Started Exception Replay" in Java
kubectl logs deployment/<DEPLOYMENT_NAME> -n <APP_NAMESPACE> --since=1h --all-containers | grep -iE 'error|exception|refused|denied' \
  | grep -vE 'Exception Replay|"level":"(INFO|DEBUG)"| INFO ' | sort | uniq -c | sort -rn | head
kubectl get statefulsets,deployments -n <APP_NAMESPACE> -o json | jq -r '.items[] | "\(.metadata.name) name-label=\(.spec.template.metadata.labels["app.kubernetes.io/name"] // "-") volumes=\([.spec.template.spec.volumes[]? | .name + ":" + (keys - ["name"] | join(","))] | join(" ")) pvc-templates=\(.spec.volumeClaimTemplates // [] | length)"'
```

Report the pre-existing failures in the inventory, including the workloads that aren't ready or restart: they're not findings of the guide, but the user decides whether to fix them in the same change.

An error that a resource type doesn't exist means its operator isn't installed. When the `opentelemetry-kube-stack-install-options` ConfigMap exists, the installer deployed the setup: record its `DD_INSTALL_FLOW`. An installer release can deploy older values than the guide's reference at `GUIDE_REV`: compare `helm get values` with `values.yaml` in Step 2, for example the `env` of each language section of `instrumentation`. The installer refuses to switch an installation from `upstream` to `ddot`, so the change is a change of the Helm values, not a new run of the installer (Step 3). When `CLUSTER_ACCESS` is `no`, ask the user how the Datadog Agent is installed and its version, whether an OpenTelemetry Collector or the OpenTelemetry Operator exists, and who owns each; until they answer, the rules that depend on them are `blocked`.

For the applications that already report to Datadog APM, record the `service`, `env`, and `version` in effect (S-11). Scope the query to this cluster: services of the same names from other clusters or earlier tests of the same organization also show in `pup apm services list`. The busiest services fill a sample of 200 traces: run it once more with `service:<SERVICE_NAME>` for each application that's missing from it:

```bash
pup traces search --query "kube_cluster_name:<K8S_CLUSTER_NAME>" --from 1d --limit 200 | jq -r '.data[]?.attributes | "\(.service) \(.env // "-") \(.custom.version // "-")"' | sort | uniq -c
# A cluster of the same name created earlier, such as a reset local cluster, reported under the same kube_cluster_name:
# count only the traces after the creation of this cluster
kubectl get namespace kube-system -o jsonpath='{.metadata.creationTimestamp}'
```

Show the inventory to the user as two tables, and **stop for confirmation**:

| Application | Language and runtime | Starting point | Activation | Providers registered in code | Destinations |
|---|---|---|---|---|---|

Starting point: `none`, `upstream OpenTelemetry`, `Datadog SDK`, or `mixed` (from `### 1. Inspect the existing setup`). Ruby, PHP, and web server modules have no DDOT SDK: keep their SDK and exporter.

| Component | Found where | Version | Owner |
|---|---|---|---|

If the cluster has no OpenTelemetry Collector, no OpenTelemetry Operator, and no Datadog Agent, and the user wants them installed: read `.claude/skills/dd-apm/k8s-otel/install-otel/SKILL.md`, then come back to Step 2 for the applications. When the cluster already runs a Datadog Agent and needs an OpenTelemetry Collector, `install-otel` refuses it: this skill deploys the OpenTelemetry Collector that C-14 chooses (Step 3, `Deploy the receiver of C-14`).

---

## Step 2: Audit against the rules, read-only

When the audit recommends DDOT components, give their status in the recommendation: DDOT SDKs are in Preview, the DDOT Collector deployed by the OpenTelemetry Operator is in Public Preview, and the DDOT Full-Host Profiler is in Limited Availability.

Load the section introductions and the rules of the components in the inventory (table in `## The guide`), and `## Known gaps`. C-04 forbids the `env` detector of `resource_detection`: the reference names a processor `resource_detection/env`, which only uses the `system` and `k8s_api` detectors, and satisfies it. Audit only the rules that the table selects for the inventory, for example S-13 only when a workload runs a Datadog SDK: the extraction of all the rules is 65 KB. When there's no OTLP receiver, load C-14 first: it chooses where the OpenTelemetry Collector runs. Audit with the requirement, recommendation, and conflicts lines of each rule (command in `## The guide`), and load a whole rule for its fix, in Step 3, or when one of its `(also)` lines applies to the inventory, such as a language, a middleware, or existing Prometheus metrics. Check the rendered `OpenTelemetryCollector` and `Instrumentation` resources (`kubectl get -o json`), not only the Helm values: the chart's presets add receivers and processors.

Compare the installed chart version, the `CHART` column of `helm list`, with the versions that the `install` script at `GUIDE_REV` installs (`grep -n -- '--version' "$GUIDE_DIR/kube-stack-install"`: cert-manager, the Datadog Operator, and the OpenTelemetry Kube Stack chart), and read `### Chart version` of the guide: an older chart needs workarounds, and ignores the values of later versions, such as `resourceAttributesAction`. Propose the upgrade as a decision.

Compare the version of each Datadog SDK in the images with the minimums of `### 2. Install or reuse one SDK` (the table after "check its version against these minimums"), and look for SDKs that the image downloads without a version, such as `dd-java-agent` from a `latest` URL (S-09): both are `to apply` findings of the SDK version decision below.

For the workloads that move from a Datadog SDK (S-13), list the monitors, SLOs, and dashboards that use their service, and report those that filter on `resource_name`, on a Datadog APM operation name that S-13 says changes, on the HTTP tags, or on runtime metrics when the move sends them over OTLP, with OpenTelemetry names (S-07; when unsure of the path, report them): they're `blocked` until the user updates them, and the workload stays on the Datadog SDK until then. Java services keep their Datadog APM operation names, such as `servlet.request`, also with `DD_TRACE_OTEL_SEMANTICS_ENABLED=true`, while the HTTP server spans of the other languages become `http.server.request`: in an application with services in several languages, also report the dashboards and monitors that cover services of several languages with the trace metrics of one Datadog APM operation name, as they need the metrics of each Datadog APM operation name (S-13).

```bash
pup monitors search --query "service:<SERVICE_NAME>" | jq -r '.data.monitors[]? | "\(.id) \(.name) | \(.query)"'
pup slos list | jq -r '.data.data[]? | select(tostring | test("<SERVICE_NAME>")) | "\(.id) \(.name)"'
# The list has only the titles and descriptions: check the queries of a match with `pup dashboards get <ID>`
pup dashboards list | jq -r '.data.dashboards[]? | select(tostring | test("<SERVICE_NAME>")) | "\(.id) \(.title)"'
```

For each rule, record one finding, with the rule ID as its stable ID:

| Rule | Component | Status | Change needed | Owner |
|---|---|---|---|---|
| C-02 | `daemon` OpenTelemetry Collector | `to apply` | Add the Datadog connector before the sampling processors | platform repo |

Status: `already satisfied`, `to apply`, `skipped` (with the reason, for example the component isn't present), or `blocked` (a known gap, a missing value, or a change that another team owns). Follow each rule's **Conflicts** line when the existing setting differs; when it doesn't cover the conflict, ask the user.

Show the audit, and list every placeholder you'll need.

[DECISION: changes] Ask the user to approve the `to apply` findings, with these defaults. Preserve explicit disables and intentional secondary exporters unless the user approves a change.

| Decision | Default | Alternative |
|---|---|---|
| APM trace metrics and export (C-01, C-02) | The Datadog connector and the Datadog exporter, replacing an `otlp_http` exporter to Datadog and a `span_metrics` connector, never next to them | The `span_metrics` connector and the OTLP HTTP exporter, only for a policy that allows only upstream OpenTelemetry components |
| SDK delivery (S-08, S-09, O-05) | The SDK of the image when it already contains a Datadog SDK that converts by configuration (S-09, the `Datadog instrumentation` row of `### 2. Install or reuse one SDK`), configured with the S-08 environment variables, and `instrumentation.enabled: false` when no workload needs injection | OpenTelemetry Operator injection (O-05), for the images without an SDK, or to stop building the SDK into the images |
| Environment-specific values (C-10, C-11, S-11) | Follow C-11, and C-10 for `k8s.cluster.name`: set `deployment.environment.name`, `k8s.cluster.name`, and the other environment-specific attributes in the OpenTelemetry Collectors' pipelines, as defaults (the chart's `resourceAttributes` with `resourceAttributesAction: insert`, never `upsert`), and on the workloads, with the same values, rendered by the mechanism that already sets values on the workloads (Step 1). With the OpenTelemetry Operator, a workload's own value goes in its `resource.opentelemetry.io/*` annotations only, never in `OTEL_RESOURCE_ATTRIBUTES` or `OTEL_SERVICE_NAME` in the container, which would take precedence over both (S-11). When the workloads' values are `split`, it's a `[DECISION]`, as C-11 describes | Pipelines only for the values that the workloads don't get today; tell the user which values another environment needs, and where |
| Datadog Agent (S-02, A-01 to A-06) | Add a Datadog Agent deployed alongside the OpenTelemetry setup, for the DDOT SDK add-ons and the Kubernetes events, when the cluster has none. It collects no core OpenTelemetry telemetry. Keep an existing one as it is | No Datadog Agent: the add-ons (Live Debugger, Dynamic Instrumentation, Continuous Profiler, Data Streams Monitoring) are off, and the Kubernetes events don't reach Datadog: report them as `blocked` (OTEL-3509) |
| Live Debugger (A-03) | Unchanged in an existing Datadog Agent: `skipped` unless the user asks for it | Turn it on |
| Datadog Agent logs in JSON (A-05) | Only when the `daemon` OpenTelemetry Collector tails the pod logs; otherwise `skipped` | — |
| DDOT Full-Host Profiler | Not added: the DDOT SDKs have the Continuous Profiler | Add it when the user asks for whole-host profiling (Limited Availability) |
| Kubernetes events (A-01) | Keep `eventCollection.collectKubernetesEvents` on in the Datadog Agent, as the reference `datadog-agent.yaml` does, and keep the `kubernetesEvents` preset off. There's no OpenTelemetry Collector equivalent: Datadog Event Management doesn't handle the Kubernetes events of the OpenTelemetry Collector's `k8s_events` and `k8s_objects` receivers (OTEL-3509). An installation made with an installer release before v0.1.1 disables them: turn them on | None, with a Datadog Agent. Without one, report the Kubernetes events as `blocked` |
| Chart version (`### Chart version`) | Upgrade to the version of the `install` script at `GUIDE_REV`, and remove the workarounds that it makes unnecessary | Keep the installed version, with the workarounds, and report the values that it doesn't support as `blocked` |
| Middleware identity (C-03) | `resource.opentelemetry.io/service.name` and `datadog.log.source` annotations on the middleware pods, so that their telemetry doesn't show under the application's service. Keep the middleware's existing service, such as its `tags.datadoghq.com/service` label (S-11); otherwise name it after the workload, such as `catalog-mysql`. Use the source of the middleware's Datadog log pipeline, such as `mysql`; for a middleware without one, such as DynamoDB Local, the source of its language. `skipped` when no OpenTelemetry Collector collects the middleware's telemetry, such as at level 1 of C-14 for APM only: the annotations then have no effect, and adding them restarts the middleware | — |
| Logs linked to traces (S-10, `## Known gaps`) | When the applications log plain text, which the `daemon` OpenTelemetry Collector tails without trace IDs, log JSON lines with the trace and span IDs, such as Spring Boot structured logging | Keep plain text: the logs aren't linked to the traces |
| Existing Prometheus metrics (C-12) | When something scrapes them today, keep it, or collect them in the `daemon` OpenTelemetry Collector before removing it. When nothing scrapes them, report them as `skipped` | Collect them in the `daemon` OpenTelemetry Collector (`prometheus` receiver, pod discovery on its node) |
| Middleware metrics (C-12) | Keep what monitors the middleware today, such as the Datadog Agent's Autodiscovery checks. Without anything, report them as `skipped` | Middleware receivers in the `daemon` OpenTelemetry Collector, with monitoring users whose passwords come from a Secret of the OpenTelemetry Collector's namespace. A new Datadog Agent starts Autodiscovery checks of the middleware by itself, such as `redisdb` and `rabbitmq`: they count as monitoring it today |
| Go instrumentation (O-06) | Orchestrion with the DDOT SDK for Go, with only the integrations the application needs, in place of the upstream instrumentation libraries, which are gated off under DDOT. The OpenTelemetry API spans aren't bridged yet (`## Known gaps`): read the trace IDs of the logs from dd-trace-go, not from the OpenTelemetry API | The upstream OpenTelemetry SDK for Go, configured by `inject-sdk`, with no DDOT SDK features |
| Where the OpenTelemetry Collector runs (C-14) | `[DECISION: C-14 level]` when there's no OTLP receiver yet: level 1, the DDOT Collector as a DaemonSet with the OpenTelemetry Kube Stack Helm chart. Tell the user its footprint (cert-manager, the OpenTelemetry Operator, a Secret), and, when the Datadog Agent already collects the logs and the infrastructure metrics, offer `Level 1 for APM only` | Levels 2 and 3 (C-14) |
| Datadog SDK below the guide's minimum, or downloaded without a version (`### 2. Install or reuse one SDK`, S-09) | Upgrade to at least the minimum, and pin the version in the image: a rebuild of the image, part of the changes the user approves | Keep that workload on the Datadog SDK |
| Trace sampling after the switch (S-13) | Compute each service's keep rate before the switch: its ingested traces (`datadog.estimated_usage.apm.ingested_traces`) divided by its requests (`trace.<OPERATION_NAME>.hits`). Close to 1: no sampling, as the DDOT SDKs keep every trace. Lower: a `probabilistic_sampler` at about that rate in the `traces/sampling` pipeline of the OpenTelemetry Collector, after the `datadog` connector (C-02). Compare the ingested spans after the canary workload (S-13), and tell the user about the change: the DDOT SDKs can create more spans per request | Sample in each SDK (`DD_TRACE_SAMPLE_RATE`), when the services need different rates |
| Failures before the change (Step 1) | Report them, and don't fix them in this change. For a workload whose SDK starts before the Datadog Agent's socket exists, offer `DD_AGENT_HOST` to the local Service of the Datadog Agent (S-08) | Fix them in this change, with the user's approval |
| Runtime below the SDK's minimum, for example Node.js 20 for the DDOT SDK for Node.js 6.x | Upgrade the runtime of the image | Use the SDK's older release line that supports the runtime, such as the DDOT SDK for Node.js 5.x, from 5.110.0, for Node.js 18 and 20; or keep the workload on its current instrumentation |
| `datadog.host.name` (C-03, A-06) | Not set when the `host` tag of the OpenTelemetry Collector's metrics and logs already matches the Datadog Agent's: compare them first, or, when the OpenTelemetry Collector doesn't exist yet, after the rollout in `verify-otel` Step 4 | Set it when they differ. This departs from the `<node name>-<cluster name>` value that C-03 and A-06 recommend outside EKS, GKE, and AKS: tell the user |
| Database Monitoring and Data Streams Monitoring (S-06) | Off: they need the Datadog Agent's database and broker integrations, and, for Data Streams Monitoring, `enable-dsm` | Enable them per workload |

---

## Step 3: Prepare the changes in Git

Work on a new branch of each repository you change; don't change the cluster directly. Changes to the components that the installer deployed, such as a patch of the `DatadogAgent` for A-01, also go to a file of the repository, for example the adapted `helm get values` or `kubectl get -o yaml` output, with how to apply it: running the installer again reverts them. Start from the configuration the cluster runs: when the repository doesn't hold the Helm values of a release, for example after the installer, save them with `helm get values <release> -n <namespace> -o yaml` and adapt that file. Apply, in order:

1. **Applications**, one at a time, following `### 2. Install or reuse one SDK`, `### 3. Move compatible configuration to environment variables`, and `### 4. Configure destinations and preserve optional features` of `## Adapt applications`, with the S-xx rules. Exactly one loader activates instrumentation per application. Check the runtime against the SDK version: for example the DDOT SDK for Node.js 6.x needs Node.js 22, and on Node.js 20 it doesn't load and doesn't log it.
2. **The OpenTelemetry Collectors** (C-xx), **the OpenTelemetry Operator and `Instrumentation`** (O-xx), and **the Datadog Agent** (A-xx).
3. **Workload annotations** (O-05): the `instrumentation.opentelemetry.io/inject-<language>` annotation, the `resource.opentelemetry.io/*` annotations for the service identity and the workload's environment-specific values (the OpenTelemetry Operator adds them to the variables it injects: don't also set `OTEL_SERVICE_NAME` or `OTEL_RESOURCE_ATTRIBUTES` in the container, S-11), and, when SSI stays enabled for other workloads, the `admission.datadoghq.com/enabled: "false"` pod label.

While writing the changes:
- **Load the whole rule of each `to apply` finding before writing its change:** the audit lines of Step 2 leave out the **Fix** bullets, and some changes are only there. For example, S-11's fix adds the `tags.datadoghq.com/*` labels from the existing `DD_SERVICE`, `DD_VERSION`, and `DD_ENV` and makes these variables read the labels, while its requirements only ask for the `resource.opentelemetry.io/*` annotations. Don't write a workload from the S-08 example alone.
- **Helm lists are replaced, not merged:** repeat every existing item of an overridden list. With indexed `--set` flags, add the new items with the next indexes, in the same place.
- **Unknown values are placeholders** (`<K8S_CLUSTER_NAME>`), listed in the report. API and application keys come from Kubernetes Secrets.
- **Workarounds get a comment** next to the setting: what it works around, the issue link, and what to remove once it's fixed.
- **Changes in another team's repository** are `blocked` findings with the owner and the exact change, not skipped.
- **Use the repository's deployment tooling:** select the DDOT values of an environment the way the repository already selects its environments, for example a helmfile environment variable or values file, so that the deployment stays reproducible from the repository. Keep the existing deployments, such as an `inject-sdk` annotation of another OpenTelemetry distribution, as the default (O-05). When the repository applies raw manifests with no environment selection, such as `kubectl apply` over a glob of folders, put the DDOT variants of the changed manifests in a separate folder outside that glob, such as `k8s-manifests/ddot/`, with a README that lists the files to keep in sync with the defaults, or a Kustomize overlay outside the glob: a `kustomization.yaml` inside it would be applied as a manifest.
- **Render the unchanged repository first:** render the deployment as the repository does today, and compare it with what the cluster runs, such as the release manifest. The changes then start from a rendering that reproduces the cluster, and the same comparison proves that the default rendering didn't change.
- **Upstream libraries wired in the code, under the DDOT Java agent:** the agent implements the OpenTelemetry API for every caller, also for the `OpenTelemetry` bean of a disabled Spring Boot starter (`otel.sdk.disabled: true`). An instrumentation library built from that bean or registered by the service loader, such as `OkHttpTelemetry` or `opentelemetry-aws-sdk-2.2-autoconfigure`, then creates a second client span for each call. Register these libraries only when the starter's SDK runs (`otel.sdk.disabled=false`), and replace the `-autoconfigure` artifacts with their libraries (Inspect the existing setup).
- **Memory of the Java workloads:** a DDOT SDK Java agent added to a workload that had no Java agent adds non-heap memory, about 100 to 150 MiB, an estimate that isn't measured yet: confirm it on the canary workload (`kubectl top pod` before and after the injection) before sizing the other workloads with it. A workload that already runs `dd-java-agent` keeps about the same footprint after the move to the DDOT SDK: compare with its usage before the change (`kubectl top pod`) rather than adding the full margin. Check the memory limit of each Java workload against its heap setting, such as `-XX:MaxRAMPercentage=75`, and raise the limit with the DDOT values, or the pod is OOMKilled under load.
- **Image tags:** the tag of the image becomes `service.version` only when nothing else sets it (C-03). With the `resource.opentelemetry.io/service.version` annotation of S-08 and S-11, the annotation sets it, and a new tag such as `-ddot` doesn't change the version. On a cluster without a registry, such as a local cluster with the Docker runtime, build the images locally, with a tag that tells them from the released ones, such as `<release>-ddot`.
- **Render what you changed:** `helm template` the charts with the deployment values, at the installed chart version, and check the rendered resources. A value that the chart version doesn't support renders nothing, with no error.
- **An OpenTelemetry Collector for APM only (C-14):** apply `Level 1 for APM only` of C-14, both of its tables, not only the presets, and run its check that every component of the rendered configuration is used by a pipeline. The check reads the `OpenTelemetryCollector` as JSON: after the rollout, `kubectl get opentelemetrycollector <RELEASE>-daemon -n <COLLECTOR_NAMESPACE> -o json`; before, convert the `helm template` output, with `yq -o json` or `python3 -c 'import sys, yaml, json; [print(json.dumps(d)) for d in yaml.safe_load_all(sys.stdin) if d and d.get("kind") == "OpenTelemetryCollector"]'`. Keep the `cluster` OpenTelemetry Collector off when the Datadog Agent already collects that data (A-01).
- **Orchestrion for Go:** `orchestrion pin` adds `dd-trace-go/orchestrion/all/v2`, which instruments every supported library: with a web framework, such as Gin, both `net/http` and the framework create a server span for each request, and the APM trace metrics count it twice. Import only the integrations the application needs in `orchestrion.tool.go`, next to `github.com/DataDog/dd-trace-go/v2/orchestrion` and `github.com/DataDog/dd-trace-go/v2/ddtrace/tracer`, and check it again after each `orchestrion pin`, which adds `all/v2` back. The `gorm` integration reports a separate `gorm.db` service. Orchestrion alone sends the Go runtime metrics through DogStatsD, with their Datadog names, `runtime.go.metrics.*`: keep the DogStatsD path to the Datadog Agent, or, with the user's approval, add the S-07 workaround `import _ "github.com/DataDog/dd-trace-go/v2/ddtrace/opentelemetry/metric"` to the application, and check in `verify-otel` that `go.goroutine.count` arrives. With no Datadog Agent to receive DogStatsD, the import is the only delivery path: propose it, and report the runtime metrics as `blocked` when the user declines (S-07, "Compatibility"). The workaround needs `dd-trace-go` v2.10.0 or later, with `DD_METRICS_OTEL_ENABLED=true` and `OTEL_METRICS_EXPORTER` unset or `otlp`. Don't add `DD_RUNTIME_METRICS_ENABLED=true` for it: `DD_RUNTIME_METRICS_V2_ENABLED`, which defaults to `true`, is enough, and `DD_RUNTIME_METRICS_ENABLED` only adds the original metric set, such as `runtime.go.num_goroutine`, on the DogStatsD path. It comes from the `dd-trace-go` source (the `init()` of `ddtrace/opentelemetry/metric` installs the hook that enables the OTLP runtime metrics) and isn't verified end to end yet: tell the user when you propose it, and keep the DogStatsD path until `go.goroutine.count` arrives. `orchestrion pin` can raise the `go` directive and the OpenTelemetry modules: update the Go version of the image and of the tool pins, such as `.mise.toml`, and build the package (`go build .`), not `go build main.go`. The build command is `orchestrion go build -o main .`, or `go tool orchestrion go build -o main .` when Orchestrion is pinned as a Go tool, not `orchestrion build`. When one image serves several deployments, such as Docker Compose with the upstream SDK, select Orchestrion at build time, for example with a Docker build argument, and start the upstream SDK only when `built.WithOrchestrion` of `github.com/DataDog/orchestrion/runtime/built` is false: `inject-sdk` sets `OTEL_SERVICE_NAME`, so an application that starts its upstream SDK when an `OTEL_*` variable is set would run both SDKs (O-06).

### Deploy the receiver of C-14

When the cluster has no OpenTelemetry Collector, and the user chose level 1 of C-14, the DDOT Collector deployed with the OpenTelemetry Kube Stack Helm chart: add its deployment to the repository, following the commands of the `install` script at `GUIDE_REV` (`grep -n -E 'helm (install|upgrade)|create secret|create namespace' "$GUIDE_DIR/kube-stack-install"`), not the installer itself, which also installs a Datadog Operator and a `DatadogAgent`. Write the commands in the README of the change, with the values file:

```bash
# cert-manager, for the admission webhook of the OpenTelemetry Operator: skip it when the cluster already runs it
# (kubectl get crd certificates.cert-manager.io). Versions: the ones of the install script at GUIDE_REV
helm install cert-manager cert-manager --repo https://charts.jetstack.io --version <CERT_MANAGER_VERSION> \
  --namespace cert-manager --create-namespace --set crds.enabled=true --wait --timeout 5m
# The Secret that the reference values read: api-key and dd-site, from the user's shell, never written in the command
kubectl create namespace opentelemetry-operator-system
kubectl create secret generic datadog-secret --namespace opentelemetry-operator-system \
  --from-file=api-key=<(printf %s "$DD_API_KEY") --from-literal=dd-site=<DD_SITE>
helm upgrade --install opentelemetry-kube-stack opentelemetry-kube-stack \
  --repo https://open-telemetry.github.io/opentelemetry-helm-charts --version <KUBE_STACK_CHART_VERSION> \
  --namespace opentelemetry-operator-system --wait --timeout 5m -f <DDOT_VALUES_FILE>
```

Keep the release name `opentelemetry-kube-stack` and the namespace `opentelemetry-operator-system`: the reference values and the S-08 example use them in the OTLP endpoint, `opentelemetry-kube-stack-daemon-collector.opentelemetry-operator-system`, and in `instrumentation.exporter.endpoint`. With another release name or namespace, change these endpoints too. Start the values file from `values.yaml` at `GUIDE_REV`, with `resourceAttributes.k8s\.cluster\.name` and `deployment\.environment\.name`, which the installer sets with `--set-string` flags. Write them in the values file, so that the deployment stays reproducible from the repository, or as the same flags in the README. When the repository renders its files with `envsubst`, name the variables, such as `envsubst '${DD_ENV} ${K8S_CLUSTER_NAME}'`: a bare `envsubst` also replaces the OpenTelemetry Collector's own `${env:...}` references, such as `${env:DD_API_KEY}`, with empty strings. For APM only, also apply the bullet `An OpenTelemetry Collector for APM only (C-14)` above.

Show the diff, and commit only when the user asks.

---

## Step 4: Check the OTLP endpoint, then roll out

Deploy the receiver of C-14 first, when Step 3 added it. After a `helm upgrade` of the OpenTelemetry Kube Stack Helm chart, wait for the new OpenTelemetry Collector pods, even when only the `Instrumentation` changed: the chart can restart them, and `helm upgrade --wait` returns before the OpenTelemetry Operator has reconciled the `OpenTelemetryCollector` resources. Run the OTLP check below after that wait, right before restarting the workloads.

### Claude runs

```bash
kubectl rollout status daemonset/<RELEASE>-daemon-collector -n <COLLECTOR_NAMESPACE> --timeout=5m
# Only when collectors.cluster.enabled is true: it's off at level 1 of C-14 for APM only, and the Deployment doesn't exist
kubectl rollout status deployment/<RELEASE>-cluster-collector -n <COLLECTOR_NAMESPACE> --timeout=5m
```

`helm upgrade` can print `[DEPRECATION]` notes of the chart, such as `component "resourcedetection/env" has been renamed to "resource_detection/env"` when the values already use the new name: they're expected, not errors.

Before the first workload exports OTLP, check that the endpoint answers from its namespace. Any HTTP status code proves it's reachable; `000` means it isn't:

### Claude runs

```bash
kubectl run otlp-check --rm -i --restart=Never --namespace <APP_NAMESPACE> --image=curlimages/curl -- \
  curl -s -o /dev/null -w '%{http_code}\n' -X POST -H 'Content-Type: application/json' -d '{}' \
  http://<OTLP_ENDPOINT_HOST>:4318/v1/traces
```

For a node IP endpoint (S-12), switch one canary workload first, and check that its traces arrive in Datadog with the `pod_name` tag of its pod. The Datadog Agent associates OTLP telemetry with a pod only through its resource attributes, `container.id`, or `k8s.pod.uid` with `k8s.container.name`, never through the IP address of the connection, and only for the pods of its own node: set `k8s.pod.uid` and `k8s.container.name` in `OTEL_RESOURCE_ATTRIBUTES` with the downward API, as the S-08 variables do, and send to the Datadog Agent of the workload's node (S-12).

ERROR: `000` — **stop: don't switch the workloads.** The OpenTelemetry Collector Service isn't reachable from this namespace: its pods are still starting (rerun the rollout checks above, then the check), or the host is wrong, a NetworkPolicy blocks it, or the OpenTelemetry Collector isn't deployed. If it persists, go to `troubleshoot-otel`.

[DECISION: rollout] The changes reach the cluster through the repository's own delivery (pull request, Argo CD or Flux sync, CI). When the user deploys them by hand, ask before each `helm upgrade`, `kubectl apply`, and workload restart: the OpenTelemetry Operator injects the SDK only into pods created after the change of the annotation or the `Instrumentation`, so restart the workloads. A change of the pod template, such as a new annotation, restarts the workload when it's applied; a change of the `Instrumentation` alone needs a `kubectl rollout restart`.

Before the first `helm upgrade` or `kubectl apply` of the application charts:
- **Middleware storage:** a change of the pod template of a middleware with `emptyDir` or in-memory storage (Step 1), such as a new annotation, restarts it and **deletes its data**. Tell the user before the rollout. Applications that create their schema, tables, or queues only at startup fail until they restart: roll out the middleware first, wait for it, then the applications, or, when one apply restarts both, check after the rollout that the applications created their schema, and plan their `kubectl rollout restart`, with the user's confirmation.
- **Generated Secrets:** `helm template` and `helmfile template` can't read the cluster, so charts that look up an existing password (`lookup`) generate a new one. With Helm, check with `helm upgrade --install --dry-run=server` that the rendered Secrets keep their values, without printing them. When the repository delivers a rendering with `kubectl apply`, leave the Secrets that already exist out of what you apply, or compare their hashes first: applying them changes the passwords that the databases still use.
- **Resources applied with `kubectl apply`**, for example from a release manifest: Helm only takes them over with the `meta.helm.sh/release-name` and `meta.helm.sh/release-namespace` annotations and the `app.kubernetes.io/managed-by: Helm` label on each resource. Helm 4 installs with server-side apply, and also needs `--force-conflicts` for the fields that `kubectl apply` owns, such as the image.

Roll out the applications one workload at a time (S-13): apply one, wait for its rollout, record its `ROLLOUT_TIME`, and check that traces of its new pod arrive in Datadog (`verify-otel` Step 4, the traces query) before the next one. `ROLLOUT_TIME` is the start of the new pod (`kubectl get pod <NEW_POD_NAME> -n <APP_NAMESPACE> -o jsonpath='{.status.startTime}'`), not the end of `kubectl rollout status`, which returns at once for a workload without a readiness probe, before the old pod has stopped: wait until the old pod is gone. When the rollout times out, the old pod keeps running with its previous SDK next to the new one. If the workload wasn't ready before the change either (Step 1), it's `blocked` by that failure: tell the user, offer to roll it back (`kubectl rollout undo deployment/<DEPLOYMENT_NAME> -n <APP_NAMESPACE>`, with confirmation), and continue with the next workload. Otherwise, the change broke it: go to `troubleshoot-otel`. `verify-otel` needs the `ROLLOUT_TIME` of each workload: the old pods keep sending telemetry while they terminate. When the middleware rolls out first, record its own `MIDDLEWARE_ROLLOUT_TIME` too: its new pods start before the applications'.

---

## Done

Exit when ALL of the following are true:
- [ ] The user confirmed the inventory (Step 1) and approved the changes (Step 2)
- [ ] Every rule of the components found has a status: `applied`, `already satisfied`, `skipped` with a reason, or `blocked` with the owner or the gap
- [ ] The changes are on a branch, or delivered, and the OTLP endpoint check passed from each application namespace (Step 4)

When the changes are deployed, ask the user whether to proceed to `.claude/skills/dd-apm/k8s-otel/verify-otel/SKILL.md` to verify telemetry. If they decline, offer to generate the onboarding report with `onboarding-summary-otel`, with the verification reported as `untested`. If they aren't deployed yet, tell the user to run `verify-otel` after the rollout, and offer to generate the onboarding report so far with `onboarding-summary-otel`: it reports the changes as not deployed, the verification as `untested`, and the `blocked` findings with their owners.

In both cases, when Step 1 substituted a traffic pod for the load generator, `verify-otel` won't clean it up yet: tell the user that the traffic pod still runs and the load generator is scaled to 0, and ask whether to delete the pod and restore the load generator's replicas now, or keep them for `verify-otel`.

---

## Security constraints

- Never write a raw API key into any file, command line, or chat message; reference Kubernetes Secrets
- Read-only on the cluster in Steps 1 and 2, except the confirmed substitution of the load generator; never run `kubectl apply`, `kubectl delete`, `helm upgrade`, or a pod restart without user confirmation
- When the user asks for a dry run or a plan, stop at each `[DECISION]` with the read-only results, and ask whether to apply: approving a plan isn't approving a change to the cluster
- Never remove the OpenTelemetry instrumentation, an explicit disable, or a secondary exporter without user approval
- Redact headers and credentials from the output you show or keep. Saved cluster state holds some: drop the `status` of `DatadogAgent` resources, whose `clusterAgent.generatedToken` is the Cluster Agent token (`kubectl get datadogagent <NAME> -n <NAMESPACE> -o json | jq 'del(.status)'`), never save Secrets, and redact keys such as `apiKey` and `appKey` from `helm get values`. Before each commit, search the files for them (`git diff --cached | grep -iE 'token|api[-_]?key|app[-_]?key|password'`)
