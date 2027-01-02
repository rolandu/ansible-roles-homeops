"""Read-only mount capability probe. Input is path-only JSON, never native config.

Kept identical in both backup roles so either role can run independently.
"""
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys


class Unsafe(ValueError):
    pass


def beneath(path, parent):
    return path == parent or path.startswith(parent.rstrip('/') + '/')


def absolute(path):
    if not isinstance(path, str) or not path.startswith('/') or any(c in path for c in '\n\r\x00*?[]{}$~'):
        raise Unsafe('Mount safety requires literal absolute source and local repository paths.')
    return os.path.normpath(path)


def mountpoints():
    with open('/proc/self/mountinfo', encoding='utf-8') as stream:
        return [re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), line.split()[4]) for line in stream]


def safe_directory(path, protected, active):
    normalized = absolute(path)
    if path != normalized or path == '/' or path.startswith('//'):
        raise Unsafe('Mount directory must be a normalized absolute non-root path.')
    # Do this before touching the directory, even with lstat/realpath: a stale
    # FUSE mount can hang filesystem operations. Never descend into a mount.
    if any(beneath(point, path) for point in active):
        raise Unsafe('An active mount exists at or below the mount directory; unmount it manually first.')
    current = '/'
    for part in path.strip('/').split('/'):
        current = os.path.join(current, part)
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise Unsafe('Mount directory and existing parents must be directories without symlinks.')
    for value in protected:
        other = absolute(value)
        if value != other or value.startswith('//'):
            raise Unsafe('Source, local repository and role-managed paths must use normalized absolute spellings.')
        if beneath(path, other) or beneath(other, path):
            raise Unsafe('Mount directory overlaps a source, local repository or role-managed path.')
        # strict=True checks aliases and permission failures; missing suffixes
        # are allowed because sources/repositories need not exist yet.
        suffix = []
        existing = other
        while True:
            try:
                resolved = str(Path(existing).resolve(strict=True))
                break
            except FileNotFoundError:
                # A missing ordinary suffix is safe to append later. A
                # dangling alias must not disappear as we walk up the path:
                # creating the mount directory could make that alias overlap.
                try:
                    info = os.lstat(existing)
                except FileNotFoundError:
                    pass
                else:
                    if stat.S_ISLNK(info.st_mode):
                        raise Unsafe('Dangling source or local repository aliases cannot be checked safely.')
                existing, tail = os.path.split(existing)
                suffix.insert(0, tail)
        resolved = os.path.join(resolved, *suffix)
        if beneath(path, resolved) or beneath(resolved, path):
            raise Unsafe('Mount directory overlaps a resolved source or local repository alias.')
    if os.path.isdir(path) and os.listdir(path):
        raise Unsafe('Existing mount directory must be empty.')


def installed_packages():
    result = subprocess.run(
        ['dpkg-query', '-W', '-f=${binary:Package}\t${db:Status-Status}\t${Version}\n'],
        capture_output=True, text=True, check=True,
    )
    return {name.split(':')[0]: version for name, status, version in
            (line.split('\t') for line in result.stdout.splitlines()) if status == 'installed'}


def helper_major(path):
    # dpkg may retain /bin ownership on merged-/usr systems. Check both
    # spellings, and require the executable's resolved target to be owned too.
    for candidate in {path, os.path.realpath(path)}:
        aliases = {candidate}
        if candidate.startswith('/usr/bin/'):
            aliases.add(candidate[4:])
        elif candidate.startswith('/bin/'):
            aliases.add('/usr' + candidate)
        owned = False
        for alias in aliases:
            result = subprocess.run(['dpkg-query', '-S', alias], capture_output=True, text=True)
            if any(line.split(': ', 1)[0].split(':')[0] in ('fuse', 'fuse3')
                   for line in result.stdout.splitlines() if ': ' in line):
                owned = True
        if not owned:
            raise Unsafe('Unknown FUSE helper ownership; install an unmodified distribution FUSE runtime.')
    result = subprocess.run([path, '--version'], capture_output=True, text=True)
    match = re.search(r'fusermount(?:3)? version:\s*([23])\.', result.stdout + result.stderr)
    if result.returncode or not match:
        raise Unsafe('Unknown FUSE helper version; repair the distribution FUSE runtime.')
    return int(match[1])


def runtime(packages):
    helpers = {name: helper_major(path) for name in ('fusermount3', 'fusermount')
               if (path := shutil.which(name))}
    fuse2 = bool(re.match(r'^(?:\d+:)?2\.', packages.get('fuse', '')))
    if ('fusermount3' in helpers and helpers['fusermount3'] != 3
            or 3 in helpers.values() and 'fuse3' not in packages
            or 2 in helpers.values() and not fuse2
            or 'fuse3' in packages and (helpers.get('fusermount3') != 3 or helpers.get('fusermount') not in (2, 3))
            or fuse2 and helpers.get('fusermount') != 2):
        raise Unsafe('Inconsistent FUSE packages/helpers; repair the distribution runtime before enabling mounts.')
    # libfuse2 and a transitional fuse package alone are not runtime evidence.
    return 3 if 'fuse3' in packages or not fuse2 else 2


def probe(data):
    if data.get('uncheckable'):
        raise Unsafe('Mount safety cannot determine effective source or local repository paths from this configuration.')
    if 'directory' in data:
        safe_directory(data['directory'], data['protected'], mountpoints())
    packages = installed_packages()
    selected = runtime(packages)
    required = ['fuse3'] if selected == 3 else ['fuse']
    if data['borg']:
        required += ['pkg-config', 'libfuse3-dev' if selected == 3 else 'libfuse-dev']
    ready = all(name in packages for name in required)
    if data.get('require_ready') and not ready:
        raise Unsafe('Mount prerequisites are missing; provide the selected runtime and headers or enable install_packages.')
    return {'runtime': selected, 'packages': required, 'ready': ready}


def main():
    try:
        print(json.dumps(probe(json.load(sys.stdin))))
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, subprocess.SubprocessError):
        # Never stringify OS/subprocess exceptions: they may embed path inputs.
        # Deliberate diagnostics below contain no supplied values.
        error = sys.exc_info()[1]
        print(str(error) if isinstance(error, Unsafe) else 'Mount safety preflight could not inspect paths or FUSE prerequisites.', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
