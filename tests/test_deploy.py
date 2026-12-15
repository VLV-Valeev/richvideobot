import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import run_local


class Deployment(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(TemporaryDirectory())
        self.state = Path(tmp)
        self.config = self.state / 'secrets.json'
        self.enterContext(patch.multiple(run_local, RUNTIME=self.state, CONFIG=self.config,
                                         CLOUD_CONFIG=self.state / 'cloud-secrets.json'))

    def test_setup_fails_closed_without_terminal(self):
        with patch.object(run_local.sys.stdin, 'isatty', return_value=False):
            with self.assertRaises(SystemExit):
                run_local.configure()
        self.assertFalse(self.config.exists())

    def test_invalid_values_rejected(self):
        for value in (None, {}, {'token': 'bad', 'owner_id': '0'}):
            with self.subTest(value=value), self.assertRaises(SystemExit):
                run_local.validate(value)

    def test_configuration_reused_without_prompt_and_mode_is_fixed(self):
        data = {'token': '123:fake', 'owner_id': '1', 'api_id': '123', 'api_hash': 'a' * 32}
        self.config.write_text(json.dumps(data))
        with patch.object(run_local.getpass, 'getpass', side_effect=AssertionError('unexpected prompt')):
            self.config.chmod(0o644)
            with self.assertRaises(SystemExit):
                run_local.configure()
            self.config.chmod(0o600)
            run_local.configure()
            with self.assertRaises(SystemExit):
                run_local.configure(cloud=True)
        self.assertEqual(json.loads(self.config.read_text()), data)

    def test_logout_only_persisted_after_confirmation(self):
        self.config.write_text(json.dumps({'token': '123:fake', 'owner_id': '1',
                                           'api_id': '123', 'api_hash': 'a' * 32}))
        self.config.chmod(0o600)
        with patch('videobot1.cloud.CloudAPI.call', side_effect=[False, True]) as call:
            with self.assertRaises(SystemExit):
                run_local.logout_cloud()
            self.assertFalse((self.state / 'cloud-logout.done').exists())
            run_local.logout_cloud()
            run_local.logout_cloud()
        self.assertEqual(call.call_count, 2)

    def test_platform_gate_rejects_arm_before_setup(self):
        uname = self.state / 'uname'
        uname.write_text('#!/bin/sh\nprintf "%s\\n" aarch64\n')
        uname.chmod(0o700)
        script = Path(run_local.__file__).with_name('install.sh')
        result = subprocess.run(['/bin/bash', str(script)], env={'PATH': f'{self.state}:/usr/bin:/bin'},
                                capture_output=True, text=True, stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, 1)
        self.assertIn('Unsupported architecture', result.stderr)
