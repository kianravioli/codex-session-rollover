import json
from pathlib import Path
import tempfile
import unittest

from install import install, EVENTS


class InstallerTests(unittest.TestCase):
    def test_preserves_existing_hooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / 'home with spaces'
            install(home)
            self.assertFalse(home.exists())
            home.mkdir()
            hooks = home / 'hooks.json'
            original = '{"hooks":{"Stop":[{"hooks":[]}]},"extra":true}'
            hooks.write_text(original)
            install(home, True)
            self.assertEqual((home / 'hooks.before-session-rollover.json').read_text(), original)
            config = json.loads(hooks.read_text())
            self.assertTrue(config['extra'])
            self.assertEqual(config['hooks']['Stop'][0], {'hooks': []})
            for event in EVENTS:
                self.assertIn('rollover.py', config['hooks'][event][-1]['hooks'][0]['command'])
            with self.assertRaises(SystemExit):
                install(home, True)
            self.assertEqual(json.loads(hooks.read_text()), config)

    def test_fresh_install(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp) / '.codex'
            install(home, True)
            self.assertEqual(set(json.loads((home / 'hooks.json').read_text())['hooks']), set(EVENTS))
            for name in ('SKILL.md', 'rollover.py', 'desktop_chat.py'):
                self.assertTrue((home / 'skills/codex-session-rollover' / name).is_file())
