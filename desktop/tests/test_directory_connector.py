import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
from uuid import uuid4
from zipfile import ZipFile

from desktop import directory_files as files
from desktop import workspace_connector as connector


class LocalDirectoryTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / '实际工程目录'
        self.root.mkdir()
        self.identity = files.directory_identity(self.root)

    def job(self, path, data, base=None):
        return {'id':str(uuid4()), 'relative_path':path, 'kind':'write', 'size_bytes':len(data),
                'sha256':hashlib.sha256(data).hexdigest(), 'base_sha256':base}

    def test_manifest_records_paths_and_selective_version(self):
        for sub in ('设计', '实测'):
            d = self.root / sub
            d.mkdir()
            (d / '说明.txt').write_text(sub, encoding='utf-8')
        (self.root / '杂项.bin').write_bytes(b'unread')
        rows = files.manifest(self.root,self.identity,{'.txt'},100)
        self.assertEqual({x['relative_path'] for x in rows}, {'设计/说明.txt','实测/说明.txt'})
        first = next(x for x in rows if x['relative_path'].startswith('设计'))
        self.assertEqual(files.read_requested(self.root,self.identity,first,100), '设计'.encode())
        (self.root / first['relative_path']).write_text('修订',encoding='utf-8')
        with self.assertRaises(files.SourceChanged):
            files.read_requested(self.root,self.identity,first,100)

    def test_new_write_update_conflict_and_replay(self):
        path = '报告/报告.md'
        first = self.job(path,b'approved')
        self.assertEqual(files.write_delivery(self.root,self.identity,first,b'approved'), ('synced',path))
        self.assertEqual(files.write_delivery(self.root,self.identity,first,b'approved'), ('synced',path))
        second = self.job(path,b'approved revision',first['sha256'])
        self.assertEqual(files.write_delivery(self.root,self.identity,second,b'approved revision'), ('synced',path))
        (self.root/path).write_bytes(b'local notes')
        third = self.job(path,b'new report',second['sha256'])
        receipt = files.write_delivery(self.root,self.identity,third,b'new report')
        self.assertEqual(receipt[0],'conflict')
        self.assertEqual((self.root/receipt[1]).read_bytes(), b'new report')
        self.assertEqual((self.root/path).read_bytes(), b'local notes')
        self.assertEqual(files.write_delivery(self.root,self.identity,third,b'new report'),receipt)
        self.assertEqual(len(list((self.root/'报告').iterdir())),2)
        (self.root/path).unlink()
        missing = self.job(path,b'replacement',second['sha256'])
        self.assertEqual(files.write_delivery(self.root,self.identity,missing,b'replacement')[0],'conflict')
        self.assertFalse((self.root/path).exists())

    def test_reject_windows_aliases_outside_paths_and_wrong_content(self):
        for p in ('../report.md','a/../../report.md','/report.md',r'C:\temp\report.md','a/CON.txt',
                  'doc:stream.md','a//b.md','a./b.md','a /b.md','.haigong-1.previous/foo.md','PRN.txt'):
            with self.subTest(path=p), self.assertRaises(files.UnsafePath):
                files.write_delivery(self.root,self.identity,self.job(p,b'x'),b'x')
        with self.assertRaises(files.SourceChanged):
            files.write_delivery(self.root,self.identity,self.job('ok.md',b'x'),b'y')
        self.assertEqual(list(self.root.iterdir()),[])

    def test_replaced_authorization_and_linked_directory_remain_outside_scope(self):
        target = self.base / '私有目录'
        target.mkdir()
        (target / 'secret.txt').write_bytes(b'private')
        link = self.root / 'redirect'
        try:
            link.symlink_to(target,target_is_directory=True)
        except OSError:
            if os.name != 'nt':
                raise
            # Junction creation on NTFS is available to unprivileged developer accounts.
            subprocess.run(['powershell','-NoProfile','-NonInteractive','-Command',
                'New-Item -ItemType Junction -Path $env:HG_TEST_LINK -Target $env:HG_TEST_TARGET | Out-Null'],
                env={**os.environ,'HG_TEST_LINK':str(link),'HG_TEST_TARGET':str(target)},check=True)
        self.addCleanup(lambda: os.rmdir(link) if link.exists() and not link.is_symlink() else None)
        self.assertFalse(files.manifest(self.root,self.identity,{'.txt'},100))
        with self.assertRaises((files.UnsafePath,OSError)):
            files.write_delivery(self.root,self.identity,self.job('redirect/new.md',b'x'),b'x')
        self.assertFalse((target/'new.md').exists())
        self.root.rename(self.base/'旧目录')
        self.root.mkdir()
        with self.assertRaises(files.UnsafePath):
            files.write_delivery(self.root,self.identity,self.job('new.md',b'x'),b'x')

    def test_ack_lost_does_not_rewrite_after_local_edit_and_local_state_is_private(self):
        state = connector.State(self.base/'state')
        row = {'id':str(uuid4()),'root_path':str(self.root),'root_identity':json.dumps(self.identity)}
        job = self.job('结果.md',b'committed')
        client = mock.Mock()
        client.send.side_effect = [b'committed', ConnectionError('response lost')]
        with self.assertRaises(ConnectionError):
            connector._sync_job(state,row,client,job,{'.md'},100)
        (self.root/'结果.md').write_bytes(b'edited after delivery')
        client.send.side_effect = [{}]
        connector._sync_job(state,row,client,job,{'.md'},100)
        self.assertEqual((self.root/'结果.md').read_bytes(),b'edited after delivery')
        self.assertEqual(client.send.call_count,3)
        self.assertEqual(client.send.call_args.args[:2], ('POST','/jobs/'+job['id']+'/ack'))
        delivered = {tuple(r) for r in state.rows('SELECT path_key,sha256 FROM local_deliveries')}
        changed = files.manifest(self.root,self.identity,{'.md'},100,delivered=delivered)
        self.assertEqual([r['sha256'] for r in changed],[hashlib.sha256(b'edited after delivery').hexdigest()])
        (self.root/'结果.md').write_bytes(b'committed')
        self.assertEqual(files.manifest(self.root,self.identity,{'.md'},100,delivered=delivered), [])
        secret = b'test-device-only-secret'
        protected = connector._credential(secret)
        self.assertEqual(connector._credential(protected, decrypt=True),secret)
        if os.name == 'nt':
            self.assertNotIn(secret,protected)

    def test_create_only_resists_collisions_baselines_and_concurrent_creation(self):
        name = '统计摘要.csv'
        job = {**self.job(name, b'summary'), 'delivery_mode': 'create_only'}
        record = mock.Mock()
        (self.root/name).write_bytes(b'summary')  # Same bytes still belong to the user.
        conflict = files._conflict_target(self.root/name, job['id'], 1)
        conflict.write_bytes(b'different')
        def race(relative):
            if record.call_count == 1:
                (self.root/relative).write_bytes(b'concurrent')
        record.side_effect = race
        with mock.patch.object(files, '_replace_known', side_effect=AssertionError('must not replace')):
            status, result = files.write_delivery(self.root, self.identity, job, b'summary', before_install=record)
            self.assertEqual(status, 'conflict')
            self.assertEqual(record.call_count, 2)
            self.assertEqual((self.root/record.call_args_list[0].args[0]).read_bytes(), b'concurrent')
            self.assertEqual((self.root/result).read_bytes(), b'summary')
            self.assertEqual((self.root/name).read_bytes(), b'summary')
            self.assertEqual(conflict.read_bytes(), b'different')
            with self.assertRaises(files.UnsafePath):
                files.write_delivery(self.root, self.identity, {**job, 'base_sha256': job['sha256']},
                                     b'summary', before_install=record)

    def test_create_only_replays_durable_receipt_and_quarantines_unproven_installation(self):
        state = connector.State(self.base/'state')
        row = {'id':str(uuid4()), 'root_path': str(self.root), 'root_identity': json.dumps(self.identity)}
        job = {**self.job('统计摘要.csv', b'result'), 'delivery_mode': 'create_only'}
        client = mock.Mock()
        client.send.side_effect = [b'result', ConnectionError('ack lost')]
        with self.assertRaises(ConnectionError):
            connector._sync_job(state, row, client, job, {'.csv'}, 100)
        receipt = client.send.call_args.kwargs['body']
        self.assertEqual((receipt['job_id'], receipt['size_bytes']), (job['id'], 6))
        (self.root/job['relative_path']).write_bytes(b'edited by user')
        client.send.side_effect = [{}]
        connector._sync_job(state, row, client, job, {'.csv'}, 100)
        self.assertEqual(client.send.call_args.kwargs['body'], receipt)
        self.assertEqual((self.root/job['relative_path']).read_bytes(), b'edited by user')

        interrupted = {**job, 'id':str(uuid4())}
        real_write = files.write_delivery
        def cut_after_install(*args, **kwargs):
            real_write(*args, **kwargs)
            raise KeyboardInterrupt
        client.send.side_effect = [b'result']
        with mock.patch.object(files, 'write_delivery', side_effect=cut_after_install), self.assertRaises(KeyboardInterrupt):
            connector._sync_job(state, row, client, interrupted, {'.csv'}, 100)
        paths = set(self.root.iterdir())
        client.send.side_effect = [{}]
        connector._sync_job(state, row, client, interrupted, {'.csv'}, 100)
        self.assertEqual(client.send.call_args.kwargs['body'], {'code': 'DELIVERY_UNCERTAIN'})
        self.assertEqual(set(self.root.iterdir()), paths)

    def test_only_preinstallation_failure_can_restart_the_same_delivery(self):
        state = connector.State(self.base/'local state')
        row = {'id':str(uuid4()), 'root_path':str(self.root), 'root_identity':json.dumps(self.identity)}
        job = {**self.job('摘要.csv', b'summary'), 'delivery_mode':'create_only'}
        client = mock.Mock()
        client.send.side_effect = [b'summary', {}]
        with mock.patch.object(files.tempfile, 'mkstemp', side_effect=PermissionError('staging unavailable')):
            connector._sync_job(state, row, client, job, {'.csv'}, 100)
        self.assertEqual(client.send.call_args.kwargs['body'], {'code':'DELIVERY_PREPARE_FAILED'})
        self.assertFalse(state.rows('SELECT job FROM receipts'))
        self.assertFalse((self.root/'摘要.csv').exists())
        client.send.side_effect = [b'summary', {}]
        connector._sync_job(state, row, client, job, {'.csv'}, 100)
        self.assertEqual(client.send.call_args.kwargs['body']['job_id'], job['id'])
        self.assertEqual((self.root/'摘要.csv').read_bytes(), b'summary')

    def test_download_matches_sources_and_real_independent_worker_exits_on_stop(self):
        root = Path(__file__).resolve().parents[2]
        app = root/'frontend/public/downloads/haigong-directory-connector.pyz'
        with ZipFile(app) as archive:
            for name in ('workspace_connector.py','connector_gui.py','directory_files.py'):
                self.assertEqual(archive.read(name),(root/'desktop'/name).read_bytes())
        state_dir = self.base/'device state'
        prefix = [sys.executable,str(app),'--state-dir',str(state_dir)]
        worker_prefix = prefix.copy()
        if os.name == 'nt':
            worker_prefix[0] = str(Path(sys.executable).with_name('pythonw.exe'))
        worker = subprocess.Popen([*worker_prefix,'run'],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL,cwd=self.base)
        self.addCleanup(lambda: worker.kill() if worker.poll() is None else None)
        import time
        deadline = time.monotonic()+10
        while time.monotonic()<deadline and not (state_dir/'worker.lock').exists():
            time.sleep(.05)
        self.assertTrue((state_dir/'worker.lock').exists())
        self.assertIsNone(worker.poll())
        self.assertEqual(subprocess.run([*prefix,'stop'],cwd=self.base).returncode,0)
        self.assertEqual(worker.wait(timeout=8),0)

    def test_pairing_reuses_private_directory_id_across_bindings_and_renames(self):
        state = self.base/'device state'
        sent = []
        def response(method, path, *, body):
            sent.append(body)
            return {'binding_id':str(uuid4()),'token':str(uuid4()),'formats':['.md'],'max_upload_bytes':1024}
        with mock.patch.object(connector.Client, 'send', side_effect=response):
            def pair(folder):
                connector.pair_directory(state,'http://127.0.0.1:18000','short-code',folder)
                self.assertNotIn(str(folder.absolute()), json.dumps(sent[-1],ensure_ascii=False))
                return sent[-1]['root_id']
            original = pair(self.root)
            self.assertEqual(original,pair(self.root))
            renamed = self.root.rename(self.base/'改名后的同一根目录')
            self.assertEqual(original,pair(renamed))
            self.root.mkdir()
            replacement = pair(self.root)
            self.assertNotEqual(original,replacement)
            other = self.base/'其他目录'
            other.mkdir()
            self.assertNotIn(pair(other),{original,replacement})
            self.assertEqual(len({b['device_id'] for b in sent}),1)
