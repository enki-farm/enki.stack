# Envoy Gateway Rate Limiting

The `ai-gateway` component installs and manages the Redis-backed Envoy Gateway
rate-limit service. No separate Helm overlay or manual Redis installation is
required:

```bash
enkictl component install ai-gateway -p profiles/spark/profile.yaml
```

The component configures Envoy Gateway to use Redis with `failClosed: true`,
creates the Redis namespace, Service, StatefulSet and NetworkPolicy, and waits
for both Redis and Envoy's `envoy-ratelimit` deployment to become ready. Redis
uses the profile's configured storage class. The NetworkPolicy requires a CNI
that enforces policies and allows Redis ingress only from the trusted
`envoy-gateway-system` namespace.

Installing the service does not create rate-limit policies or per-model token
budgets. Routes without a global rate-limit policy are unaffected. Configure
`llmRequestCosts` and a `BackendTrafficPolicy` on the intended model routes to
enforce budgets. AgentRouter's `QuotaPolicy` uses a separate rate-limit
endpoint and is not configured by these Envoy Gateway settings.

The single Redis replica uses a 1Gi persistent volume and AOF with
`appendfsync everysec`. Normal component removal retains the PVC; an explicit
purge deletes it and resets counters. There is no HA, disk-loss recovery, or
strict spending guarantee. A crash can lose about one second of writes, and
memory exhaustion causes errors rather than silently evicting quota counters.
Monitor memory and volume capacity. Redis has no password and should not be
exposed across untrusted networks.

When fail-closed global rate-limit policies are applied, an unavailable limiter
rejects covered requests (HTTP 500), and exhausted budgets return HTTP 429.
This does not imply that model routes have budgets by default.

Clusters with Redis or gateway values installed manually are not automatically
adopted. The CLI refuses to take ownership of untracked resources; plan an
explicit migration and back up any counters that must be retained before
reconciling the component.
