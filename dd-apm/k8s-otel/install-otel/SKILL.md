---
name: install-otel
description: Install DDOT (Datadog OpenTelemetry) on a Kubernetes cluster that runs neither an OpenTelemetry Collector, the OpenTelemetry Operator, nor a Datadog Agent - the OpenTelemetry Operator, the DDOT Collector, DDOT SDK injection, and a Datadog Agent for the DDOT SDK add-ons - with the OpenTelemetry Kube Stack DDOT installer. Only use when the dd-apm router, adapt-otel, or a dd-orchestrator plan selected the install path; on a cluster with an existing setup, it installs nothing and hands over to adapt-otel.
metadata:
  version: "1.0.4"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,apm,kubernetes,opentelemetry,otel,ddot,install,opentelemetry-operator
  alwaysApply: "false"
  tools: kubectl,helm,curl,pup
---

# Install DDOT on Kubernetes with OpenTelemetry

> **Before doing anything else:** Fully resolve all variables in `## Context to resolve before acting`. Do not begin Step 1 until every variable has a concrete value.

> **Silent failure risk:** the installer stops when it finds an OpenTelemetry Operator or a Datadog Operator that it didn't install. Don't work around it by deleting the existing operator: that cluster has an existing setup, so install nothing and hand over to `adapt-otel` (Prerequisites).

This path installs Datadog's recommended OpenTelemetry setup. DDOT SDKs are in Preview, the DDOT Collector deployed by the OpenTelemetry Operator is in Public Preview, and the optional DDOT Full Host Profiler is in Limited Availability (LA). Tell the user these statuses in the confirmation of Step 1.

## Triggers

Invoke this skill when:
- The `dd-apm` router or `adapt-otel` found a Kubernetes cluster with neither an OpenTelemetry Collector, the OpenTelemetry Operator, a Datadog Agent, nor a Datadog Operator
- The user asks to install OpenTelemetry, DDOT, or the OpenTelemetry Operator with Datadog on a new or empty cluster

Do NOT invoke this skill if:
- The cluster already runs an OpenTelemetry Collector, the OpenTelemetry Operator, a Datadog Agent, or a Datadog Operator: use `adapt-otel`, which adapts them instead of reinstalling, and deploys the OpenTelemetry Collector that C-14 chooses when only a Datadog Agent or a Datadog Operator exists
- The user wants Datadog-native APM with Single Step Instrumentation (SSI): use `k8s-ssi`

A plan, such as a `dd-orchestrator` plan, can run this skill before `adapt-otel` without knowing what the cluster runs, as the SSI plan runs `k8s-ssi/agent-install`, which skips an installed Datadog Agent. On a cluster with an existing setup, the Prerequisites find it, and the skill exits successfully without installing anything.

---

## The guide

This skill follows **Install on a Kubernetes cluster without DDOT components** of Datadog's guide for coding agents, at a pinned revision. Load only the sections you need, not the whole 250 KB guide:

### Claude runs

```bash
GUIDE_REV=e128a162aad660db8b8349c821ba69c0bd42a78d
GUIDE_BASE=https://raw.githubusercontent.com/DataDog/opentelemetry-examples/$GUIDE_REV/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot
# One cache per guide revision, shared by the k8s-otel sub-skills: download only what is missing
GUIDE_DIR="${TMPDIR:-/tmp}/dd-apm-guide-$GUIDE_REV"; mkdir -p "$GUIDE_DIR"
[ -s "$GUIDE_DIR/ADAPT-EXISTING-CONFIG.md" ] || curl -fsSL -o "$GUIDE_DIR/ADAPT-EXISTING-CONFIG.md" "$GUIDE_BASE/ADAPT-EXISTING-CONFIG.md"
[ -s "$GUIDE_DIR/INSTALL.md" ] || curl -fsSL -o "$GUIDE_DIR/INSTALL.md" "$GUIDE_BASE/INSTALL.md"
ln -sf ADAPT-EXISTING-CONFIG.md "$GUIDE_DIR/guide.md"
# A level-3 section of the guide, until the next level-2 or level-3 heading
awk -v h="### Install on a Kubernetes cluster without DDOT components" '/^##/{if(p&&$0!=h)exit} $0==h{p=1} p' "$GUIDE_DIR/guide.md"
```

Relative links of the guide, such as `INSTALL.md#changes-to-the-kubernetes-cluster`, point to `INSTALL.md` at the same revision. Read the `INSTALL.md` sections the steps below name, the same way:

```bash
# A level-2 section of INSTALL.md
awk -v h="## Changes to the Kubernetes cluster" '/^## /{p=($0==h)} p' "$GUIDE_DIR/INSTALL.md"
```

---

## Context to resolve before acting

Do not ask the user for information you can find yourself.

| Variable | How to resolve |
|---|---|
| `KUBE_CONTEXT` | `kubectl config current-context`. Show it to the user and confirm it's the target cluster |
| `K8S_CLUSTER_TYPE` | `eks`, `gcp` (GKE), `aks`, or `other`: from the context name, `kubectl get nodes -o jsonpath='{.items[0].spec.providerID}'` (`aws://`, `gce://`, `azure://`; `k3s://`, `kind://`, and others are `other`), or ask |
| `K8S_CLUSTER_NAME` | Auto-detected on EKS, GKE, and AKS: leave unset. Otherwise ask, or derive it from the context name, following the Kubernetes cluster name constraints (lowercase letters, digits, `-`, `.`) |
| `DD_SITE` | Ask the user, or read it from an existing Datadog configuration in the repository. Default `datadoghq.com` |
| `DEPLOYMENT_ENVIRONMENT_NAME` | The environment of the workloads (`deployment.environment.name`), for example from the namespaces or the repository's deployment config. Default `production` |
| `APPLY_MODE` | `gitops` when Argo CD or Flux manages the cluster (`kubectl get applications.argoproj.io --all-namespaces` and `kubectl get kustomizations.kustomize.toolkit.fluxcd.io --all-namespaces`, one command per type: a combined one fails as a whole when one type doesn't exist), or the repository holds the Helm values and manifests of the cluster components of this target cluster, not of another one, such as the Terraform of a cloud cluster; otherwise `script` |
| `HOST_PROFILER` | `false` by default: the DDOT SDKs have the Continuous Profiler. `true` only when the user asks for the DDOT Full Host Profiler, for whole-host profiling (Linux nodes with kernel 5.10 or later, Kubernetes 1.30 or later) |
| `DD_AGENT_ENABLED` | `true` by default: the Datadog Agent for the DDOT SDK add-ons. `false` only when the user doesn't want the add-ons |

---

## Prerequisites

### Claude runs

```bash
kubectl version --client && helm version --short && curl --version | head -1
# Each must be empty, or "error: the server doesn't have a resource type": an existing setup goes to adapt-otel.
# One command per type: a combined `kubectl get a,b,c` fails as a whole when one type doesn't exist, and hides the others
for type in datadogagents opentelemetrycollectors instrumentations; do kubectl get "$type" --all-namespaces; done
kubectl get crd | grep -E 'opentelemetry.io|datadoghq.com'
kubectl auth can-i create customresourcedefinitions && kubectl auth can-i create clusterroles
```

If an OpenTelemetry or Datadog resource or CRD exists — the cluster has an existing setup: install nothing, and skip to `## Done` (existing setup). This isn't a failure: `adapt-otel` adapts the existing components, and deploys the OpenTelemetry Collector that C-14 chooses when only a Datadog Agent or a Datadog Operator exists. Don't delete or reinstall any component.
ERROR: `kubectl auth can-i` answers `no` — the installation needs cluster-admin permissions. Ask the user to run it with an account that has them, or to hand it to the cluster's owner.

---

## Step 1: Show what the installation changes

Read `## Changes to the Kubernetes cluster` of `INSTALL.md` (command above), and summarize it for the user:

- cert-manager, when it's missing
- the OpenTelemetry Operator and the Datadog Operator, with their CRDs and admission webhooks
- the `cluster` and `daemon` OpenTelemetry Collectors (DDOT Collector), and an `Instrumentation` custom resource that injects the DDOT SDKs into annotated workloads
- a Datadog Agent deployed alongside the OpenTelemetry setup, only for the DDOT SDK add-ons (Live Debugger, Dynamic Instrumentation, Remote Configuration of sampling, Continuous Profiler, Data Streams Monitoring). It collects no core OpenTelemetry telemetry: traces, metrics, and logs go over OTLP to the OpenTelemetry Collectors. It also collects the Kubernetes events, for Datadog Event Management, which no OpenTelemetry Collector can send to Datadog
- the namespaces `opentelemetry-operator-system` and `datadog`, and the `datadog-secret` secret in both
- the install telemetry that the script sends to Datadog when it exits, unless `DD_INSTRUMENTATION_TELEMETRY_ENABLED=false`
- **the Kubernetes events in the Datadog Agent**, which the reference `datadog-agent.yaml` at `GUIDE_REV` enables (`eventCollection.collectKubernetesEvents: true`): Datadog Event Management doesn't handle the Kubernetes events of the OpenTelemetry Collector's `k8s_events` and `k8s_objects` receivers (OTEL-3509), so the Datadog Agent collects them, and the `kubernetesEvents` preset stays off

[DECISION: install] Ask the user to approve the installation, with `KUBE_CONTEXT` and the statuses of the DDOT components (top of this skill). Install only after the user approves. When the user asked for a dry run or a plan, ask explicitly whether to install now, or to stop here and continue with the read-only audit of `adapt-otel`.

---

## Step 2: Set the Datadog API key

Never write the API key into a file, a command line, or the chat, and never ask the user to paste it.

Each command Claude runs starts a new shell, so a key exported with `! export` in the prompt doesn't reach the next commands. Pass it in a file that only the user can read, outside the repository or ignored by Git, as in `## 2. Configure the installation` of `INSTALL.md`. Use `ENV_FILE=$HOME/.config/ddot-install.env` unless the user names another path.

### What you need to do in a terminal

Run this in your own terminal: it asks for the key without showing it.

```
read -s "k?Datadog API key: " && printf 'export DD_API_KEY=%s\n' "$k" > <ENV_FILE> && chmod 600 <ENV_FILE> && unset k
```

Add `export DD_APP_KEY=...` on a second line to enable Fleet Automation for the Datadog Agent.

### Claude runs

```bash
set -a; source <ENV_FILE>; set +a
test -n "$DD_API_KEY" && echo "DD_API_KEY is set" || echo "DD_API_KEY is missing"
# The key works for DD_SITE: 200, never print the key
curl -s -o /dev/null -w '%{http_code}\n' "https://api.<DD_SITE>/api/v1/validate" --header @<(printf 'DD-API-KEY: %s\n' "$DD_API_KEY")
```

ERROR: `403` — the key is wrong or belongs to another Datadog site: ask the user to fix the file; don't install with it, the OpenTelemetry Collectors would only log the rejections.

---

## Step 3: Apply the installation

[DECISION: APPLY_MODE]

**`script`** — run the installer, with its script and its configuration files pinned to the revision of the guide, `GUIDE_REV`. Not to the `v0.1.0` release tag: it installs the OpenTelemetry Kube Stack Helm chart 0.27.3 with older values than the guide's rules and reference `values.yaml`. The script at `GUIDE_REV` installs the chart version of the guide, but still reports `INSTALLER_VERSION=v0.1.0`, and downloads its configuration files from that tag unless `TESTING_BASE_URL` points elsewhere. This is a workaround: pin both to the next installer release tag once it matches the guide, and remove `TESTING_BASE_URL`.

### Claude runs

```bash
set -a; source <ENV_FILE>; set +a
export DD_INSTALL_FLOW=ddot
export DD_SITE=<DD_SITE>
export K8S_CLUSTER_TYPE=<K8S_CLUSTER_TYPE>
export DEPLOYMENT_ENVIRONMENT_NAME=<DEPLOYMENT_ENVIRONMENT_NAME>
export DD_HOST_PROFILER_ENABLED=<HOST_PROFILER>
export DD_AGENT_ENABLED=<DD_AGENT_ENABLED>
# Only on platforms other than EKS, GKE, and AKS:
# export K8S_CLUSTER_NAME=<K8S_CLUSTER_NAME>
# For Step 4: the entries of Fleet Automation restarted after this time come from this installation
date -u +%s000 > "$HOME/.config/ddot-install-time"
GUIDE_REV=e128a162aad660db8b8349c821ba69c0bd42a78d
KUBE_STACK_BASE=https://raw.githubusercontent.com/DataDog/opentelemetry-examples/$GUIDE_REV/guides/kubernetes/configuration/opentelemetry-kube-stack
# Workaround: the configuration files of the same revision as the script, instead of the v0.1.0 tag
export TESTING_BASE_URL=$KUBE_STACK_BASE
INSTALL_DIR=$(mktemp -d)
curl -fsSL -o "$INSTALL_DIR/install" "$KUBE_STACK_BASE/install"
chmod +x "$INSTALL_DIR/install"
# The chart version it installs, to check against the guide's ### Chart version
grep -n -- '--version' "$INSTALL_DIR/install"
"$INSTALL_DIR/install"
```

An installation made earlier with another release of the installer can run older values than the guide at `GUIDE_REV`: `adapt-otel` compares them with the reference `values.yaml`, and the chart version with the guide's `### Chart version`, in its audit. Some `WARNING` lines are expected, for example when a namespace already exists, and so are `[DEPRECATION]` notes of the chart about component names. The script never deletes anything, so re-running it is safe.

**`gitops`** — don't run the script: the next sync could revert or conflict with it. Read `## Install without the \`install\` script` of `INSTALL.md`, write the same installation into the repository that owns the cluster components, with `eventCollection.collectKubernetesEvents: true` in its `DatadogAgent`, as the reference does, with the API key referenced from a Secret that the repository's secret mechanism creates, and deliver it through that repository's review and sync. When another team owns that repository, report the installation as `blocked` for that owner, with the changes needed.

If the script stops on a conflict check, read its message. An existing operator means an existing setup: skip Step 4, and exit as in `## Done` (existing setup), with what the message says the script did before it stopped. Any other conflict is an error: report its message.

---

## Step 4: Verify the installation

### Claude runs

```bash
# The OpenTelemetry Operator creates the OpenTelemetry Collector pods after the install script's helm command returns
INSTALL_TIME=$(cat "$HOME/.config/ddot-install-time")   # Recorded in Step 3, before the install
kubectl rollout status daemonset/opentelemetry-kube-stack-daemon-collector --namespace opentelemetry-operator-system --timeout=5m
kubectl rollout status deployment/opentelemetry-kube-stack-cluster-collector --namespace opentelemetry-operator-system --timeout=5m
kubectl wait pod --namespace datadog -l app.kubernetes.io/component=agent --for=condition=Ready --timeout=5m
kubectl get pods --namespace opentelemetry-operator-system
kubectl get pods --namespace datadog
kubectl get opentelemetrycollectors --namespace opentelemetry-operator-system
kubectl get instrumentations --namespace opentelemetry-operator-system
kubectl get datadogagent --namespace datadog
# The Kubernetes events: true
kubectl get datadogagent datadog --namespace datadog -o jsonpath='{.spec.features.eventCollection.collectKubernetesEvents}{"\n"}'
```

The `DatadogAgent` status can show `Progressing` for a few minutes after the pods are ready. Expect one `cluster` OpenTelemetry Collector pod, one `daemon` OpenTelemetry Collector pod per node (plus one `host-profiler` pod per node when enabled), the OpenTelemetry Operator, and one Datadog Agent pod per node next to the Datadog Operator and the Datadog Cluster Agent.

Then in Datadog, after a few minutes:

### Claude runs

```bash
pup auth status --site <DD_SITE>
# Only the entries restarted since the installation
pup fleet agents list --filter "cluster_name:<K8S_CLUSTER_NAME>" \
  | jq -c --argjson t "$INSTALL_TIME" '.data[]?.attributes | select((.last_restart_at // 0) > $t) | {hostname, agent_version, otel_collector_distributions, otel_collector_deployment_types}'
# Kubernetes metrics of the OpenTelemetry Collectors: the time of the last point. Datadog maps k8s.cluster.name to the kube_cluster_name tag
pup metrics query --query "avg:k8s.node.cpu.usage{kube_cluster_name:<K8S_CLUSTER_NAME>}" --from 5m | jq -r '.data.series[]? | .pointlist[-1][0]/1000 | todate'
```

Fleet Automation lists one entry per node, the Datadog Agent, with the OpenTelemetry Collectors of the node as attributes: `Datadog OpenTelemetry Collector` in `otel_collector_distributions`, and their deployment types, such as `daemonset`. The new entries take a few minutes to appear. An entry restarted before `INSTALL_TIME` comes from an earlier installation on a node with the same hostname, not from this one. Fleet Automation and the host tags key on the hostname: after a reinstall on the same host, such as a reset local cluster, an entry can keep the `cluster_name` and tags of the earlier installation, so the `cluster_name` filter can return an entry that shows another name. Check the Datadog Agent itself: `kubectl exec <Datadog Agent pod> -n datadog -c agent -- agent status | grep -iE 'cluster[ _-]name|hostname'`.

ERROR: no `k8s.node.cpu.usage` point after `INSTALL_TIME` — the OpenTelemetry Collectors don't export: read their logs for `403` or export errors, then go to `troubleshoot-otel`.
ERROR: pods in `CrashLoopBackOff` or `Pending` — `kubectl describe pod` and `kubectl logs` the failing pod, then go to `troubleshoot-otel`.

---

## Done

**Existing setup:** exit successfully when the Prerequisites found an OpenTelemetry or Datadog resource or CRD, or the script stopped on an existing operator (Step 3). Report `existing setup, nothing installed`, with the components found (the resource types, CRDs, and namespaces from the Prerequisites), and ask the user whether to proceed to `.claude/skills/dd-apm/k8s-otel/adapt-otel/SKILL.md`, which adapts them. If they decline, tell them that nothing was changed on the cluster.

**Installation:** otherwise, exit when ALL of the following are true:
- [ ] The user approved the installation (Step 1)
- [ ] The installation was applied by the script, or delivered or reported as `blocked` for the owner of the GitOps repository (Step 3)
- [ ] The OpenTelemetry Collectors, the OpenTelemetry Operator, the Datadog Operator, and the Datadog Agent are running (Step 4)

When all checks pass, report the verified installation and ask the user whether to proceed to `.claude/skills/dd-apm/k8s-otel/adapt-otel/SKILL.md` to instrument the applications. If they decline, tell them that no application is instrumented yet: the `Instrumentation` injects the DDOT SDKs only into annotated workloads, and they can run `adapt-otel` later.

---

## Security constraints

- Never write a raw API key into any file, command line, or chat message, and never ask the user to paste it
- Never run `kubectl delete` or `helm uninstall` without user confirmation
- Never delete an existing OpenTelemetry Operator, Datadog Operator, or their CRDs to make the installer pass
