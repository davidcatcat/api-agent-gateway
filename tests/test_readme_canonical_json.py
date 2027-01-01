import json
import unittest
from pathlib import Path

from api_agent_gateway.audit import canonical, sha256_hex


class ReadmeCanonicalJsonTest(unittest.TestCase):
    def test_documented_example(self):
        readme = Path(__file__).resolve().parents[1] / "README.md"
        section = readme.read_text(encoding="utf-8").split("### Canonical JSON\n", 1)[1]
        example = section.split("\n### ", 1)[0]

        def field(label):
            prefix = f"- {label}: `"
            line, = (line for line in example.splitlines() if line.startswith(prefix))
            self.assertTrue(line.endswith("`"))
            return line[len(prefix):-1]

        encoded = canonical(json.loads(field("Input")))
        self.assertEqual(encoded, field("Canonical JSON").encode("ascii"))
        self.assertEqual(sha256_hex(encoded), field("SHA-256"))
