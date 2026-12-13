"""Offline persistence regressions; no network, inventories or real VPN identities.

Run: python3 -m unittest discover -s tests/wireguard -v
"""
import base64
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location('psks', ROOT / 'plugins/modules/wireguard_peer_psks.py')
psks = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(psks)
KEY = base64.b64encode(bytes(range(32))).decode()
OTHER = base64.b64encode(bytes(range(1, 33))).decode()


class Persistence(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.keys = self.root / 'keys'
        self.keys.mkdir(mode=0o700)
        self.clients = self.root / 'clients'
        self.clients.mkdir(mode=0o700)
        self.server = self.root / 'wg0.conf'
        self.peers = [{'name': 'phone', 'public_key': 'public-phone'}]
        # Ownership is asserted by the local role scenario under become; unit tests
        # remain usable as an unprivileged user without changing any real owner.
        self.chown = patch.object(psks.os, 'chown')
        self.chown.start()
        self.addCleanup(self.chown.stop)

    def run_state(self, **kwargs):
        return psks.reconcile(self.keys, self.server, self.clients, self.peers, generated_peer_keys=False, **kwargs)

    def key_path(self, name='phone'):
        return self.keys / ('peer_' + name + '_preshared.key')

    def create(self, value=KEY):
        self.key_path().write_text(value + '\n')
        self.key_path().chmod(0o600)

    def generator(self, value=KEY):
        return patch.object(psks.subprocess, 'run', return_value=subprocess.CompletedProcess(['wg', 'genpsk'], 0, value + '\n', ''))

    def test_default_on_atomic_generation_and_reuse(self):
        with self.generator() as generate:
            self.assertTrue(self.run_state())
            before = self.key_path().read_bytes()
            self.run_state()
            self.assertEqual(self.key_path().read_bytes(), before)
            generate.assert_called_once_with(['wg', 'genpsk'], check=True, capture_output=True, text=True)
        self.assertEqual(self.key_path().stat().st_mode & 0o777, 0o600)
        self.assertTrue(self.key_path().with_suffix('.managed').exists())
        self.assertFalse(list(self.keys.glob('.psk-*')))

    def test_opt_out_preserves_existing_key_and_marker(self):
        with self.generator():
            self.run_state()
        before = {p.name: p.read_bytes() for p in self.keys.iterdir()}
        self.peers[0]['preshared_key_enabled'] = False
        self.run_state()
        self.assertEqual(before, {p.name: p.read_bytes() for p in self.keys.iterdir()})

    def test_omitted_peer_retains_key(self):
        with self.generator():
            self.run_state()
        self.peers = []
        self.run_state()
        self.assertTrue(self.key_path().exists())

    def test_mixed_peers_create_only_enabled(self):
        self.peers.append({'name': 'laptop', 'preshared_key_enabled': False})
        with self.generator() as generate:
            self.run_state()
            self.assertEqual(generate.call_count, 1)
        self.assertFalse(self.key_path('laptop').exists())

    def test_check_mode_fresh_creates_nothing(self):
        self.keys.rmdir()
        with self.generator() as generate:
            self.assertTrue(self.run_state(check_mode=True))
            generate.assert_not_called()
        self.assertFalse(self.keys.exists())

    def test_check_mode_existing_is_byte_and_metadata_preserving(self):
        self.create()
        before = self.key_path().stat()
        self.run_state(check_mode=True)
        after = self.key_path().stat()
        self.assertEqual((before.st_mtime_ns, before.st_mode), (after.st_mtime_ns, after.st_mode))
        self.assertFalse(self.key_path().with_suffix('.managed').exists())
        self.assertFalse((self.keys / '.preshared.lock').exists())

    def test_missing_managed_key_fails_even_without_profiles(self):
        with self.generator():
            self.run_state()
        self.key_path().unlink()
        with self.generator() as generate, self.assertRaisesRegex(psks.StateError, 'Missing PSK for peer phone'):
            self.run_state()
        generate.assert_not_called()

    def test_missing_key_with_prior_server_or_client_psk_fails(self):
        for profile in (self.server, self.clients / 'phone.conf'):
            with self.subTest(profile=profile.name):
                profile.write_text('[Peer]\nPublicKey = public-phone\nPresharedKey = ' + KEY + '\n')
                with self.generator() as generate, self.assertRaisesRegex(psks.StateError, 'Missing PSK'):
                    self.run_state()
                generate.assert_not_called()
                profile.unlink()

    def test_inconsistent_prior_state_fails_without_exposing_values(self):
        self.create()
        self.server.write_text('[Peer]\nPublicKey = public-phone\nPresharedKey = ' + OTHER + '\n')
        with self.assertRaises(psks.StateError) as caught:
            self.run_state()
        self.assertNotIn(KEY, str(caught.exception))
        self.assertNotIn(OTHER, str(caught.exception))

    def test_invalid_key_encodings_and_zero_key_fail(self):
        for value in ('', 'truncated', base64.b64encode(bytes(32)).decode(), base64.b64encode(bytes(31)).decode()):
            with self.subTest(value_length=len(value)):
                self.create(value)
                with self.generator() as generate, self.assertRaises(psks.StateError):
                    self.run_state()
                generate.assert_not_called()

    def test_invalid_later_peer_prevents_earlier_creation(self):
        self.peers.append({'name': 'laptop'})
        self.key_path('laptop').write_text('invalid')
        with self.generator() as generate, self.assertRaises(psks.StateError):
            self.run_state()
        generate.assert_not_called()
        self.assertFalse(self.key_path().exists())

    def test_invalid_flag_and_duplicate_name_rejected(self):
        for peers in ([{'name': 'phone', 'preshared_key_enabled': 'false'}], [{'name': 'phone'}, {'name': 'phone'}], [{'name': '../escape'}]):
            self.peers = peers
            with self.assertRaises(psks.StateError):
                self.run_state()

    def test_symlink_key_is_rejected(self):
        target = self.root / 'outside'
        target.write_text(KEY)
        self.key_path().symlink_to(target)
        with self.assertRaises(psks.StateError):
            self.run_state()
        self.assertEqual(target.read_text(), KEY)

    def test_interrupted_publication_leaves_no_partial_key(self):
        with patch.object(psks.os, 'link', side_effect=OSError('interrupted')):
            with self.generator(), self.assertRaises(OSError):
                self.run_state()
        self.assertFalse(self.key_path().exists())
        self.assertFalse(list(self.keys.glob('.psk-*')))
        with self.generator():
            self.run_state()
        self.assertEqual(self.key_path().read_text().strip(), KEY)

    def test_publish_never_replaces_existing_key(self):
        self.create()
        with self.assertRaises(FileExistsError):
            psks.publish(self.key_path(), OTHER)
        self.assertEqual(self.key_path().read_text().strip(), KEY)

    def test_generated_psk_invalid_is_not_published(self):
        with self.generator('invalid'), self.assertRaises(psks.StateError):
            self.run_state()
        self.assertFalse(self.key_path().exists())

    def test_backup_restore_preserves_key_marker_and_identity(self):
        import shutil
        identity = self.keys / 'peer_phone_private.key'
        identity.write_text('fixture identity')
        with self.generator():
            self.run_state()
        backup = self.root / 'protected-recovery'
        shutil.copytree(self.keys, backup)
        shutil.rmtree(self.keys)
        shutil.copytree(backup, self.keys)
        with self.generator() as generate:
            self.run_state()
        generate.assert_not_called()
        self.assertEqual(identity.read_text(), 'fixture identity')
        self.assertEqual(self.key_path().read_text().strip(), KEY)

class RuntimeRecovery(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.keys = Path(self.temporary.name)
        (self.keys / 'peer_phone_preshared.key').write_text(KEY)
        self.peers = [{'name': 'phone', 'public_key': 'public-phone'}]

    def compare(self, live, interfaces='wg0\n', rc=0):
        replies = [subprocess.CompletedProcess([], 0, interfaces, ''), subprocess.CompletedProcess([], rc, live, '')]
        with patch.object(psks.subprocess, 'run', side_effect=replies):
            return psks.runtime_requires_restart('wg0', self.keys, self.peers, False)

    def test_interrupted_activation_queues_restart(self):
        self.assertTrue(self.compare('public-phone\t(none)\n'))

    def test_matching_runtime_needs_no_restart(self):
        self.assertFalse(self.compare('public-phone\t' + KEY + '\n'))

    def test_interrupted_opt_out_queues_restart(self):
        self.peers[0]['preshared_key_enabled'] = False
        self.assertTrue(self.compare('public-phone\t' + KEY + '\n'))
        self.assertFalse(self.compare('public-phone\t(none)\n'))

    def test_stopped_interface_needs_no_extra_restart(self):
        self.assertFalse(self.compare('', interfaces=''))

    def test_stale_extra_peer_requires_restart(self):
        self.assertTrue(self.compare('public-phone\t' + KEY + '\nother-peer\t(none)\n'))


if __name__ == '__main__':
    unittest.main()
