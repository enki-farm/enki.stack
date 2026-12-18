from __future__ import annotations

from typing import TYPE_CHECKING

from enkictl.components.base import Component

if TYPE_CHECKING:
    from enkictl.lifecycle import Installation
    from enkictl.render import Deployment


def compose(d: Deployment) -> None:
    d.resources["gateway-controller"] = d.load("k8s/gateway-api/deployment.yaml")
    rate_limit_resources = d.load("k8s/ai-gateway-ratelimit/redis.yaml")
    redis = next(
        doc
        for doc in rate_limit_resources
        if doc["kind"] == "StatefulSet" and doc["metadata"]["name"] == "redis"
    )
    redis["spec"]["volumeClaimTemplates"][0]["spec"]["storageClassName"] = d.profile.storage_class
    d.resources["gateway-controller"] += rate_limit_resources
    d.resources["gateway"] = [
        doc
        for name in (
            "gatewayclass",
            "gateway-config",
            "gateway",
            "client-traffic-policy",
            "envoy-proxy",
        )
        for doc in d.load(f"k8s/gateway-api/{name}.yaml")
    ]
    gateway = next(doc for doc in d.resources["gateway"] if doc["kind"] == "Gateway")
    gateway["spec"]["listeners"][0]["tls"]["certificateRefs"][0]["name"] = "enki-platform-tls"


def ready(i: Installation, phase: str) -> None:
    if phase == "gateway-controller":
        i.runner.kubectl(
            "rollout",
            "status",
            "deployment/envoy-ratelimit",
            "-n",
            "envoy-gateway-system",
            "--timeout=300s",
        )
    elif phase == "gateway":
        i.runner.kubectl(
            "wait",
            "gateway/envoy-ai-gateway-basic",
            "-n",
            i.deployment.gateway_namespace,
            "--for=condition=Programmed",
            "--timeout=300s",
        )


COMPONENT = Component(
    "ai-gateway",
    ("certificates",),
    ("gateway-controller", "gateway"),
    ("envoy-gateway-system", "envoy-ai-gateway-system", "ai-gateway-ratelimit"),
    compose,
    ("helm/gateway", "k8s/gateway-api", "k8s/ai-gateway-ratelimit"),
    storage=True,
    ready=ready,
)
