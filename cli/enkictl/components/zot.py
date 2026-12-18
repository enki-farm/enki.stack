from __future__ import annotations

import base64
import hashlib
import json
from typing import TYPE_CHECKING

import bcrypt

from enkictl.components.auth import configure_external_policy
from enkictl.components.base import Component, Secret
from enkictl.config import StackError

if TYPE_CHECKING:
    from enkictl.render import Deployment


def session_keys(key: str) -> dict[str, str]:
    return {
        "hashKey": key,
        "encryptKey": hashlib.sha256(("zot-session-encryption:" + key).encode()).hexdigest()[:32],
    }


def compose(d: Deployment) -> None:
    p = d.profile
    assert p.auth and p.domain and p.tls
    group = p.auth.zot_group or p.auth.access_group
    d.resources["zot"] = d.load("k8s/zot", True)
    d.resources["zot"] += d.load("k8s/zot/inference-puller.yaml")
    config = next(doc for doc in d.resources["zot"] if doc["kind"] == "ConfigMap")
    zot_config = json.loads(config["data"]["config.json"])
    zot_config["http"]["externalUrl"] = p.origin("zot-ui")
    provider = p.auth.external
    oidc = zot_config["http"]["auth"]["openid"]["providers"]["oidc"]
    oidc["issuer"] = provider.issuer if provider else p.origin("auth")
    if provider:
        oidc["name"] = "OpenID Connect"
        oidc["scopes"] = provider.scopes.split()
    zot_config["http"]["accessControl"]["repositories"]["models/**"]["policies"][2]["groups"] = [
        group
    ]
    config["data"]["config.json"] = json.dumps(zot_config, indent=2)
    workload = next(doc for doc in d.resources["zot"] if doc["kind"] == "Deployment")
    workload["spec"]["template"]["metadata"].setdefault("annotations", {})[
        "checksum/zot-config"
    ] = hashlib.sha256(config["data"]["config.json"].encode()).hexdigest()
    policy = next(doc for doc in d.resources["zot"] if doc["kind"] == "SecurityPolicy")
    policy["spec"]["authorization"]["rules"][0]["principal"]["jwt"]["claims"][0]["values"] = [group]
    if provider:
        configure_external_policy(policy, provider, "zot")
    if p.tls.mode == "self-signed" and not provider:
        d.resources["zot"].append(
            d.resource(
                "Backend",
                "zot-dex",
                "zot",
                spec={
                    "endpoints": [{"fqdn": {"hostname": f"auth.{p.domain}", "port": 443}}],
                    "tls": {
                        "sni": f"auth.{p.domain}",
                        "caCertificateRefs": [
                            {"group": "", "kind": "ConfigMap", "name": "enki-platform-trust"}
                        ],
                    },
                },
            )
        )
        refs = [
            {"group": "gateway.envoyproxy.io", "kind": "Backend", "name": "zot-dex", "port": 443}
        ]
        policy["spec"]["oidc"]["provider"]["backendRefs"] = refs
        policy["spec"]["jwt"]["providers"][0]["remoteJWKS"]["backendRefs"] = refs
        pod = workload["spec"]["template"]["spec"]
        pod["containers"][0].setdefault("env", []).append(
            {"name": "SSL_CERT_FILE", "value": "/etc/enki-trust/ca.crt"}
        )
        pod["containers"][0]["volumeMounts"].append(
            {"name": "platform-trust", "mountPath": "/etc/enki-trust", "readOnly": True}
        )
        pod["volumes"].append(
            {"name": "platform-trust", "configMap": {"name": "enki-platform-trust"}}
        )


def credentials(d: Deployment) -> list[Secret]:
    generated = d.config.secrets.generated
    provider = d.profile.auth.external if d.profile.auth else None
    client_id = provider.clients["zot"] if provider else "zot"
    client_secret = d.config.secrets.external_oidc["zot"] if provider else generated["zot"]
    result = [
        Secret(
            "zot",
            "zot-auth",
            {
                "publisher-password": generated["zot-publisher"],
                "kserve-password": generated["zot-kserve"],
                "htpasswd": "\n".join(
                    account
                    + ":"
                    + bcrypt.hashpw(generated["zot-" + account].encode(), bcrypt.gensalt()).decode()
                    for account in ("publisher", "kserve")
                )
                + "\n",
            },
        ),
        Secret(
            "zot",
            "zot-ui-auth",
            {
                "client-secret": client_secret,
                "openid.json": json.dumps({"clientid": client_id, "clientsecret": client_secret}),
                "session.json": json.dumps(session_keys(generated["zot-session"])),
            },
        ),
    ]
    docker = json.dumps(
        {
            "auths": {
                f"zot.{d.profile.domain}": {
                    "auth": base64.b64encode(f"kserve:{generated['zot-kserve']}".encode()).decode(),
                }
            }
        }
    )
    result.append(
        Secret(
            "inference",
            "zot-pull",
            {".dockerconfigjson": docker},
            "kubernetes.io/dockerconfigjson",
        )
    )
    result.append(
        Secret(
            "inference",
            "kit-secret",
            {"KIT_USER": "kserve", "KIT_PASSWORD": generated["zot-kserve"]},
        )
    )
    return result


def preflight(installation) -> None:
    legacy = installation.runner.get("persistentvolumeclaim", "zot-data", "kubeflow")
    destination = installation.runner.get("persistentvolumeclaim", "zot-data", "zot")
    auth = installation.runner.get("secret", "zot-auth", "zot")
    generated = installation.config.secrets.generated
    ui_auth = installation.runner.get("secret", "zot-ui-auth", "zot")
    if ui_auth and not generated.get("zot-session"):
        try:
            session = json.loads(base64.b64decode(ui_auth["data"]["session.json"], validate=True))
            key = session["hashKey"]
            if not isinstance(key, str) or len(key) != 64 or session != session_keys(key):
                raise ValueError
            generated["zot-session"] = key
        except (KeyError, ValueError, TypeError):
            raise StackError("Existing Zot UI session credential is missing or invalid") from None
    if "auth" not in installation.deployment.acting and not (
        installation.config.profile.auth and installation.config.profile.auth.external
    ):
        dex = installation.runner.get("configmap", "dex-config", "dex")
        clients = (
            installation.deployment.documents(dex["data"]["config.yaml"])[0].get(
                "staticClients", []
            )
            if dex
            else []
        )
        origin = installation.config.profile.origin("zot-ui")
        if not any(
            client.get("id") == "zot"
            and client.get("secretEnv") == "ZOT_CLIENT_SECRET"
            and {origin + "/oauth2/callback", origin + "/zot/auth/callback/oidc"}.issubset(
                client.get("redirectURIs", [])
            )
            for client in clients
        ):
            raise StackError("Reconcile the auth component before installing Zot UI")
        dex_secret = installation.runner.get("secret", "dex-secrets", "dex")
        if not dex_secret or not dex_secret.get("data", {}).get("ZOT_CLIENT_SECRET"):
            raise StackError("Reconcile the auth component before installing Zot UI")
        try:
            dex_key = base64.b64decode(
                dex_secret["data"]["ZOT_CLIENT_SECRET"], validate=True
            ).decode()
        except (ValueError, UnicodeDecodeError):
            raise StackError("Dex Zot client credential has invalid encoding") from None
        if not generated.get("zot") or dex_key != generated["zot"]:
            raise StackError("Restore the existing Dex Zot client credential before installing Zot")
    if generated.get("zot-hub") and not generated.get("zot-publisher"):
        generated["zot-publisher"] = generated["zot-hub"]
    if auth and "publisher-password" not in auth.get("data", {}):
        stored = auth.get("data", {}).get("hub-password")
        if not stored:
            raise StackError("Existing Zot writer credential is missing; restore zot/zot-auth")
        try:
            password = base64.b64decode(stored, validate=True).decode()
        except (ValueError, UnicodeDecodeError):
            raise StackError("Existing Zot writer credential has invalid encoding") from None
        if not password or any(
            generated.get(key) and generated[key] != password
            for key in ("zot-hub", "zot-publisher")
        ):
            raise StackError("Existing Zot writer credential differs from local credentials")
        generated["zot-publisher"] = password
    annotations = (destination or {}).get("metadata", {}).get("annotations", {})
    verified_migration = (
        annotations.get("enki.stack/zot-migrated-from") == "kubeflow/zot-data"
        and annotations.get("enki.stack/zot-migration-verified") == "true"
    )
    if legacy and not verified_migration:
        raise StackError(
            "Legacy Zot data exists at kubeflow/zot-data. Back up and restore it to zot/zot-data, "
            "then mark the restored PVC as verified before installing the Zot component."
        )
    if destination and not auth and not (legacy and verified_migration):
        raise StackError(
            "Zot data exists without zot/zot-auth. Restore the original credentials; "
            "refusing to generate replacements."
        )
    if legacy and verified_migration:
        if not all(
            installation.config.secrets.generated.get(key)
            for key in ("zot-publisher", "zot-kserve")
        ):
            raise StackError(
                "Restore Zot writer and kserve credentials from the existing private secrets.yaml; "
                "refusing to rotate credentials for migrated data."
            )


COMPONENT = Component(
    "zot",
    ("ai-gateway", "auth"),
    ("zot",),
    ("zot", "inference"),
    compose,
    ("k8s/zot",),
    storage=True,
    generated_credentials=("zot-publisher", "zot-kserve", "zot-session"),
    required_credentials=("zot-publisher", "zot-kserve", "zot-session", "zot"),
    secret_names=(
        ("zot", "zot-auth"),
        ("zot", "zot-ui-auth"),
        ("inference", "zot-pull"),
        ("inference", "kit-secret"),
    ),
    credentials=credentials,
    preflight=preflight,
)
