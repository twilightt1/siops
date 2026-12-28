from importlib.metadata import version

from rich.text import Text
from typer.testing import CliRunner

from siops.cli import app


def test_version_matches_package_metadata() -> None:
    result = CliRunner().invoke(app, ["--version"])

    assert result.exit_code == 0
    assert result.stdout.strip() == version("siops")


def test_help_lists_the_version_option() -> None:
    result = CliRunner().invoke(app, ["--help"], terminal_width=100)

    assert result.exit_code == 0
    help_text = Text.from_ansi(result.stdout).plain
    assert "--version" in help_text
    assert "inspect" in help_text
