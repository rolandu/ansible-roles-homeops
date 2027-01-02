"""Offline safety tests with real temporary paths and simulated package facts.

Run: PYTHONDONTWRITEBYTECODE=1 /usr/bin/python3 -m unittest discover -s tests/backup_mount -v
No mount, package installation, backup, repository or managed host is used.
"""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
(ROOT / '.ansible-tmp/local').mkdir(parents=True, exist_ok=True)
os.environ.setdefault('ANSIBLE_LOCAL_TEMP', str(ROOT / '.ansible-tmp/local'))

from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar
try:
    from ansible.template import trust_as_template
except ImportError:  # Older controller supported by the collection baseline.
    def trust_as_template(value):
        return value

HELPER = ROOT / 'roles/borgmatic_backup/files/mount_preflight.py'
spec = importlib.util.spec_from_file_location('mount_preflight', HELPER)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


class DirectorySafety(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=ROOT / '.ansible-tmp')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.directory = str(self.root / 'mount')

    def check(self, protected=(), active=(), directory=None):
        probe.safe_directory(directory or self.directory, list(protected), list(active))

    def test_absent_and_empty_directories_are_read_only(self):
        """Absent paths stay absent and empty directories retain their contents."""
        self.check([str(self.root / 'source')])
        self.assertFalse(Path(self.directory).exists())
        Path(self.directory).mkdir(mode=0o700)
        self.check()
        self.assertEqual(list(Path(self.directory).iterdir()), [])

    def test_invalid_paths(self):
        """Root, relative, non-normalized and dynamic paths are rejected."""
        for path in ('/', '/tmp/../mnt/test', 'relative', '/mnt/test/', '//mnt/test', '/mnt/$VARIABLE'):
            with self.subTest(path=path), self.assertRaises(probe.Unsafe):
                self.check(directory=path)

    def test_symlink_directory_and_parent(self):
        """A symlink at the mount directory or an existing parent rejects."""
        actual = self.root / 'actual'
        actual.mkdir()
        Path(self.directory).symlink_to(actual)
        for path in (self.directory, self.directory + '/child'):
            with self.subTest(path=path), self.assertRaisesRegex(probe.Unsafe, 'symlinks'):
                self.check(directory=path)

    def test_non_directory_and_nonempty_directory(self):
        """Files and nonempty directories reject while canary data remains intact."""
        Path(self.directory).touch()
        with self.assertRaises(probe.Unsafe):
            self.check()
        Path(self.directory).unlink()
        Path(self.directory).mkdir()
        canary = Path(self.directory) / 'canary'
        canary.write_text('preserve')
        with self.assertRaisesRegex(probe.Unsafe, 'empty'):
            self.check()
        self.assertEqual(canary.read_text(), 'preserve')

    def test_active_mount_at_or_below_is_rejected_before_path_access(self):
        """An active mount at or below the target rejects before any filesystem call."""
        for active in (self.directory, self.directory + '/nested'):
            with self.subTest(active=active), patch.object(probe.os, 'lstat', side_effect=AssertionError('filesystem touched')):
                with self.assertRaisesRegex(probe.Unsafe, 'active mount'):
                    self.check([str(self.root / 'source')], [active])

    def test_mountinfo_decodes_escaped_paths(self):
        """Octal-escaped mount points decode to the literal path before comparison."""
        from io import StringIO
        line = '42 1 0:44 / /mnt/space\\040here rw - fuse restic rw\n'
        with patch('builtins.open', return_value=StringIO(line)):
            self.assertEqual(probe.mountpoints(), ['/mnt/space here'])

    def test_overlap_in_both_directions_and_equal(self):
        """Equal, ancestor and descendant paths reject; similar prefixes are allowed."""
        for other in (str(self.root), self.directory, self.directory + '/repository'):
            with self.subTest(other=other), self.assertRaisesRegex(probe.Unsafe, 'overlaps'):
                self.check([other])
        self.check([self.directory + '-different'])

    def test_existing_source_and_repository_aliases(self):
        """Existing aliases into the mount tree reject even with a missing suffix."""
        Path(self.directory).mkdir()
        alias = self.root / 'alias'
        alias.symlink_to(self.directory)
        for other in (str(alias), str(alias / 'not-created')):
            with self.subTest(other=other), self.assertRaisesRegex(probe.Unsafe, 'resolved'):
                self.check([other])

    def test_non_normalized_source_alias_is_rejected(self):
        """Symlink-plus-parent source spelling rejects before lexical normalization hides overlap."""
        actual = self.root / 'actual'
        (actual / 'nested').mkdir(parents=True)
        alias = self.root / 'alias'
        alias.symlink_to(actual / 'nested')
        mount = actual / 'source'
        source = str(alias) + '/../source'
        with self.assertRaisesRegex(probe.Unsafe, 'normalized absolute'):
            self.check([source], directory=str(mount))
        self.assertFalse(mount.exists())
        self.assertEqual(os.readlink(alias), str(actual / 'nested'))

    def test_dangling_source_alias_is_rejected_without_mutation(self):
        """Aliases to an absent mount directory reject before creation can make them overlap."""
        alias = self.root / 'alias'
        alias.symlink_to(self.directory)
        for source in (str(alias), str(alias / 'missing-child')):
            with self.subTest(source=source), self.assertRaisesRegex(probe.Unsafe, 'Dangling'):
                self.check([source])
        self.assertFalse(Path(self.directory).exists())
        self.assertTrue(alias.is_symlink())
        self.assertEqual(os.readlink(alias), self.directory)

    def test_ordinary_missing_source_suffix_remains_allowed(self):
        """Ordinary missing source/repository suffixes remain valid and are not created."""
        source = self.root / 'source' / 'missing-child'
        self.check([str(source)])
        self.assertFalse(source.exists())
        self.assertFalse(Path(self.directory).exists())

    def test_inaccessible_path_is_not_ignored(self):
        """Permission failure inspecting an alias fails closed instead of allowing it."""
        with patch.object(probe.Path, 'resolve', side_effect=PermissionError):
            with self.assertRaises(PermissionError):
                self.check([str(self.root / 'source')])

    def test_cli_symlink_loop_has_controlled_private_diagnostic(self):
        """A real symlink loop fails with a fixed message and no supplied path marker."""
        marker = 'private-loop-marker'
        alias = self.root / marker
        alias.symlink_to(alias)
        result = subprocess.run([sys.executable, str(HELPER)], input=json.dumps({
            'directory': self.directory, 'protected': [str(alias)], 'borg': False,
        }), text=True, capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, '')
        self.assertEqual(result.stderr, 'Mount safety preflight could not inspect paths or FUSE prerequisites.\n')
        self.assertNotIn(marker, result.stdout + result.stderr)
        self.assertFalse(Path(self.directory).exists())
        self.assertTrue(alias.is_symlink())

    def test_cli_failure_has_no_input_or_secret_output(self):
        """The standalone probe emits a controlled failure without supplied values."""
        result = subprocess.run(['/usr/bin/python3', str(HELPER)], input=json.dumps({
            'directory': '/', 'protected': ['/secret-canary'], 'borg': False,
        }), text=True, capture_output=True)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn('secret-canary', result.stdout + result.stderr)
        self.assertIn('non-root', result.stderr)


class FuseSelection(unittest.TestCase):
    def select(self, packages, helpers):
        with patch.object(probe.shutil, 'which', side_effect=lambda name: name if name in helpers else None):
            with patch.object(probe, 'helper_major', side_effect=lambda name: helpers[name]):
                return probe.runtime(packages)

    def test_fresh_and_library_only_choose_fuse3(self):
        """Fresh, library-only and transitional installations select FUSE3."""
        for packages in ({}, {'libfuse2': '2.9.9'}, {'fuse': '3.10.5-1'}):
            self.assertEqual(self.select(packages, {}), 3)

    def test_distribution_fuse3_and_transitional_package(self):
        """Distribution FUSE3 remains selected alongside its transitional fuse package."""
        self.assertEqual(self.select({'fuse3': '3.14.0', 'fuse': '3.14.0'}, {'fusermount3': 3, 'fusermount': 3}), 3)

    def test_fuse3_wins_if_valid_runtimes_coexist(self):
        """Coexisting recognized helpers select FUSE3 without removing FUSE2."""
        self.assertEqual(self.select({'fuse': '2.9.9', 'fuse3': '3.14'},
                                     {'fusermount': 2, 'fusermount3': 3}), 3)

    def test_preserve_genuine_fuse2(self):
        """An installed FUSE2 runtime and helper keep FUSE2 selected."""
        self.assertEqual(self.select({'fuse': '2:2.9.9'}, {'fusermount': 2}), 2)

    def test_inconsistent_runtime_fails_instead_of_switching(self):
        """Missing, mismatched and partial FUSE helpers reject without selecting fallback."""
        for packages, helpers in (({'fuse3': '3.14.0'}, {}), ({'fuse': '2.9.9'}, {}),
                                  ({}, {'fusermount': 2}), ({'fuse3': '3.14'}, {'fusermount3': 2}),
                                  ({'fuse3': '3.14'}, {'fusermount3': 3})):
            with self.subTest(packages=packages, helpers=helpers), self.assertRaises(probe.Unsafe):
                self.select(packages, helpers)

    def test_unknown_helpers_fail(self):
        """Helpers without distribution package ownership reject before installation."""
        with patch.object(probe.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, '', '')):
            with self.assertRaisesRegex(probe.Unsafe, 'ownership'):
                probe.helper_major('/usr/local/bin/fusermount')

    def test_distribution_owned_helper_version_is_checked(self):
        """A distribution-owned helper with a recognized major version is accepted."""
        def command(argv, **kwargs):
            if argv[0] == 'dpkg-query':
                return subprocess.CompletedProcess(argv, 0, 'fuse3: /usr/bin/fusermount3\n', '')
            return subprocess.CompletedProcess(argv, 0, 'fusermount3 version: 3.14.0\n', '')
        with patch.object(probe.subprocess, 'run', side_effect=command):
            self.assertEqual(probe.helper_major('/usr/bin/fusermount3'), 3)

    def test_borg_requires_matching_headers_without_installing(self):
        """Missing selected Borg headers fail readiness until the caller provides them."""
        for version, header in ((2, 'libfuse-dev'), (3, 'libfuse3-dev')):
            packages = {'fuse' if version == 2 else 'fuse3': str(version)}
            with patch.object(probe, 'installed_packages', return_value=packages), patch.object(probe, 'runtime', return_value=version):
                result = probe.probe({'borg': True})
                self.assertIn(header, result['packages'])
                self.assertFalse(result['ready'])
                with self.assertRaisesRegex(probe.Unsafe, 'prerequisites'):
                    probe.probe({'borg': True, 'require_ready': True})
                packages.update({header: '1', 'pkg-config': '1'})
                self.assertTrue(probe.probe({'borg': True, 'require_ready': True})['ready'])

    def test_restic_has_no_borg_build_dependencies(self):
        """Restic mount readiness needs only the selected FUSE runtime package."""
        with patch.object(probe, 'installed_packages', return_value={'fuse3': '3.14'}), patch.object(probe, 'runtime', return_value=3):
            self.assertEqual(probe.probe({'borg': False})['packages'], ['fuse3'])

    def test_role_order_uses_installed_fuse3_on_second_role(self):
        """A second role selects the FUSE3 runtime installed by the first."""
        self.assertEqual(self.select({}, {}), 3)
        self.assertEqual(self.select({'fuse3': '3.14'}, {'fusermount': 3, 'fusermount3': 3}), 3)


class EffectivePaths(unittest.TestCase):
    def render(self, role, variables):
        role_dir = ROOT / 'roles' / role
        loader = DataLoader()
        defaults = loader.load_from_file(str(role_dir / 'defaults/main.yml'))
        defaults.update(variables)
        rendered = Templar(loader=loader, variables=defaults).template(trust_as_template((role_dir / 'templates/mount-paths.json.j2').read_text()))
        return json.loads(rendered) if isinstance(rendered, str) else rendered

    def test_colons_in_absolute_paths_remain_local(self):
        """Absolute paths containing colons still participate in overlap safety."""
        borg = self.render('borgmatic_backup', {'borgmatic_backup_config': {
            'source_directories': ['/srv/source:one'], 'repositories': [{'path': '/srv/repo:one'}],
        }})
        restic = self.render('resticprofile_backup', {'_resticprofile_raw_targets': [
            {'repository': '/srv/repo:two'},
        ]})
        self.assertIn('/srv/source:one', borg['protected'])
        self.assertIn('/srv/repo:one', borg['protected'])
        self.assertIn('/srv/repo:two', restic['protected'])

    def test_borg_dynamic_patterns_are_uncheckable(self):
        """Native pattern source roots fail closed while exclusions stay usable."""
        for key in ('patterns', 'patterns_from'):
            with self.subTest(key=key):
                result = self.render('borgmatic_backup', {'borgmatic_backup_config': {key: ['R /mnt/borgmatic']}})
                self.assertTrue(result['uncheckable'])
        result = self.render('borgmatic_backup', {'borgmatic_backup_config': {'exclude_patterns': ['/tmp/**']}})
        self.assertFalse(result['uncheckable'])

    def test_borg_mapping_and_shorthand_repositories(self):
        """Local Borg repository forms are retained while remote credentials stay out."""
        result = self.render('borgmatic_backup', {'borgmatic_backup_config': {
            'source_directories': ['/srv/source'], 'encryption_passphrase': 'secret-canary',
            'repositories': [{'path': '/srv/local'}, '/srv/another', {'path': 'ssh://user:secret-canary@example.net/./repo'}, 'user@example.net:repo'],
        }})
        self.assertIn('/srv/source', result['protected'])
        self.assertIn('/srv/local', result['protected'])
        self.assertIn('/srv/another', result['protected'])
        self.assertNotIn('secret-canary', json.dumps(result))

    def test_restic_effective_overrides_follow_native_merge(self):
        """Target overrides replace global overrides while base source lists append."""
        result = self.render('resticprofile_backup', {
            'resticprofile_sources': ['/srv/base'],
            'resticprofile_extra_config': {'repository': '/srv/global-repo', 'backup': {'source': ['/srv/global-source']}},
            '_resticprofile_raw_targets': [{'repository': '/srv/unused', 'password': 'secret-canary',
                                           'extra_config': {'repository': 'local:/srv/effective', 'backup': {'source': ['/srv/target-source']}}}],
        })
        self.assertIn('/srv/base', result['protected'])
        self.assertIn('/srv/target-source', result['protected'])
        self.assertIn('/srv/effective', result['protected'])
        self.assertNotIn('/srv/unused', result['protected'])
        self.assertNotIn('/srv/global-source', result['protected'])
        self.assertNotIn('secret-canary', json.dumps(result))

    def test_restic_command_repository_overrides_are_protected(self):
        """Command-specific local repository overrides also participate in safety."""
        result = self.render('resticprofile_backup', {'_resticprofile_raw_targets': [
            {'repository': 'sftp:backup@example.net:/repo', 'extra_config': {
                'backup': {'repository': '/srv/backup-repository'},
                'mount': {'repository': 'local:/srv/mount-repository'},
                'env': {'repository': 'secret-canary'},
            }},
        ]})
        self.assertIn('/srv/backup-repository', result['protected'])
        self.assertIn('/srv/mount-repository', result['protected'])
        self.assertNotIn('secret-canary', json.dumps(result))

    def test_restic_remote_repository_credentials_never_reach_probe(self):
        """Remote Restic URI credentials are omitted from the path-only projection."""
        result = self.render('resticprofile_backup', {'_resticprofile_raw_targets': [
            {'repository': 's3:https://secret-canary@example.net/bucket'},
        ]})
        self.assertNotIn('secret-canary', json.dumps(result))

    def test_dynamic_sources_fail_clearly(self):
        """Indirect Restic source lists reject with a controlled diagnostic."""
        result = self.render('resticprofile_backup', {'_resticprofile_raw_targets': [
            {'repository': '/repo', 'extra_config': {'backup': {'files-from': '/tmp/paths'}}},
        ]})
        self.assertTrue(result['uncheckable'])
        with self.assertRaisesRegex(probe.Unsafe, 'cannot determine'):
            probe.probe(result)

    def test_helpers_remain_identical_for_independent_role_use(self):
        """Independent roles carry exactly the same runtime and filesystem policy."""
        self.assertEqual(HELPER.read_bytes(), (ROOT / 'roles/resticprofile_backup/files/mount_preflight.py').read_bytes())


if __name__ == '__main__':
    (ROOT / '.ansible-tmp').mkdir(exist_ok=True)
    unittest.main()
