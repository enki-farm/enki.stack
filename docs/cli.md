# enkictl CLI

The Python CLI collects platform intent and calls Helm, Kustomize and kubectl
directly. It does not call the shell installers. Helm values and Kubernetes
manifests remain the source of truth; orchestration pins live in
[`helm/platform.yaml`](../helm/platform.yaml).
Component-specific composition, credentials and readiness live in
[`cli/enkictl/components/`](../cli/enkictl/components/); ownership and execution
are shared across platform services and applications. The superseded core shell
installers have been removed.

## Install the tooling

Use Python 3.12 or newer, Helm 3 or 4, and kubectl compatible with your server.
Standalone Kustomize is optional; kubectl's embedded Kustomize is the fallback.
Run from this checkout, or supply `--stack-root /path/to/enki.stack` on deployment
commands. The CLI neither provisions Kubernetes nor changes kubeconfig.

```bash
python -m pip install -e .
enkictl --help
```

### Optional command plugins

Installed Python packages can expose a Typer command group through the
`enkictl.plugins` entry-point group. The entry-point name is the top-level
command, and its value is a `typer.Typer` application. Installed commands appear
in `enkictl --help`; no plugin is required by core. Duplicate plugin names are
unavailable, and plugins cannot replace core commands. Load failures are
reported without blocking unrelated core commands.

Plugins may use the explicitly exported operations in `enkictl.api`; other
modules are internal. This API is experimental and may change before a stable
release. Plugins are trusted Python code, not a security sandbox.
The LibreChat helpers configure instance-specific Helm values and render RAG and
Redis resources; they do not install an instance or provide tenant isolation.

Do not apply legacy whole-stack overlays alongside the CLI on the same installation.
Only fresh installations and subsequent CLI-owned updates are supported; legacy
resources are never silently adopted.
Inventory schema 2 records explicit component ownership. Prior CLI inventory
schemas are rejected, not converted or discarded. Use the original CLI to
operate an old installation and back up state before creating a fresh one.
In-place domain, GPU-management and certificate-mode/environment migrations are
not supported for affected installed components: uninstall those components and
their dependents first (retaining data), revise the profile, then
reinstall. Ordinary reruns reconcile the same topology and preserve credentials.
Changing unused domain/auth settings does not require removing an unrelated
standalone GPU Operator.

## Components and selection

```bash
enkictl component list -p profiles/customer/profile.yaml
enkictl init -p profiles/customer/profile.yaml
enkictl init --component auth --component kserve -p profiles/customer/profile.yaml
enkictl install -p profiles/customer/profile.yaml --dry-run
enkictl install -p profiles/customer/profile.yaml
enkictl uninstall -p profiles/customer/profile.yaml --dry-run
enkictl validate auth kserve -p profiles/customer/profile.yaml --render
enkictl preflight auth kserve -p profiles/customer/profile.yaml
enkictl component install auth kserve -p profiles/customer/profile.yaml --dry-run
enkictl component install auth kserve -p profiles/customer/profile.yaml
enkictl component install monitoring -p profiles/customer/profile.yaml
enkictl component uninstall kserve -p profiles/customer/profile.yaml --dry-run
```

| Target | Includes | Required components |
| --- | --- | --- |
| `certificates` | cert-manager, platform issuance/export, conditional self-signed trust-manager/Bundle | None |
| `ai-gateway` | Envoy Gateway and AI Gateway controllers/CRDs plus the shared HTTPS Gateway | certificates |
| `auth` | Managed Dex or direct external OIDC provider configuration | ai-gateway |
| `monitoring` | Prometheus/Grafana, optional Tempo, dashboards, scrapes, Grafana OAuth and conditional trust reloader | auth |
| `gpu-operator` | NVIDIA GPU Operator with the existing DGX OS driver | None |
| `kserve` | KServe, LLMInferenceService and runtime configs | certificates, ai-gateway |
| `zot` | Authenticated OCI registry, storage, route and KServe pull credentials | ai-gateway |

KServe includes the KitOps ClusterStorageContainer for `kit://` ModelKits.
Zot creates `inference/kit-secret` with its read-only credentials. For other
registries, namespaces or installations without Zot, provide appropriate
`KIT_USER` and `KIT_PASSWORD` keys in `kit-secret`. Image-pull Secrets such as
`zot-pull` do not supply these credentials to the KitOps process. Custom
predictors specify the URI in their `STORAGE_URI` environment variable.
Zot reinstalls restore its credentials in the managed `inference/kit-secret`;
use a separate namespace for KitOps credentials for another registry.

Zot is included in the full-core defaults and requires the profile's domain and
TLS settings and creates the `zot` and `inference` namespaces.

```bash
enkictl init --component zot -p profiles/customer/profile.yaml
enkictl validate zot -p profiles/customer/profile.yaml --render
enkictl component install zot -p profiles/customer/profile.yaml
```

These are supported stack configurations, not the minimum upstream product
dependencies. In particular, Envoy Gateway and AI Gateway deliberately remain
one target because their current extension-service configuration is coupled.

The KServe CRD charts both contain `clusterstoragecontainers.serving.kserve.io`.
The CLI keeps that CRD solely in the `kserve-crd` release, excluding it from
`kserve-llmisvc-crd` through the Helm post-renderer during previews and installs.
The LLM-specific CRDs are still installed. This avoids changing the shared CRD's
Helm release annotation or forcing field conflicts. If an earlier install failed
on that annotation conflict, rerun the same install command with the retained
inventory; do not delete the CRD or use `--force-conflicts`.

CRD installation polls for `Established=True` for up to 120 seconds, tolerating
missing or null conditions while the API server initializes status. This avoids
`kubectl wait` accessor errors on newly created CRDs. A timeout reports the CRD
name and its last conditions; API access errors are not retried or suppressed.

Ownership labels are added to resource metadata and supported workload pod
templates. KServe `LLMInferenceServiceConfig.spec.template` is a PodSpec, not
a pod template with metadata, and is left unchanged. If runtime-config
installation previously failed with `.spec.template.metadata: field not declared
in schema`, rerun the component install with the retained inventory after
updating the CLI.

The CLI also normalizes whole-core CPU quantities in LLM config containers
(`4000m` to `"4"` and numeric values to strings) to match controller serialization.
CPU amounts are unchanged; this avoids Helm server-side apply conflicts on
semantically identical values without forcing ownership from the controller.

Top-level `install` uses the selected `desired.components` saved by `init` in
the adjacent `inventory.yaml`. It installs selected components and their
dependencies in one dependency order, stopping on failure while retaining
recovery inventory. Applications such as LibreChat remain opt-in. Without a
saved selection, install uses full-core defaults. An empty selection is rejected.

Failed Helm, Kustomize and kubectl commands report their exit code and full
captured stderr/stdout, including partial output on timeout. This applies to
`kubectl apply` as well as readiness waits. Command arguments and stdin are not
added to the error, but tools can echo manifest bodies, Helm values and
credentials in their output. Diagnostics are not redacted or truncated: treat
terminal output and captured logs as sensitive, and remove secrets before
sharing them. Installation failures retain the inventory for recovery.

Top-level `uninstall` removes all inventory-recorded components in reverse
dependency order, including failed or partially installed items, regardless of
the current desired selection. Already removed
items are skipped unless `--purge` is requested to clean up their retained data.
It previews all removals before confirmation and preserves data by default.
Use `component install/uninstall` for individual operations.

Named installs are additive. Missing dependencies are previewed and installed in
dependency order. Already-installed dependencies are checked for ownership and
readiness, not silently upgraded; name a dependency explicitly to reconcile it.
No-target `init`, `validate` and `preflight` use the full-core defaults, with GPU
Operator only for `gpu: operator`. No-target `component install` uses the
component selection saved by `init`; without a saved selection it uses the
full-core default.
`component list` shows all entries in the shared local inventory with their
recorded status, including failed, in-progress, and removed entries.
They do not query Kubernetes or report live health. A partially installed
component can have applied resources but still be marked `failed`; rerun its
install command to reconcile it rather than editing the inventory status.
Explicit `component install <name>` commands persist their results in the
profile's adjacent `inventory.yaml` under `components`. Dependencies installed
along the way are recorded too, and unrelated inventory entries are preserved.
These commands do not change the `desired` selection saved by `init`; a dry run
does not record an installation.

Named uninstalls remove only those targets, in reverse dependency order, and
leave dependencies installed. Removal is refused while another active or
partially installed managed component needs a selected dependency; remove the
dependents explicitly first. There is no cascade or automatic orphan cleanup.
No-target `component uninstall` operates on all inventory-recorded components, not the
current default list. External workloads are not tracked as component dependents:
review controller users before removal.

AI Gateway without monitoring, or with `tempo: false` in the profile, warns that
traces cannot be delivered to Tempo. Tempo is enabled by default and can be
disabled independently of Prometheus/Grafana. This does not disable tracing or
pull monitoring/auth in as dependencies.
Monitoring owns DCGM scraping unless `gpu: none` is selected; GPU Operator does
not require Prometheus CRDs, and KServe's controller does not require GPU
Operator or advertised GPU capacity.

### Partial profile requirements

Only selected components being installed/reconciled require their secrets and
assets. For example, a standalone GPU installation needs no domain, TLS, Dex
connector or storage class:

```yaml
schema_version: 1
platform: dgx-spark
context: spark
gpu: operator
```

```bash
enkictl init --component gpu-operator -p profiles/gpu/profile.yaml
enkictl component install gpu-operator -p profiles/gpu/profile.yaml
```

Use the same profile when adding components to that installation.
`gpu-operator` requires `gpu: operator` rather than overriding intent.
Components other than `gpu-operator` need domain/TLS. Dex auth loads its
connector; monitoring needs `auth.grafana_viewer_group`. External OIDC
consumers require their client credentials in the profile's private secrets file.
Already-installed certificate/auth dependencies do not require re-supplying
their solver/connector inputs for a consumer-only operation. Complete existing
profiles remain valid for fresh installations.

## Models

Models are opt-in and managed by the same profile inventory as components.
The CLI installs missing KServe and gateway dependencies, checks ownership,
and does not adopt manually installed resources. Existing installations of
`fast`, `bge-embeddings`, `huggingface-cache`, or the gateway policy must be
backed up and migrated explicitly before using these commands; remove the
unmanaged resources only after reviewing their data and dependent workloads.

For the default text model, add one or more strong client keys to the profile's
private `secrets.yaml` (preserve its existing fields):

```yaml
components:
  model-access:
    client-one: "REPLACE_ME_WITH_STRONG_GENERATED_KEY"
```

Restrict the file to mode `0600`. Existing keys from `models/.env` can be
transferred to this mapping without changing their client names or values.
Never commit the file or print the keys. Then:

```bash
enkictl model install default -p profiles/customer/profile.yaml --dry-run
enkictl model install default -p profiles/customer/profile.yaml
enkictl model install embedding -p profiles/customer/profile.yaml
enkictl model status -p profiles/customer/profile.yaml
enkictl model uninstall default -p profiles/customer/profile.yaml --dry-run
enkictl model uninstall default -p profiles/customer/profile.yaml
```

Omitting the model name selects `default`. The default model uses the profile's
`ai.<domain>` hostname and requires a shared GPU resource; the ARM64 CPU-only
embedding model is cluster-local and required by LibreChat RAG. Model installs
wait for InferenceService readiness; the default also waits for the generated
HTTPRoute and gateway SecurityPolicy. A dry run defers checks that need
dependencies not yet installed and reports that readiness has not been verified.

Both models share a 100Gi `local-path` PVC. Removing either model retains the
cache and shared gateway policy and keys. Full profile uninstall preserves the
PVC and Secret unless `--purge` is explicitly confirmed. The CLI refuses to
remove the managed embedding model while LibreChat is installed, or remove
the shared gateway policy while labeled routes remain. Reconcile changed
gateway keys with `enkictl component install model-access -p <profile>`.
Verify actual gateway authentication and block direct predictor bypass before
relying on the policy.

The supported manifests are in [models/default](../models/default) and
[models/embedding](../models/embedding); [models/experimental](../models/experimental)
is a local, ignored workspace and its contents are not distributed.

## Optional components: LibreChat

LibreChat and its RAG API, PostgreSQL/pgvector database, upload storage,
self-hosted artifact bundler and protected routes are managed as one component.
SearXNG and Crawl4AI are components too:

```bash
enkictl component install searxng -p profiles/customer/profile.yaml
enkictl component install crawl4ai -p profiles/customer/profile.yaml
enkictl component install librechat -p profiles/customer/profile.yaml --dry-run
enkictl component install librechat -p profiles/customer/profile.yaml
enkictl component install librechat -p profiles/customer/profile.yaml \
  --with-code-interpreter --dry-run
enkictl component uninstall librechat -p profiles/customer/profile.yaml --dry-run
enkictl component uninstall librechat -p profiles/customer/profile.yaml
enkictl component uninstall librechat -p profiles/customer/profile.yaml --purge
```

LibreChat uses the profile's `chat.<domain>` hostname and requires `ai-gateway`,
`kserve`, `auth`, SearXNG and Crawl4AI, plus a Ready
`inference/bge-embeddings` InferenceService. Install the embedding model
separately with `enkictl model install embedding -p <profile>`. Component
dependencies are resolved and
installed in order. Already installed dependencies are left unchanged; name
them explicitly to reconcile them. Crawl4AI requires `ai-gateway`; SearXNG has
no dependencies.
Existing release/resource ownership is required; the CLI refuses to
adopt unmanaged resources or releases.
Dry-run renders dependencies without applying them; dependent live checks are
explicitly deferred when the dependencies still need installation.

LibreChat uses OIDC login with PKCE and a group restriction:
`auth.chat_group`, or `auth.access_group` when omitted. Email/password login,
local registration and public shared links are disabled. Social account
creation is available only through OpenID. The callback is
`https://chat.<domain>/oauth/openid/callback`. In Dex mode, the auth component
owns the `librechat` client; on older installations reconcile `auth` before
LibreChat to register it. External clients are registered with the provider.
The component checks matching credentials before upgrading. Self-signed
profiles mount the platform CA bundle without disabling TLS verification.

Scheduled Chats are enabled as an experimental LibreChat feature. All users
allowed by the OIDC group gate can create schedules, subject to the upstream
defaults of 10 schedules per user, a 60-minute minimum interval, automatic
disable after 5 consecutive failures, and at most 5 admitted runs. The component
provides a dedicated authenticated Redis Streams service for resumable and
approval-paused agent runs; Redis is not shared with the optional CodeAPI
service. MongoDB remains the durable default checkpointer. The Redis instance
uses one profile-backed PVC with AOF persistence; it survives pod restarts but
is not highly available or a backup. NetworkPolicy restrictions depend on a
CNI that enforces them. MCP consent is not enabled by default, so scheduled
runs cannot perform MCP actions that require interactive authorization.
LibreChat also requires `USE_REDIS=true` to initialize the Redis client
used by streams; this enables Redis-backed caching and session storage too.

Artifacts use `bundler.<domain>` for React and per-preview
`*.bundler.<domain>` hosts for static previews. Both routes require OIDC login
and the same chat group; the bundler Service remains ClusterIP. Configure both
DNS names and reconcile `enkictl component install certificates auth` on older
installations to add nested wildcard TLS coverage and the separate OIDC client.
Visit `https://bundler.<domain>` in a top-level tab before using previews, then
enable **Artifacts** in each agent's tools. See
[artifact setup and validation](../k8s/librechat/README.md#self-hosted-artifacts).

Component values use profile-relative `secrets.yaml`. User-provided or generated
values are stored under `components.<name>`; generated values are written with
owner-only permissions:

```yaml
components:
  searxng:
    SEARXNG_SECRET: optional-existing-secret
  crawl4ai:
    CRAWL4AI_API_TOKEN: optional-existing-token
    FIRECRAWL_SHIM_API_KEY: optional-existing-shim-key
    OPENAI_API_KEY: replace-with-your-gateway-key
  librechat:
    ENKI_GATEWAY_API_KEY: replace-with-your-gateway-key
    RAG_POSTGRES_PASSWORD: optional-existing-database-password
```

The CLI reuses the existing LibreChat/RAG Secrets on rerun, otherwise creates
stable credentials, including the Redis password, and saves them locally.
Crawl4AI shim and API credentials
are read from its Kubernetes Secret when not supplied locally.
`ENKI_GATEWAY_API_KEY` defaults to the current local placeholder
(`sk-local-vllm`) if omitted; set a real key if gateway authentication is
enabled. Keep `secrets.yaml` private and back it up with the cluster Secrets.

SearXNG and Crawl4AI use their fixed namespaces and profile-relative secrets.
Missing credentials are reused from the live Secret or
generated and saved privately. Configured values that differ from existing
credentials are rejected rather than silently rotated. Crawl4AI's gateway key
is named `OPENAI_API_KEY` and defaults to `sk-local-vllm`. Its gateway URL uses
the profile domain.

LibreChat's `--namespace` defaults to `librechat`; `--chart-version` defaults to
the pinned chart version, and `--rag-image` can select an alternate RAG API image.
The default chart 3.2.4 deploys LibreChat v0.8.9, currently marked upstream as
a pre-release. Before upgrading an existing deployment, back up MongoDB,
uploads, configuration and encryption credentials; review upstream's
[upgrade and rollback guidance](https://www.librechat.ai/docs/configuration/upgrade),
including the MCP name-reservation migration and credential-format changes.
Do not rotate `CREDS_KEY` or `CREDS_IV` during the upgrade.
`--with-code-interpreter` additionally installs the pinned CodeAPI release and
enables code execution. Build and publish its ARM64 images and install the
upstream NsJail seccomp profile on eligible nodes first. This no-KVM mode shares
the host kernel and is restricted to trusted group members. These options and
`--uploads-archive` apply only to LibreChat, not its dependencies. See the
[LibreChat operations guide](../k8s/librechat/README.md#code-interpreter)
for deployment and retention caveats.
Existing uploads are checked before migration. If files are still in the old
container, pass a validated backup archive with `--uploads-archive <tar>`; the
CLI refuses unsafe archive paths and never silently hides existing files with
the new PVC.

Uninstall removes tracked workload resources and the Helm release, retaining
Secrets and PVCs for recovery/reinstall. `--purge` also deletes retained
credentials and data, and requires a separate data-loss confirmation unless
`--confirm-data-loss` is supplied together with `--yes`. Local `secrets.yaml`
is not removed.
Removing LibreChat leaves its dependencies installed. Uninstall LibreChat
before removing SearXNG or Crawl4AI; full-profile uninstall uses dependency order.

### Legacy option retirement

| Former behavior/option | Replacement or disposition |
| --- | --- |
| Core deploy/installation scripts | Named or full-core `enkictl component install` |
| Platform/context flags | Profile `platform`/`context` |
| Skip GPU Operator | `gpu: existing`, `gpu: none`, or explicit component selection |
| Per-script dry-run | `validate --render` offline; install `--dry-run` for read-only cluster checks |
| Generated auth/env directory | Profile, connector and private local secrets |
| Chart pins and platform values | `helm/platform.yaml` and existing Helm/Kustomize assets |
| Arbitrary namespace/version flags, CRD takeover | Not exposed; fixed stack topology/pins and no adoption |
| Dashboards-only, skip-tempo, skip-crds | Not exposed; reconcile the monitoring component |
| Gateway usage-rate-limiting flag | The backend is installed with `ai-gateway`; per-route policies remain explicit model configuration |
| SearXNG/Crawl4AI shell installers | `enkictl component install/uninstall searxng` / `crawl4ai` |

Component commands refuse to adopt unmanaged resources or releases. Independent
model and application scripts remain separate.

## Configure a profile

```bash
enkictl init --profile profiles/customer/profile.yaml
enkictl validate --profile profiles/customer/profile.yaml
enkictl validate --profile profiles/customer/profile.yaml --render
```

Init prompts for the DGX Spark context, one base domain, TLS mode, an identity
provider, credentials and groups for the active apps. It offers GitHub/Entra
starters or an arbitrary Dex connector YAML file, as well as direct external
OIDC. The `auth` component remains required by authenticated applications; it
does not deploy Dex in external mode. No unauthenticated application mode is
offered. See [authentication](authentication.md#direct-external-oidc) for client
registrations and migration restrictions. The review screen hides secrets and lets
you revise target settings, component selections, TLS or auth settings before saving.
The wizard uses interactive checkbox/select/text/password prompts when run in a
terminal. All core components are selected by default; application components
are opt-in. Repeat
`--component NAME` to preselect a custom component set (replacing the all-selected
default). Selections are saved to the profile's `inventory.yaml`; `component
install` with no targets uses the saved selection. `init` only configures local files; it does
not install cluster resources.

The only checked-in profile is [`profiles/example/`](../profiles/example/).
Customers can commit their own profile directories in forks:

| File | Treatment |
| --- | --- |
| `profile.yaml` | Non-secret desired configuration; commit in your fork |
| `connector.yaml` | Dex mode only: connector using `$NAME` references; commit without credentials |
| `secrets.yaml` | Plaintext local credentials; ignored by Git, mode 0600 |
| `inventory.yaml` | Private install selections, resource ownership and recovery state; ignored by Git, mode 0600 |
| `secrets.example.yaml` | Optional placeholder structure; safe to commit |

Back up `secrets.yaml` securely. Generated application/database credentials are
added there on first install and must not be silently rotated on subsequent runs.
The CLI records installation ownership, resource UIDs and partial progress in
`inventory.yaml`. Back up this inventory with the profile and restore it to operate
an existing installation from another checkout/machine. An absent inventory is
not permission to delete a cluster by matching resource names. Existing generated
JSON inventories remain readable and are copied to `inventory.yaml` on the next
write. Moving a profile changes its local inventory lookup path.

Fixed service origins are `https://auth.<domain>`,
`https://grafana.<domain>` and `https://zot.<domain>`.
Configure DNS/network access to the shared HTTPS Gateway separately. `ai` is
reserved for separately installed models, not published by this CLI.

DGX Spark defaults to GPU Operator with the host-provided DGX OS driver, using
`local-path` storage. Select `existing` GPU management to use an existing device
plugin, or `none` on a CPU-only cluster.
`none` skips the full-install GPU capacity check and omits NVIDIA exporter and
DCGM scrape resources from monitoring. If monitoring was installed with GPU
monitoring, uninstall it without purging data before reconciling with `none`,
then reinstall it; omitted resources are not automatically pruned. To change
back to `existing`, reconcile monitoring to restore those resources.
Storage/resource/runtime tuning remains in Helm and Kustomize.
The CLI pins GPU Operator v26.7.2, the version selected by the legacy floating
installer when this CLI was introduced. Chart rendering is not certification
of DGX Spark host/driver compatibility; verify that on the target machine.

## Certificate configuration

The CLI installs cert-manager and tracks solver Secrets, issuers, Certificates,
and generated TLS Secrets. There is no existing-TLS-Secret-only mode.
All modes issue the base-domain and wildcard SANs and configure the Gateway to
use the resulting Secret. Issuance must succeed before HTTPS-dependent services
are installed. cert-manager handles renewal without a CLI process running.

### Cloudflare DNS-01

```yaml
tls:
  mode: cloudflare
  acme_email: admin@your-domain.tld
  environment: production
  dns_zone: your-domain.tld
```

Put `cloudflare_api_token` in `secrets.yaml`. Scope the token to this zone with
Zone DNS Edit and Zone Read. Use `staging` explicitly to test ACME issuance;
staging certificates are not publicly trusted.

### Azure DNS-01

```yaml
tls:
  mode: azure
  acme_email: admin@your-domain.tld
  environment: production
  dns_zone: your-domain.tld
  azure:
    subscription_id: 11111111-1111-1111-1111-111111111111
    tenant_id: 22222222-2222-2222-2222-222222222222
    client_id: 33333333-3333-3333-3333-333333333333
    resource_group: dns-zone-resource-group
```

Put `azure_client_secret` in `secrets.yaml`. Grant the service principal DNS Zone
Contributor on this DNS zone only. No Azure CLI, host Azure login, or managed
identity setup is required. The solver targets Azure Public Cloud.
The authoritative DNS zone can be the base domain or a parent zone containing it.
Create the DNS zone and service principal separately, and configure the zone's
authoritative name servers at your registrar. The profile above configures the
zone and principal for certificate issuance.

### Directly self-signed

```yaml
tls:
  mode: self-signed
```

No ACME email or DNS credentials are requested. There is no private CA hierarchy:
cert-manager directly signs the platform certificate. Self-signed mode installs
trust-manager to distribute the public certificate and a namespace-scoped
Reloader to refresh Grafana's OAuth trust after changes. For Dex, Envoy
OIDC/JWKS backends use an explicit trust reference watched by Envoy Gateway.
External providers must be trusted by the workloads' system trust stores.
Verification is never disabled.

The public certificate is exported beside the installation inventory as
`platform-certificate.crt`. Trust it manually on browsers and external clients.
Model-pulling node runtimes will also need trust before using self-signed Zot.
The CLI does not modify host trust stores. Renewed certificates may require
refreshing external trust; get the current public certificate from the Gateway
TLS Secret or rerun install to refresh the export. ACME staging is likewise
testing-only and does not provide public trust.

## Check and deploy

```bash
enkictl preflight -p profiles/customer/profile.yaml
enkictl install -p profiles/customer/profile.yaml --dry-run
enkictl install -p profiles/customer/profile.yaml
# Explicit confirmation for automation:
enkictl install -p profiles/customer/profile.yaml --yes
```

Install always runs validation, local/chart rendering and read-only preflight
before mutating the cluster. Preflight checks versions, API access, cluster-wide
installation permissions, Ready nodes, GPU bootstrap/existing management,
StorageClass and aggregate scheduling requests, resource conflicts and solver
inputs. It does not claim that credential presence proves DNS provider
permissions, or that StorageClass existence proves free disk space. Warnings
identify external DNS, physical disk, drivers, quotas, image compatibility and
network conditions that need operator verification.

Conflict checks list live resources once per API-group-qualified type and namespace,
and list Helm releases once per namespace. Namespaced lookups are skipped when the
namespace does not exist; cluster-scoped resources from those charts are still
checked. Resource kinds not yet served in any version of their API group are
skipped, even when other kinds in the group already exist. These read-only batches
are reused only within that conflict check;
installation operations still fetch current resources before changing them.
Recreated cluster-scoped and cross-namespace Helm resources are accepted only when
their ownership metadata matches an unambiguous release recorded for the same
component.
The caller needs permission to list namespaces and the resource types being checked,
including Secrets in existing target namespaces.
Helm release lookups use explicit status filters compatible with Helm 3 and 4;
Helm 4 no longer accepts `helm list --all`.

Preflight prints its target, local manifest and Helm release counts, then
reports each remote check as it runs, including tool/Kubernetes versions,
ready/GPU node counts, configured StorageClass and aggregate CPU/memory
requests versus available capacity. A failed check still stops immediately
with its existing error; progress output does not imply checks that cannot be
verified remotely have passed.
Preflight asks kubectl to return only the node and pod fields needed for
readiness and capacity, and uses names-only output for StorageClasses and
ResourceQuotas. The pod projection excludes environment variables and Secret
references. Kubernetes still sends objects to kubectl for client-side
projection; this limits data passed to enkictl, not the API server's response
or the permissions required to list those resources.
Failed `kubectl get` requests name the resource and kubecontext, while raw
command output remains hidden to avoid exposing credentials.

Dry-run previews are read-only with respect to the cluster. Rendering may fetch
charts and update local tool caches. Secret bodies and raw failing tool output
are not printed; failures identify the phase and retain recovery inventory.
Inspect resource events and CertificateRequest/Order/Challenge status for
issuance problems, without dumping Secret contents.

On a fresh profile, `install --dry-run` renders selected components locally and
defers dependent live checks until prerequisites are installed. This is not a
successful preflight. A real install checks each component after its
dependencies. External prerequisites (for LibreChat: the Ready BGE model)
remain operator-managed and can stop installation; completed components stay
installed. Use `component install librechat` for namespace, version, image or
uploads-migration overrides; profile-wide installation uses defaults.

The core install contains cert-manager, Gateway/AI Gateway, managed Dex or
external OIDC configuration,
Prometheus/Grafana/Tempo, optional Spark GPU Operator, KServe and Zot.
Top-level install also includes explicitly selected optional components
(including LibreChat). Models remain separate from the core installation; use
the CLI to install model endpoints and their machine-authentication policy.
Install or reconcile the policy with
`enkictl component install model-access -p profiles/customer/profile.yaml`,
then install supported model endpoints with
`enkictl model install <model> -p profiles/customer/profile.yaml`. See
[model setup](cli.md#models) and [Gateway API-key authentication](authentication.md#machine-access-gateway-api-keys).

## Uninstall and purge

```bash
enkictl uninstall -p profiles/customer/profile.yaml --dry-run
enkictl uninstall -p profiles/customer/profile.yaml
enkictl uninstall -p profiles/customer/profile.yaml --purge
# Two explicit confirmations for unattended destructive purge:
enkictl uninstall -p profiles/customer/profile.yaml --purge --yes --confirm-data-loss
```

Default uninstall retains managed PVCs, database/application credentials,
certificate private keys, ACME account Secrets and DNS solver credentials.
Certificates/issuers are removed, so certificates no longer renew until
reinstallation. Helm persistence annotations and owner-reference handling
preserve retained objects rather than relying on chart defaults.

Purge removes owned retained data/Secrets and removes CLI-created CRDs only when
cluster-wide checks prove they have no instances. Unverifiable or still-used
CRDs are preserved with a warning. A deleted PVC can destroy its backing disk
or leave a retained PV according to the storage reclaim policy. No namespaces
are blanket-deleted, no external resources are adopted, and no finalizers are
force-removed. Local `secrets.yaml` and recovery inventory remain available.

If deletion times out, the error identifies the resource and namespace. Inspect
its deletion timestamp, finalizers and owner references without printing resource
data, for example:

```bash
kubectl --context CONTEXT get KIND NAME -n NAMESPACE \
  -o 'jsonpath={.metadata.deletionTimestamp}{"\n"}{.metadata.finalizers}{"\n"}{.metadata.ownerReferences}{"\n"}'
```

Omit `-n NAMESPACE` for a cluster-scoped resource. Investigate the responsible
controller or any workloads still using the resource; do not force-remove
finalizers without understanding the consequences. Once the blocker is resolved,
retry the same uninstall command with the retained inventory. A failed uninstall
may already have deleted other resources.

## Development and future distribution

```bash
python -m pip install -e '.[dev]'
python -m pytest cli/tests
python -m ruff check cli
python -m ruff format --check cli
python -m build
```

The chart rendering test fetches pinned upstream charts but never contacts a
Kubernetes cluster. Unit tests use stubbed cluster operations. Real browser
login, GPU readiness, certificate issuance/renewal and live install/uninstall
still need acceptance testing on a disposable cluster.

Source lives under `cli/enkictl/`, with root packaging metadata. Asset lookup
is separate from Python imports in preparation for later PyInstaller packaging.
Standalone binary builds and bundling Helm/kubectl/manifests are not part of this
release. Helm 4 uses a bundled, process-local post-renderer plugin descriptor;
the CLI does not install plugins into your global Helm configuration.
