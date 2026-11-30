"""Region font source preparation from synthetic Sony archives; no camera I/O."""
from contextlib import contextmanager
from io import BytesIO
import json
import tarfile
from types import SimpleNamespace
from unittest.mock import patch
import zlib
import pytest
from desktopapp import official, regionfonts

PAYLOADS = {name: (name + ' font bytes ').encode() * (i + 3) for i, name in enumerate(regionfonts.NAMES)}


def sum_text(payloads, extra=''):
    rows = ['5,ffffffff,00000000,000001ed,00000000,000003e8,root,root,-1,-1,tmp/images,']
    for name, data in payloads.items():
        rows.append('0,%08x,%08x,000001a4,00000000,000003e8,root,root,-1,-1,tmp/images/%s,'
                    % (zlib.crc32(data) & 0xffffffff, len(data), name))
    rows.append('0,1e93e118,0000001b,000001a4,00000000,000003e8,root,root,-1,-1,tmp/hosts,')
    return ('\n'.join(rows) + extra + '\n').encode()


def archive(payloads=PAYLOADS, summed=None, symlink=None, extra=''):
    stream = BytesIO()
    with tarfile.open(fileobj=stream, mode='w') as tar:
        def add(name, data):
            info = tarfile.TarInfo(name);info.size = len(data);tar.addfile(info, BytesIO(data))
        add(regionfonts.SUM_MEMBER, sum_text(summed if summed is not None else payloads, extra))
        for name, data in payloads.items():
            if name == symlink:
                info = tarfile.TarInfo(regionfonts.MEMBER_ROOT + name);info.type = tarfile.SYMTYPE
                info.linkname = '/usr/lib/appFw.so';tar.addfile(info)
            else:
                add(regionfonts.MEMBER_ROOT + name, data)
        add('0800_appli/tmp/hosts', b'127.0.0.1 localhost\n')
    stream.seek(0)
    return tarfile.open(fileobj=stream, mode='r:')


def test_extract_keeps_only_the_three_crc_checked_fonts(tmp_path):
    rows = regionfonts.extract(archive(), tmp_path)
    assert set(rows) == set(regionfonts.NAMES)
    assert {p.name for p in tmp_path.iterdir()} == set(regionfonts.NAMES)
    for name, data in PAYLOADS.items():
        assert (tmp_path / name).read_bytes() == data
        assert rows[name]['camera_path'] == '/tmp/images/' + name
        assert rows[name]['crc32'] == '%08x' % (zlib.crc32(data) & 0xffffffff)


@pytest.mark.parametrize('fault', ['crc', 'size', 'missing_row', 'missing_member', 'symlink', 'duplicate_row'])
def test_bad_archive_never_produces_a_source(tmp_path, fault):
    payloads = dict(PAYLOADS);summed = dict(PAYLOADS);name = regionfonts.NAMES[0]
    if fault == 'crc':payloads[name] = payloads[name][:-1] + b'X'
    elif fault == 'size':payloads[name] = payloads[name] + b'!'
    elif fault == 'missing_row':summed.pop(name)
    elif fault == 'missing_member':payloads.pop(name)
    extra = ('\n0,00000000,00000001,000001a4,0,0,root,root,-1,-1,tmp/images/%s,' % name
             if fault == 'duplicate_row' else '')
    with pytest.raises((ValueError, KeyError)):
        regionfonts.extract(archive(payloads, summed, symlink=name if fault == 'symlink' else None,
                                    extra=extra), tmp_path)


def prepared(tmp_path):
    @contextmanager
    def firmware(path):
        stream = archive().fileobj;stream.seek(0)
        yield SimpleNamespace(firmware=stream), 'test-decoder'
    source = tmp_path / 'BODYDATA.DAT';source.write_bytes(b'official input')
    with patch.object(official, 'firmware', firmware):
        return regionfonts.prepare(source, tmp_path / 'cache'), source


def test_prepare_publishes_a_checked_source_without_touching_the_input(tmp_path):
    folder, source = prepared(tmp_path)
    manifest = regionfonts.load(folder)
    assert manifest['camera_io'] is False and source.read_bytes() == b'official input'
    assert regionfonts.targets(manifest) == {
        name: dict(bytes=len(data), sha256=manifest['files'][name]['sha256']) for name, data in PAYLOADS.items()}
    assert not [p for p in (tmp_path / 'cache').iterdir() if p.name.startswith('preparing-')]


@pytest.mark.parametrize('fault', ['model', 'version', 'file', 'path', 'missing'])
def test_changed_cache_is_rejected_before_use(tmp_path, fault):
    folder, _ = prepared(tmp_path)
    path = tmp_path / 'cache' / folder.rsplit('/', 1)[-1] / 'source.private.json'
    value = json.loads(path.read_text())
    if fault == 'model':value['model'] = 'ILCE-7CR'
    elif fault == 'version':value['version'] = '2.00'
    elif fault == 'file':(path.parent / regionfonts.NAMES[0]).write_bytes(b'changed')
    elif fault == 'path':value['files'][regionfonts.NAMES[0]]['camera_path'] = '/usr/lib/appFw.so'
    else:value['files'].pop(regionfonts.NAMES[0])
    path.write_text(json.dumps(value))
    with pytest.raises(ValueError):regionfonts.load(path.parent)
