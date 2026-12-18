import os

import pytest
from pydantic import ValidationError
from typer.testing import CliRunner

from enkictl.config import (
    Configuration,
    Profile,
    Secrets,
    StackError,
    dump,
    private_write,
    read_yaml,
)
from enkictl.main import app


def test_valid_configuration(config):
    config.validate()
    assert config.profile.origin("auth") == "https://auth.platform.internal"
    assert config.references == {"CLIENT_ID", "CLIENT_SECRET"}


def test_legacy_addon_secrets_are_normalized_to_components():
    secrets = Secrets.model_validate({"addons": {"librechat": {"TOKEN": "secret"}}})

    assert secrets.components == {"librechat": {"TOKEN": "secret"}}
    assert "addons" not in secrets.model_dump()


def test_legacy_access_group_is_preserved(profile_path):
    profile = read_yaml(profile_path)
    profile["auth"]["hub_group"] = profile["auth"].pop("access_group")
    private_write(profile_path, dump(profile))
    config = Configuration(profile_path, targets=["auth"])
    assert config.profile.auth.access_group == "test:core"


def test_zot_requires_an_access_group(profile_path):
    profile = read_yaml(profile_path)
    profile["auth"]["access_group"] = ""
    private_write(profile_path, dump(profile))
    with pytest.raises(StackError, match="zot requires auth.zot_group or auth.access_group"):
        Configuration(profile_path, targets=["zot"]).validate()


@pytest.mark.parametrize(
    "domain",
    [
        "https://foo.com",
        "foo.com.",
        "*.foo.com",
        "UPPER.com",
        "-foo.com",
        "foo..com",
        "x" * 64 + ".com",
    ],
)
def test_invalid_domains(config, domain):
    data = config.profile.model_dump()
    data["domain"] = domain
    with pytest.raises(ValidationError):
        Profile.model_validate(data)


def test_only_dgx_spark_is_supported(config):
    data = config.profile.model_dump()
    data["platform"] = "unsupported"
    with pytest.raises(ValidationError):
        Profile.model_validate(data)


def test_dgx_spark_storage_class(config):
    assert config.profile.storage_class == "local-path"


def test_tempo_defaults_enabled_and_can_be_disabled(config):
    data = config.profile.model_dump()
    assert Profile.model_validate(data).tempo is True

    data["tempo"] = False
    assert Profile.model_validate(data).tempo is False


def test_missing_secret_and_permissions(profile_path):
    secret_path = profile_path.parent / "secrets.yaml"
    private_write(secret_path, dump({}))
    with pytest.raises(StackError, match="Missing connector"):
        Configuration(profile_path).validate()
    os.chmod(secret_path, 0o644)
    with pytest.raises(StackError, match="chmod 600"):
        Configuration(profile_path)


@pytest.mark.parametrize("mode", ["azure", "cloudflare"])
def test_acme_fields(config, mode):
    data = config.profile.model_dump()
    data["tls"] = {
        "mode": mode,
        "acme_email": "admin@platform.internal",
        "dns_zone": "internal",
    }
    with pytest.raises(ValidationError):
        Profile.model_validate(data)


def test_cli_help_and_offline_validate(profile_path):
    runner = CliRunner()
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0, result.output
    for command in ("init", "validate", "preflight", "component"):
        assert command in result.output
    assert "addon" not in result.output
    result = runner.invoke(app, ["validate", "-p", str(profile_path)])
    assert result.exit_code == 0, result.output
    assert "never-print-me" not in result.output


def test_validation_error_does_not_print_secret(profile_path):
    private_write(profile_path.parent / "secrets.yaml", "connector: never-print-me\n")
    result = CliRunner().invoke(app, ["validate", "-p", str(profile_path)])
    assert result.exit_code == 1
    assert "never-print-me" not in result.output


def test_init_self_signed_conditional_prompts(profile_path):
    result = CliRunner().invoke(
        app,
        ["init", "-p", str(profile_path)],
        input="\n".join(
            [
                "y",
                "dgx-spark",
                "test-only-never-contact",
                "operator",
                "auth,librechat",
                "platform.internal",
                "self-signed",
                "file",
                str(profile_path.parent / "connector.yaml"),
                "",
                "",
                "",
                "save",
                "",
            ]
        ),
    )
    assert result.exit_code == 0, result.output
    assert "ACME registration email" not in result.output
    assert "Cloudflare API token" not in result.output
    assert "never-print-me" not in result.output
    assert read_yaml(profile_path)["tls"] == {"mode": "self-signed"}
    assert read_yaml(profile_path)["auth"]["chat_group"] == ""
    assert read_yaml(profile_path.parent / "inventory.yaml")["desired"] == {
        "components": ["auth", "librechat"],
    }


def test_init_external_oidc_skips_connector_and_keeps_secrets_private(profile_path):
    result = CliRunner().invoke(
        app,
        ["init", "-p", str(profile_path)],
        input="\n".join(
            [
                "y",
                "dgx-spark",
                "test-only-never-contact",
                "operator",
                "monitoring,zot,librechat",
                "platform.internal",
                "self-signed",
                "external",
                "https://idp.customer.test/tenant",
                "https://idp.customer.test/authorize",
                "https://idp.customer.test/token",
                "https://idp.customer.test/userinfo",
                "https://idp.customer.test/jwks",
                "openid profile email groups",
                "grafana-id",
                "grafana-private",
                "zot-id",
                "zot-private",
                "chat-id",
                "chat-private",
                "bundler-id",
                "bundler-private",
                "",
                "",
                "test:users",
                "",
                "save",
                "",
            ]
        ),
    )
    assert result.exit_code == 0, result.output
    assert "Dex connector YAML file" not in result.output
    assert "Connector value" not in result.output
    assert "grafana-private" not in result.output
    auth = read_yaml(profile_path)["auth"]
    assert auth["mode"] == "external"
    assert auth["external"]["clients"] == {
        "grafana": "grafana-id",
        "zot": "zot-id",
        "librechat": "chat-id",
        "bundler": "bundler-id",
    }
    assert read_yaml(profile_path.parent / "secrets.yaml")["external_oidc"]["bundler"] == (
        "bundler-private"
    )
    assert "https://zot-ui.platform.internal/zot/auth/callback/oidc" in result.output
    assert Configuration(profile_path, targets=["monitoring", "zot"]).references == set()


def test_external_oidc_requires_https_and_client_secrets(external_profile_path):
    profile = read_yaml(external_profile_path)
    profile["auth"]["external"]["jwks_uri"] = "http://insecure.test/jwks"
    with pytest.raises(ValidationError, match="HTTPS URL"):
        Profile.model_validate(profile)
    secrets = read_yaml(external_profile_path.parent / "secrets.yaml")
    del secrets["external_oidc"]["zot"]
    private_write(external_profile_path.parent / "secrets.yaml", dump(secrets))
    with pytest.raises(StackError, match="client ID and secret for zot"):
        Configuration(external_profile_path, targets=["zot"]).validate()


def test_none_is_not_an_authentication_mode(profile_path):
    profile = read_yaml(profile_path)
    profile["auth"]["mode"] = "none"
    with pytest.raises(ValidationError):
        Profile.model_validate(profile)


def test_init_review_can_switch_solver(profile_path):
    result = CliRunner().invoke(
        app,
        ["init", "-p", str(profile_path)],
        input="\n".join(
            [
                "y",
                "",
                "",
                "",
                "",
                "",
                "self-signed",
                "file",
                str(profile_path.parent / "connector.yaml"),
                "",
                "",
                "",
                "test:users",
                "",
                "tls",
                "cloudflare",
                "admin@customer.net",
                "staging",
                "platform.internal",
                "hidden-cloudflare-token",
                "save",
                "",
            ]
        ),
    )
    assert result.exit_code == 0, result.output
    assert read_yaml(profile_path)["tls"]["environment"] == "staging"
    assert read_yaml(profile_path.parent / "secrets.yaml")["cloudflare_api_token"] == (
        "hidden-cloudflare-token"
    )
    assert "hidden-cloudflare-token" not in result.output
    assert "Azure client secret" not in result.output


def test_init_can_use_existing_gpu_management(tmp_path):
    profile = tmp_path / "profile.yaml"
    result = CliRunner().invoke(
        app,
        ["init", "-p", str(profile)],
        input="dgx-spark\ncloud-context\nexisting\nnone\nsave\n",
    )

    assert result.exit_code == 0, result.output
    assert "GPU management" in result.output
    inventory = read_yaml(tmp_path / "inventory.yaml")
    assert inventory["desired"] == {"components": []}
    assert read_yaml(profile)["gpu"] == "existing"
    assert read_yaml(profile)["platform"] == "dgx-spark"


def test_init_supports_no_gpu(tmp_path):
    profile = tmp_path / "profile.yaml"
    result = CliRunner().invoke(
        app,
        ["init", "-p", str(profile)],
        input="dgx-spark\ncloud-context\nnone\nnone\nsave\n",
    )
    assert result.exit_code == 0, result.output
    assert read_yaml(profile)["gpu"] == "none"


def test_init_defaults_to_all_supported_components(tmp_path, monkeypatch):
    from enkictl import main

    monkeypatch.setattr(main, "defaults", lambda _: ["gpu-operator"])
    result = CliRunner().invoke(
        app,
        ["init", "-p", str(tmp_path / "profile.yaml")],
        input="dgx-spark\ntest-context\noperator\n\nsave\n",
    )

    assert result.exit_code == 0, result.output
    assert "Components to install" in result.output
    assert read_yaml(tmp_path / "inventory.yaml")["desired"] == {
        "components": ["gpu-operator"],
    }


def test_questionary_checkbox_marks_default_components_selected(monkeypatch):
    from enkictl import main

    captured = {}
    prompt = main.questionary.checkbox("choices", ["auth", "kserve"])
    prompt.ask = lambda: ["auth"]
    monkeypatch.setattr(main.sys, "stdin", type("TTY", (), {"isatty": lambda self: True})())

    def checkbox(message, choices, **kwargs):
        captured["message"] = message
        captured["choices"] = choices
        captured["kwargs"] = kwargs
        captured["prompt"] = prompt
        return prompt

    monkeypatch.setattr(main.questionary, "checkbox", checkbox)

    assert main.prompt_selection("Components", ["auth", "kserve"], ["auth"]) == ["auth"]
    assert captured["message"] == "Components"
    assert [choice.checked for choice in captured["choices"]] == [True, False]
    assert captured["kwargs"]["instruction"] == (
        "Use arrow keys to move, <space> to select, <i> to invert"
    )
    bindings = captured["prompt"].application.key_bindings.bindings
    assert not any(binding.keys == ("a",) for binding in bindings)
    assert any(binding.keys == ("i",) for binding in bindings)


def test_literal_connector_secret_is_rejected_before_save(profile_path):
    path = profile_path.parent / "connector.yaml"
    connector = read_yaml(path)
    connector["connectors"][0]["config"]["clientSecret"] = "never-print-me"
    private_write(path, dump(connector))
    result = CliRunner().invoke(app, ["validate", "-p", str(profile_path)])
    assert result.exit_code == 1
    assert "must reference a secret" in result.output
    assert "never-print-me" not in result.output
