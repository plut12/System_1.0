# 验证备份校验能发现文件损坏和越界路径，并在恢复前拒绝生产目标。
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

SPEC = importlib.util.spec_from_file_location('backup_system', Path(__file__).resolve().parents[1] / 'backup_system.py')
backup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(backup)


class BackupVerificationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        dump = self.root / 'database.dump'
        dump.write_bytes(b'fixture-dump')
        self.manifest = {'schema': 1, 'database': {'file': dump.name, 'sha256': backup.digest(dump), 'bytes': dump.stat().st_size},
                         'objects': [], 'buckets': ['source']}
        self.save()

    def save(self):
        (self.root / 'manifest.json').write_text(json.dumps(self.manifest), encoding='utf-8')

    def test_checksum_validation_rejects_corruption(self):
        backup.verify(self.root)
        (self.root / 'database.dump').write_bytes(b'corrupted')
        with self.assertRaises(ValueError):
            backup.verify(self.root)

    def test_path_escape_is_rejected_before_file_access(self):
        self.manifest['database']['file'] = '../database.dump'
        self.save()
        with self.assertRaises(ValueError):
            backup.verify(self.root)

    def test_restore_rejects_production_targets_before_connecting(self):
        for database, bucket in [('haigong', 'haigong-restore-test'), ('haigong_restore_test', 'haigong-files')]:
            with self.assertRaises(ValueError):
                backup.restore(self.root, database, bucket)
