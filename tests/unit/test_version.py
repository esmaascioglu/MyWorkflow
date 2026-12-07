from click.testing import CliRunner

from esworkflow import __version__
from esworkflow.cli import cli


def test_version():
    result = CliRunner().invoke(cli, ["--version"])
    assert result.exit_code == 0
    assert result.output.strip() == __version__ == "0.1.0"
