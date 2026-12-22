"""Public build inputs and Windows resources; no publishing or system changes."""
import hashlib
import json
import math
import os
from pathlib import Path
import stat
import struct
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'src'))
from core.version import VERSION
PUBLIC_ROOT = ('LICENSE', '.gitignore', '.gitattributes', '.editorconfig',
               'requirements.txt', 'requirements-build.txt', 'requirements-agent.txt', 'README.md',
               '.github/workflows/ci.yml', 'docs/USER_GUIDE.md',
               'docs/RELEASE_NOTES_v0.3.1.md', 'docs/RELEASE_NOTES_v0.3.2.md',
               f'docs/RELEASE_NOTES_v{VERSION}.md',
               'docs/REQUIREMENTS_v0.4.0_GA.md',
               'docs/REQUIREMENTS_v0.5.0.md',
               'docs/REQUIREMENTS_v0.5.0-rc2.md',
               'docs/REVIEW_RULES.md', 'docs/WINDOWS_ACCEPTANCE.md')
SOURCE_EXTENSIONS = {'.ps1', '.cs', '.cmd', '.py', '.html', '.css', '.js', '.mjs', '.cjs'}
SOURCE_DIRECTORIES = ('src', 'scripts', 'tests')


def _assert_public_path(path):
    """Do not let build/export inputs follow a link outside their whitelist."""
    for candidate in (path, *path.parents):
        info = candidate.lstat()
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & 0x400:
            raise ValueError('Public source inputs do not follow links: ' + str(candidate))
        if candidate == ROOT:
            break


def public_source_files():
    """One public file whitelist shared by builds and the PowerShell exporter."""
    def scan_error(error):
        raise error

    files = set(PUBLIC_ROOT)
    for name in PUBLIC_ROOT:
        path = ROOT / name
        _assert_public_path(path)
        if not path.is_file():
            raise ValueError('Required public file is missing: ' + name)
    for name in SOURCE_DIRECTORIES:
        directory = ROOT / name
        _assert_public_path(directory)
        if not directory.is_dir():
            raise ValueError('Required public source directory is missing: ' + name)
        for parent, directories, names in os.walk(directory, followlinks=False, onerror=scan_error):
            for child in directories:
                _assert_public_path(Path(parent) / child)
            directories[:] = [child for child in directories if child != '__pycache__']
            for child in names:
                path = Path(parent) / child
                _assert_public_path(path)
                relative = path.relative_to(ROOT).as_posix()
                if not path.is_file() or path.suffix.lower() not in SOURCE_EXTENSIONS:
                    raise ValueError('Unexpected public source file type: ' + relative)
                files.add(relative)
    return sorted(files)


def source_snapshot():
    return {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
            for name in public_source_files()}


def write_version_resource(path, version, product, title):
    base, _, candidate = version.partition('-rc')
    number = tuple(int(part) for part in base.split('.')) + (int(candidate or 0),)
    strings = {'CompanyName': 'PowerPlanManager contributors', 'FileDescription': title,
               'FileVersion': version, 'InternalName': product,
               'OriginalFilename': product + '.exe', 'ProductName': title,
               'ProductVersion': version, 'LegalCopyright': 'See LICENSE.txt'}
    items = ',\n'.join(f'StringStruct({key!r}, {value!r})' for key, value in strings.items())
    path.write_text(f'''VSVersionInfo(
  ffi=FixedFileInfo(filevers={number!r}, prodvers={number!r}, mask=0x3f,
                   flags={2 if candidate else 0}, OS=0x40004, fileType=0x1, subtype=0, date=(0, 0)),
  kids=[StringFileInfo([StringTable('040904B0', [{items}])]),
        VarFileInfo([VarStruct('Translation', [1033, 1200])])])
''', encoding='utf-8')


def write_icon(path):
    """Original geometric power glyph, rendered directly into a 32-bit ICO."""
    size = 64
    pixels = bytearray()
    for y in reversed(range(size)):
        for x in range(size):
            color = [0, 0, 0, 0]
            for dy in (0.125, 0.375, 0.625, 0.875):
                for dx in (0.125, 0.375, 0.625, 0.875):
                    px, py = x + dx, y + dy
                    rounded = math.hypot(max(abs(px-32)-20, 0), max(abs(py-32)-20, 0)) <= 10
                    radius = math.hypot(px-32, py-34)
                    arc = 15 <= radius <= 20 and not (py < 24 and abs(px-32) < 9)
                    bar = abs(px-32) <= 2.7 and 12 <= py <= 33
                    rgba = (255, 255, 255, 255) if (arc or bar) else ((37, 99, 235, 255) if rounded else (0, 0, 0, 0))
                    for i, value in enumerate(rgba): color[i] += value
            r, g, b, a = (round(value/16) for value in color)
            pixels.extend((b, g, r, a))
    mask = bytes(((size + 31)//32)*4*size)
    dib = struct.pack('<IIIHHIIIIII', 40, size, size*2, 1, 32, 0,
                      len(pixels), 0, 0, 0, 0) + pixels + mask
    path.write_bytes(struct.pack('<HHH', 0, 1, 1) +
                     struct.pack('<BBBBHHII', size, size, 0, 0, 1, 32, len(dib), 22) + dib)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-files', action='store_true', required=True)
    parser.parse_args()
    print(json.dumps(public_source_files(), ensure_ascii=True))
