import copy
import io
import json
import re
from pathlib import Path

import pytest

from enkictl.config import Configuration, Profile, dump
from enkictl.postrender import LABEL, mark
from enkictl.postrender import main as postrender
from enkictl.render import Deployment, documents, resource
from enkictl.tools import Runner

ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize(
    ("gpu", "expected"), [("none", False), ("existing", True), ("operator", True)]
)
def test_gpu_mode_controls_gpu_monitoring_resources(config, gpu, expected):
    config.profile.gpu = gpu
    deployment = Deployment(config, ROOT, Runner(config.profile.context), ["monitoring"])
    deployment.compose()
    names = {doc["metadata"]["name"] for doc in deployment.resources["content"]}
    assert ("nvidia-process-exporter" in names) is expected
    assert ("gpu-operator-dcgm" in names) is expected
    assert "dashboard-nvidia-dcgm-exporter" in names


def test_tempo_can_be_disabled_by_profile(config):
    deployment = Deployment(config, ROOT, Runner(config.profile.context), ["monitoring"])
    assert any(release.name == "tempo" for release in deployment.releases)

    config.profile.tempo = False
    deployment = Deployment(config, ROOT, Runner(config.profile.context), ["monitoring"])
    assert all(release.name != "tempo" for release in deployment.releases)


def test_monitoring_plugin_configmap_is_in_helm_phase(config):
    deployment = Deployment(config, ROOT, Runner(config.profile.context), ["monitoring"])
    deployment.compose()

    assert any(
        doc["kind"] == "ConfigMap"
        and doc["metadata"]["name"] == "grafana-plugin-provisioning"
        for doc in deployment.resources["monitoring"]
    )
    assert not any(
        doc["kind"] == "ConfigMap"
        and doc["metadata"]["name"] == "grafana-plugin-provisioning"
        for doc in deployment.resources["content"]
    )


def test_external_oidc_renders_authenticated_consumers_without_dex(external_profile_path):
    config = Configuration(external_profile_path, targets=["monitoring", "zot"])
    config.validate()
    deployment = Deployment(config, ROOT, Runner(config.profile.context), ["monitoring", "zot"])
    deployment.compose()

    assert [doc["metadata"]["name"] for doc in deployment.resources["auth"]] == [
        "external-oidc-provider"
    ]
    grafana = deployment.overrides["grafana"]["grafana.ini"]["auth.generic_oauth"]
    assert grafana["client_id"] == "customer-grafana"
    assert grafana["auth_url"] == "https://login.customer.test/authorize"
    assert grafana["token_url"] == "https://login.customer.test/token"
    assert grafana["api_url"] == "https://login.customer.test/userinfo"
    assert grafana["role_attribute_strict"] is True
    assert "tls_client_ca" not in grafana
    policy = next(doc for doc in deployment.resources["zot"] if doc["kind"] == "SecurityPolicy")
    assert policy["spec"]["oidc"]["clientID"] == "customer-zot"
    assert policy["spec"]["oidc"]["provider"]["issuer"] == "https://idp.customer.test/tenant"
    jwt = policy["spec"]["jwt"]["providers"][0]
    assert jwt["audiences"] == ["customer-zot"]
    assert jwt["remoteJWKS"]["uri"] == "https://login.customer.test/jwks"
    assert policy["spec"]["authorization"]["defaultAction"] == "Deny"
    assert not any(doc["kind"] == "Backend" for doc in deployment.resources["zot"])
    from enkictl.components import monitoring, zot

    config.secrets.generated.update(
        {
            "grafana-admin": "admin",
            "zot-publisher": "publisher",
            "zot-kserve": "pull",
            "zot-session": "session",
        }
    )
    assert monitoring.credentials(deployment)[0].values["client-secret"] == "secret-grafana"
    zot_secret = zot.credentials(deployment)[1].values
    assert json.loads(zot_secret["openid.json"]) == {
        "clientid": "customer-zot",
        "clientsecret": "secret-zot",
    }


def test_kserve_composes_kitops_storage_container(config):
    deployment = Deployment(config, ROOT, Runner(config.profile.context), ["kserve"])
    deployment.compose()

    kitops = next(
        doc for doc in deployment.resources["kserve"] if doc["metadata"]["name"] == "kitops"
    )
    assert kitops["kind"] == "ClusterStorageContainer"
    assert kitops["spec"]["container"]["name"] == "storage-initializer"
    assert kitops["spec"]["supportedUriFormats"] == [{"prefix": "kit://"}]


def test_ai_gateway_composes_rate_limit_backend(config):
    from enkictl.components.ai_gateway import COMPONENT

    deployment = Deployment(config, ROOT, Runner(config.profile.context), ["ai-gateway"])
    deployment.compose()

    redis = next(
        doc
        for doc in deployment.resources["gateway-controller"]
        if doc["kind"] == "StatefulSet" and doc["metadata"]["name"] == "redis"
    )
    assert redis["metadata"]["namespace"] == "ai-gateway-ratelimit"
    assert (
        redis["spec"]["volumeClaimTemplates"][0]["spec"]["storageClassName"]
        == config.profile.storage_class
    )
    assert COMPONENT.storage
    assert "ai-gateway-ratelimit" in COMPONENT.namespaces
    assert any(
        doc["kind"] == "NetworkPolicy" and doc["metadata"]["name"] == "redis-ingress"
        for doc in deployment.resources["gateway-controller"]
    )


def test_ai_gateway_waits_for_rate_limit_deployment():
    from enkictl.components.ai_gateway import ready

    calls = []

    class FakeRunner:
        def kubectl(self, *args):
            calls.append(args)

    ready(type("InstallationStub", (), {"runner": FakeRunner()})(), "gateway-controller")
    assert calls == [
        (
            "rollout",
            "status",
            "deployment/envoy-ratelimit",
            "-n",
            "envoy-gateway-system",
            "--timeout=300s",
        )
    ]


def test_zot_explicit_group_overrides_fallback(config):
    config.profile.auth.zot_group = "other:readers"
    deployment = Deployment(config, ROOT, Runner(config.profile.context), ["zot"])
    deployment.compose()
    zot = deployment.resources["zot"]
    config_map = next(doc for doc in zot if doc["kind"] == "ConfigMap")
    zot_config = json.loads(config_map["data"]["config.json"])
    policies = zot_config["http"]["accessControl"]["repositories"]["models/**"]["policies"]
    assert policies[-1]["groups"] == ["other:readers"]
    policy = next(doc for doc in zot if doc["kind"] == "SecurityPolicy")
    assert policy["spec"]["authorization"]["rules"][0]["principal"]["jwt"]["claims"][0][
        "values"
    ] == ["other:readers"]


def test_mark_preserves_kserve_podspec():
    template = {"containers": [{"name": "worker", "image": "example/worker:test"}]}
    doc = resource(
        "LLMInferenceServiceConfig",
        "worker",
        "kserve",
        apiVersion="serving.kserve.io/v1alpha2",
        spec={"template": copy.deepcopy(template)},
    )

    marked = mark(doc, "installation", "kserve")

    assert marked["spec"]["template"] == template
    assert marked["metadata"]["labels"][LABEL] == "installation"
    assert marked["metadata"]["labels"]["enki.stack/component"] == "kserve"


@pytest.mark.parametrize(
    ("cpu", "expected"), [(6, "6"), ("4000m", "4"), ("28000m", "28"), ("256m", "256m"), ("4", "4")]
)
def test_mark_normalizes_llm_scheduler_cpu(cpu, expected):
    resources = {"requests": {"cpu": cpu, "memory": "2Gi"}, "limits": {"cpu": cpu}}
    doc = resource(
        "LLMInferenceServiceConfig",
        "scheduler",
        spec={
            "router": {
                "scheduler": {
                    "template": {"containers": [{"name": "main", "resources": resources}]}
                }
            }
        },
    )

    mark(doc, "installation", "kserve")

    assert resources == {
        "requests": {"cpu": expected, "memory": "2Gi"},
        "limits": {"cpu": expected},
    }


@pytest.mark.parametrize(
    "kind", ["Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "ReplicationController", "Job"]
)
def test_mark_labels_workload_podtemplates(kind):
    doc = resource(
        kind,
        "worker",
        spec={"template": {"metadata": {"labels": {"existing": "label"}}, "spec": {}}},
    )

    marked = mark(doc, "installation", "kserve")

    assert marked["spec"]["template"]["metadata"]["labels"] == {
        "existing": "label",
        LABEL: "installation",
        "enki.stack/component": "kserve",
    }


@pytest.mark.parametrize("name", ["librechat", "searxng", "crawl4ai"])
def test_component_ownership_uses_valid_kubernetes_labels(name):
    doc = resource("Deployment", name, name, spec={"template": {"spec": {"containers": []}}})
    marked = mark(doc, "installation", name)
    for metadata in (marked["metadata"], marked["spec"]["template"]["metadata"]):
        value = metadata["labels"]["enki.stack/component"]
        assert value == name
        assert len(value) <= 63
        assert re.fullmatch(r"[a-zA-Z0-9]([a-zA-Z0-9_.-]*[a-zA-Z0-9])?", value)


@pytest.mark.parametrize("excluded", ["", "shared.example.test"])
def test_postrenderer_excludes_only_selected_crds(monkeypatch, capsys, excluded):
    docs = [
        resource("CustomResourceDefinition", "shared.example.test"),
        resource("CustomResourceDefinition", "unique.example.test"),
        resource("ConfigMap", "shared.example.test", "kserve"),
    ]
    monkeypatch.setenv("ENKI_INSTALLATION_ID", "test-render-only")
    monkeypatch.setenv("ENKI_HELM_EXCLUDE_CRDS", excluded)
    monkeypatch.setattr("sys.stdin", io.StringIO("\n---\n".join(dump(doc) for doc in docs)))

    postrender()

    actual = documents(capsys.readouterr().out)
    assert [(doc["kind"], doc["metadata"]["name"]) for doc in actual] == [
        (doc["kind"], doc["metadata"]["name"])
        for doc in docs
        if not (doc["kind"] == "CustomResourceDefinition" and doc["metadata"]["name"] == excluded)
    ]


@pytest.mark.parametrize("mode", ["self-signed", "azure", "cloudflare"])
def test_real_kustomize_composition(config, mode):
    data = config.profile.model_dump()
    data.update(platform="dgx-spark", gpu="operator")
    if mode != "self-signed":
        data["tls"] = {
            "mode": mode,
            "acme_email": "admin@platform.internal",
            "dns_zone": "platform.internal",
        }
        if mode == "azure":
            data["tls"]["azure"] = {
                "subscription_id": "11111111-1111-1111-1111-111111111111",
                "tenant_id": "22222222-2222-2222-2222-222222222222",
                "client_id": "33333333-3333-3333-3333-333333333333",
                "resource_group": "dns",
            }
    config.profile = Profile.model_validate(data)
    deployment = Deployment(config, ROOT, Runner(config.profile.context))
    deployment.compose()
    text = dump(deployment.resources)
    assert "your-domain.tld" not in text
    assert "enki-farm:core" not in text
    assert "@DEX_" not in text
    assert "never-print-me" not in text
    assert "kind: Certificate\n" in text
    platform_certificate = next(
        doc for doc in deployment.resources["certificate"] if doc["kind"] == "Certificate"
    )
    assert "*.bundler.platform.internal" in platform_certificate["spec"]["dnsNames"]
    clients = next(
        doc
        for doc in deployment.resources["auth"]
        if doc["kind"] == "ConfigMap" and doc["metadata"]["name"] == "dex-config"
    )
    dex = documents(clients["data"]["config.yaml"])[0]
    zot_client = next(client for client in dex["staticClients"] if client["id"] == "zot")
    assert set(zot_client["redirectURIs"]) == {
        "https://zot-ui.platform.internal/oauth2/callback",
        "https://zot-ui.platform.internal/zot/auth/callback/oidc",
    }
    zot = deployment.resources["zot"]
    zot_config = json.loads(
        next(doc for doc in zot if doc["kind"] == "ConfigMap")["data"]["config.json"]
    )
    policies = zot_config["http"]["accessControl"]["repositories"]["models/**"]["policies"]
    assert policies[-1] == {"groups": ["test:core"], "actions": ["read"]}
    assert zot_config["http"]["auth"]["secureSession"] is True
    assert zot_config["log"]["level"] == "warn"
    policy = next(doc for doc in zot if doc["kind"] == "SecurityPolicy")
    assert policy["spec"]["authorization"]["defaultAction"] == "Deny"
    assert policy["spec"]["authorization"]["rules"][0]["principal"]["jwt"]["claims"][0][
        "values"
    ] == ["test:core"]
    routes = {doc["metadata"]["name"]: doc for doc in zot if doc["kind"] == "HTTPRoute"}
    assert routes["zot"]["spec"]["hostnames"] == ["zot.platform.internal"]
    assert routes["zot"]["spec"]["rules"][0]["matches"][0]["path"]["value"] == "/v2"
    assert routes["zot-ui"]["spec"]["hostnames"] == ["zot-ui.platform.internal"]
    assert any(
        doc["kind"] == "Backend" and doc["metadata"]["name"] == "zot-dex" for doc in zot
    ) == (mode == "self-signed")
    client = next(client for client in dex["staticClients"] if client["id"] == "librechat")
    assert client["redirectURIs"] == ["https://chat.platform.internal/oauth/openid/callback"]
    assert client["secretEnv"] == "LIBRECHAT_CLIENT_SECRET"
    bundler = next(client for client in dex["staticClients"] if client["id"] == "bundler")
    assert bundler["redirectURIs"] == ["https://bundler.platform.internal/oauth2/callback"]
    assert bundler["secretEnv"] == "BUNDLER_CLIENT_SECRET"
    assert not any(
        doc["metadata"].get("namespace") == "librechat"
        for docs in deployment.resources.values()
        for doc in docs
    )
    issuer = deployment.resources["certificate"][0]
    if mode == "self-signed":
        assert issuer["spec"] == {"selfSigned": {}}
        assert deployment.resources["trust"][0]["kind"] == "Bundle"
        assert "insecureSkipVerify" not in text
    else:
        assert "acme-v02.api.letsencrypt.org" in issuer["spec"]["acme"]["server"]
        assert len(issuer["spec"]["acme"]["solvers"]) == 1
