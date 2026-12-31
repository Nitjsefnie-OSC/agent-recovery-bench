"""The archive of a release: what goes in, and what a check of a copy finds."""
from contextlib import redirect_stderr, redirect_stdout
import io
from pathlib import Path
import shutil
import subprocess
import tarfile
from tempfile import TemporaryDirectory
import unittest
import zipfile

from scripts import release_archive as archive

ROOT = Path(__file__).resolve().parents[1]
WHEEL, SDIST = 'agent_recovery_bench-1.0-py3-none-any.whl', 'agent_recovery_bench-1.0.tar.gz'
SOURCE = 'agent-recovery-bench-1.0-source.tar'
CODE = b'print("released")\n'


def git(repository, *command):
    identity = ('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', '-c', 'commit.gpgsign=false')
    subprocess.run(['git', '-C', str(repository), *identity, *command], capture_output=True, check=True)


def distributions(directory, code=CODE):
    directory.mkdir()
    with zipfile.ZipFile(directory / WHEEL, 'w') as wheel:
        wheel.writestr('package/', b'')
        wheel.writestr('package/run.py', code)
        wheel.writestr('agent_recovery_bench-1.0.dist-info/METADATA', b'Version: 1.0\n')
    with tarfile.open(directory / SDIST, 'w:gz') as source:
        for name, data in (('package/run.py', CODE), ('PKG-INFO', b'Version: 1.0\n')):
            member = tarfile.TarInfo('agent_recovery_bench-1.0/' + name)
            member.size = len(data)
            source.addfile(member, io.BytesIO(data))
    return directory


def command(*argv):
    out, error = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(error):
        code = archive.main([str(value) for value in argv])
    return code, out.getvalue(), error.getvalue()


class Archive(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.repository = self.root / 'repository'
        (self.repository / 'package').mkdir(parents=True)
        (self.repository / 'package/run.py').write_bytes(CODE)
        git(self.repository, 'init', '-q')
        git(self.repository, 'add', '.')
        git(self.repository, 'commit', '-q', '-m', 'release')
        git(self.repository, 'tag', 'v1.0')
        self.dist = distributions(self.root / 'dist')
        self.kept = self.repository / 'docs/archive/1.0'
        self.kept.mkdir(parents=True)
        (self.kept / 'README.md').write_text('# 1.0\n')
        # The first build has nothing to compare with. Its checksums are reviewed and kept.
        with self.assertRaises(FileNotFoundError):
            archive.build('1.0', self.dist, self.root / 'first', self.repository)
        shutil.copy(self.root / 'first' / archive.SUMS, self.kept)

    def build(self, name, dist=None):
        problems = archive.build('1.0', dist or self.dist, self.root / name, self.repository)
        return self.root / name, problems

    def test_a_clean_copy_passes_and_one_changed_byte_is_named(self):
        built, problems = self.build('built')
        self.assertEqual(problems, [])
        copy = self.root / 'copy'
        shutil.copytree(built, copy)
        self.assertEqual(command('verify', copy), (0, 'Verified: 5 files\n', ''))
        data = bytearray((copy / WHEEL).read_bytes())
        data[len(data) // 2] ^= 1
        (copy / WHEEL).write_bytes(data)
        self.assertEqual(command('verify', copy), (1, f'changed: {WHEEL}\n', ''))
        (copy / SDIST).unlink()
        (copy / 'notes.txt').touch()
        self.assertEqual(command('verify', copy)[:2],
                         (1, f'changed: {WHEEL}\nmissing: {SDIST}\nadditional: notes.txt\n'))

    def test_only_the_commit_of_the_tag_goes_in(self):
        built, _ = self.build('built')
        (self.repository / 'package/run.py').write_bytes(b'print("later")\n')
        (self.repository / 'later.py').touch()
        git(self.repository, 'add', '.')
        git(self.repository, 'commit', '-q', '-m', 'later')
        (self.repository / '.env').write_text('untracked')
        git(self.repository, 'config', 'tar.umask', '0077')
        again, problems = self.build('again')
        self.assertEqual(problems, [])
        for path in built.iterdir():
            self.assertEqual(path.read_bytes(), (again / path.name).read_bytes(), path.name)
        with tarfile.open(again / SOURCE) as source:
            self.assertEqual([m.name for m in source if m.isfile()], ['agent-recovery-bench-1.0/package/run.py'])

    def test_a_distribution_with_another_file_is_refused(self):
        dist = distributions(self.root / 'other', code=b'print("later")\n')
        with self.assertRaisesRegex(ValueError, f'{WHEEL}: package/run.py is not the file of v1.0'):
            self.build('built', dist)
        self.assertFalse((self.root / 'built').exists())

    def test_the_kept_checksums_find_an_archive_that_was_replaced_with_its_own(self):
        built, _ = self.build('built')
        (built / WHEEL).write_bytes(b'replaced')
        sums = built / archive.SUMS
        old = archive.checksums(sums)[WHEEL]
        sums.write_bytes(sums.read_bytes().replace(old.encode(), archive.sha256(b'replaced').hexdigest().encode()))
        self.assertEqual(command('verify', built)[0], 0)
        self.assertEqual(command('verify', built, '--manifest', self.kept / archive.SUMS)[:2],
                         (1, f'changed: {archive.SUMS}\nchanged: {WHEEL}\n'))

    def test_checksums_that_cannot_be_trusted_are_no_result(self):
        built, _ = self.build('built')
        lines = (built / archive.SUMS).read_text().splitlines(keepends=True)
        for case in ([], lines[::-1], lines + lines[-1:], ['0' * 64 + '  ../outside\n'], ['not a checksum\n']):
            with self.subTest(case=case):
                (built / archive.SUMS).write_text(''.join(case))
                code, out, error = command('verify', built)
                self.assertEqual((code, out), (2, ''))
                self.assertIn('Not checked: SHA256SUMS', error)
        self.assertEqual(command('verify', self.root / 'absent')[0], 2)

    def test_checksums_that_list_themselves_are_no_result(self):
        built, _ = self.build('built')
        valid = (built / archive.SUMS).read_text().splitlines(keepends=True)
        entry = f'{"0" * 64}  {archive.SUMS}\n'
        (self.root / 'only').mkdir()
        for directory, lines in ((self.root / 'only', []), (built, valid)):
            listed = ''.join(sorted([*lines, entry], key=lambda line: line[66:]))
            kept = self.root / 'kept.txt'
            kept.write_text(listed)
            with self.subTest(directory=directory.name):
                code, out, error = command('verify', directory, '--manifest', kept)
                self.assertEqual((code, out), (2, ''))
                self.assertIn('Not checked: kept.txt', error)
                (directory / archive.SUMS).write_text(listed)
                code, out, error = command('verify', directory)
                self.assertEqual((code, out), (2, ''))
                self.assertIn(f'Not checked: {archive.SUMS}', error)

    def test_each_kept_readme_has_its_reviewed_checksum(self):
        for sums in ROOT.glob('docs/archive/*/' + archive.SUMS):
            readme = archive.text(sums.with_name('README.md')).encode()
            self.assertEqual(archive.checksums(sums)['README.md'], archive.sha256(readme).hexdigest(), sums.parent.name)


if __name__ == '__main__':
    unittest.main()
