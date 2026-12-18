from __future__ import annotations

import copy
import hashlib
from typing import TYPE_CHECKING

from enkictl.components.base import Component, Secret
from enkictl.config import dump

if TYPE_CHECKING:
    from enkictl.config import ExternalOIDC
    from enkictl.render import Deployment


def compose(d: Deployment) -> None:
    p = d.profile
    if p.auth and p.auth.external:
        d.resources["auth"] = [
            d.resource(
                "ConfigMap",
                "external-oidc-provider",
                d.gateway_namespace,
                data={"provider.yaml": dump(p.auth.external.model_dump())},
            )
        ]
        return
    d.resources["auth"] = d.load("k8s/dex", True)
    next(doc for doc in d.resources["auth"] if doc["kind"] == "PersistentVolumeClaim")["spec"][
        "storageClassName"
    ] = p.storage_class
    dex = d.template(
        "k8s/dex/config.base.yaml", {**d.tokens(), "CHAT_URL": "", "ADMIN_CALLBACK": ""}
    )[0]
    dex["staticClients"] = [
        {
            "id": service,
            "name": service.title(),
            "secretEnv": f"{service.upper()}_CLIENT_SECRET",
            "redirectURIs": [p.origin(host) + callback],
        }
        for service, host, callback in (
            ("grafana", "grafana", "/login/generic_oauth"),
            ("librechat", "chat", "/oauth/openid/callback"),
            ("bundler", "bundler", "/oauth2/callback"),
            ("zot", "zot-ui", "/zot/auth/callback/oidc"),
        )
    ]
    next(client for client in dex["staticClients"] if client["id"] == "zot")["redirectURIs"].append(
        p.origin("zot-ui") + "/oauth2/callback"
    )
    connector = copy.deepcopy(d.config.connector)
    dex.update(d.documents(dump(connector).replace("@DEX_ISSUER@", p.origin("auth")))[0])
    d.resources["auth"].insert(
        0, d.resource("ConfigMap", "dex-config", "dex", data={"config.yaml": dump(dex)})
    )
    deployment = next(doc for doc in d.resources["auth"] if doc["kind"] == "Deployment")
    deployment["spec"]["template"].setdefault("metadata", {}).setdefault("annotations", {})[
        "checksum/dex-config"
    ] = hashlib.sha256(dump(dex).encode()).hexdigest()
    d.resources["auth"] += d.template("k8s/dex/templates/dex-route.yaml", d.tokens())


def credentials(d: Deployment) -> list[Secret]:
    if d.profile.auth and d.profile.auth.external:
        return []
    generated = d.config.secrets.generated
    return [
        Secret(
            "dex",
            "dex-secrets",
            {
                **d.config.secrets.connector,
                "GRAFANA_CLIENT_SECRET": generated["grafana"],
                "LIBRECHAT_CLIENT_SECRET": generated["librechat"],
                "BUNDLER_CLIENT_SECRET": generated["bundler"],
                "ZOT_CLIENT_SECRET": generated["zot"],
            },
        )
    ]


def configure_external_policy(policy: dict, provider: ExternalOIDC, client: str) -> None:
    oidc = policy["spec"]["oidc"]
    oidc["provider"].update(
        issuer=provider.issuer,
        authorizationEndpoint=provider.authorization_endpoint,
        tokenEndpoint=provider.token_endpoint,
    )
    oidc["clientID"] = provider.clients[client]
    oidc["scopes"] = provider.scopes.split()
    jwt = policy["spec"]["jwt"]["providers"][0]
    jwt["issuer"] = provider.issuer
    jwt["audiences"] = [provider.clients[client]]
    jwt["remoteJWKS"]["uri"] = provider.jwks_uri


COMPONENT = Component(
    "auth",
    ("ai-gateway",),
    ("auth",),
    ("dex",),
    compose,
    ("k8s/dex",),
    storage=True,
    generated_credentials=("grafana", "librechat", "bundler", "zot"),
    required_credentials=("grafana", "librechat", "bundler", "zot"),
    secret_names=(("dex", "dex-secrets"),),
    credentials=credentials,
)
