import inspect

import click
from click.testing import CliRunner


def _group():
    assert "command_aliases" in inspect.signature(click.Group).parameters, (
        "Group must accept command_aliases"
    )
    command = click.Command("deploy", callback=lambda: click.echo("deployed"))
    return click.Group(
        name="tool",
        commands={"deploy": command},
        command_aliases={"push": "deploy"},
    )


def test_alias_invokes_registered_command():
    result = CliRunner().invoke(_group(), ["push"])
    assert result.exit_code == 0
    assert result.output == "deployed\n"


def test_alias_is_not_listed_in_group_help():
    result = CliRunner().invoke(_group(), ["--help"])
    assert result.exit_code == 0
    assert "deploy" in result.output
    assert "push" not in result.output
