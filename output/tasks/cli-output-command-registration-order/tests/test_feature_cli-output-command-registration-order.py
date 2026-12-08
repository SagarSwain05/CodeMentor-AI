import inspect

import click
from click.testing import CliRunner


def _group(sort_commands=None):
    assert "sort_commands" in inspect.signature(click.Group).parameters, (
        "Group must accept sort_commands"
    )
    kwargs = {} if sort_commands is None else {"sort_commands": sort_commands}
    return click.Group(
        name="tool",
        commands=[click.Command("zeta"), click.Command("alpha")],
        **kwargs,
    )


def test_help_can_preserve_registration_order():
    result = CliRunner().invoke(_group(False), ["--help"])
    assert result.exit_code == 0
    assert result.output.index("zeta") < result.output.index("alpha")


def test_help_remains_sorted_by_default():
    result = CliRunner().invoke(_group(), ["--help"])
    assert result.exit_code == 0
    assert result.output.index("alpha") < result.output.index("zeta")
