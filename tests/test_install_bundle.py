from contextlib import redirect_stdout
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import Mock, patch

if sys.platform == 'win32':
    sys.modules.setdefault('fcntl', Mock())
    sys.modules.setdefault('pwd', Mock())
import exam_software as software
import install_bundle as bundle
import preparation_profile as profiles


class BundleTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.archive = self.root / bundle.FILENAME
        self.host = {'ID': 'mos', 'VERSION': '12', 'VERSION_ID': '2021.1', 'arch': 'x86_64'}

    def test_profile_and_discovery(self):
        profile = self.root / 'profile.json'
        self.archive.touch()
        settings = {'archive': './' + bundle.FILENAME, 'offline_policy': 'require_repo'}
        profiles.write(profile, profiles.Profile(packages=settings))
        self.assertEqual(profiles.read(profile).packages, settings)
        self.assertEqual(bundle.discover(profile, settings), self.archive)
        self.assertEqual(bundle.discover(profile, {}), self.archive)
        self.assertIsNone(bundle.discover('https://example.test/profile.json', {}))
        with self.assertRaises(ValueError):
            bundle.profile_options({'archive': '../' + bundle.FILENAME})

    def test_manifest_and_path_traversal(self):
        data = json.dumps({'version': 1, 'system': self.host, 'packages': {'test.rpm': 'a' * 64}}).encode()
        with tarfile.open(self.archive, 'w:gz') as archive:
            member = tarfile.TarInfo(bundle.MANIFEST)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
        with patch.object(bundle, 'system', return_value=self.host):
            self.assertEqual(bundle.inspect(self.archive)['packages'], {'test.rpm': 'a' * 64})
        with tarfile.open(self.archive, 'w:gz') as archive:
            archive.addfile(tarfile.TarInfo('rpm/../../unexpected.rpm'))
        with self.assertRaises(ValueError):
            bundle.inspect(self.archive)

    def test_attach_crypto(self):
        import hashlib
        rpm = b'test RPM'
        payload = b'test installer'
        installer = self.root / 'installer.tar.gz'
        installer.write_bytes(payload)
        data = json.dumps({'version': 1, 'system': self.host,
                           'packages': {'test.rpm': hashlib.sha256(rpm).hexdigest()}}).encode()
        with tarfile.open(self.archive, 'w:gz') as archive:
            for name, blob in ((bundle.MANIFEST, data), ('rpm/test.rpm', rpm)):
                member = tarfile.TarInfo(name)
                member.size = len(blob)
                archive.addfile(member, io.BytesIO(blob))
        with patch.object(bundle, 'system', return_value=self.host), \
                patch.object(bundle.cryptopro_license, 'from_install_archive') as validate:
            bundle.add_cryptopro(self.archive, installer)
            validate.assert_called_once()
            self.assertEqual(bundle.inspect(self.archive)['cryptopro_sha256'], hashlib.sha256(payload).hexdigest())
            previous = self.archive.read_bytes()
            validate.side_effect = ValueError('bad installer')
            with self.assertRaises(ValueError):
                bundle.add_cryptopro(self.archive, installer)
            self.assertEqual(self.archive.read_bytes(), previous)
        with tarfile.open(self.archive, 'r:gz') as archive:
            self.assertEqual(archive.extractfile(bundle.CRYPTO_FILE).read(), payload)
            self.assertEqual(archive.extractfile('rpm/test.rpm').read(), rpm)

    def test_crypto_retries_with_profile_url_only_after_failure(self):
        report = Mock()
        url = 'https://example.test/installer.tar.gz'
        remote = Mock(return_value=0)
        crypto = bundle.cryptopro_license
        with patch.object(crypto, 'install_bundle', return_value=0):
            self.assertEqual(crypto.install_preferred(report, '/tmp/embedded', url, remote), 0)
        remote.assert_not_called()
        with patch.object(crypto, 'install_bundle', side_effect=crypto.ArchiveSourceError('Bad archive')):
            self.assertEqual(crypto.install_preferred(report, '/tmp/embedded', url, remote), 0)
        remote.assert_called_once_with(report, path=None, url=url)

    def test_bad_embedded_crypto_does_not_block_verified_rpms_with_fallback(self):
        import hashlib
        rpm = b'Test RPM'
        manifest = json.dumps({'version': 1, 'system': self.host,
                              'packages': {'test.rpm': hashlib.sha256(rpm).hexdigest()},
                              'cryptopro_sha256': 'a' * 64}).encode()
        with tarfile.open(self.archive, 'w:gz') as archive:
            for name, blob in ((bundle.MANIFEST, manifest), (bundle.CRYPTO_FILE, b'broken'), ('rpm/test.rpm', rpm)):
                member = tarfile.TarInfo(name)
                member.size = len(blob)
                archive.addfile(member, io.BytesIO(blob))
        with patch.object(bundle, 'system', return_value=self.host), patch.object(bundle, 'require_tool'), \
                patch.object(bundle, 'verify_signature'), \
                patch.object(bundle.printers, 'checked', return_value='DNO|test|0|1|1|noarch'):
            with self.assertRaises(ValueError), bundle.stage_bundle(self.archive):
                pass
            with bundle.stage_bundle(self.archive, crypto_fallback=True) as staged:
                self.assertIsNone(staged.crypto_path)
                self.assertEqual(len(staged.index), 1)

    def test_source_priority(self):
        rpm = software.Package('pycharm-community', '0', '2023.2', '5', 'x86_64')
        requirement = software.Requirement(rpm.name)
        local = Mock()
        local.index = {rpm: (self.archive, 'a' * 64)}
        local.matching.side_effect = lambda candidate, hashes: bundle.Bundle(self.root, local.index, None).matching(candidate, hashes)
        rows = 'DNO|pycharm-community|0|2023.2|5|x86_64'
        key = bundle.Bundle.identity(rpm)
        scenarios = [('local', 0, 'a' * 64, True), ('repo', 0, 'b' * 64, True),
                     ('local', 1, None, True), ('skip', 1, None, False)]
        for source, status, checksum, allow in scenarios:
            with self.subTest(source=source, online=status == 0):
                local.allow_fallback.return_value = allow
                local.install.reset_mock()
                installed = {rpm.name: [rpm]}
                with patch.object(software.printers, 'checked', return_value='x86_64'), \
                        patch.object(software.printers, 'command', return_value=Mock(returncode=status, stdout=rows)), \
                        patch.object(bundle, 'remote_hashes', return_value={key: {checksum}}), \
                        patch.object(software, 'system_packages', side_effect=[{}, installed]), \
                        patch.object(software, 'install_packages') as online, redirect_stdout(io.StringIO()):
                    result = software._run([requirement], 'koge', True, lambda a, b: (a > b) - (a < b), bundle=local)
                self.assertEqual(result, 2 if source == 'skip' else 0)
                self.assertEqual(local.install.call_count, int(source == 'local'))
                self.assertEqual(online.call_count, int(source == 'repo'))


if __name__ == '__main__':
    unittest.main()

