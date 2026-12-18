from __future__ import annotations

from typing import TYPE_CHECKING

from enkictl.components.base import Component, Secret
from enkictl.config import StackError

if TYPE_CHECKING:
    from enkictl.render import Deployment


def compose(d: Deployment) -> None:
    p = d.profile
    if p.auth is None or p.tls is None:
        raise StackError("monitoring requires auth and tls configuration")
    roles = f"(contains(groups[*], '{p.auth.grafana_viewer_group}') && 'Viewer')"
    if p.auth.grafana_admin_group:
        roles = f"(contains(groups[*], '{p.auth.grafana_admin_group}') && 'Admin') || {roles}"
    d.overrides["grafana"] = d.template(
        "k8s/dex/templates/grafana-values.yaml", {**d.tokens(), "GRAFANA_ROLE_PATH": roles}
    )[0]
    if p.auth.external:
        provider = p.auth.external
        oauth = d.overrides["grafana"]["grafana.ini"]["auth.generic_oauth"]
        oauth.update(
            name="OpenID Connect",
            client_id=provider.clients["grafana"],
            scopes=provider.scopes,
            auth_url=provider.authorization_endpoint,
            token_url=provider.token_endpoint,
            api_url=provider.userinfo_endpoint,
            use_refresh_token="offline_access" in provider.scopes.split(),
        )
    d.overrides["kube-prometheus-stack"] = {
        "prometheusOperator": {"admissionWebhooks": {"certManager": {"enabled": True}}},
    }
    plugin_provisioning = d.load("k8s/monitoring/grafana-plugin-provisioning.yaml")[0]
    d.resources["monitoring"].append(plugin_provisioning)
    d.resources["content"] = [
        doc
        for doc in d.load("k8s/monitoring", True)
        if doc["kind"] != "HTTPRoute"
        and not (
            doc["kind"] == "ConfigMap"
            and doc["metadata"]["name"] == "grafana-plugin-provisioning"
        )
    ]
    if p.gpu == "none":
        d.resources["content"] = [
            doc
            for doc in d.resources["content"]
            if doc["metadata"]["name"] not in {"nvidia-process-exporter", "gpu-operator-dcgm"}
        ]
    d.resources["content"] += d.template("k8s/dex/templates/grafana-route.yaml", d.tokens())
    d.resources["content"] += d.load("k8s/monitoring/dashboards", True)
    if p.tls.mode == "self-signed":
        d.overrides["enki-trust-reloader"] = {
            "reloader": {
                "watchGlobally": False,
                "ignoreSecrets": True,
                "reloadStrategy": "annotations",
            }
        }
        d.overrides["grafana"]["extraConfigmapMounts"] = [
            {
                "name": "plugin-provisioning",
                "mountPath": "/etc/grafana/provisioning/plugins",
                "configMap": "grafana-plugin-provisioning",
                "readOnly": True,
            },
            {
                "name": "platform-trust",
                "mountPath": "/etc/enki-trust",
                "configMap": "enki-platform-trust",
                "readOnly": True,
            },
        ]
        if not p.auth.external:
            d.overrides["grafana"]["grafana.ini"]["auth.generic_oauth"]["tls_client_ca"] = (
                "/etc/enki-trust/ca.crt"
            )
        d.overrides["grafana"]["annotations"] = {
            "configmap.reloader.stakater.com/reload": "enki-platform-trust",
        }


def credentials(d: Deployment) -> list[Secret]:
    generated = d.config.secrets.generated
    auth = d.profile.auth
    grafana_secret = (
        d.config.secrets.external_oidc["grafana"]
        if auth and auth.external
        else generated["grafana"]
    )
    return [
        Secret("observability", "oidc-credentials", {"client-secret": grafana_secret}),
        Secret(
            "observability",
            "grafana-admin",
            {
                "admin-user": "admin",
                "admin-password": generated["grafana-admin"],
            },
        ),
    ]


COMPONENT = Component(
    "monitoring",
    ("auth",),
    ("monitoring", "content"),
    ("observability",),
    compose,
    ("helm/monitoring", "k8s/monitoring", "k8s/dex/templates"),
    storage=True,
    generated_credentials=("grafana-admin",),
    required_credentials=("grafana", "grafana-admin"),
    secret_names=(("observability", "oidc-credentials"), ("observability", "grafana-admin")),
    credentials=credentials,
)
