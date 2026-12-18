"""Discovery of optional enkictl command groups."""

from importlib import metadata

import typer
from typer.core import TyperGroup
from typer.main import get_command

ENTRY_POINT_GROUP = "enkictl.plugins"


class PluginGroup(TyperGroup):
    """Load installed Typer command groups without blocking core commands."""

    def _plugins(self):
        if not hasattr(self, "_plugin_entries"):
            entries = {}
            for entry in metadata.entry_points(group=ENTRY_POINT_GROUP):
                entries.setdefault(entry.name, []).append(entry)
            self._plugin_entries = entries
            self._plugin_commands = {}
        return self._plugin_entries

    def list_commands(self, ctx):
        commands = super().list_commands(ctx)
        return commands + sorted(name for name in self._plugins() if name not in commands)

    def get_command(self, ctx, cmd_name):
        core = super().get_command(ctx, cmd_name)
        entries = self._plugins().get(cmd_name, [])
        if core is not None:
            if entries:
                typer.echo(
                    f"Warning: plugin '{cmd_name}' conflicts with a core command and is ignored.",
                    err=True,
                )
            return core
        if not entries:
            return None
        if cmd_name not in self._plugin_commands:
            try:
                if len(entries) != 1:
                    raise ValueError(f"{len(entries)} plugins claim this command name")
                plugin = entries[0].load()
                if not isinstance(plugin, typer.Typer):
                    raise TypeError("entry point must reference a Typer application")
                command = get_command(plugin)
            except Exception as exc:
                message = f"Plugin '{cmd_name}' could not be loaded: {type(exc).__name__}: {exc}"
                typer.echo(f"Warning: {message}", err=True)
                unavailable = typer.Typer(help=f"Unavailable: {message}")

                @unavailable.callback(invoke_without_command=True)
                def unavailable_plugin():
                    typer.echo(f"Error: {message}", err=True)
                    raise typer.Exit(1)

                command = get_command(unavailable)
            command.name = cmd_name
            self._plugin_commands[cmd_name] = command
        return self._plugin_commands[cmd_name]
