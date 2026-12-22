"""Offline desktop setup tests. No files, real credentials or Docker calls."""

import io
import json
import os
import secrets
import unittest
from contextlib import contextmanager, redirect_stdout
from types import SimpleNamespace
from unittest.mock import Mock, patch

import local_github as github


class MemoryState:
    record = None

    def __truediv__(self, filename):
        if filename != github.FILE:
            raise AssertionError
        return self

    @contextmanager
    def open(self, mode):
        if mode == 'rb':
            if self.record is None:
                raise FileNotFoundError
            yield io.BytesIO(self.record)
            return
        if mode != 'xb' or self.record is not None:
            raise FileExistsError
        buf = io.BytesIO()
        yield buf
        self.record = buf.getvalue()


class LocalGithubTests(unittest.TestCase):
    def setUp(self):
        self.state = MemoryState()
        self.config = {'code': {'web_tls': True}}
        self.local = SimpleNamespace(
            STATE=self.state, verify_local=lambda: self.config,
            business=self._business, compose=Mock(),
        )
        self.log = io.StringIO()
        self.enterContext(redirect_stdout(self.log))
        self.enterContext(patch.object(github, 'os', SimpleNamespace(name=os.name, environ={})))
        self.answer = self.enterContext(patch('builtins.input', return_value='APPLY'))
        self.prompt = self.enterContext(patch.object(github.getpass, 'getpass'))

    def _business(self, cfg):
        env = {**github.settings(self.state), github.REDIRECT: github.CALLBACK,
               'ALLOWED_ORIGINS': json.dumps([github.ORIGIN])}
        return {'services': {r: {'environment': env} for r in ('api', 'agent-worker')}}

    def test_cancel_missing_configuration(self):
        self.assertEqual(github.settings(self.state), {})
        self.answer.return_value = ''
        github.configure(self.local)
        self.assertIsNone(self.state.record)
        self.prompt.assert_not_called()
        self.local.compose.assert_not_called()

    def test_requires_tls(self):
        self.config['code'] = {}
        with self.assertRaises(SystemExit):
            github.configure(self.local)
        self.answer.assert_not_called()
        self.local.compose.assert_not_called()

    def test_invalid_input(self):
        self.prompt.side_effect = ['123456', secrets.token_hex(24)]
        with self.assertRaises(SystemExit):
            github.configure(self.local)
        self.assertIsNone(self.state.record)
        self.local.compose.assert_not_called()

    @unittest.skipUnless(os.name == 'nt', 'Windows DPAPI')
    def test_save_reapply_and_fail_on_corruption(self):
        client, secret = 'x' + secrets.token_hex(10), secrets.token_hex(32)
        self.prompt.side_effect = [client, secret]
        github.configure(self.local)
        original = self.state.record
        self.assertTrue(original and all(v.encode() not in original for v in (client, secret)))
        self.assertTrue(github.settings(self.state) == {github.CLIENT: client, github.SECRET: secret})
        github.configure(self.local)
        self.assertEqual(self.prompt.call_count, 2)
        self.assertIs(self.state.record, original)
        self.assertEqual(self.local.compose.call_count, 2)
        self.local.compose.assert_called_with(
            self.config, 'business', 'up', '-d', '--no-deps', '--no-build', '--pull', 'never',
            '--wait', '--wait-timeout', '180', 'api', 'agent-worker',
        )
        self.state.record = original[:-4]
        with self.assertRaises(RuntimeError) as error:
            github.configure(self.local)
        self.assertEqual(self.local.compose.call_count, 2)
        self.assertTrue(all(v not in self.log.getvalue() + str(error.exception) for v in (client, secret)))


if __name__ == '__main__':
    unittest.main()
