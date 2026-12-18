"""Network-backed rendering smoke test; never contacts a Kubernetes cluster."""

from pathlib import Path

import yaml
from test_resources import assert_container_resources

from enkictl.components.librechat import CHART, CHART_VERSION, configure_librechat_values
from enkictl.render import TRUST, Deployment, documents
from enkictl.tools import Runner

ROOT = Path(__file__).resolve().parents[2]


def test_librechat_values_render_distinct_instances():
    runner = Runner("test-only-never-contact")
    for tenant in ("acme", "other"):
        namespace = f"tenant-{tenant}"
        values = yaml.safe_load((ROOT / "k8s/librechat/values.yaml").read_text())
        configure_librechat_values(
            values,
            namespace=namespace,
            chat_origin=f"https://{tenant}.example.test",
            bundler_origin=f"https://{tenant}.delivery.example.test",
            preview_origin=f"https://preview.{tenant}.delivery.example.test",
            preview_frame_source=f"https://*.{tenant}.delivery.example.test",
            issuer="https://id.example.test",
            client_id=f"{tenant}-client",
            scope="openid email",
            required_claim="tenant",
            required_value=tenant,
        )
        rendered = documents(
            runner.helm(
                "template", "librechat", CHART, "--version", CHART_VERSION,
                "--namespace", namespace, "-f", "-", data=yaml.safe_dump(values)
            )
        )
        env = next(
            doc["data"] for doc in rendered
            if doc["kind"] == "ConfigMap"
            and doc["metadata"]["name"] == "librechat-librechat-configenv"
        )
        assert env["DOMAIN_CLIENT"] == f"https://{tenant}.example.test"
        assert env["OPENID_CLIENT_ID"] == f"{tenant}-client"
        assert env["OPENID_REQUIRED_ROLE"] == tenant
        assert env["REDIS_URI"] == (
            f"redis://librechat-redis-streams.{namespace}.svc.cluster.local:6379"
        )


def test_librechat_oidc_and_trust_render_with_pinned_chart(profile_path):
    from enkictl.components.librechat import LibreChatComponent

    addon = LibreChatComponent(profile_path, ROOT)
    addon.runner.installation = "test-render-only"
    addon.deployment.render_charts("1.34.0")
    assert_container_resources(addon.deployment.templates["librechat"], "librechat")
    deployment = next(
        doc
        for doc in addon.deployment.templates["librechat"]
        if doc["kind"] == "Deployment" and doc["metadata"]["name"] == "librechat-librechat"
    )
    pod = deployment["spec"]["template"]["spec"]
    pod_labels = deployment["spec"]["template"]["metadata"]["labels"]
    assert pod_labels["app.kubernetes.io/name"] == "librechat-librechat"
    assert pod_labels["app.kubernetes.io/instance"] == "librechat"
    container = pod["containers"][0]
    assert container["image"].endswith("/librechat:v0.8.9")
    assert container["readinessProbe"]["httpGet"]["path"] == "/readyz"
    assert not any(
        entry["name"] in {"MONGO_URI", "REDIS_PASSWORD"} for entry in container.get("env", [])
    )
    env = next(
        doc["data"]
        for doc in addon.deployment.templates["librechat"]
        if doc["kind"] == "ConfigMap" and doc["metadata"]["name"] == "librechat-librechat-configenv"
    )
    assert env["ALLOW_EMAIL_LOGIN"] == "false"
    assert env["MONGO_URI"] == "mongodb://librechat-mongodb.librechat.svc.cluster.local:27017/LibreChat"
    assert env["USE_REDIS"] == "true"
    assert env["USE_REDIS_STREAMS"] == "true"
    assert env["REDIS_URI"] == "redis://librechat-redis-streams.librechat.svc.cluster.local:6379"
    assert env["OPENID_ISSUER"] == "https://auth.platform.internal"
    assert env["NODE_EXTRA_CA_CERTS"] == "/etc/enki-trust/ca.crt"
    assert env["SANDPACK_BUNDLER_URL"] == "https://bundler.platform.internal"
    assert env["SANDPACK_STATIC_BUNDLER_URL"] == "https://preview.bundler.platform.internal"
    assert env["CSP_FRAME_SRC_EXTRA"] == (
        "https://bundler.platform.internal https://*.bundler.platform.internal"
    )
    assert any(
        source.get("secretRef", {}).get("name") == "librechat-credentials-env"
        for source in container["envFrom"]
    )
    assert any(
        source.get("configMapRef", {}).get("name") == "librechat-librechat-configenv"
        for source in container["envFrom"]
    )
    assert any(
        volume.get("configMap", {}).get("name") == "enki-platform-trust"
        for volume in pod["volumes"]
    )
    assert any(mount["mountPath"] == "/etc/enki-trust" for mount in container["volumeMounts"])


def test_pinned_helm_charts_render(config):
    deployment = Deployment(config, ROOT, Runner(config.profile.context))
    deployment.runner.installation = "test-render-only"
    deployment.compose()
    deployment.render_charts("1.34.0")
    rate_limit_config = next(
        yaml.safe_load(value)
        for doc in deployment.templates["eg"]
        if doc["kind"] == "ConfigMap"
        for value in doc.get("data", {}).values()
        if isinstance(value, str) and "redis.ai-gateway-ratelimit.svc.cluster.local:6379" in value
    )
    assert rate_limit_config["rateLimit"] == {
        "failClosed": True,
        "timeout": "200ms",
        "backend": {
            "type": "Redis",
            "redis": {"url": "redis.ai-gateway-ratelimit.svc.cluster.local:6379"},
        },
    }
    for name, docs in deployment.templates.items():
        # LLM configs are composable templates; a concrete LLMInferenceService supplies resources.
        docs = [doc for doc in docs if doc["kind"] != "LLMInferenceServiceConfig"]
        defaults = None
        if name == "gpu-operator":
            policy = deployment.resources["gpu"][0]
            assert policy["metadata"]["namespace"] == "gpu-operator"
            budget = policy["spec"]["limits"][0]
            defaults = {"requests": budget["defaultRequest"], "limits": budget["default"]}
        assert_container_resources(docs, name, defaults)
    assert all(deployment.templates[release.name] for release in deployment.releases)
    gpu_policy = next(
        doc for doc in deployment.templates["gpu-operator"] if doc["kind"] == "ClusterPolicy"
    )
    assert gpu_policy["spec"]["dcgmExporter"]["serviceMonitor"]["enabled"] is False
    assert any(
        doc["kind"] == "ServiceMonitor" and doc["metadata"]["name"] == "gpu-operator-dcgm"
        for doc in deployment.resources["content"]
    )
    grafana = next(doc for doc in deployment.templates["grafana"] if doc["kind"] == "Deployment")
    assert grafana["spec"]["template"]["metadata"]["labels"]["enki.stack/component"] == "monitoring"
    assert grafana["metadata"]["annotations"]["configmap.reloader.stakater.com/reload"] == TRUST
    mounts = grafana["spec"]["template"]["spec"]["volumes"]
    assert any(volume.get("configMap", {}).get("name") == TRUST for volume in mounts)
    settings = next(
        doc
        for doc in deployment.templates["grafana"]
        if doc["kind"] == "ConfigMap" and "grafana.ini" in doc.get("data", {})
    )["data"]["grafana.ini"]
    assert "tls_client_ca = /etc/enki-trust/ca.crt" in settings
    crds = {
        doc["metadata"]["name"]: doc
        for doc in deployment.resources["gateway-controller"]
        if doc["kind"] == "CustomResourceDefinition"
    }

    def fields(name):
        schema = next(
            v["schema"]["openAPIV3Schema"] for v in crds[name]["spec"]["versions"] if v["storage"]
        )
        return schema["properties"]["spec"]["properties"]

    backend = fields("backends.gateway.envoyproxy.io")
    assert "caCertificateRefs" in backend["tls"]["properties"]
    policy = fields("securitypolicies.gateway.envoyproxy.io")
    assert "backendRefs" in policy["oidc"]["properties"]["provider"]["properties"]
    assert (
        "backendRefs"
        in policy["jwt"]["properties"]["providers"]["items"]["properties"]["remoteJWKS"][
            "properties"
        ]
    )


def test_kserve_crd_charts_have_unique_ownership(config):
    deployment = Deployment(config, ROOT, Runner(config.profile.context), ["kserve"])
    deployment.runner.installation = "test-render-only"
    deployment.acting = ["kserve"]
    deployment.releases = [
        release
        for release in deployment.releases
        if release.name in {"kserve-crd", "kserve-llmisvc-crd"}
    ]
    deployment.render_charts("1.34.0")
    owners = {}
    for release in deployment.releases:
        for doc in deployment.templates[release.name]:
            if doc["kind"] == "CustomResourceDefinition":
                name = doc["metadata"]["name"]
                assert name not in owners, (
                    f"{name} rendered by {owners.get(name)} and {release.name}"
                )
                owners[name] = release.name
    assert owners["clusterstoragecontainers.serving.kserve.io"] == "kserve-crd"
    assert owners["llminferenceserviceconfigs.serving.kserve.io"] == "kserve-llmisvc-crd"
    assert owners["llminferenceservices.serving.kserve.io"] == "kserve-llmisvc-crd"
