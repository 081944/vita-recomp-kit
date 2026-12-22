"""Exercise the packaging contract without requiring Apple tools."""
import importlib.util
from pathlib import Path
import plistlib
import tempfile
import unittest
from unittest import mock


def load_tool(name):
    path = Path(__file__).resolve().parents[1] / (name + '.py')
    spec = importlib.util.spec_from_file_location(name, path)
    tool = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(tool)
    return tool


class MacIconTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.project = self.root / 'project'
        self.project.mkdir()
        self.png = self.project / 'icon.png'
        self.png.touch()

    def test_only_project_files(self):
        package = load_tool('make-setup')
        (self.root / 'outside.png').touch()
        self.assertEqual(package.macos_icon(self.project, 'icon.png'), str(self.png))
        for value in (None, 'missing.png', '../outside.png', str(self.png), 'icon.ico'):
            with self.subTest(value=value), self.assertRaises(SystemExit):
                package.macos_icon(self.project, value)

    def test_icon_required_only_when_requested(self):
        setup = load_tool('setup')
        exe = self.root / 'demo'
        exe.touch()
        game = {'id': 'demo', 'name': 'Demo'}
        app = self.root / 'Demo.app'
        plist = app / 'Contents/Info.plist'
        with mock.patch.object(setup.subprocess, 'run') as sign, mock.patch.object(setup, 'mac_icns') as convert:
            convert.return_value = False
            setup.mac_bundle(exe, game, app, None)
            self.assertNotIn('CFBundleIconFile', plistlib.loads(plist.read_bytes()))
            sign.reset_mock()
            game['macos_icon'] = 'icon.png'
            with self.assertRaises(SystemExit):
                setup.mac_bundle(exe, game, app, self.png)
            sign.assert_not_called()
            convert.return_value = True
            setup.mac_bundle(exe, game, app, self.png)
            self.assertEqual(plistlib.loads(plist.read_bytes())['CFBundleIconFile'], 'demo')
            sign.assert_called_once()
