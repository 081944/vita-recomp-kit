"""The macOS capture monitor waits for all required modules and normal shutdown."""
import importlib.util
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location('install_game', Path(__file__).resolve().parents[1] / 'install-game.py')
installer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(installer)


class CaptureTests(unittest.TestCase):
    def test_waits_for_complete_stable_set(self):
        with tempfile.TemporaryDirectory() as root:
            proc = mock.Mock()
            folder = Path(root)
            (folder / '0x1_eboot.elf').write_bytes(b'code')
            def tick(timeout):
                n = proc.wait.call_count
                if n == 3:
                    (folder / '0x2_libc.elf').touch()
                if n in (9, 12):
                    (folder / '0x2_libc.elf').write_bytes(bytes(n))
                if n > 20:
                    self.fail('monitor did not finish')
                raise subprocess.TimeoutExpired('frontend', timeout)
            proc.wait.side_effect = tick
            installer.stop_after_dump(proc, folder, ['eboot', 'libc'])
            self.assertEqual(proc.wait.call_count, 16)
            proc.terminate.assert_called_once_with()

    def test_missing_module_leaves_frontend_timeout_in_control(self):
        with tempfile.TemporaryDirectory() as root:
            proc = mock.Mock()
            proc.wait.side_effect = [subprocess.TimeoutExpired('frontend', .25)] * 8 + [0]
            installer.stop_after_dump(proc, root, ['eboot'])
            proc.terminate.assert_not_called()
