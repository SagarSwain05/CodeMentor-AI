import click
from click.testing import CliRunner


def _group():
    return click.Group(
        name="tool",
        commands={
            "status": click.Command("status"),
            "secret": click.Command("secret", hidden=True),
        },
    )


def test_unknown_command_suggests_close_visible_command():
    result = CliRunner().invoke(_group(), ["stauts"])
    assert result.exit_code == 2
    assert "No such command 'stauts'." in result.output
    assert "Did you mean 'status'?" in result.output


def test_suggestion_omits_hidden_command_but_still_suggests_visible_one():
    hidden_result = CliRunner().invoke(_group(), ["secre"])
    assert hidden_result.exit_code == 2
    assert "Did you mean 'secret'?" not in hidden_result.output

    visible_result = CliRunner().invoke(_group(), ["stauts"])
    assert "Did you mean 'status'?" in visible_result.output
