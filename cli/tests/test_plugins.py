import typer
from typer.testing import CliRunner

from enkictl.main import app
from enkictl.plugins import ENTRY_POINT_GROUP


class Entry:
    def __init__(self, name, value=None, error=None):
        self.name = name
        self.value = value
        self.error = error

    def load(self):
        if self.error:
            raise self.error
        return self.value


def test_optional_plugin_is_discoverable_and_invokable(monkeypatch):
    plugin = typer.Typer(help="Farm commands.")

    @plugin.command()
    def deploy():
        typer.echo("deployed")

    @plugin.callback()
    def group():
        pass

    monkeypatch.setattr(
        "enkictl.plugins.metadata.entry_points",
        lambda *, group: [Entry("farm", plugin)] if group == ENTRY_POINT_GROUP else [],
    )
    runner = CliRunner()
    assert "farm" in runner.invoke(app, ["--help"]).output
    result = runner.invoke(app, ["farm", "deploy"])
    assert result.exit_code == 0
    assert "deployed" in result.output


def test_broken_plugin_reports_failure_without_blocking_core(monkeypatch):
    monkeypatch.setattr(
        "enkictl.plugins.metadata.entry_points",
        lambda **kwargs: [Entry("farm", error=ImportError("missing dependency"))],
    )
    runner = CliRunner()
    root = runner.invoke(app, ["--help"])
    assert root.exit_code == 0
    assert "missing dependency" in root.output
    assert runner.invoke(app, ["component", "--help"]).exit_code == 0
    plugin = runner.invoke(app, ["farm"])
    assert plugin.exit_code != 0
    assert "missing dependency" in plugin.output


def test_duplicate_plugin_names_fail_clearly(monkeypatch):
    monkeypatch.setattr(
        "enkictl.plugins.metadata.entry_points",
        lambda **kwargs: [Entry("farm"), Entry("farm")],
    )
    result = CliRunner().invoke(app, ["farm"])
    assert result.exit_code != 0
    assert "2 plugins claim this command name" in result.output


def test_plugin_cannot_replace_core_command(monkeypatch):
    monkeypatch.setattr(
        "enkictl.plugins.metadata.entry_points",
        lambda **kwargs: [Entry("component", error=AssertionError("must not load"))],
    )
    result = CliRunner().invoke(app, ["component", "--help"])
    assert result.exit_code == 0
    assert "conflicts with a core command" in result.output
