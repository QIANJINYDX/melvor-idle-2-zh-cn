import json
from pathlib import Path
import tempfile
import unittest
import re
from collections import Counter
from unittest.mock import patch

import assembly_patch as ap


class AssemblyTransactionTests(unittest.TestCase):
    @patch('patcher.ensure_closed')
    @patch('assembly_patch.patch_game', side_effect=lambda x: x + b'game-patch')
    @patch('assembly_patch.patch_time', side_effect=lambda x: x)
    def test_workqueue_layer_survives_repeat_and_blocks_unsafe_restore(self, *_):
        import hashlib
        with tempfile.TemporaryDirectory() as folder:
            root = self.make_root(folder)
            ap.install(folder)
            target = root / ap.GAME_DLL
            base = target.read_bytes()
            hooked = base + b'queue-hooks'
            target.write_bytes(hooked)
            backup = Path(folder) / '.workqueue-backups/test'
            backup.mkdir(parents=True)
            (backup / ap.GAME_DLL).write_bytes(base)
            record = Path(folder) / 'workqueue-install.json'
            record.write_text(json.dumps({'status': 'Installed', 'backupDirectory': '.workqueue-backups/test',
                'files': [{'relativePath': ap.DATA_DIR + '/' + ap.GAME_DLL, 'backupFile': ap.GAME_DLL,
                           'originalSha256': hashlib.sha256(base).hexdigest(),
                           'installedSha256': hashlib.sha256(hooked).hexdigest()}]}))
            ap.install(folder)
            self.assertEqual(target.read_bytes(), hooked)
            with self.assertRaisesRegex(ValueError, '先卸载工作队列'):
                ap.restore(folder)
            self.assertEqual(target.read_bytes(), hooked)
            target.write_bytes(base)
            record.unlink()
            ap.restore(folder)
            self.assertEqual(target.read_bytes(), b'original')

    def test_reviewed_display_templates_preserve_tokens_and_fit(self):
        translations = json.loads(Path(ap.__file__).with_name('assembly_translations.json').read_text('utf-8'))
        for source, target in translations.items():
            with self.subTest(source=source):
                self.assertLessEqual(len(target.encode('utf-16-le')), len(source.encode('utf-16-le')))
                for pattern in (r'\{[^{}]*\}', r'\[[^\]]*\]'):
                    self.assertEqual(Counter(re.findall(pattern, source)), Counter(re.findall(pattern, target)))

    def make_root(self, folder):
        root = Path(folder)/ap.DATA_DIR
        root.mkdir()
        for name in (ap.GAME_DLL, ap.TIME_DLL): (root/name).write_bytes(b'original')
        return root

    @patch('patcher.ensure_closed')
    @patch('assembly_patch.patch_game', side_effect=lambda x: x + b'game-patch')
    @patch('assembly_patch.patch_time', side_effect=lambda x: x + b'time-patch')
    def test_partial_install_is_recoverable(self, *_):
        with tempfile.TemporaryDirectory() as folder:
            root = self.make_root(folder)
            real_write = ap.atomic_bytes
            def fail_second(path, data):
                if path.name == ap.TIME_DLL: raise OSError('simulated disk failure')
                real_write(path, data)
            with patch('assembly_patch.atomic_bytes', side_effect=fail_second):
                with self.assertRaises(OSError): ap.install(folder)
            self.assertEqual((root/ap.GAME_DLL).read_bytes(), b'originalgame-patch')
            self.assertEqual((root/ap.TIME_DLL).read_bytes(), b'original')
            ap.restore(folder)
            for name in (ap.GAME_DLL, ap.TIME_DLL): self.assertEqual((root/name).read_bytes(), b'original')

    @patch('patcher.ensure_closed')
    @patch('assembly_patch.patch_game', side_effect=lambda x: x + b'game-patch')
    @patch('assembly_patch.patch_time', side_effect=lambda x: x + b'time-patch')
    def test_repeat_install_and_update_guard(self, *_):
        with tempfile.TemporaryDirectory() as folder:
            root = self.make_root(folder)
            ap.install(folder)
            ap.install(folder)
            self.assertEqual((root/ap.GAME_DLL).read_bytes(), b'originalgame-patch')
            (root/ap.TIME_DLL).write_bytes(b'new-version')
            with self.assertRaises(ValueError): ap.restore(folder)
            self.assertEqual((root/ap.GAME_DLL).read_bytes(), b'originalgame-patch')
