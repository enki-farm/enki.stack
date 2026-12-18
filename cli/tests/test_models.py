import base64
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from test_lifecycle import Cluster
from typer.testing import CliRunner

from enkictl.components.models import (
    ModelAccessComponent,
    ModelCacheComponent,
    ModelDefaultComponent,
    ModelEmbeddingComponent,
)
from enkictl.config import StackError, dump, private_write, read_yaml
from enkictl.main import app, component_order

ROOT = Path(__file__).resolve().parents[2]


def test_model_dependencies_and_manifests(profile_path):
    assert component_order(["model-default"])[-3:] == [
        "model-cache",
        "model-access",
        "model-default",
    ]
    assert component_order(["model-embedding"])[-2:] == ["model-cache", "model-embedding"]
    default = ModelDefaultComponent(profile_path, ROOT)
    docs = default.deployment.resources["content"]
    assert [doc["kind"] for doc in docs] == [
        "InferenceService", "Backend", "AIServiceBackend", "AIGatewayRoute"
    ]
    assert docs[-1]["spec"]["hostnames"] == ["ai.platform.internal"]
    assert docs[-1]["spec"]["parentRefs"][0]["name"] == "envoy-ai-gateway-basic"
    assert all(doc["metadata"]["namespace"] == "inference" for doc in docs)
    embedding = ModelEmbeddingComponent(profile_path, ROOT)
    predictor = embedding.deployment.resources["content"][0]["spec"]["predictor"]
    container = predictor["containers"][0]
    assert predictor["nodeSelector"]["kubernetes.io/arch"] == "arm64"
    assert not any("nvidia.com/gpu" in key for key in container["resources"]["limits"])
    assert predictor["volumes"][0]["persistentVolumeClaim"]["claimName"] == "huggingface-cache"


def test_default_route_uses_profile_domain_and_requires_it(profile_path):
    template = yaml.safe_load((ROOT / "models/default/ai-gateway-route.yaml").read_text())
    assert "hostnames" not in template["spec"]
    assert "parentRefs" not in template["spec"]

    profile = read_yaml(profile_path)
    profile["domain"] = "customer.example"
    private_write(profile_path, dump(profile))
    default = ModelDefaultComponent(profile_path, ROOT)
    route = default.deployment.resources["content"][-1]
    assert route["spec"]["hostnames"] == ["ai.customer.example"]

    profile.pop("domain")
    private_write(profile_path, dump(profile))
    with pytest.raises(StackError, match="requires profile domain"):
        ModelDefaultComponent(profile_path, ROOT)


def test_gateway_credentials_are_required_and_rendered_without_plaintext(profile_path):
    access = ModelAccessComponent(profile_path, ROOT)
    with pytest.raises(StackError, match="components.model-access"):
        access.credentials()
    access.config.secrets.components["model-access"] = {"client-a": "example-secret-value"}
    values = access.credentials()
    access.prepare(values)
    secret, policy = access.deployment.resources["content"]
    assert policy["kind"] == "SecurityPolicy"
    assert base64.b64decode(secret["data"]["client-a"]).decode() == values["client-a"]
    assert "example-secret-value" not in str(secret)
    access.config.secrets.components["model-access"] = {"bad key": "key"}
    with pytest.raises(StackError, match="Invalid gateway"):
        access.credentials()


def test_default_checks_gpu_and_provisions_model_only_after_access(profile_path, monkeypatch):
    default = ModelDefaultComponent(profile_path, ROOT)
    with pytest.raises(StackError, match="model-cache"):
        default.check()
    default.installation.state["components"].update(
        {"model-cache": {"status": "installed"}, "model-access": {"status": "installed"}}
    )
    dependencies = []
    monkeypatch.setattr(
        default.installation,
        "verify_dependency",
        lambda name, **kwargs: dependencies.append((name, kwargs["wait"])),
    )
    monkeypatch.setattr(default.runner, "json", lambda *_: {"items": []})
    with pytest.raises(StackError, match="nvidia.com/gpu.shared"):
        default.check()
    assert dependencies == [("model-cache", True), ("model-access", False)]
    monkeypatch.setattr(
        default.runner,
        "json",
        lambda *_: {
            "items": [{
                "status": {
                    "conditions": [{"type": "Ready", "status": "True"}],
                    "allocatable": {"nvidia.com/gpu.shared": "1"},
                }
            }]
        },
    )
    monkeypatch.setattr("enkictl.components.models.check_prerequisites", lambda *_, **__: [])
    monkeypatch.setattr(default.installation, "conflicts", lambda: None)
    values, _, warnings = default.check()
    assert values == {}
    assert any("predictor requests" in warning for warning in warnings)


@pytest.mark.parametrize("fail", [False, True])
def test_model_install_records_partial_failure_and_waits(profile_path, monkeypatch, fail):
    model = ModelEmbeddingComponent(profile_path, ROOT)
    events = []
    monkeypatch.setattr(
        model.installation,
        "bind",
        lambda **kwargs: events.append("bind-write" if kwargs.get("write") else "bind-check"),
    )
    monkeypatch.setattr(model.runner, "get", lambda *_: None)

    def apply(doc, phase):
        events.append((doc["kind"], phase))
        if fail and doc["kind"] == "InferenceService":
            raise StackError("apply failed")

    monkeypatch.setattr(model.installation, "apply", apply)
    monkeypatch.setattr(model, "ready", lambda: events.append("ready"))
    if fail:
        with pytest.raises(StackError, match="partial inventory retained"):
            model.install({})
    else:
        model.install({})
        assert events == [
            "bind-check", "bind-write", ("Namespace", "namespaces"),
            ("InferenceService", "component"), "ready",
        ]
    state = read_yaml(model.installation.path)
    assert state["components"]["model-embedding"]["status"] == (
        "failed" if fail else "installed"
    )
    assert model.installation.component is None


def test_readiness_waits_for_model_route_and_policy(profile_path, monkeypatch):
    default = ModelDefaultComponent(profile_path, ROOT)
    calls = []
    monkeypatch.setattr(default.runner, "kubectl", lambda *args: calls.append(args))
    monkeypatch.setattr(
        default.runner,
        "get",
        lambda *_: {"metadata": {"labels": {"require-api-key": "true"}}},
    )
    monkeypatch.setattr(
        default.installation,
        "wait_resources",
        lambda docs: calls.extend(doc["kind"] for doc in docs),
    )
    default.ready()
    assert calls[0][:2] == ("wait", "inferenceservice/fast")
    assert calls[1:] == ["HTTPRoute", "SecurityPolicy"]
    monkeypatch.setattr(default.runner, "get", lambda *_: {"metadata": {"labels": {}}})
    with pytest.raises(StackError, match="missing the API-key policy label"):
        default.ready()


def test_shared_resources_and_librechat_are_protected(profile_path, monkeypatch):
    cache = ModelCacheComponent(profile_path, ROOT)
    state = cache.installation.state["components"]
    state["model-default"] = {"status": "installed"}
    with pytest.raises(StackError, match="dependency of model-default"):
        cache.installation.uninstall_component("model-cache")
    state.clear()
    state["librechat"] = {"status": "installed"}
    with pytest.raises(StackError, match="LibreChat"):
        cache.installation.uninstall_component("model-embedding")
    state.clear()
    state["model-access"] = {"status": "installed"}
    monkeypatch.setattr(type(cache.installation), "exists", property(lambda _: True))
    monkeypatch.setattr(cache.installation, "bind", lambda: None)
    monkeypatch.setattr(
        cache.runner, "json", lambda *_: {"items": [{"metadata": {"name": "other"}}]}
    )
    with pytest.raises(StackError, match="protected routes exist"):
        cache.installation.uninstall_component("model-access")


def test_model_cli_dispatch_and_rejects_unknown(profile_path, monkeypatch):
    from enkictl import main

    calls = []
    monkeypatch.setattr(main, "run_component_install", lambda *args: calls.append(args))
    runner = CliRunner()
    result = runner.invoke(app, ["model", "install", "embedding", "-p", str(profile_path), "-y"])
    assert result.exit_code == 0, result.output
    assert calls[0][0] == ["model-embedding"]
    result = runner.invoke(app, ["model", "install", "unknown", "-p", str(profile_path), "-y"])
    assert result.exit_code == 1
    assert "Unknown model" in result.output
    assert len(calls) == 1


def test_missing_gateway_keys_fail_before_installing_dependencies(profile_path, monkeypatch):
    from enkictl import main

    monkeypatch.setattr(main, "checked", lambda *_: pytest.fail("unexpected core install"))
    result = CliRunner().invoke(
        app, ["model", "install", "default", "-p", str(profile_path), "--yes"]
    )
    assert result.exit_code == 1
    assert "components.model-access" in result.output


def test_installed_core_dependencies_are_not_reconciled(profile_path, monkeypatch):
    from enkictl import main

    state = {
        "components": {
            name: {"status": "installed"} for name in ("certificates", "ai-gateway", "kserve")
        }
    }
    inventory = SimpleNamespace(state=state)
    monkeypatch.setattr(main, "local_inventory", lambda *_: inventory)
    monkeypatch.setattr(main, "checked", lambda *_: pytest.fail("unexpected core reconciliation"))

    class FakeModel:
        dependencies = ("kserve",)

        def __init__(self, **_kwargs):
            self.name = self.namespace = "model-embedding"
            self.config = SimpleNamespace(profile=SimpleNamespace(context="test"))
            self.installation = SimpleNamespace(state=state, path="inventory.yaml")
            self.deployment = SimpleNamespace(templates={}, resources={})

        def check(self, **_kwargs):
            return {}, "", []

        def install(self, *_):
            pass

    monkeypatch.setitem(main.OPTIONAL_COMPONENTS, "model-embedding", FakeModel)
    result = CliRunner().invoke(
        app, ["model", "install", "embedding", "-p", str(profile_path), "--yes"]
    )
    assert result.exit_code == 0, result.output


def test_model_install_tracks_shared_resources_and_waits(profile_path, monkeypatch):
    class ModelCluster(Cluster):
        def json(self, *args):
            if args == ("get", "nodes"):
                return {"items": [{
                    "status": {
                        "conditions": [{"type": "Ready", "status": "True"}],
                        "allocatable": {"nvidia.com/gpu.shared": "1"},
                    }
                }]}
            return super().json(*args)

        def kubectl(self, *args, data=None):
            if args[0] == "api-versions":
                return (
                    "serving.kserve.io/v1beta1\n"
                    "gateway.envoyproxy.io/v1alpha1\n"
                    "gateway.networking.k8s.io/v1\n"
                    "aigateway.envoyproxy.io/v1beta1\n"
                )
            result = super().kubectl(*args, data=data)
            if args[0] == "apply":
                doc = yaml.safe_load(data)
                if doc["kind"] == "AIGatewayRoute":
                    self.put({
                        "apiVersion": "gateway.networking.k8s.io/v1",
                        "kind": "HTTPRoute",
                        "metadata": {
                            "name": "fast-model",
                            "namespace": "inference",
                            "labels": {"require-api-key": "true"},
                        },
                    })
            return result

    cluster = ModelCluster()
    monkeypatch.setattr("enkictl.components.models.check_prerequisites", lambda *_, **__: [])

    def configure(model):
        model.runner = model.deployment.runner = model.installation.runner = cluster
        monkeypatch.setattr(model.installation, "conflicts", lambda: None)
        verify = model.installation.verify_dependency
        monkeypatch.setattr(
            model.installation,
            "verify_dependency",
            lambda name, **kwargs: (
                None if name in {"kserve", "ai-gateway"} else verify(name, **kwargs)
            ),
        )
        return model

    cache = configure(ModelCacheComponent(profile_path, ROOT))
    cache.installation.state["components"].update({
        "kserve": {"status": "installed"}, "ai-gateway": {"status": "installed"}
    })
    values, password, _ = cache.check()
    cache.install(values, password)

    access = configure(ModelAccessComponent(profile_path, ROOT))
    access.config.secrets.components["model-access"] = {"client": "secret-value"}
    values, password, _ = access.check()
    access.install(values, password)

    default = configure(ModelDefaultComponent(profile_path, ROOT))
    values, password, _ = default.check()
    default.install(values, password)

    state = read_yaml(default.installation.path)
    owners = {(item["kind"], item["name"]): item["component"] for item in state["resources"]}
    assert owners["PersistentVolumeClaim", "huggingface-cache"] == "model-cache"
    assert owners["SecurityPolicy", "ai-subdomain-apikey-policy"] == "model-access"
    assert owners["Secret", "ai-gateway-apikeys"] == "model-access"
    assert owners["InferenceService", "fast"] == "model-default"
    route = cluster.get("aigatewayroute", "fast-model", "inference")
    assert route["spec"]["hostnames"] == ["ai.platform.internal"]
    assert route["spec"]["parentRefs"][0]["namespace"] == "envoy-ai-gateway-system"
    assert state["components"]["model-default"]["status"] == "installed"
    assert "secret-value" not in default.installation.path.read_text()
