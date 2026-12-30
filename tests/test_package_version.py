"""Keep the command's version in sync with the package metadata."""
import io
import tomllib
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from api_agent_gateway import cli


class PackageVersionTests(unittest.TestCase):
    def test_cli_version_matches_metadata(self):
        path = Path(__file__).resolve().parents[1] / 'pyproject.toml'
        with path.open('rb') as source:
            version = tomllib.load(source)['project']['version']
        output = io.StringIO()
        with redirect_stdout(output):
            self.assertEqual(cli.main(['--version']), 0)
        self.assertEqual(output.getvalue().strip(), version)
