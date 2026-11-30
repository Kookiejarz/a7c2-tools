"""Prepare Sony's /tmp/images fonts from a user's official 2.01 update.

Sony's updater installs ``0800_appli/tmp/images`` onto the writable work
partition. Bodies that left the factory without them cannot render the
Simplified/Traditional Chinese fonts listed in ``/usr/share/app/fontlist.dat``.
This module only reads the user's file; it never opens USB or ships Sony bytes.
"""
from hashlib import sha256
import json
from pathlib import Path
import tarfile
import tempfile
import uuid
import zlib
from . import official
from .paths import data_root, write_json

SCHEMA = 'a7c2-region-fonts-source/1'
NAMES = ('MYingHeiC-GB18030-SJ_wIcon.ltt', 'MYingHeiC-Big5-SJ_wIcon.ltt', 'Sony_DI_Icons.ttf')
MEMBER_ROOT = '0800_appli/tmp/images/'
SUM_MEMBER = '0801_appli_sum/appli.sum'
SUM_ROOT = 'tmp/images/'
CAMERA_ROOT = '/tmp/images/'
MAX_BYTES = 8 * 1024 * 1024


def checksums(raw):
    """Return Sony's declared CRC32 and size for the three font rows."""
    rows = {}
    for line in raw.decode('ascii').splitlines():
        parts = line.split(',')
        if len(parts) < 11 or parts[0] != '0' or not parts[10].startswith(SUM_ROOT):
            continue
        name = parts[10][len(SUM_ROOT):]
        if name not in NAMES:
            continue
        if name in rows or len(parts[1]) != 8 or len(parts[2]) != 8:
            raise ValueError('Malformed or duplicate appli.sum font row: ' + name)
        rows[name] = dict(crc32=int(parts[1], 16), bytes=int(parts[2], 16))
    if set(rows) != set(NAMES):
        raise ValueError('appli.sum lacks font rows: ' + ', '.join(sorted(set(NAMES) - set(rows))))
    return rows


def extract(archive, output):
    """Copy the three regular members whose size and CRC32 match appli.sum."""
    output = Path(output)
    member = archive.getmember(SUM_MEMBER)
    if not member.isfile():
        raise ValueError('Sony update lacks appli.sum')
    declared = checksums(archive.extractfile(member).read())
    rows = {}
    for name in NAMES:
        member = archive.getmember(MEMBER_ROOT + name)
        spec = declared[name]
        if not member.isfile() or member.size != spec['bytes'] or not 0 < member.size <= MAX_BYTES:
            raise ValueError('Invalid Sony font member: ' + name)
        crc, digest, size = 0, sha256(), 0
        with archive.extractfile(member) as source, (output / name).open('xb') as target:
            while block := source.read(1024 * 1024):
                crc = zlib.crc32(block, crc)
                digest.update(block)
                size += len(block)
                target.write(block)
        if size != spec['bytes'] or crc & 0xffffffff != spec['crc32']:
            raise ValueError('Sony font differs from appli.sum: ' + name)
        rows[name] = dict(bytes=size, crc32='%08x' % spec['crc32'], sha256=digest.hexdigest(),
                          camera_path=CAMERA_ROOT + name)
    return rows


def prepare(source, cache=None):
    """Validate model/version and keep a checked local copy of the fonts."""
    source = Path(source).expanduser().resolve(strict=True)
    cache = Path(cache or data_root() / 'region-fonts-source')
    cache.mkdir(parents=True, exist_ok=True)
    target = cache / ('sony-2.01-' + uuid.uuid4().hex[:12])
    with tempfile.TemporaryDirectory(prefix='preparing-', dir=cache) as temporary:
        folder = Path(temporary)
        with official.firmware(source) as (contents, decoder):
            with tarfile.open(fileobj=contents.firmware, mode='r:') as archive:
                rows = extract(archive, folder)
        write_json(folder / 'source.private.json', dict(schema=SCHEMA, model='ILCE-7CM2', version='2.01',
                   decoder=decoder, files=rows, camera_io=False))
        load(folder)
        folder.rename(target)
    return str(target)


def load(folder):
    """Recheck a prepared source immediately before it is used."""
    folder = Path(folder)
    manifest = json.loads((folder / 'source.private.json').read_text(encoding='utf-8'))
    if (manifest.get('schema'), manifest.get('model'), manifest.get('version')) != (SCHEMA, 'ILCE-7CM2', '2.01'):
        raise ValueError('Expected Sony ILCE-7CM2 2.01 region fonts')
    if set(manifest.get('files', {})) != set(NAMES):
        raise ValueError('Incomplete region font source')
    for name, row in manifest['files'].items():
        path = folder / name
        if row.get('camera_path') != CAMERA_ROOT + name or not path.is_file() or path.is_symlink() \
                or path.stat().st_size != row['bytes']:
            raise ValueError('Region font path/size differs: ' + name)
        crc, digest = 0, sha256()
        with path.open('rb') as stream:
            while block := stream.read(1024 * 1024):
                crc = zlib.crc32(block, crc)
                digest.update(block)
        if digest.hexdigest() != row['sha256'] or '%08x' % (crc & 0xffffffff) != row['crc32']:
            raise ValueError('Region font contents differ: ' + name)
    return manifest


def targets(manifest):
    return {name: dict(bytes=row['bytes'], sha256=row['sha256']) for name, row in manifest['files'].items()}
