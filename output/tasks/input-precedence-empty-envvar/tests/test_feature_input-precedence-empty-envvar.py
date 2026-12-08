import inspect

import click
from click.testing import CliRunner


def _command(allow_empty_envvar):
    assert "allow_empty_envvar" in inspect.signature(click.Option).parameters, (
        "Option must accept allow_empty_envvar"
    )

    @click.command()
    @click.option(
        "--label", envvar="APP_LABEL", default="fallback",
        allow_empty_envvar=allow_empty_envvar
    )
    def command(label):
        click.echo(f"<{label}>")

    return command


def test_empty_environment_value_overrides_default_when_enabled(monkeypatch):
    monkeypatch.setenv("APP_LABEL", "")
    result = CliRunner().invoke(_command(True))
    assert result.exit_code == 0
    assert result.output == "<>\n"


def test_empty_environment_value_uses_default_when_disabled(monkeypatch):
    monkeypatch.setenv("APP_LABEL", "")
    result = CliRunner().invoke(_command(False))
    assert result.exit_code == 0
    assert result.output == "<fallback>\n"


def test_missing_environment_value_uses_default(monkeypatch):
    monkeypatch.delenv("APP_LABEL", raising=False)
    result = CliRunner().invoke(_command(True))
    assert result.exit_code == 0
    assert result.output == "<fallback>\n"
