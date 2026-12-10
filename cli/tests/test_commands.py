from types import SimpleNamespace

import pytest
import typer
from typer.testing import CliRunner

from enkictl.config import StackError
from enkictl.main import app


@pytest.mark.parametrize("secret", [False, True])
@pytest.mark.parametrize("default", ["", "existing-value"])
def test_interactive_prompt_preserves_default(monkeypatch, secret, default):
    from enkictl import main

    monkeypatch.setattr(main.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(
        main.questionary.Question, "ask", lambda self: self.application.current_buffer.text
    )
    assert main.prompt("Value", default, secret) == default


@pytest.mark.parametrize("secret", [False, True])
def test_interactive_prompt_cancellation_aborts(monkeypatch, secret):
    from enkictl import main

    monkeypatch.setattr(main.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(main.questionary.Question, "ask", lambda self: None)
    with pytest.raises(typer.Abort):
        main.prompt("Value", secret=secret)


@pytest.mark.parametrize(
    "status", ["new", "installing", "installed", "failed", "uninstalling", "uninstalled", "purged"]
)
def test_component_list_includes_all_managed_components(profile_path, monkeypatch, status):
    from enkictl import main

    inventory = SimpleNamespace(
        state={
            "components": {
                "auth": {"status": "installed"},
                "librechat": {"status": status},
                "searxng": {"status": status},
            }
        }
    )
    monkeypatch.setattr(main, "Installation", lambda _deployment: inventory)
    result = CliRunner().invoke(app, ["component", "list", "-p", str(profile_path)])
    assert result.exit_code == 0, result.output
    assert "auth: installed" in result.output
    assert f"librechat: {status}" in result.output
    assert f"searxng: {status}" in result.output


def test_component_group_is_the_only_component_lifecycle_command():
    runner = CliRunner()
    component_help = runner.invoke(app, ["component", "--help"])
    root_help = runner.invoke(app, ["--help"])
    assert component_help.exit_code == 0, component_help.output
    assert all(command in component_help.output for command in ("install", "uninstall", "list"))
    assert "component" in root_help.output
    assert "addon" not in root_help.output
    assert runner.invoke(app, ["addon", "--help"]).exit_code == 2


def test_component_install_dispatches_mixed_registry_as_one_selection(profile_path, monkeypatch):
    from enkictl import main

    calls = []
    monkeypatch.setattr(main, "run_component_install", lambda *args: calls.append(args))
    result = CliRunner().invoke(
        app,
        ["component", "install", "librechat", "searxng", "-p", str(profile_path), "--yes"],
    )
    assert result.exit_code == 0, result.output
    assert calls and calls[0][0] == ["librechat", "searxng"]
    assert calls[0][4] is True


def test_component_install_preflight_failure_prevents_confirmation(profile_path, monkeypatch):
    from enkictl import main

    monkeypatch.setattr(
        main, "checked", lambda *_: (_ for _ in ()).throw(StackError("Known prerequisite failure"))
    )
    result = CliRunner().invoke(
        app, ["component", "install", "auth", "--yes", "-p", str(profile_path)]
    )
    assert result.exit_code == 1
    assert "Known prerequisite failure" in result.output
    assert "Install the selected components" not in result.output


def test_profile_install_uses_merged_component_selection(profile_path, monkeypatch):
    from enkictl import main

    inventory = SimpleNamespace(
        state={"desired": {"components": ["auth", "librechat"]}},
        config=SimpleNamespace(profile=SimpleNamespace(gpu="existing")),
    )
    calls = []
    monkeypatch.setattr(main, "local_inventory", lambda *_: inventory)
    monkeypatch.setattr(main, "run_component_install", lambda *args: calls.append(args))
    result = CliRunner().invoke(app, ["install", "-p", str(profile_path), "--yes"])
    assert result.exit_code == 0, result.output
    assert calls[0][0] == ["auth", "librechat"]


def test_profile_uninstall_delegates_all_recorded_components(profile_path, monkeypatch):
    from enkictl import main

    inventory = SimpleNamespace(
        exists=True,
        state={
            "components": {
                "auth": {"status": "installed"},
                "librechat": {"status": "failed"},
                "kserve": {"status": "uninstalled"},
            }
        },
    )
    calls = []
    monkeypatch.setattr(main, "local_inventory", lambda *_: inventory)
    monkeypatch.setattr(main, "run_component_uninstall", lambda *args: calls.append(args))
    result = CliRunner().invoke(app, ["uninstall", "-p", str(profile_path), "--yes"])
    assert result.exit_code == 0, result.output
    assert calls[0][0] == ["auth", "librechat"]


def test_profile_uninstall_requires_existing_inventory(profile_path):
    result = CliRunner().invoke(app, ["uninstall", "-p", str(profile_path), "--yes"])
    assert result.exit_code == 1, result.output
    assert "No installation inventory" in result.output
