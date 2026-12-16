---
name: adapt-otel
description: Adapt a Docker Compose application to DDOT (Datadog OpenTelemetry) - services with no instrumentation, upstream OpenTelemetry SDKs, Datadog SDKs, or a mix, with or without a Datadog Agent or an OpenTelemetry Collector - by inventorying it read-only, auditing it against the rules of Datadog's guide for coding agents, and preparing a Compose override file with the DDOT Collector and the DDOT SDK settings. Keeps the OpenTelemetry instrumentation in place. Only use when the dd-apm router selected the OpenTelemetry on Docker Compose path.
metadata:
  version: "1.0.0"
  author: datadog-labs
  repository: https://github.com/datadog-labs/agent-skills
  tags: datadog,apm,docker,docker-compose,opentelemetry,otel,ddot,migration,opentelemetry-collector
  alwaysApply: "false"
  tools: docker,curl,git,pup
---

# Adapt a Docker Compose application to DDOT with OpenTelemetry

> **Before doing anything else:** Fully resolve all variables in `## Context to resolve before acting`. Do not begin Step 1 until every variable has a concrete value.

> **Common wrong approaches that LOOK like they work but silently fail:**
> - Removing the OpenTelemetry API calls or the OpenTelemetry instrumentation of the application — keep them: DDOT SDKs implement the OpenTelemetry API.
> - Editing the base `docker-compose.yml` in place — put the DDOT Collector and the DDOT SDK variables in an override file (`docker-compose.ddot.yml`): rolling back is then starting without it. When the repository already has an observability overlay that its README or CI applies, such as `docker-compose.tracing.yml`, edit that overlay instead of adding a second one: rolling back is then reverting the commit.
> - Setting `OTEL_SDK_DISABLED=true` to keep an in-app OpenTelemetry SDK off next to `dd-java-agent` — the DDOT SDK Java agent reads it too and turns itself off: no traces, no OTLP metrics (S-09). Disable the in-app SDK in the application's own configuration.
> - Migrating an application that has no Datadog Agent without adding one, or without collecting the container logs with the DDOT Collector — the logs that the DDOT SDKs don't export over OTLP, such as Logback, Log4j 2, winston, and pino logs, then never reach Datadog.
> - Setting `hostname` in the `datadog` exporter of the DDOT Collector — the DDOT Collector ignores it, and reads `DD_HOSTNAME`.

## Triggers

Invoke this skill when:
- The `dd-apm` router selected **OpenTelemetry on Docker Compose**: the application runs with Docker Compose (`docker-compose.yml`, `compose.yaml`), and the user asks for OpenTelemetry, OTel, OTLP, or DDOT, or the services already use an OpenTelemetry SDK
- The user asks to migrate Compose services from upstream OpenTelemetry SDKs or from Datadog SDKs to DDOT SDKs

Do NOT invoke this skill if:
- The application runs on Kubernetes: use the `k8s-otel` sub-skills
- The application runs on Amazon ECS: use `dd-agent-install-ecs`
- The containers are started with `docker run` or scripts without a Compose file: follow the guide's `### Run the OpenTelemetry Collector outside Kubernetes` section directly; this skill covers Docker Compose only
- The user chose Datadog-native APM: use `dd-agent-install-docker`

---

## The guide

This skill applies the rules of Datadog's guide for coding agents, at a pinned revision. Each rule has an ID (`C-xx` OpenTelemetry Collector, `S-xx` DDOT SDKs), a requirement, a fix, and conflicts. Outside Kubernetes, the guide's `### Run the OpenTelemetry Collector outside Kubernetes` section lists the rules that apply, and replaces the Kubernetes ones. **Load only the sections and rules you need**, not the whole 250 KB guide.

### Claude runs

```bash
GUIDE_REV=5d04e676726d37fc26f050439b85c0acaf34ccd7
GUIDE_BASE=https://raw.githubusercontent.com/DataDog/opentelemetry-examples/$GUIDE_REV/guides/kubernetes/configuration/opentelemetry-kube-stack/ddot
# One cache per guide revision, shared by the docker-otel sub-skills: download only what is missing
GUIDE_DIR="${TMPDIR:-/tmp}/dd-apm-guide-$GUIDE_REV"; mkdir -p "$GUIDE_DIR"
for f in ADAPT-EXISTING-CONFIG.md values.yaml; do [ -s "$GUIDE_DIR/$f" ] || curl -fsSL -o "$GUIDE_DIR/$f" "$GUIDE_BASE/$f"; done
G="$GUIDE_DIR/ADAPT-EXISTING-CONFIG.md"
```

Extract what a step needs:

```bash
# A level-3 section, for example the Docker Compose instructions
awk -v h="### Run the OpenTelemetry Collector outside Kubernetes" '/^##/{if(p&&$0!=h)exit} $0==h{p=1} p' "$G"
# A level-2 section, for example "## Adapt applications" or "## Known gaps"
awk -v h="## Adapt applications" '/^## /{p=($0==h)} p' "$G"
# One rule, by ID
awk -v id="S-09" '/^## /{p=0} /^### [A-Z]-[0-9][0-9]:/{p=(index($0,"### " id ":")==1)} p' "$G"
# The link targets that a section uses ([text][ref])
grep -E '^\[[^]]+\]: ' "$G"
```

`values.yaml` (downloaded above) is the reference configuration: read the DDOT Collector image from `opentelemetry-operator.manager.collectorImage` (`repository` and `tag`) and the DDOT SDK activation settings from `instrumentation.env`, never from prose. The guide's prose names a `collector.image` key that `values.yaml` doesn't have.

| Section | Rules | Load when |
|---|---|---|
| `## Instructions for coding agents` | — | Always, Step 1 |
| `### Run the OpenTelemetry Collector outside Kubernetes` | Lists the rules that apply | Always, Steps 1 and 3 |
| `## Adapt applications` | — | Always, for each service |
| `## OpenTelemetry Collector rules` | C-01, C-02, C-04, C-06 to C-09, C-11 | The OpenTelemetry Collector of the application, existing or added |
| `## DDOT SDK environment rules` | S-01 to S-07, S-09, S-10, S-13; S-08 and S-11 through the section's service identity | Always, for the services; S-09 for a Java agent bundled in the image, S-13 from Datadog SDKs |
| `## Known gaps` | — | Always, Step 2 |

The rules about Kubernetes resources don't apply: the `k8s_attributes` processor, C-10, C-12 to C-14, the OpenTelemetry Operator rules O-01 to O-05, and the Datadog Agent and Datadog Operator rules (A-xx). O-06, the compile-time instrumentation of Go, applies to Go services in any environment.

**Ahead of the guide at `GUIDE_REV`** (remove each item when `GUIDE_REV` includes DataDog/opentelemetry-examples#606): the "When the application has no Datadog Agent" paragraph and the `OTEL_SDK_DISABLED` requirement of S-09 come from that pull request. This skill carries them in Step 2 and Step 3.

---

## Context to resolve before acting

Do not ask the user for information you can find yourself.

| Variable | How to resolve |
|---|---|
| `COMPOSE_FILES` | The Compose files that start the application, in order: `docker-compose.yml`, `compose.yaml`, and the `-f` files of its README, Makefile, scripts, or CI workflows |
| `OVERRIDE_FILE` | An observability overlay among `COMPOSE_FILES`, such as `docker-compose.tracing.yml` with an OpenTelemetry Collector service, else `docker-compose.ddot.yml`, a new file |
| `COMPOSE_PROJECT` | `docker compose ls`, or the `name:` of the Compose file, or the directory name |
| `DOCKER_ACCESS` | `docker compose -f <COMPOSE_FILES> ps` works: `yes`; otherwise `no` (inventory from the files only) |
| `SERVICES` | The services of the Compose files that run the application's code, and the middleware (databases, brokers, caches) |
| `DD_SITE` | `DD_SITE` of an existing `dd-agent` service or of `.env`, or ask |
| `DD_ENV` | `DD_ENV` of the services or of the Datadog Agent, or ask. Becomes `deployment.environment.name` (C-11) |
| `DD_HOSTNAME` | The hostname of the existing Datadog Agent (`docker compose exec <DD_AGENT_SERVICE> agent hostname`), else `DD_HOSTNAME` of `.env`, else ask. The DDOT Collector and the Datadog Agent must report the same host |

---

## Step 1: Inventory, read-only

Load `## Instructions for coding agents`, `### Run the OpenTelemetry Collector outside Kubernetes`, and `### 1. Inspect the existing setup` of `## Adapt applications`. Change nothing in this step.

**In the repository**, for each service: language and runtime, image build (Dockerfile or a prebuilt image), SDK packages and resolved versions, activation (`-javaagent`, `--require`, CLR profiler, Orchestrion, `ddtrace-run`), code that registers a `TracerProvider`, `MeterProvider`, or `LoggerProvider` (for example the OpenTelemetry Spring Boot starter), every `OTEL_*` and `DD_*` setting (`environment`, `env_file`, `.env`, Dockerfile `ENV`, startup scripts), and destinations. Then the components: a Datadog Agent service (`gcr.io/datadoghq/agent`, `datadog/agent`), an OpenTelemetry Collector service and its configuration, and the Docker labels (`com.datadoghq.tags.*`, `com.datadoghq.ad.*`).

**In Docker**, when `DOCKER_ACCESS` is `yes`:

### Claude runs

```bash
docker compose -f <COMPOSE_FILE> config --services
# dd-shim: APM Instrumentation (Single Step Instrumentation) injects a Datadog tracer into every new container of this host
docker system info --format '{{.DefaultRuntime}}'
docker compose -f <COMPOSE_FILE> ps --format 'table {{.Service}}\t{{.Image}}\t{{.State}}\t{{.Status}}'
# The effective environment of each running service: what the image, env_file, and environment give together
docker compose -f <COMPOSE_FILE> exec <SERVICE> env | grep -E '^(DD|OTEL|JAVA_TOOL_OPTIONS|NODE_OPTIONS)' | sed -E 's/(KEY|TOKEN)=.*/\1=<redacted>/'
# The startup configuration line of a Datadog SDK: its service, env, version, and Agent URL in effect
docker compose -f <COMPOSE_FILE> logs --no-color <SERVICE> | grep -m1 -E 'DATADOG TRACER CONFIGURATION|DATADOG CONFIGURATION'
# Errors of each service before the change
docker compose -f <COMPOSE_FILE> logs --no-color --since 1h <SERVICE> | grep -iE 'error|exception|refused' | sort | uniq -c | sort -rn | head
```

For the services that already report to Datadog APM, record the `service`, `env`, and `version` in effect, from the startup line or Datadog APM (S-11):

```bash
pup traces search --query "env:<DD_ENV>" --from 1d --limit 200 | jq -r '.data[]?.attributes | "\(.service) \(.env // "-") \(.custom.version // "-")"' | sort | uniq -c
```

Record also how each service logs (plain text or JSON with the trace IDs, S-10), and its health before the change: drive the main flows, preferably with the repository's load generator, so that `verify-otel` tells a pre-existing failure from one that the migration causes.

Show the inventory to the user as two tables, and **stop for confirmation**:

| Service | Language and runtime | Starting point | Activation | Providers registered in code | Destinations | Logs |
|---|---|---|---|---|---|---|

Starting point: `none`, `upstream OpenTelemetry`, `Datadog SDK`, or `mixed` (from `### 1. Inspect the existing setup`). Ruby, PHP, and web server modules such as `nginx-datadog` have no DDOT SDK: keep their SDK, pointed at the Datadog Agent (S-13).

| Component | Compose file | Image and version |
|---|---|---|

---

## Step 2: Audit against the rules, read-only

Load the rules that `### Run the OpenTelemetry Collector outside Kubernetes` lists for the inventory, and `## Known gaps`. Compare the version of each Datadog SDK with the minimums of `### 2. Install or reuse one SDK`, and look for SDKs that the image downloads without a version, such as `dd-java-agent` from a `latest` URL (S-09).

Look for these traps in particular:
- **`OTEL_SDK_DISABLED=true`**, the `otel.sdk.disabled=true` system property, or the same key in an OpenTelemetry configuration file, on a JVM that will run `dd-java-agent`: the DDOT SDK Java agent reads them and turns off its tracing, its OpenTelemetry metrics and logs, and its runtime metrics (`OtelEnvironmentConfigSource` in `dd-trace-java`, observed with 1.69.1). Applications that start the OpenTelemetry Spring Boot starter in their code often set it. `to apply`: disable the in-app SDK in the application's own configuration instead (ahead of the guide, DataDog/opentelemetry-examples#606).
- **Logs that only the standard output carries:** with the DDOT SDKs, only the OpenTelemetry Logs API logs go over OTLP in Java and Go, and Python and .NET also export their `logging` and `ILogger` logs (S-10). Logback, Log4j 2, `java.util.logging`, winston, pino, bunyan, and the NestJS logger stay on the standard output. Applications migrated from upstream OpenTelemetry SDKs often have no collection of the standard output, because the upstream instrumentation exported these logs over OTLP.
- **Instrumentation libraries that register themselves:** the `*-autoconfigure` artifacts of the OpenTelemetry instrumentation libraries, such as `opentelemetry-aws-sdk-2.2-autoconfigure`, register their interceptor through SPI whatever the in-app SDK does: next to the DDOT SDK Java agent, they instrument the same calls a second time. `to apply`: replace them with the library artifact (`opentelemetry-aws-sdk-2.2`, compile scope), and register the interceptor in code only when the in-app SDK runs. Look also for code that wraps clients unconditionally, such as `OkHttpTelemetry`.
- **Monitors, SLOs, and dashboards** of the services that move from a Datadog SDK (S-13): those that filter on `resource_name`, on a Datadog APM operation name that S-13 says changes, on the HTTP tags, or on runtime metrics are `blocked` until the user updates them.
- **Tests and dashboards of the other backends**, such as trace assertions against Jaeger, for the services that move from an upstream OpenTelemetry SDK: the OpenTelemetry semantics of the DDOT SDKs cover HTTP. Observed with `dd-trace-go` v2.12.0 and `dd-trace` 6.27.0: the Go database spans keep Datadog attribute names (`db.name`, `out.host`, `sql.query_type`, no `db.statement` or `db.query.text`), the Node.js Redis spans carry `db.type`, not `db.system`, and server spans are named `<METHOD> <route>`. Report the assertions that match these names as `blocked` until the user updates them.

For each rule, record one finding, with the rule ID as its stable ID:

| Rule | Component | Status | Change needed |
|---|---|---|---|

Status: `already satisfied`, `to apply`, `skipped` (with the reason), or `blocked` (a known gap or a missing value). Follow each rule's **Conflicts** line; when it doesn't cover the conflict, ask the user.

[DECISION: changes] Ask the user to approve the `to apply` findings, with these defaults. When you recommend DDOT components, give their status: DDOT SDKs are in Preview, and the DDOT Collector is in Public Preview. Preserve explicit disables and intentional secondary exporters unless the user approves a change.

| Decision | Default | Alternative |
|---|---|---|
| OpenTelemetry Collector | The DDOT Collector as a Compose service, `ddot-collector`, with the image of `opentelemetry-operator.manager.collectorImage` in `values.yaml` | An existing OpenTelemetry Collector service, adapted (C-01 to C-11); or the Agent's Collector (the DDOT Collector bundled in the Datadog Agent), generally available, when a separate service isn't an option; or OTLP ingest in the Datadog Agent |
| Datadog Agent | Keep an existing one. When the application has none, add a `dd-agent` service that collects the container logs, the container metrics, and the DDOT SDK add-ons such as Remote Configuration (ahead of the guide, #606) | The DDOT Collector collects the container logs, container metrics, and host metrics, as the `daemon` OpenTelemetry Collector does on Kubernetes, and a `dd-agent` service runs only for the DDOT SDK add-ons (beyond the guide, see `### Container logs and metrics collected by the DDOT Collector`); or no Datadog Agent: the standard output logs and the DDOT SDK add-ons (Live Debugger, Dynamic Instrumentation, Continuous Profiler, Data Streams Monitoring) don't reach Datadog: report them as `blocked` |
| SDK delivery (`### 2. Install or reuse one SDK`, S-09) | The Datadog SDK of the image, when it already has one, configured by environment variables | Add the DDOT SDK to the image: a rebuild, with a tag that tells it from the released one, such as `<release>-ddot` |
| In-app OpenTelemetry SDK next to a DDOT SDK | Disable it in the application's own configuration, such as `otel.sdk.disabled: true` in the `application.yml` of a Spring Boot application; register the upstream instrumentation libraries only when it runs | Keep the upstream SDK on that service, without a DDOT SDK |
| Logs linked to traces (S-10) | JSON lines with the trace and span IDs (`DD_LOGS_INJECTION=true`), collected by the Datadog Agent from the standard output, such as Spring Boot structured logging (`LOGGING_STRUCTURED_FORMAT_CONSOLE`) | Keep plain text: the logs aren't linked to the traces |
| Trace sampling after the switch (S-13) | Compute each service's keep rate before the switch (ingested traces divided by requests); close to 1, no sampling; lower, a `probabilistic_sampler` in the `traces/sampling` pipeline, after the Datadog connector (C-02) | Sample in each SDK (`DD_TRACE_SAMPLE_RATE`) |
| Go instrumentation (O-06) | Orchestrion with the DDOT SDK for Go, with only the integrations the application needs; the OpenTelemetry API spans aren't bridged before `dd-trace-go` v2.13.0 (`## Known gaps`). See the Go notes of Step 3 | The upstream OpenTelemetry SDK for Go, with no DDOT SDK features |
| Runtime below the SDK's minimum, such as Node.js 20 for the DDOT SDK for Node.js 6.x | Upgrade the runtime of the image | The SDK's older release line that supports the runtime, such as the DDOT SDK for Node.js 5.x, from 5.110.0, for Node.js 18 and 20; or keep the service on its current instrumentation |
| Middleware monitoring | Keep what monitors it today, such as the Datadog Agent's Autodiscovery checks | `skipped` |

---

## Step 3: Prepare the changes in Git

Work on a new branch; don't run the application with the changes yet. Load the whole rule of each `to apply` finding before writing its change: the audit leaves out the **Fix** bullets. Put the changes in `OVERRIDE_FILE`: a new `docker-compose.ddot.yml` next to the application's Compose file, so that the default `docker compose up` stays unchanged, or the existing observability overlay, edited in place:

1. **The DDOT Collector service and its configuration** (`ddot-collector/config.yaml`, or the configuration file of the existing OpenTelemetry Collector, rewritten), from the example of `### Run the OpenTelemetry Collector outside Kubernetes`: the image of `opentelemetry-operator.manager.collectorImage` in `values.yaml`, `DD_HOSTNAME`, and `DD_OTELCOLLECTOR_CONVERTER_FEATURES=pprof,zpages` (a workaround: OTEL-3513; check the converter of a newer version). The configuration keeps the Datadog connector before any sampling (C-02), `resource/global` with `action: insert` for `deployment.environment.name` (C-11), and `cumulative_to_delta` in a metrics pipeline that receives cumulative metrics (C-06): the guide's example leaves it out, and `pprof,zpages` stops the converter from adding it. Keep a secondary exporter of the existing OpenTelemetry Collector, such as Jaeger, in the traces pipeline, with the `otlp_http` type: `otlphttp` is a deprecated alias. Don't add the `k8s_attributes` processor.
2. **The Datadog Agent service**, when the application has none (ahead of the guide, #606): the same version as the DDOT Collector, the same `DD_HOSTNAME`, log collection of all the containers except its own (`DD_LOGS_CONFIG_CONTAINER_COLLECT_ALL`, `DD_CONTAINER_EXCLUDE_LOGS: "name:dd-agent"`), APM and DogStatsD non-local traffic, the Docker socket, `/proc`, and cgroup volumes, and `cgroup: host`: on cgroup v2 the Datadog Agent otherwise warns that it doesn't run in the host cgroup namespace ([Docker Agent](https://docs.datadoghq.com/containers/docker/), [Docker log collection](https://docs.datadoghq.com/containers/docker/log/)).
3. **Each migrated service:**
   - the DDOT SDK activation settings of S-01 from `instrumentation.env` in `values.yaml`, all of them, never only OTLP export or only OpenTelemetry semantics, with `DD_LOGS_OTEL_ENABLED=false` for Python, Node.js, and .NET (S-01, S-10);
   - `OTEL_EXPORTER_OTLP_ENDPOINT=http://ddot-collector:4318`, and `DD_AGENT_HOST` pointed at the Datadog Agent service for the add-ons (S-02);
   - the service identity: `OTEL_SERVICE_NAME` and `OTEL_RESOURCE_ATTRIBUTES` (`deployment.environment.name`, `service.version`), set from the same variables as `DD_SERVICE`, `DD_ENV`, and `DD_VERSION`, which stay (S-11). Also the Docker labels of Unified Service Tagging, `com.datadoghq.tags.service`, `com.datadoghq.tags.env`, and `com.datadoghq.tags.version`, from the same variables, so that the Datadog Agent tags the container logs ([Unified Service Tagging](https://docs.datadoghq.com/getting_started/tagging/unified_service_tagging/?tab=docker));
   - `depends_on: [ddot-collector]`;
   - when the Docker daemon's default runtime is `dd-shim` (Step 1): `DD_INSTRUMENT_SERVICE_WITH_APM=false`, so that APM Instrumentation doesn't inject a second Datadog tracer next to the DDOT SDK or the OpenTelemetry SDK ([Single Step APM Instrumentation on Docker](https://docs.datadoghq.com/tracing/trace_collection/automatic_instrumentation/single-step-apm/docker/), "Remove instrumentation for specific services");
   - for a JVM with `dd-java-agent`: no `OTEL_SDK_DISABLED`; the in-app SDK disabled in the application's configuration (Step 2);
   - `DD_RUNTIME_METRICS_ENABLED=true` for Go, Node.js, and .NET (S-07; the default in Java). Go sends its runtime metrics over OTLP only when the application imports `ddtrace/opentelemetry/metric`; otherwise, as `runtime.go.*` through DogStatsD to the Datadog Agent;
   - for Go with Orchestrion: list the integrations of the service in `orchestrion.tool.go`, without `orchestrion/all/v2`, and without `net/http` next to a web framework integration such as Gin: both create a server span for each request. `orchestrion pin`, also with `-validate`, adds `orchestrion/all/v2` back: remove it after each run. Set `DD_TRACE_REMOVE_INTEGRATION_SERVICE_NAMES_ENABLED=true`, or the `gorm` and `database/sql` spans appear as the services `gorm.db` and `mysql.db`. `dd-trace-go` v2.12.0 doesn't support the `baggage` propagator of `OTEL_PROPAGATORS`, and logs a warning at startup: harmless.
   - when an in-app OpenTelemetry SDK stays in the image, gate its start on the DDOT SDK, such as `if (!globalThis._ddtrace)` around `NodeSDK.start()`, or `!built.WithOrchestrion` (`github.com/DataDog/orchestrion/runtime/built`) around the Go SDK setup.
4. **Image changes**, when the SDK isn't in the image: following `### 2. Install or reuse one SDK` and S-09, with a pinned SDK version.

While writing the changes:
- **How Compose merges the override file:** `environment` and `labels` merge per key, `command`, `entrypoint`, and `image` are replaced, and `depends_on`, `volumes`, and `ports` add to the base file's. Check the merged result with `docker compose -f <COMPOSE_FILE> -f docker-compose.ddot.yml config`, and redact its output: it prints the interpolated environment, keys included.
- **Secrets stay out of the files:** `DD_API_KEY: ${DD_API_KEY}`, from the user's shell or a `.env` file that Git ignores. Never write the key, and check that `.env` is in `.gitignore`.
- **Unknown values are placeholders** (`<DD_HOSTNAME>`), listed in the report.
- **Workarounds get a comment** next to the setting: what it works around, the issue, and what to remove once it's fixed.
- **Memory of the Java services:** a DDOT SDK Java agent added to a service that had no Java agent adds non-heap memory, about 100 to 150 MiB, an estimate that isn't measured yet; one dry run with Spring Boot services and `dd-java-agent` 1.69.1 saw 200 to 340 MiB more after load, without a fixed `-Xmx`. Compare with `docker stats` before and after the switch of the first service, and raise the `mem_limit` or `deploy.resources.limits.memory` of a service close to its limit.

Write the commands in the README of the change: with a new override file, start with `docker compose -f <COMPOSE_FILE> -f docker-compose.ddot.yml up -d`, roll back with `docker compose -f <COMPOSE_FILE> up -d`; with the existing overlay, roll back by reverting the commit and rebuilding. Show the diff, and commit only when the user asks.

### Container logs and metrics collected by the DDOT Collector

Beyond the guide, when the user chose the DDOT Collector for the container logs and metrics (Step 2). Tested with `datadog/ddot-collector:7.86.0` (OpenTelemetry Collector Contrib components v0.163.0), Docker Compose, Java, Node.js, and Go services (2026-12-16).

- **Volumes of the `ddot-collector` service:** `/var/run/docker.sock:/var/run/docker.sock:ro`, `/var/lib/docker/containers:/var/lib/docker/containers:ro`, `/proc:/hostfs/proc:ro`, `/sys:/hostfs/sys:ro`, `/:/hostfs:ro`, and a named volume for the read positions of the logs, such as `ddot-collector-storage:/var/lib/otelcol/file_storage`.
- **The `dd-agent` service, for the add-ons only:** `DD_LOGS_ENABLED: "false"`, `DD_PROCESS_CONFIG_PROCESS_COLLECTION_ENABLED: "false"`, and `DD_CONTAINER_EXCLUDE_METRICS: "name:.*"`, so that the container metrics aren't reported twice; its Docker socket stays, for the container tags of DogStatsD.
- **The Docker labels** `com.datadoghq.tags.service`, `com.datadoghq.tags.env`, and `com.datadoghq.tags.version` on each migrated service: the DDOT Collector reads them to set the service identity of the container logs.

Receivers and extensions to add to the DDOT Collector configuration, with `receiver_creator/logs` in the `logs` pipeline, and `docker_stats` and `host_metrics` in the `metrics` pipeline, before `cumulative_to_delta`:

```yaml
receivers:
  receiver_creator/logs:
    watch_observers: [docker_observer]
    receivers:
      # A missing label is an empty string, not nil. k8s_*: the containers that cri-dockerd runs for a Kubernetes
      # cluster on the same Docker engine, such as Docker Desktop or Rancher Desktop; that cluster collects them.
      filelog/ust:
        rule: type == "container" && port == 0 && !(name matches "^k8s_") && labels["com.datadoghq.tags.service"] != ""
        config: &filelog
          include:
            - /var/lib/docker/containers/`container_id`/`container_id`-json.log
          # From the start of each file, or the first lines of a new container are lost, with the read positions in
          # file_storage, so that a restart neither re-reads nor skips lines.
          start_at: beginning
          storage: file_storage
          operators:
            - type: container
              format: docker
              add_metadata_from_filepath: false
            # Add a JSON parser for the JSON logs of the application here (see below).
        resource_attributes:
          service.name: '`labels["com.datadoghq.tags.service"]`'
          service.version: '`labels["com.datadoghq.tags.version"]`'
          deployment.environment.name: '`labels["com.datadoghq.tags.env"]`'
      filelog/other:
        rule: type == "container" && port == 0 && !(name matches "^k8s_") && labels["com.datadoghq.tags.service"] == ""
        config: *filelog
        resource_attributes:
          service.name: '`image`'
  docker_stats:
    endpoint: unix:///var/run/docker.sock
  host_metrics:
    root_path: /hostfs
    scrapers: {cpu: {}, load: {}, memory: {}, disk: {}, filesystem: {}, network: {}, paging: {}, processes: {}}
processors:
  filter/k8s_containers:
    error_mode: ignore
    metrics:
      metric:
        - IsMatch(resource.attributes["container.name"], "^k8s_")
extensions:
  docker_observer:
    endpoint: unix:///var/run/docker.sock
    # One port-less endpoint per container: without it, one endpoint per exposed port, and a container with several
    # ports gets one filelog receiver per port, each reading the same file.
    include_all_containers: true
  file_storage:
    directory: /var/lib/otelcol/file_storage
    create_directory: true
```

- **JSON logs:** parse them with a `json_parser` into an attribute, move the message to the body, and take the severity from the level. Remove a parsed `log` attribute: Datadog reads a `log` attribute as the message, and stores an empty `message`. Spring Boot's ECS format nests the level and the logger in `log` (`{"log":{"level":"INFO","logger":"..."}}`): take the severity from `attributes.app_log.log.level`, move `log.logger` to `logger.name`, and remove `log`, `service` (Spring Boot's own version), and `ecs` before flattening. Test the operators with a throwaway DDOT Collector, a sample line, and the `debug` exporter before the rollout. `?[...]` isn't valid in their `if` expressions: write `attributes["app_log"] != nil and attributes["app_log"]["@timestamp"] != nil`.
- **Limits:** the logs have no `source`, so the log pipelines of the Datadog integrations don't apply; the read position key includes the endpoint's IP address, so a container that restarts with another address is read again from the beginning; the DDOT Collector's logger samples repeated messages, so it prints only about ten `starting receiver` lines: count the open log files instead (`docker exec <DDOT_COLLECTOR> sh -c 'ls -l /proc/[0-9]*/fd' | grep -c json.log`).

---

## Step 4: Check the OTLP endpoint, then roll out

[DECISION: rollout] Ask before starting the DDOT Collector and before each service restart.

Start the DDOT Collector, and the Datadog Agent when Step 3 added it, then check that the OTLP endpoint answers from the application's network. Any HTTP status code proves it's reachable; `000` means it isn't.

When the existing OpenTelemetry Collector publishes the OTLP ports on the host, such as `4318:4318`, the DDOT Collector can't publish them while it runs (`port is already allocated`). Keep the old one running until the last service is switched, so that the services not yet switched keep exporting: start the DDOT Collector without the published ports, with a temporary file outside the repository (`services: {ddot-collector: {ports: !reset []}}`, added as the last `-f`), then remove the old OpenTelemetry Collector (`up -d --remove-orphans ddot-collector` without the temporary file).

### Claude runs

```bash
docker compose -f <COMPOSE_FILE> -f <OVERRIDE_FILE> up -d ddot-collector
docker compose -f <COMPOSE_FILE> -f <OVERRIDE_FILE> logs --no-color ddot-collector | grep -iE 'error|Everything is ready' | head
# The network of the project: <COMPOSE_PROJECT>_default unless the Compose file names others
docker run --rm --network <COMPOSE_PROJECT>_default curlimages/curl -s -o /dev/null -w '%{http_code}\n' \
  -X POST -H 'Content-Type: application/json' -d '{}' http://ddot-collector:4318/v1/traces
```

ERROR: `000` — **stop: don't switch the services.** The DDOT Collector isn't on the services' network, or isn't running: check `docker compose ps` and its logs, then `troubleshoot-otel`.

Then switch the services one at a time (S-13): `docker compose -f <COMPOSE_FILE> -f <OVERRIDE_FILE> up -d <SERVICE>`, record its `ROLLOUT_TIME` (`docker inspect -f '{{.State.StartedAt}}' <CONTAINER>`), and check that its traces arrive in Datadog (`verify-otel` Step 4) before the next one.

---

## Done

Exit when ALL of the following are true:
- [ ] The user confirmed the inventory (Step 1) and approved the changes (Step 2)
- [ ] Every rule that `### Run the OpenTelemetry Collector outside Kubernetes` selects has a status: `applied`, `already satisfied`, `skipped` with a reason, or `blocked`
- [ ] The changes are on a branch, and the OTLP endpoint check passed from the application's network (Step 4)

When the services run with the changes, ask the user whether to proceed to `.claude/skills/dd-apm/docker-otel/verify-otel/SKILL.md` to verify telemetry. If they decline, offer to generate the onboarding report with `onboarding-summary-otel`, with the verification reported as `untested`.

---

## Security constraints

- Never write a raw API key into any file, command line, or chat message; reference `${DD_API_KEY}` from the user's shell or a `.env` file that Git ignores
- Read-only in Steps 1 and 2; never run `docker compose up`, `down`, `restart`, or `rm` without user confirmation
- When the user asks for a dry run or a plan, stop at each `[DECISION]` with the read-only results, and ask whether to apply: approving a plan isn't approving a change to the running application
- Never remove the OpenTelemetry instrumentation, an explicit disable, or a secondary exporter without user approval
- Redact keys and tokens from the output you show or keep, such as `docker compose config`, which prints the interpolated environment
