from __future__ import annotations

import base64
import re
from pathlib import Path

from enkictl.checks import preflight as check_prerequisites
from enkictl.config import Configuration, StackError
from enkictl.lifecycle import Installation
from enkictl.render import GW_NS, Deployment, documents, resource
from enkictl.tools import Runner


class ModelComponent:
    name: str
    dependencies: tuple[str, ...] = ()
    manifests: tuple[str, ...] = ()

    def __init__(self, profile: Path, root: Path):
        self.config = Configuration(profile, load_connector=False, targets=[])
        self.config.validate()
        self.namespace = "inference"
        self.deployment = Deployment(
            self.config, root.resolve(), Runner(self.config.profile.context), targets=[]
        )
        self.installation = Installation(self.deployment)
        self.runner = self.deployment.runner
        self.deployment.resources["content"] = [
            self.deployment.transform(doc)
            for path in self.manifests
            for doc in documents((root / path).read_text())
        ]
        for doc in self.deployment.resources["content"]:
            doc["metadata"].setdefault("namespace", self.namespace)

    def credentials(self) -> dict[str, str]:
        return {}

    def check(self, progress=None) -> tuple[dict[str, str], str, list[str]]:
        for name in self.dependencies:
            if self.installation.state["components"].get(name, {}).get("status") != "installed":
                raise StackError(f"{self.name} requires the installed {name} component")
            self.installation.verify_dependency(name, wait=name != "model-access")
        values = self.credentials()
        self.prepare(values)
        warnings = check_prerequisites(self.deployment, progress=progress)
        if self.name in {"model-default", "model-embedding"}:
            warnings.append(
                "Capacity preflight does not include KServe predictor requests; "
                "verify node CPU, memory and GPU headroom separately."
            )
        self.installation.conflicts()
        return values, "", warnings

    def prepare(self, values: dict[str, str]) -> None:
        pass

    def ready(self) -> None:
        pass

    def install(self, values: dict[str, str], _password: str = "") -> None:
        self.installation.bind(configuration=True)
        state = self.installation.state["components"].setdefault(self.name, {})
        state["status"] = "installing"
        self.installation.save()
        try:
            self.installation.bind(write=True, configuration=True)
            self.installation.component = self.name
            if not self.runner.get("namespace", self.namespace):
                self.installation.apply(resource("Namespace", self.namespace), "namespaces")
            for doc in self.deployment.resources["content"]:
                self.installation.apply(doc, "component")
            self.ready()
            state["status"] = "installed"
            self.installation.state["status"] = "installed"
            self.installation.save()
        except StackError as exc:
            state["status"] = "failed"
            self.installation.save()
            raise StackError(
                f"{self.name} install failed; partial inventory retained at "
                f"{self.installation.path}. Correct the cause and rerun: {exc}"
            ) from None
        finally:
            self.installation.component = None


class ModelCacheComponent(ModelComponent):
    name = "model-cache"
    dependencies = ("kserve",)
    manifests = ("models/shared/pvc_hf-cache.yaml",)

    def prepare(self, values: dict[str, str]) -> None:
        self.runner.kubectl("get", "storageclass", self.config.profile.storage_class, "-o", "name")
        self.deployment.resources["content"][0]["spec"]["storageClassName"] = (
            self.config.profile.storage_class
        )


class ModelAccessComponent(ModelComponent):
    name = "model-access"
    dependencies = ("ai-gateway",)
    manifests = ("models/shared/securitypolicy_ai_api-key.yaml",)

    def credentials(self) -> dict[str, str]:
        values = self.config.secrets.components.get(self.name, {})
        if not values:
            raise StackError(
                "Configure gateway client keys under components.model-access in secrets.yaml"
            )
        if any(
            not re.fullmatch(r"[A-Za-z0-9._-]+", key)
            or not value.strip()
            or "CHANGE_ME" in value
            or "REPLACE_ME" in value
            for key, value in values.items()
        ):
            raise StackError("Invalid gateway client key names or empty/example credentials")
        return values

    def prepare(self, values: dict[str, str]) -> None:
        policy = next(
            doc for doc in self.deployment.resources["content"] if doc["kind"] == "SecurityPolicy"
        )
        self.deployment.resources["content"] = [
            resource(
                "Secret",
                "ai-gateway-apikeys",
                self.namespace,
                type="Opaque",
                data={
                    key: base64.b64encode(value.encode()).decode()
                    for key, value in values.items()
                },
            ),
            policy,
        ]


class ModelDefaultComponent(ModelComponent):
    name = "model-default"
    dependencies = ("model-cache", "model-access")
    manifests = (
        "models/default/inferenceservice_lfm2.5-1.2b-instruct.yaml",
        "models/default/backend.yaml",
        "models/default/ai-service-backend.yaml",
        "models/default/ai-gateway-route.yaml",
    )

    def __init__(self, profile: Path, root: Path):
        super().__init__(profile, root)
        if not self.config.profile.domain:
            raise StackError("The default model requires profile domain and TLS configuration")
        route = next(
            doc for doc in self.deployment.resources["content"] if doc["kind"] == "AIGatewayRoute"
        )
        route["spec"]["hostnames"] = [f"ai.{self.config.profile.domain}"]
        route["spec"]["parentRefs"] = [{
            "name": "envoy-ai-gateway-basic",
            "kind": "Gateway",
            "group": "gateway.networking.k8s.io",
            "namespace": GW_NS,
        }]

    def prepare(self, values: dict[str, str]) -> None:
        if not self.config.profile.domain or not self.config.profile.tls:
            raise StackError("The default model requires profile domain and TLS configuration")
        nodes = self.runner.json("get", "nodes")["items"]
        if not any(
            not node.get("spec", {}).get("unschedulable")
            and any(
                condition.get("type") == "Ready" and condition.get("status") == "True"
                for condition in node.get("status", {}).get("conditions", [])
            )
            and int(node.get("status", {}).get("allocatable", {}).get("nvidia.com/gpu.shared", "0"))
            > 0
            for node in nodes
        ):
            raise StackError("The default model requires a Ready node with nvidia.com/gpu.shared")

    def ready(self) -> None:
        self.runner.kubectl(
            "wait", "inferenceservice/fast", "-n", self.namespace,
            "--for=condition=Ready", "--timeout=15m",
        )
        route = {
            "kind": "HTTPRoute",
            "metadata": {"name": "fast-model", "namespace": self.namespace},
        }
        self.installation.wait_resources([route])
        live_route = self.runner.get("httproute", "fast-model", self.namespace)
        if not live_route or live_route.get("metadata", {}).get("labels", {}).get(
            "require-api-key"
        ) != "true":
            raise StackError("Generated fast-model HTTPRoute is missing the API-key policy label")
        self.installation.wait_resources([{
            "kind": "SecurityPolicy",
            "metadata": {"name": "ai-subdomain-apikey-policy", "namespace": self.namespace},
        }])


class ModelEmbeddingComponent(ModelComponent):
    name = "model-embedding"
    dependencies = ("model-cache",)
    manifests = ("models/embedding/inferenceservice_bge_small-en-v1.5-vllm.yaml",)

    def ready(self) -> None:
        self.runner.kubectl(
            "wait", "inferenceservice/bge-embeddings", "-n", self.namespace,
            "--for=condition=Ready", "--timeout=15m",
        )
