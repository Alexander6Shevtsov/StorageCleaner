import hashlib
import tempfile
import threading
import unittest
import zipfile
from pathlib import Path
from storage_cleaner import scan_folders, markdown_report, ScanCancelled


class StorageCleanerTests(unittest.TestCase):
    def test_duplicates_and_zip_content(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            (root / 'first.bin').write_bytes(b'example')
            (root / 'renamed.bin').write_bytes(b'example')
            (root / 'different.bin').write_bytes(b'another')
            for filename, method in [('first.zip', zipfile.ZIP_STORED), ('second.zip', zipfile.ZIP_DEFLATED)]:
                with zipfile.ZipFile(root / filename, 'w', compression=method) as archive:
                    archive.writestr('folder/', b'')
                    archive.writestr('folder/data.json', b'{"value": 123}')
            (root / 'copy.zip').write_bytes((root / 'first.zip').read_bytes())
            (root / 'broken.zip').write_bytes(b'not a zip')
            (root / 'link.bin').symlink_to(root / 'first.bin')
            before = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in root.iterdir() if not path.is_symlink()}
            report = scan_folders([root], threading.Event())
            self.assertEqual(report['file_count'], 7)
            self.assertEqual(len(report['exact_duplicates']), 2)
            self.assertEqual(len(report['zip_content_matches']), 1)
            self.assertEqual(report['zip_content_matches'][0]['entry_count'], 2)
            self.assertEqual(len(report['issues']), 2)
            self.assertIn('renamed.bin', markdown_report(report))
            after = {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in root.iterdir() if not path.is_symlink()}
            self.assertEqual(before, after)

    def test_cancel(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(ScanCancelled):
            scan_folders([Path('.')], cancel)

    def test_zip_extra_entry_distinguishes_archives(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for filename, extra in [('first.zip', False), ('second.zip', True)]:
                with zipfile.ZipFile(root / filename, 'w') as archive:
                    archive.writestr('data.json', b'{}')
                    if extra:
                        archive.writestr('empty/', b'')
            report = scan_folders([root], threading.Event())
            self.assertEqual(report['zip_content_matches'], [])


if __name__ == '__main__':
    unittest.main()
