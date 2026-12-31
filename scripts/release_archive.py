"""Prepare a release for a permanent archive such as Zenodo, and verify a copy of it. Offline.

    python scripts/release_archive.py build 1.0.0rc5 --dist dist --out archive
    python scripts/release_archive.py verify archive

The source comes from the release tag, never from the checkout. The archive's README and the
reviewed checksums are kept in docs/archive/VERSION. Exit 0: verified. 1: a file is missing,
changed or additional. 2: the archive could not be built or read.
"""
import argparse
from hashlib import sha1, sha256
import io
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
SUMS = 'SHA256SUMS'
LINE = re.compile(r'([0-9a-f]{64})  ([A-Za-z0-9][A-Za-z0-9._-]*)')


def git(repository, *command):
    # A person's own settings must not change the bytes of the source archive.
    fixed = ('-c', 'tar.umask=0002', '-c', 'core.autocrlf=false', '-c', 'core.eol=lf')
    return subprocess.run(['git', '-C', str(repository), *fixed, *command],
                          capture_output=True, check=True).stdout


def text(path):
    # With line feeds only, also in a checkout on Windows.
    return path.read_text(encoding='utf8')


def packaged(name, data):
    """The source files in a distribution, by their path in the repository."""
    if name.endswith('.whl'):
        with zipfile.ZipFile(io.BytesIO(data)) as wheel:
            return {n: wheel.read(n) for n in wheel.namelist()
                    if not n.endswith('/') and '.dist-info/' not in n}
    with tarfile.open(fileobj=io.BytesIO(data)) as source:
        files = {m.name.split('/', 1)[1]: source.extractfile(m).read() for m in source if m.isfile()}
    files.pop('PKG-INFO', None)
    return files


def build(version, dist, out, repository=ROOT):
    """Write the archive to a new directory and return what differs from the reviewed checksums."""
    tag, kept = f'refs/tags/v{version}^{{commit}}', repository / 'docs/archive' / version
    commit = git(repository, 'rev-parse', '--verify', tag).decode().strip()
    tree = {}
    for entry in git(repository, 'ls-tree', '-r', '-z', commit).decode().split('\0')[:-1]:
        meta, path = entry.split('\t', 1)
        tree[path] = meta.split()[2]
    files = {'README.md': text(kept / 'README.md').encode()}
    for name in (f'agent_recovery_bench-{version}-py3-none-any.whl', f'agent_recovery_bench-{version}.tar.gz'):
        files[name] = (dist / name).read_bytes()
        for path, data in packaged(name, files[name]).items():
            if tree.get(path) != sha1(b'blob %d\0' % len(data) + data).hexdigest():
                raise ValueError(f'{name}: {path} is not the file of v{version}')
    source = f'agent-recovery-bench-{version}'
    files[f'{source}-source.tar'] = git(repository, 'archive', '--format=tar', f'--prefix={source}/', commit)
    files[SUMS] = ''.join(f'{sha256(files[name]).hexdigest()}  {name}\n' for name in sorted(files)).encode()
    out.mkdir()
    for name, data in files.items():
        (out / name).write_bytes(data)
    return verify(out, kept / SUMS)


def checksums(path):
    lines = [LINE.fullmatch(line) for line in text(path).splitlines()]
    names = [line[2] for line in lines if line]
    # A list with its own checksum in it cannot be right.
    if not names or not all(lines) or names != sorted(set(names)) or SUMS in names:
        raise ValueError(f'{path.name} is not a sorted list of checksums of the other files')
    return {line[2]: line[1] for line in lines}


def verify(directory, manifest=None):
    """Return one line for each file that is missing, changed or additional."""
    manifest = manifest or directory / SUMS
    expected = checksums(manifest)
    expected[SUMS] = sha256(text(manifest).encode()).hexdigest()
    found = {path.name: path for path in directory.iterdir()}
    problems = []
    for name in sorted({*expected, *found}):
        if name not in found:
            problems.append(f'missing: {name}')
        elif name not in expected:
            problems.append(f'additional: {name}')
        elif (found[name].is_symlink() or not found[name].is_file()
              or sha256(found[name].read_bytes()).hexdigest() != expected[name]):
            problems.append(f'changed: {name}')
    return problems


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest='command', required=True)
    command = commands.add_parser('build', help='write the archive of a release to a new directory')
    command.add_argument('version', help='without the v of its tag')
    command.add_argument('--dist', type=Path, required=True, help='directory with the released wheel and source archive')
    command.add_argument('--out', type=Path, required=True)
    command = commands.add_parser('verify', help='check every file of an archive')
    command.add_argument('directory', type=Path)
    command.add_argument('--manifest', type=Path, help=f'a {SUMS} kept elsewhere, instead of the one in the archive')
    args = parser.parse_args(argv)
    try:
        if args.command == 'build':
            args.directory = args.out
            problems = build(args.version, args.dist, args.out)
        else:
            problems = verify(args.directory, args.manifest)
    except subprocess.CalledProcessError as error:
        print(f'Not checked: {error.stderr.decode(errors="replace").strip()}', file=sys.stderr)
        return 2
    except (OSError, ValueError, tarfile.TarError, zipfile.BadZipFile) as error:
        print(f'Not checked: {error}', file=sys.stderr)
        return 2
    print('\n'.join(problems) or f'Verified: {len(list(args.directory.iterdir()))} files')
    return int(bool(problems))


if __name__ == '__main__':
    raise SystemExit(main())
