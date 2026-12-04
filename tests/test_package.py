import tomllib
from pathlib import Path

import pytest

import invoice_agent
from invoice_agent.cli import main


def test_version_matches_pyproject():
    pyproject = tomllib.loads((Path(__file__).parents[1] / "pyproject.toml").read_text())
    assert invoice_agent.__version__ == pyproject["project"]["version"]


def test_cli_prints_version(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert invoice_agent.__version__ in capsys.readouterr().out
