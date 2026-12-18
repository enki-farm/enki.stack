# Zot OCI Registry

Zot is an authenticated OCI registry managed by the `zot` component.

The registry stores data in the `zot/zot-data` PVC and serves the `models/**`
repository namespace. The `publisher` account can read, create and update repositories
under `models/**`. The `kserve` account is read-only. Anonymous access is
rejected, and registry credentials are separate from browser authentication.

## Browser UI

Visit `https://zot-ui.<domain>` and sign in with the configured OIDC provider.
The gateway requires the `groups` claim to contain `auth.zot_group`, or
`auth.access_group` when `zot_group` is empty. Configure the exact group emitted by the provider (for
example, `enki-farm:core`). Zot also applies a read-only group policy for
`models/**`; upload artifacts using the `publisher` OCI account, not the UI.
The gateway and Zot each maintain a session, so an initial visit may involve
two provider redirects.

The UI hostname must resolve to the gateway and clients must trust its TLS
certificate. Self-signed installations distribute the platform trust bundle
to Zot and Envoy when using Dex; external providers must be system-trusted.
TLS verification remains enabled. Zot discovers the OIDC provider when starting,
so its HTTPS endpoint must be reachable even when serving OCI clients.

## Endpoints

The Kubernetes Service is:

```text
http://zot.zot.svc.cluster.local:8080
```

This is the backend address, not the general-purpose in-cluster endpoint. It is
plain HTTP, and the Zot NetworkPolicy only permits ingress from
`envoy-gateway-system`; ordinary workload pods cannot connect to it directly.

Use the profile's public HTTPS gateway hostname for in-cluster clients and
Kubernetes image pulls:

```text
zot.<domain>
```

For example, with the local profile, the registry is
`https://zot.your-domain.tld`. DNS must resolve from the client, the gateway route
must be accepted, and the client must trust the TLS certificate. KServe pulls
use this hostname so node container runtimes can validate TLS without custom
insecure-registry or private-CA configuration.

The gateway publishes the OCI Distribution API under `/v2`. Registry clients
use `zot.<domain>` as the registry name; do not append `/v2` to Docker, Podman,
or ORAS image references.

Zot's HTTP write timeout is 30 minutes, matching the gateway request timeout so
large model downloads can run longer than Zot's default 60 seconds. Each limit
still applies to the whole response; external proxies can impose shorter limits.

## Credentials

The component creates `zot/zot-auth` with `publisher-password`, `kserve-password`,
and the htpasswd file used by Zot. It also creates a Docker-format `zot-pull`
Secret in `inference`. The `zot-model-puller` ServiceAccount references the read-only
pull Secret. Zot also creates `inference/kit-secret` with the same read-only
account for the KitOps KServe storage initializer. It is not an image-pull
Secret and is used by KitOps for `kit://` URIs in the `inference` namespace.

An existing manually created `inference/kit-secret` is not automatically
adopted. The installer reports an ownership conflict; arrange a maintenance
window to remove it before reinstalling Zot so the installer can create and
track it. New KitOps pods cannot authenticate until the replacement exists.

To log in from a workstation without printing the password, pipe the Secret
value directly to Docker:

```bash
DOMAIN=your-domain.tld
kubectl --context spark -n zot get secret zot-auth \
  -o jsonpath='{.data.publisher-password}' |
  python3 -c 'import base64,sys; sys.stdout.write(base64.b64decode(sys.stdin.read()).decode())' |
  docker login "zot.$DOMAIN" --username publisher --password-stdin
```

Use `kserve` with `kserve-password` when configuring a pull-only OCI client.
Never commit or log either password. The CLI stores generated values in the
profile's private `secrets.yaml` and reuses them; restore those values when
migrating existing registry data rather than rotating credentials.

## Push And Pull

Docker and other OCI clients use normal registry references. The authenticated
`publisher` account can push only under `models/**`:

```bash
docker tag my-image:latest zot.your-domain.tld/models/my-image:v1
docker push zot.your-domain.tld/models/my-image:v1
docker pull zot.your-domain.tld/models/my-image:v1
```

Replace `your-domain.tld` with the profile's domain. A `kserve` login can pull from
`models/**` but cannot push. Other repositories are not granted by the current
access policy.

For workloads in `inference`, use the preconfigured puller ServiceAccount:

```yaml
spec:
  predictor:
    serviceAccountName: zot-model-puller
    model:
      storageUri: oci://zot.your-domain.tld/models/my-image@sha256:REPLACE_WITH_DIGEST
```

Use an immutable manifest digest for model serving. The Zot component provisions
the Secret and ServiceAccount in `inference`; it does not change the namespace's
default ServiceAccount.

## Migration

Existing installations should reconcile Zot in a maintenance window. The
writer account is renamed to `publisher` while retaining its existing password;
OCI clients using the old username must log in again. Pull-only `kserve`
credentials and the registry PVC are unchanged.

Reconcile `auth` first, then reconcile Zot. In Dex mode this registers the UI
callbacks; in external mode register them with the provider:

```bash
enkictl component install auth -p profiles/customer/profile.yaml
enkictl component install zot -p profiles/customer/profile.yaml
```

The UI client and session credentials are stable and stored in the private
profile secrets and managed Kubernetes Secrets. Restore missing credentials
rather than rotating an already registered client or session. Existing
unmanaged Secrets, including `inference/kit-secret`, must be resolved separately
before installation. After deployment, verify login and browsing with a group
member, denial for a nonmember, OCI pushes with `publisher`, and pulls with
`kserve`.
