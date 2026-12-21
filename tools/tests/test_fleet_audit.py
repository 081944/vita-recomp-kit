"""Unit tests for fleet-audit.py."""
from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parent.parent
SPEC = importlib.util.spec_from_file_location('fleet_audit', TOOLS_DIR / 'fleet-audit.py')
assert SPEC and SPEC.loader
fleet_audit = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(fleet_audit)


class FleetAuditTests(unittest.TestCase):
    def test_classify_commit_owner(self):
        self.assertIsNone(fleet_audit.classify_commit_owner('game-frontend: confirm quick exit from F4'))
        self.assertIsNone(fleet_audit.classify_commit_owner('install: refuse an update unpacked over files'))
        self.assertIsNone(fleet_audit.classify_commit_owner('Vulkan: prefer Immediate over FIFO in RDP'))
        self.assertEqual(fleet_audit.classify_commit_owner('ss-delta: enable the shared Trophies tab'), 'ss-delta')
        self.assertEqual(fleet_audit.classify_commit_owner('SS Delta: keep ultrawide battle UI'), 'ss-delta')
        self.assertEqual(fleet_audit.classify_commit_owner('utakata: fix stealth camera'), 'utakata')
        self.assertEqual(fleet_audit.classify_commit_owner('shinobido2: update menu strings'), 'utakata')
        self.assertEqual(fleet_audit.classify_commit_owner('re-nova: adjust mip bias'), 're-nova')

    def test_is_relevant_to_project(self):
        # Shared commits are relevant to every project.
        self.assertTrue(fleet_audit.is_relevant_to_project('game-frontend: add trophy viewer', 'utakata'))
        self.assertTrue(fleet_audit.is_relevant_to_project('setup: memory-capped parallel compiles', 're-nova'))
        # Same-project commits are relevant.
        self.assertTrue(fleet_audit.is_relevant_to_project('ss-delta: fix slash timing', 'ss-delta'))
        self.assertTrue(fleet_audit.is_relevant_to_project('shinobido2: crouch latch', 'utakata'))
        # Other-project commits are filtered out.
        self.assertFalse(fleet_audit.is_relevant_to_project('ss-delta: fix slash timing', 'utakata'))
        self.assertFalse(fleet_audit.is_relevant_to_project('utakata: crouch latch', 'ss-delta'))
        self.assertFalse(fleet_audit.is_relevant_to_project('re-nova: mip bias', 'ss-delta'))

    def test_parse_game_profiles(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fe = root / 'vita3k' / 'game-frontend'
            fe.mkdir(parents=True)
            (fe / 'profile.h').write_text(
                'struct Profile {\n'
                '    bool show_trophies = true;\n'
                '    bool multiplayer = false;\n'
                '    bool smooth_mip_sampling = false;\n'
                '    bool icon_resource = false;\n'
                '    bool restrict_language_choices_to_title = false;\n'
                '};\n',
                encoding='utf-8',
            )
            g1 = root / 'vita3k' / 'games' / 'ss-delta'
            g1.mkdir(parents=True)
            (g1 / 'main.cpp').write_text(
                'profile.multiplayer = true;\n'
                'profile.menu_translations = ss_delta::menu_translations();\n',
                encoding='utf-8',
            )
            g2 = root / 'vita3k' / 'games' / 'shinobido2'
            g2.mkdir(parents=True)
            (g2 / 'main.cpp').write_text(
                'profile.show_trophies = false;\n'
                'profile.screen_latch = { 1, "CROUCH" };\n',
                encoding='utf-8',
            )
            defaults, matrix = fleet_audit.parse_game_profiles(root)
            self.assertTrue(defaults['show_trophies'])
            self.assertFalse(defaults['multiplayer'])
            self.assertEqual(matrix['ss-delta']['show_trophies'], 'on (default)')
            self.assertEqual(matrix['ss-delta']['multiplayer'], 'on (explicit)')
            self.assertEqual(matrix['ss-delta']['menu_i18n'], 'yes')
            self.assertEqual(matrix['shinobido2']['show_trophies'], 'OFF (explicit)')
            self.assertEqual(matrix['shinobido2']['screen_latch'], 'yes')


if __name__ == '__main__':
    unittest.main()
