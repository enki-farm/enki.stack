from pathlib import Path

import pytest

from enkictl.config import Configuration, dump, private_write, read_yaml

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def profile_path(tmp_path):
    path = tmp_path / "profile.yaml"
    private_write(
        path,
        dump(
            {
                "platform": "dgx-spark",
                "context": "test-only-never-contact",
                "domain": "platform.internal",
                "gpu": "operator",
                "auth": {
                    "connector": "connector.yaml",
                    "access_group": "test:core",
                    "grafana_viewer_group": "test:users",
                },
                "tls": {"mode": "self-signed"},
            }
        ),
    )
    private_write(
        tmp_path / "connector.yaml",
        dump(
            {
                "connectors": [
                    {
                        "id": "test",
                        "type": "oidc",
                        "config": {
                            "clientID": "$CLIENT_ID",
                            "clientSecret": "$CLIENT_SECRET",
                            "redirectURI": "@DEX_ISSUER@/callback",
                        },
                    }
                ]
            }
        ),
    )
    private_write(
        tmp_path / "secrets.yaml",
        dump(
            {
                "connector": {"CLIENT_ID": "id-test", "CLIENT_SECRET": "never-print-me"},
            }
        ),
    )
    return path


@pytest.fixture
def config(profile_path):
    return Configuration(profile_path)


@pytest.fixture
def external_profile_path(profile_path):
    profile = read_yaml(profile_path)
    profile["auth"]["mode"] = "external"
    profile["auth"]["external"] = {
        "issuer": "https://idp.customer.test/tenant",
        "authorization_endpoint": "https://login.customer.test/authorize",
        "token_endpoint": "https://login.customer.test/token",
        "userinfo_endpoint": "https://login.customer.test/userinfo",
        "jwks_uri": "https://login.customer.test/jwks",
        "scopes": "openid profile email groups",
        "clients": {
            name: f"customer-{name}" for name in ("grafana", "zot", "librechat", "bundler")
        },
    }
    private_write(profile_path, dump(profile))
    secrets = read_yaml(profile_path.parent / "secrets.yaml")
    secrets["external_oidc"] = {
        name: f"secret-{name}" for name in ("grafana", "zot", "librechat", "bundler")
    }
    private_write(profile_path.parent / "secrets.yaml", dump(secrets))
    return profile_path
