"""Screening regressions using ordinary text and incomplete prefixes."""
import json
from pathlib import Path
import tempfile
import unittest

import helpers  # noqa: F401  (sets sys.path)
from api_agent_gateway.confine import Scope, Workspace
from api_agent_gateway.screen import PLACEHOLDER, Screener
from api_agent_gateway.tools import ToolExecutor


class ScreenShapeTests(unittest.TestCase):
    def test_incomplete_segments(self):
        screen = Screener()
        line = ('ey' + 'J-') * 20000 + '.unfinished'
        self.assertEqual(screen.text(line), (line, 0))
        self.assertFalse(screen.residual(line))

    def test_non_literal_and_middle_word(self):
        code = 'github_token = get_token()\npassword_hint_color = "pale blue"\n'
        self.assertEqual(Screener().text(code), (code, 0))

    def test_nested_grep_uses_visible_text(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root, 'notes', 'drafts', 'page.txt')
            path.parent.mkdir(parents=True)
            original = 'Introduction\nHeading: blue meadow\n'
            path.write_text(original, encoding='utf-8')
            Path(root, 'other').mkdir()
            ws = Workspace(root, Scope(['notes/'], []))
            self.addCleanup(ws.close)
            executor = ToolExecutor(ws, 4096, Screener(['blue meadow']))

            def grep(pattern, folder='notes/drafts'):
                return executor.execute('grep', json.dumps({
                    'path': folder, 'pattern': pattern, 'ignore_case': True,
                }))

            hidden = grep('MEADOW')
            self.assertTrue(hidden.ok)
            self.assertEqual(hidden.content, grep('absent').content)
            self.assertEqual(json.loads(hidden.content), {'matches': [], 'truncated': False})
            self.assertEqual(json.loads(grep('heading').content)['matches'], [
                {'path': 'notes/drafts/page.txt', 'line': 2, 'text': 'Heading: ' + PLACEHOLDER},
            ])
            self.assertEqual(grep('heading', 'other').code, 'OUT_OF_SCOPE_READ')
            self.assertEqual(path.read_text(encoding='utf-8'), original)
